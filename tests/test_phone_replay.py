"""P07 tests: Full end-to-end replay from synthetic triage pack through viewing, chunked transfer,
decisions, album apply, Live Photo/original drain, disk unplug/reconnect, lost responses, and M12 replay fixture.

Reuses real production modules:
- ``intake.photos_triage`` (scan_library, record_decisions, report_batch, apply_batch, resolve_similarity_group)
- ``intake.photos_viewing`` (view_batch with fake Antigravity-4 CLI)
- ``intake.phone_pack`` (build_pack with private ID mapping and P3->sRGB)
- ``intake.phone_port`` (PhonePort and strict desk-phone-v1 validators)
- ``intake.phone_transfer`` (send_pack, list_decisions, list_rules, report_result, withdraw)
- ``intake.phone_originals`` (set_target, queue_originals, drain_originals)
- ``intake.phone_sync`` (sync_once)

Does NOT read stdin. Always verifies ``tests/fixtures/desk-phone.json`` against
``tests/fixtures/desk-phone.source.sha256``. When ``DESK_PHONE_CONTRACT_SOURCE`` is set,
compares the source file byte-for-byte with the local mirror and fixed SHA-256.
All data is synthetic; no real Photos library, model, or network service is touched.
"""
from __future__ import annotations

import base64
import copy
import hashlib
import io
import json
import logging
import os
import random
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import textwrap
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
from PIL import Image, ImageCms, ImageDraw
from PIL.TiffImagePlugin import IFDRational

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from intake import (
    footage_tiers,
    phone_originals,
    phone_pack,
    phone_port,
    phone_sync,
    phone_transfer,
    photos_album_pull,
    photos_triage,
    photos_viewing,
)
from studio.script_sheet.desk_port import (
    DeskAway,
    DeskChanged,
    DeskDenied,
    DeskNotFound,
    DeskRefused,
    DeskUnreadable,
)

MIRROR_JSON_PATH = REPO_ROOT / "tests" / "fixtures" / "desk-phone.json"
MIRROR_SHA_PATH = REPO_ROOT / "tests" / "fixtures" / "desk-phone.source.sha256"
REPLAY_FIXTURE_PATH = REPO_ROOT / "tests" / "fixtures" / "desk-phone-replay.json"
CONTRACT_SOURCE_ENV = "DESK_PHONE_CONTRACT_SOURCE"

GIB = 1024 * 1024 * 1024
MAX_ITEMS_PER_PART = 50
MAX_PART_REQUEST_BYTES = 4 * 1024 * 1024

SECRET_ALBUM_NAME = "私密家庭相册P07Sentinel"
RAW_PHOTO_MARKER = b"SYNTHETIC-RAW-PHOTO-SENTINEL-P07"
EXIF_COMMENT_MARKER = b"SecretPhotoExifCommentP07"
SECRET_COORD_LAT = "39.9042"
SECRET_COORD_LON = "116.4074"
FORBIDDEN_ALBUM_NAMES = ("特别好", "建议删", SECRET_ALBUM_NAME)

ACCOUNT_A = {
    "grant_id": "grant-p07-aaa1",
    "device_name": "Synthetic-Mac-Alpha",
    "scopes": ["draft", "read", "submit"],
    "expires_at": "2027-01-30T00:00:00Z",
    "user_id": "user-alpha-01",
    "tenant_id": "tenant-alpha-01",
    "username": "alpha",
    "workspace_mode": "personal",
    "member_role": "owner",
}

ACCOUNT_B = {
    "grant_id": "grant-p07-bbb2",
    "device_name": "Synthetic-Mac-Beta",
    "scopes": ["draft", "read", "submit"],
    "expires_at": "2027-01-30T00:00:00Z",
    "user_id": "user-beta-02",
    "tenant_id": "tenant-beta-02",
    "username": "beta",
    "workspace_mode": "personal",
    "member_role": "owner",
}


class _FixedClock:
    def __init__(self, start: datetime | None = None) -> None:
        self._base = start or datetime(2026, 12, 29, 10, 0, 0, tzinfo=timezone.utc)
        self._step = 0

    def __call__(self) -> datetime:
        ts = self._base + timedelta(seconds=self._step)
        self._step += 1
        return ts


def _canon_hex32(label: str) -> str:
    return hashlib.sha256(f"p07:{label}".encode("utf-8")).hexdigest()[:32]


def _make_local_id(tag: str, index: int) -> str:
    return f"P07ASSET-{tag}-{index:06d}/L0/001"


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _parse_sha_manifest(sha_text: str) -> tuple[str, str]:
    lines = [line.strip() for line in sha_text.splitlines() if line.strip()]
    if len(lines) != 1:
        raise AssertionError("desk-phone.source.sha256 must contain exactly one entry")
    parts = re.split(r"\s+", lines[0], maxsplit=1)
    if len(parts) != 2:
        raise AssertionError("desk-phone.source.sha256 format invalid")
    expected_sha, recorded_source = parts[0].lower(), parts[1].strip()
    if not re.fullmatch(r"[0-9a-f]{64}", expected_sha):
        raise AssertionError("desk-phone.source.sha256 digest invalid")
    if not recorded_source or recorded_source.startswith("/"):
        raise AssertionError("desk-phone.source.sha256 source path invalid")
    return expected_sha, recorded_source


def _verify_mirror_sha(mirror_bytes: bytes, sha_text: str) -> tuple[dict[str, Any], str, str]:
    expected_sha, recorded_source = _parse_sha_manifest(sha_text)
    mirror_sha = hashlib.sha256(mirror_bytes).hexdigest()
    if mirror_sha != expected_sha:
        raise AssertionError(
            f"Local mirror sha256 drift: expected={expected_sha} actual={mirror_sha} len={len(mirror_bytes)}"
        )
    try:
        parsed = json.loads(mirror_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AssertionError(f"Contract JSON decode failed: {type(exc).__name__}") from None
    if not isinstance(parsed, dict) or parsed.get("source") != recorded_source:
        raise AssertionError("Contract source field does not match recorded source path")
    return parsed, expected_sha, recorded_source


def _verify_contract_source_bytes(source_bytes: bytes, mirror_bytes: bytes, sha_text: str) -> dict[str, Any]:
    if not source_bytes:
        raise AssertionError("M contract original source file is empty")
    expected_sha, _ = _parse_sha_manifest(sha_text)
    source_sha = hashlib.sha256(source_bytes).hexdigest()
    if source_sha != expected_sha:
        raise AssertionError(
            f"M original source sha256 drift: expected={expected_sha} actual={source_sha} len={len(source_bytes)}"
        )
    parsed, _, _ = _verify_mirror_sha(mirror_bytes, sha_text)
    if source_bytes != mirror_bytes:
        raise AssertionError(
            f"Local mirror bytes differ from source original: source_len={len(source_bytes)} mirror_len={len(mirror_bytes)}"
        )
    return parsed


def _load_source_bytes_from_env(env_value: str) -> bytes:
    source_path = Path(env_value).expanduser()
    if not source_path.is_file():
        raise AssertionError(f"{CONTRACT_SOURCE_ENV} points to missing or unreadable file")
    try:
        return source_path.read_bytes()
    except OSError as exc:
        raise AssertionError(f"{CONTRACT_SOURCE_ENV} read failed: {type(exc).__name__}") from None


def _load_verified_contract() -> tuple[dict[str, Any], str, str]:
    assert MIRROR_JSON_PATH.is_file(), "tests/fixtures/desk-phone.json missing"
    assert MIRROR_SHA_PATH.is_file(), "tests/fixtures/desk-phone.source.sha256 missing"
    return _verify_mirror_sha(
        MIRROR_JSON_PATH.read_bytes(),
        MIRROR_SHA_PATH.read_text(encoding="utf-8"),
    )


def _assert_no_privacy_leak(
    obj: Any,
    *,
    local_ids: list[str] | tuple[str, ...] = (),
    extra_forbidden: tuple[str, ...] = (),
    allow_album_names: bool = False,
) -> None:
    text = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False)
    for lid in local_ids:
        assert lid not in text, f"privacy leak: localIdentifier {lid!r}"
    for tok in (
        "P07ASSET-",
        "PHAsset",
        "localIdentifier",
        "/L0/001",
        RAW_PHOTO_MARKER.decode("ascii"),
        _b64(RAW_PHOTO_MARKER),
        EXIF_COMMENT_MARKER.decode("ascii"),
        SECRET_COORD_LAT,
        SECRET_COORD_LON,
        SECRET_ALBUM_NAME,
        *extra_forbidden,
    ):
        assert tok not in text, f"privacy leak: {tok!r}"
    if not allow_album_names:
        for album_name in ("特别好", "建议删"):
            assert album_name not in text, f"privacy leak: album name {album_name!r}"
    assert not re.search(r"/(?:Users|Volumes|private|tmp|var)/", text), "privacy leak: local filesystem path"
    assert not re.search(r"/9j/[A-Za-z0-9+/]{24,}", text), "privacy leak: JPEG base64 content"


def _snapshot_tree(root: Path) -> dict[str, tuple[int, int]]:
    if not root.exists():
        return {}
    snap: dict[str, tuple[int, int]] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            st = p.stat()
            snap[str(p.relative_to(root))] = (st.st_size, st.st_mtime_ns)
    return snap


def _make_encoded_preview(
    *,
    tag_rgb: tuple[int, int, int] = (20, 40, 60),
    body_color: tuple[int, int, int] = (80, 120, 160),
    size: tuple[int, int] = (960, 720),
    quality: int = 85,
    with_exif_secret: bool = False,
    with_noise_fill: bool = False,
    noise_seed: int = 0,
    with_p3_profile: bool = False,
    variant: int = 0,
) -> bytes:
    """Create a synthetic preview JPEG with a top-left color patch readable by fake_agy."""
    img = Image.new("RGB", size, color=body_color)
    draw = ImageDraw.Draw(img)
    # Distinct structured scene so sharpness probe is well above blur threshold (unless dark/small).
    step = max(24, size[0] // 20)
    for x in range(0, size[0], step):
        draw.line([(x, 0), (x, size[1])], fill=(235, 235, 235), width=2)
    for y in range(0, size[1], step):
        draw.line([(0, y), (size[0], y)], fill=(35, 35, 35), width=2)
    if with_noise_fill:
        # High-entropy pixel blocks to push JPEG size close to MAX_LARGE_BYTES for 4 MiB part-limit testing.
        rng = random.Random(noise_seed)
        block = 4
        for y in range(0, size[1], block):
            for x in range(0, size[0], block):
                c = (rng.randint(0, 255), rng.randint(0, 255), rng.randint(0, 255))
                draw.rectangle([x, y, x + block - 1, y + block - 1], fill=c)
    # Top-left tag patch (non-canary background) encoded cleanly for fake_agy pixel reading.
    patch_w = max(16, size[0] // 6)
    patch_h = max(16, size[1] // 6)
    draw.rectangle([0, 0, patch_w, patch_h], fill=tag_rgb)
    if variant > 0:
        # Distinct scene stripe so unrelated ordinary photos are never exact-byte duplicates.
        stripe_x = (variant * 97) % max(1, size[0] - 80) + 40
        stripe_color = ((variant * 67) % 200 + 30, (variant * 113) % 200 + 30, (variant * 151) % 200 + 30)
        draw.rectangle([stripe_x, size[1] // 2, min(size[0] - 1, stripe_x + 70), min(size[1] - 1, size[1] // 2 + 120)], fill=stripe_color)

    save_kwargs: dict[str, Any] = {"format": "JPEG", "quality": quality}
    if with_p3_profile:
        try:
            p3 = ImageCms.createProfile("sRGB")
            save_kwargs["icc_profile"] = ImageCms.ImageCmsProfile(p3).tobytes()
        except Exception:
            pass
    if with_exif_secret:
        exif = Image.Exif()
        exif[271] = "Apple"
        exif[272] = "iPhone SecretModel"
        exif[34853] = {
            1: "N",
            2: (IFDRational(39, 1), IFDRational(54, 1), IFDRational(12, 1)),
            3: "E",
            4: (IFDRational(116, 1), IFDRational(23, 1), IFDRational(45, 1)),
        }
        save_kwargs["exif"] = exif.tobytes()

    buf = io.BytesIO()
    img.save(buf, **save_kwargs)
    raw = buf.getvalue()
    if with_exif_secret:
        raw = raw[:2] + b"\xFF\xFE" + struct.pack(">H", len(EXIF_COMMENT_MARKER) + 2) + EXIF_COMMENT_MARKER + raw[2:]
    return raw


# ---------------------------------------------------------------------------
# Fake Antigravity-4 CLI (pixel-reading canaries + encoded synthetic photo tags)
# ---------------------------------------------------------------------------

FAKE_AGY_SOURCE = textwrap.dedent(
    '''\
    #!/usr/bin/env python3
    """Fake agy CLI for P07: verifies account 4 env, metadata stripping, canaries, and pixel tags."""
    from __future__ import annotations

    import csv
    import json
    import os
    import sys
    from pathlib import Path

    from PIL import Image

    def _detect_color(rgb: tuple[int, int, int]) -> str:
        palette = {
            "红": (220, 38, 38),
            "蓝": (30, 90, 230),
            "绿": (28, 165, 65),
            "黄": (240, 205, 20),
            "紫": (148, 52, 202),
        }
        return min(palette.items(), key=lambda kv: sum((kv[1][i] - rgb[i]) ** 2 for i in range(3)))[0]

    def _detect_shape(img: Image.Image) -> str:
        w, h = img.size
        px = img.load()
        fg = []
        for y in range(0, h, 4):
            for x in range(0, w, 4):
                r, g, b = px[x, y]
                if abs(r - 245) + abs(g - 245) + abs(b - 245) > 45:
                    fg.append((x, y))
        if not fg:
            return "圆"
        xs = [p[0] for p in fg]
        ys = [p[1] for p in fg]
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)
        bw = max(1, max_x - min_x)
        bh = max(1, max_y - min_y)
        bbox_ratio = (len(fg) * 16.0) / float(bw * bh)
        top_w = len({x for x, y in fg if y < min_y + bh * 0.2})
        bot_w = len({x for x, y in fg if y > max_y - bh * 0.2})
        if bbox_ratio > 0.90:
            return "方"
        if bbox_ratio > 0.65:
            return "圆"
        if bot_w > top_w * 2.5 and bbox_ratio > 0.42:
            return "三角"
        return "星"

    def _is_plain_canary_bg(img: Image.Image) -> bool:
        px = img.load()
        return abs(px[5, 5][0] - 245) < 12 and abs(px[5, 5][1] - 245) < 12 and abs(px[5, 5][2] - 245) < 12

    def _classify_face(img: Image.Image) -> tuple[str, str]:
        px = img.load()
        wave_pixels = 0
        for y in range(160, 260, 4):
            for x in range(490, 590, 4):
                r, g, b = px[x, y]
                if abs(r - 245) + abs(g - 245) + abs(b - 245) > 45:
                    wave_pixels += 1
        has_wave = wave_pixels > 40
        white_eye = 0
        for y in range(248, 282, 2):
            for x in range(248, 288, 2):
                r, g, b = px[x, y]
                if r > 240 and g > 240 and b > 240:
                    white_eye += 1
        eyes = "都睁眼" if white_eye > 25 else "有人闭眼"
        return eyes, ("B" if has_wave else "A")

    def _nearest_tag(rgb: tuple[int, int, int], table: list[dict]) -> dict:
        best = table[0]
        best_dist = 10**9
        for entry in table:
            tr, tg, tb = entry["tagRgb"]
            d = (rgb[0] - tr) ** 2 + (rgb[1] - tg) ** 2 + (rgb[2] - tb) ** 2
            if d < best_dist:
                best_dist = d
                best = entry
        return best

    def main() -> int:
        cwd = Path.cwd()
        cfg = json.loads(Path(os.environ["FAKE_AGY_CONFIG"]).read_text(encoding="utf-8"))
        log_path = Path(os.environ["FAKE_AGY_LOG"])
        calls = json.loads(log_path.read_text(encoding="utf-8")) if log_path.exists() else []

        leak_hits = []
        exif_hits = []
        texts = {}
        jpg_count = 0
        for p in sorted(cwd.rglob("*")):
            if not p.is_file():
                continue
            rel = str(p.relative_to(cwd))
            if p.suffix.lower() in {".md", ".csv"}:
                txt = p.read_text(encoding="utf-8")
                texts[rel] = txt
                for tok in ("P07ASSET-", "PHAsset", "私密家庭相册", "39.9042", "116.4074"):
                    if tok in txt:
                        leak_hits.append(f"{rel}:{tok}")
            elif p.suffix.lower() == ".jpg":
                jpg_count += 1
                raw = p.read_bytes()
                if b"SecretPhotoExifCommentP07" in raw or b"Exif" in raw:
                    exif_hits.append(rel)

        calls.append({
            "callNo": len(calls),
            "account": os.environ.get("HARNESS_AGENT_ACCOUNT"),
            "tool": os.environ.get("HARNESS_AGENT_TOOL"),
            "homeBasename": Path(os.environ.get("HOME", "")).name,
            "hasLocalMediaRoot": "LOCAL_MEDIA_ROOT" in os.environ,
            "jpgCount": jpg_count,
            "leakHits": leak_hits,
            "exifHits": exif_hits,
            "hasRulesHeading": any("用户判法" in t or "逆光剪影" in t for t in texts.values()),
            "taskMdLength": len(texts.get("任务.md", "")),
        })
        log_path.write_text(json.dumps(calls, ensure_ascii=False, indent=2), encoding="utf-8")

        with (cwd / "清单.csv").open("r", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        is_similarity = "组号" in (rows[0].keys() if rows else ())
        table = cfg["tags"]
        out = []

        if not is_similarity:
            for r in rows:
                code = r["编号"]
                with Image.open(cwd / "图" / f"{code}.jpg") as img:
                    img.load()
                    if _is_plain_canary_bg(img):
                        c = _detect_color(img.getpixel((img.width // 2, img.height // 2)))
                        s = _detect_shape(img)
                        out.append({
                            "n": code,
                            "flaw": "无", "picture": "山路穿过树林", "seen": f"{c}色{s}形",
                            "tier": "可能有用",
                            "score": 50,
                            "reason": "纯色测试图形",
                            "uncertain": False,
                        })
                    else:
                        tag = _nearest_tag(img.getpixel((10, 10)), table)
                        out.append({
                            "n": code,
                            "flaw": "闭眼" if tag["reason"] in ("闭眼瞬间", "有人闭眼") else "糊" if tag["tier"] == "建议删" else "无", "picture": "山路穿过树林", "seen": tag.get("seen", "合成场景"),
                            "tier": tag["tier"],
                            "score": int(tag["score"]),
                            "reason": tag["reason"],
                            "uncertain": bool(tag.get("uncertain", False)),
                        })
        else:
            for r in rows:
                code = r["编号"]
                g = int(r["组号"])
                with Image.open(cwd / "图" / f"{code}.jpg") as img:
                    img.load()
                    if _is_plain_canary_bg(img) and img.size == (640, 640):
                        eyes, action = _classify_face(img)
                        out.append({
                            "n": code,
                            "g": g,
                            "eyes": eyes,
                            "action": action,
                            "act": "抬手挥手" if action == "B" else "站立正面",
                            "sure": True,
                        })
                    else:
                        tag = _nearest_tag(img.getpixel((10, 10)), table)
                        act_val = tag.get("action", "A")
                        out.append({
                            "n": code,
                            "g": g,
                            "eyes": tag.get("eyes", "都睁眼"),
                            "action": act_val,
                            "act": tag.get("act", "动作二" if act_val == "B" else "动作一"),
                            "sure": bool(tag.get("sure", True)),
                        })

        (cwd / "结果.json").write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
        return 0


    if __name__ == "__main__":
        raise SystemExit(main())
    '''
)


# ---------------------------------------------------------------------------
# Fake mediapilot CLI with 3-stage begin/part/finish upload protocol
# ---------------------------------------------------------------------------

FAKE_MEDIAPILOT_SOURCE = textwrap.dedent(
    '''\
    #!/usr/bin/env python3
    """Fake mediapilot CLI for P07: implements whoami, photos {send,decisions,rules,result,withdraw}
    and simulates server-side 3-stage chunked upload (begin / part <=50 items & <=4 MiB / finish).
    """
    from __future__ import annotations

    import base64
    import fcntl
    import hashlib
    import json
    import os
    import re
    import sys
    import uuid
    from contextlib import contextmanager
    from pathlib import Path
    from typing import Any

    HEX32 = re.compile(r"^[0-9a-f]{32}$")
    MAX_ITEMS_PER_PART = 50
    MAX_PART_BYTES = 4 * 1024 * 1024

    EXIT_CODES = {
        "invalid_arguments": 2,
        "unauthenticated": 3,
        "expired": 3,
        "revoked": 3,
        "scope_denied": 3,
        "forbidden": 3,
        "operation_not_allowed": 3,
        "unsupported_operation": 3,
        "not_found": 5,
        "desk_photo_stale": 5,
        "desk_photo_confirmed": 5,
        "desk_photo_running": 5,
        "idempotency_conflict": 5,
        "desk_photo_digest_mismatch": 5,
        "desk_photo_storage_full": 5,
        "desk_photo_image_gone": 5,
        "result_unknown": 5,
        "retry_later": 5,
    }


    def _canon_bytes(value: Any) -> bytes:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


    def _sha256_json(value: Any) -> str:
        return hashlib.sha256(_canon_bytes(value)).hexdigest()


    def _batch_digest(payload: dict[str, Any]) -> str:
        items = sorted(payload["items"], key=lambda r: r["ordinal"])
        digest_items = []
        for r in items:
            tb, lb = r["thumbJpeg"], r["largeJpeg"]
            entry = {
                "itemId": r["itemId"],
                "ordinal": r["ordinal"],
                "kind": r["kind"],
                "tier": r["tier"],
                "group": r["group"],
                "groupKey": r["groupKey"],
                "keepItemId": r["keepItemId"],
                "reasonText": r["reasonText"],
                "judge": r["judge"],
                "thumbSha256": None if tb is None else hashlib.sha256(base64.b64decode(tb, validate=True)).hexdigest(),
                "largeSha256": None if lb is None else hashlib.sha256(base64.b64decode(lb, validate=True)).hexdigest(),
                "unsure": bool(r.get("unsure", False)),
            }
            for opt_key in ("picture", "ruleId", "ruleEdition", "ruleText", "event"):
                if opt_key in r:
                    entry[opt_key] = r[opt_key]
            digest_items.append(entry)
        return _sha256_json({
            **({"sourceKind": payload["sourceKind"]} if "sourceKind" in payload else {}),
            "title": payload["title"],
            "shotFrom": payload["shotFrom"],
            "shotTo": payload["shotTo"],
            "itemCount": len(items),
            "items": digest_items,
        })


    def _split_parts(items: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
        """Split items strictly by <=50 items AND <=4 MiB canonical part request body."""
        if not items:
            return []
        ordered = sorted(items, key=lambda r: r["ordinal"])
        parts: list[list[dict[str, Any]]] = []
        cur: list[dict[str, Any]] = []
        overhead = 512  # envelope fields: step, uploadId, partNo, partCount, digest
        cur_bytes = overhead
        for item in ordered:
            item_bytes = len(_canon_bytes(item)) + 1
            if cur and (len(cur) >= MAX_ITEMS_PER_PART or cur_bytes + item_bytes > MAX_PART_BYTES):
                parts.append(cur)
                cur = []
                cur_bytes = overhead
            cur.append(item)
            cur_bytes += item_bytes
        if cur:
            parts.append(cur)
        return parts


    @contextmanager
    def _lock(path: Path):
        lp = path.with_suffix(".lock")
        lp.parent.mkdir(parents=True, exist_ok=True)
        with lp.open("a+", encoding="utf-8") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


    def _read_state(path: Path) -> dict[str, Any]:
        return json.loads(path.read_text(encoding="utf-8"))


    def _write_state(path: Path, data: dict[str, Any]) -> None:
        tmp = path.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)


    def _emit(obj: dict[str, Any], rc: int = 0) -> int:
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\\n")
        sys.stdout.flush()
        return rc


    def _emit_ok(data: dict[str, Any]) -> int:
        return _emit({"ok": True, "data": data, "next": [], "waiting": None, "cost": None}, 0)


    def _emit_err(
        code: str,
        say: str,
        *,
        retry: str | None = None,
        data: dict[str, Any] | None = None,
        extra_err: dict[str, Any] | None = None,
    ) -> int:
        err: dict[str, Any] = {"code": code, "message": say, "say": say, "retry": retry}
        if extra_err:
            err.update(extra_err)
        env: dict[str, Any] = {"ok": False, "error": err, "next": [], "waiting": None, "cost": None}
        if data is not None:
            env["data"] = data
        return _emit(env, EXIT_CODES.get(code, 5))


    def _consume_fault(state: dict[str, Any], key: str) -> dict[str, Any] | None:
        queue = state.setdefault("faults", {}).get(key)
        if isinstance(queue, list) and queue:
            return queue.pop(0)
        return None


    def _apply_fault(fault: dict[str, Any]) -> int:
        return _emit_err(
            str(fault["code"]),
            str(fault.get("say", "模拟失败")),
            retry=fault.get("retry"),
            data=fault.get("data"),
            extra_err=fault.get("extraErr"),
        )


    def _run_three_stage_send(state_path: Path, payload: dict[str, Any], acct_key: str, *, suppress_ok: bool = False) -> int:
        bid = payload["batchId"]
        items = sorted(payload["items"], key=lambda r: r["ordinal"])
        digest = _batch_digest(payload)
        parts = _split_parts(items)
        part_count = len(parts)

        with _lock(state_path):
            state = _read_state(state_path)
            if bid in state.get("withdrawn", {}):
                return _emit_err("not_found", "找不到这条内容")
            batches = state.setdefault("batches", {})
            existing = batches.get(bid)
            if existing is not None:
                if existing["accountKey"] != acct_key:
                    return _emit_err("not_found", "找不到这条内容")
                if existing["digest"] == digest:
                    state.setdefault("uploadLog", []).append({
                        "step": "begin_idempotent",
                        "batchId": bid,
                        "revision": existing["revision"],
                    })
                    _write_state(state_path, state)
                    if suppress_ok:
                        return 0
                    return _emit_ok({
                        "batchId": bid,
                        "revision": existing["revision"],
                        "state": existing["state"],
                    })
                if existing["state"] in ("confirmed", "running", "done", "partial", "failed"):
                    return _emit_err("desk_photo_confirmed", "这一趟已确认，不能再改档或换批")

            uploads = state.setdefault("uploads", {})
            up = uploads.get(bid)
            if up is not None and up["accountKey"] == acct_key and up["digest"] == digest:
                upload_id = up["uploadId"]
                received = sorted(int(k) for k in up["parts"].keys())
                is_resume = len(received) > 0
            else:
                upload_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, f"{bid}:{digest}"))
                up = {
                    "uploadId": upload_id,
                    "accountKey": acct_key,
                    "batchId": bid,
                    "digest": digest,
                    "partCount": part_count,
                    "parts": {},
                    "title": payload["title"],
                    "shotFrom": payload["shotFrom"],
                    "shotTo": payload["shotTo"],
                    "itemCount": len(items),
                }
                uploads[bid] = up
                received = []
                is_resume = False

            state.setdefault("uploadLog", []).append({
                "step": "begin_resume" if is_resume else "begin",
                "batchId": bid,
                "uploadId": upload_id,
                "partCount": part_count,
                "itemCount": len(items),
                "receivedParts": list(received),
            })
            interrupt_after = state.get("interruptUploadAfterPart")
            tamper_part = state.get("tamperDigestPart")
            _write_state(state_path, state)

        # Stage 2: send missing parts only.
        for idx, part_items in enumerate(parts, start=1):
            if idx in received:
                continue
            part_digest = _sha256_json(part_items)
            req_bytes = len(_canon_bytes({
                "step": "part",
                "uploadId": upload_id,
                "partNo": idx,
                "partCount": part_count,
                "digest": part_digest,
                "items": part_items,
            }))
            if req_bytes > MAX_PART_BYTES:
                return _emit_err("invalid_arguments", "分片超过 4 MiB 上限")
            if tamper_part == idx:
                with _lock(state_path):
                    st = _read_state(state_path)
                    st["tamperDigestPart"] = None
                    _write_state(state_path, st)
                return _emit_err("desk_photo_digest_mismatch", "分片摘要对不上")

            with _lock(state_path):
                st = _read_state(state_path)
                cur_up = st["uploads"][bid]
                # Store metadata without huge JPEG base64 inside state JSON for fast 1200-item runs.
                stored_items = []
                for row in part_items:
                    stored_row = {
                        "itemId": row["itemId"],
                        "ordinal": row["ordinal"],
                        "kind": row["kind"],
                        "tier": row["tier"],
                        "group": row["group"],
                        "groupKey": row["groupKey"],
                        "keepItemId": row["keepItemId"],
                        "reasonText": row["reasonText"],
                        "judge": row["judge"],
                        "unsure": bool(row.get("unsure", False)),
                        "hasThumb": row["thumbJpeg"] is not None,
                        "hasLarge": row["largeJpeg"] is not None,
                    }
                    for opt_key in ("picture", "ruleId", "ruleEdition", "ruleText", "event"):
                        if opt_key in row:
                            stored_row[opt_key] = row[opt_key]
                    stored_items.append(stored_row)
                cur_up["parts"][str(idx)] = {"digest": part_digest, "items": stored_items}
                st.setdefault("uploadLog", []).append({
                    "step": "part",
                    "batchId": bid,
                    "partNo": idx,
                    "partCount": part_count,
                    "itemCount": len(part_items),
                    "partBytes": req_bytes,
                    "digest": part_digest,
                })
                if interrupt_after is not None and idx == int(interrupt_after):
                    st["interruptUploadAfterPart"] = None
                    _write_state(state_path, st)
                    return _emit_err("retry_later", "上传中断，请稍后继续", retry="later")
                _write_state(state_path, st)

        # Stage 3: finish.
        with _lock(state_path):
            st = _read_state(state_path)
            cur_up = st["uploads"].pop(bid)
            if len(cur_up["parts"]) != part_count:
                return _emit_err("desk_photo_digest_mismatch", "分片不完整")
            merged_items = []
            for idx in range(1, part_count + 1):
                merged_items.extend(cur_up["parts"][str(idx)]["items"])
            existing = st.setdefault("batches", {}).get(bid)
            new_rev = 1 if existing is None else int(existing["revision"]) + 1
            st["batches"][bid] = {
                "accountKey": acct_key,
                "digest": digest,
                "revision": new_rev,
                "state": "ready",
                "title": payload["title"],
                "shotFrom": payload["shotFrom"],
                "shotTo": payload["shotTo"],
                "itemCount": len(merged_items),
                "partCount": part_count,
                "items": merged_items,
            }
            st.setdefault("uploadLog", []).append({
                "step": "finish",
                "batchId": bid,
                "revision": new_rev,
                "state": "ready",
                "itemCount": len(merged_items),
                "partCount": part_count,
            })
            _write_state(state_path, st)
        if suppress_ok:
            return 0
        return _emit_ok({"batchId": bid, "revision": new_rev, "state": "ready"})


    def main() -> int:
        state_path = Path(os.environ["FAKE_DESK_STATE"])
        raw_args = sys.argv[1:]
        args = [a for a in raw_args if a != "--json"]
        if not args:
            return _emit_err("invalid_arguments", "缺少命令")

        if args == ["--version"]:
            with _lock(state_path):
                st = _read_state(state_path)
                caps = st.get(
                    "capabilities",
                    ["footage_text_v1", "desk_photos_v1", "desk_photo_source_v1", "desk_photo_four_tiers_v1"],
                )
            print(json.dumps({
                "name": "mediapilot",
                "version": "0.6.0",
                "capabilities": caps,
            }, ensure_ascii=False, separators=(",", ":")))
            return 0

        with _lock(state_path):
            state = _read_state(state_path)
            calls = state.setdefault("calls", [])
            if args == ["whoami"]:
                calls.append({"op": "whoami_plain"})
                _write_state(state_path, state)
                return _emit_ok({
                    "tenant_id": "t_plain",
                    "user_id": "u_plain",
                    "grant_id": "g_plain",
                    "device_name": "普通连接",
                    "expires_at": "2027-12-31T00:00:00+00:00",
                    "scopes": ["photos:read"],
                })

            if args == ["whoami", "--studio"]:
                calls.append({"op": "whoami"})
                fault = _consume_fault(state, "whoami")
                account = state.get("activeAccount")
                _write_state(state_path, state)
                if fault:
                    return _apply_fault(fault)
                if not isinstance(account, dict):
                    return _emit_err("unauthenticated", "请先连接制作台")
                return _emit_ok(account)

            if args[0] == "footage":
                calls.append({"op": "footage_forbidden"})
                _write_state(state_path, state)
                return _emit_err("operation_not_allowed", "禁止使用素材文字命令")

            if args[0] != "photos" or len(args) < 2:
                calls.append({"op": "unknown"})
                _write_state(state_path, state)
                return _emit_err("unsupported_operation", "未知命令")

            sub = args[1]
            account = state.get("activeAccount")
            _write_state(state_path, state)

        if not isinstance(account, dict):
            return _emit_err("unauthenticated", "请先连接简序衍化")
        acct_key = f"{account['tenant_id']}:{account['user_id']}"

        if sub == "send":
            raw_stdin = sys.stdin.read()
            if not raw_stdin.strip():
                return _emit_err("invalid_arguments", "标准输入为空")
            payload = json.loads(raw_stdin)
            with _lock(state_path):
                state = _read_state(state_path)
                state.setdefault("calls", []).append({"op": "send", "batchId": payload.get("batchId"), "accountKey": acct_key})
                fault = _consume_fault(state, "send")
                _write_state(state_path, state)
            if fault is not None and not fault.get("afterCommit"):
                return _apply_fault(fault)
            after_commit = bool(fault is not None and fault.get("afterCommit"))
            rc = _run_three_stage_send(state_path, payload, acct_key, suppress_ok=after_commit)
            if after_commit:
                return _apply_fault(fault)
            return rc

        if sub == "decisions":
            with _lock(state_path):
                state = _read_state(state_path)
                state.setdefault("calls", []).append({"op": "decisions", "accountKey": acct_key})
                fault = _consume_fault(state, "decisions")
                _write_state(state_path, state)
            if fault:
                return _apply_fault(fault)
            with _lock(state_path):
                state = _read_state(state_path)
                batches_out = list(state.get("decisionsByAccount", {}).get(acct_key, []))
            return _emit_ok({"batches": batches_out})

        if sub == "rules":
            with _lock(state_path):
                state = _read_state(state_path)
                state.setdefault("calls", []).append({"op": "rules", "accountKey": acct_key})
                fault = _consume_fault(state, "rules")
                _write_state(state_path, state)
            if fault:
                return _apply_fault(fault)
            with _lock(state_path):
                state = _read_state(state_path)
                rules_out = list(state.get("rulesByAccount", {}).get(acct_key, []))
            return _emit_ok({"rules": rules_out})

        if sub == "result":
            payload = json.loads(sys.stdin.read())
            with _lock(state_path):
                state = _read_state(state_path)
                state.setdefault("calls", []).append({
                    "op": "result",
                    "batchId": payload["batchId"],
                    "decisionId": payload["decisionId"],
                    "status": payload["status"],
                    "accountKey": acct_key,
                    "payload": payload,
                })
                fault = None
                queue = state.setdefault("faults", {}).get("result")
                if isinstance(queue, list) and queue:
                    if queue[0].get("whenStatus") is None or queue[0].get("whenStatus") == payload["status"]:
                        fault = queue.pop(0)
                _write_state(state_path, state)
            if fault is not None and not fault.get("afterCommit"):
                return _apply_fault(fault)
            bid = payload["batchId"]
            did = payload["decisionId"]
            with _lock(state_path):
                state = _read_state(state_path)
                if bid in state.get("withdrawn", {}):
                    return _emit_err("not_found", "找不到这条内容")
                batch = state.get("batches", {}).get(bid)
                if batch is None or batch["accountKey"] != acct_key:
                    return _emit_err("not_found", "找不到这条内容")
                results = state.setdefault("results", {})
                prev = results.get(did)
                if prev is None or prev.get("status") != "done":
                    results[did] = payload
                    batch["state"] = payload["status"]
                    if payload["status"] == "done":
                        # Remove finished decision from pending queue.
                        acct_q = state.setdefault("decisionsByAccount", {}).get(acct_key, [])
                        state["decisionsByAccount"][acct_key] = [d for d in acct_q if d["decisionId"] != did]
                _write_state(state_path, state)
            if fault is not None and fault.get("afterCommit"):
                return _apply_fault(fault)
            return _emit_ok({"ok": True})

        if sub == "withdraw":
            rest = args[2:]
            if len(rest) != 1 or not HEX32.fullmatch(rest[0]):
                return _emit_err("invalid_arguments", "撤回需要 32 位十六进制批次编号")
            bid = rest[0]
            with _lock(state_path):
                state = _read_state(state_path)
                state.setdefault("calls", []).append({"op": "withdraw", "batchId": bid, "accountKey": acct_key})
                fault = _consume_fault(state, "withdraw")
                _write_state(state_path, state)
            if fault is not None and not fault.get("afterCommit"):
                return _apply_fault(fault)
            with _lock(state_path):
                state = _read_state(state_path)
                withdrawn = state.setdefault("withdrawn", {})
                batches = state.setdefault("batches", {})
                if bid in withdrawn:
                    if withdrawn[bid] != acct_key or state.get("repeatWithdraw404"):
                        return _emit_err("not_found", "找不到这条内容")
                    return _emit_ok({"ok": True})
                batch = batches.get(bid)
                if batch is None or batch["accountKey"] != acct_key:
                    return _emit_err("not_found", "找不到这条内容")
                if batch.get("state") == "running":
                    return _emit_err("desk_photo_running", "正在执行，不能撤回")
                batches.pop(bid, None)
                withdrawn[bid] = acct_key
                _write_state(state_path, state)
            if fault is not None and fault.get("afterCommit"):
                return _apply_fault(fault)
            return _emit_ok({"ok": True})

        return _emit_err("unsupported_operation", "未知命令")


    if __name__ == "__main__":
        raise SystemExit(main())
    '''
)


# ---------------------------------------------------------------------------
# Fake unified Swift helper (preview, status, album-add, export with Live Photos)
# ---------------------------------------------------------------------------

FAKE_HELPER_SOURCE = textwrap.dedent(
    '''\
    #!/usr/bin/env python3
    """Fake Swift Photos helper for P07: preview, status, album-add, and export (including paired Live Photos)."""
    from __future__ import annotations

    import base64
    import fcntl
    import json
    import os
    import sys
    from pathlib import Path

    ALLOWED_WRITE_ALBUMS = {"特别好", "建议删"}


    def _parse_args(argv: list[str]) -> dict[str, str]:
        opts: dict[str, str] = {}
        i = 0
        while i < len(argv):
            a = argv[i]
            if a == "--prompt":
                opts["prompt"] = "1"
                i += 1
            elif a.startswith("--") and i + 1 < len(argv):
                opts[a[2:]] = argv[i + 1]
                i += 2
            else:
                i += 1
        return opts


    def main() -> int:
        opts = _parse_args(sys.argv[1:])
        state_path = Path(opts["state-file"])
        result_path = Path(opts["result"])
        mode = opts.get("mode", "")

        state = json.loads(state_path.read_text(encoding="utf-8"))
        state.setdefault("calls", []).append({"mode": mode, "album": opts.get("album")})
        state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")

        auth = state.get("authorization", "authorized")

        if mode == "preview":
            dest = Path(opts["dest"])
            items = []
            for idx, asset in enumerate(state.get("assets", []), start=1):
                if asset.get("deleted"):
                    continue
                fname = f"preview_{idx}.jpg"
                raw_path = asset.get("previewFile")
                raw_b64 = asset.get("previewB64")
                ok = False
                if raw_path and Path(raw_path).is_file():
                    (dest / fname).write_bytes(Path(raw_path).read_bytes())
                    ok = True
                elif raw_b64:
                    (dest / fname).write_bytes(base64.b64decode(raw_b64))
                    ok = True
                items.append({
                    "localIdentifier": asset["localIdentifier"],
                    "creationDate": asset.get("creationDate"),
                    "modificationDate": asset.get("modificationDate"),
                    "mediaType": asset.get("mediaType", "image"),
                    "isLivePhoto": bool(asset.get("isLivePhoto", False)),
                    "isScreenshot": bool(asset.get("isScreenshot", False)),
                    "pixelWidth": int(asset.get("pixelWidth", 960)),
                    "pixelHeight": int(asset.get("pixelHeight", 720)),
                    "durationSec": asset.get("durationSec"),
                    "burstIdentifier": asset.get("burstIdentifier"),
                    "hasLocation": bool(asset.get("hasLocation", False)),
                    "latitude": asset.get("latitude"),
                    "longitude": asset.get("longitude"),
                    "albumsReadable": asset.get("albumsReadable", True),
                    "albums": asset.get("albums", []),
                    "inExcludedAlbum": bool(asset.get("inExcludedAlbum", False)),
                    "ok": ok,
                    "previewOk": ok,
                    "previewFilename": fname if ok else None,
                })
            payload = {
                "ok": True,
                "mode": "preview",
                "code": "ok",
                "authorization": auth,
                "limited": False,
                "excluded_count": sum(1 for a in state.get("assets", []) if a.get("inExcludedAlbum")),
                "stopped_reason": None,
                "total_count": len(items),
                "previewed_count": sum(1 for x in items if x["previewOk"]),
                "failed_count": sum(1 for x in items if not x["previewOk"]),
                "items": items,
            }
            result_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            return 0

        if mode == "status":
            album = opts.get("album", "")
            if auth != "authorized":
                result_path.write_text(json.dumps({
                    "ok": False,
                    "mode": "status",
                    "code": f"auth_{auth}",
                    "authorization": auth,
                    "limited": auth == "limited",
                }), encoding="utf-8")
                return 1
            albums_map = state.get("write_albums", {})
            found = album in albums_map
            result_path.write_text(json.dumps({
                "ok": True,
                "mode": "status",
                "code": "ok",
                "authorization": auth,
                "limited": False,
                "album_found": found,
                "album_count": 1 if found else 0,
                "asset_count": len(albums_map.get(album, [])),
            }), encoding="utf-8")
            return 0

        if mode == "album-add":
            album = opts.get("album", "")
            if album not in ALLOWED_WRITE_ALBUMS:
                result_path.write_text(json.dumps({"ok": False, "mode": "album-add", "code": "album_not_allowed"}), encoding="utf-8")
                return 1
            if auth != "authorized":
                result_path.write_text(json.dumps({
                    "ok": False,
                    "mode": "album-add",
                    "code": f"auth_{auth}",
                    "authorization": auth,
                    "limited": auth == "limited",
                    "album": album,
                }), encoding="utf-8")
                return 1
            ids_obj = json.loads(Path(opts["ids-file"]).read_text(encoding="utf-8"))
            specs = ids_obj["items"]
            lib_by_id = {a["localIdentifier"]: a for a in state.get("assets", []) if not a.get("deleted")}
            albums_map = state.setdefault("write_albums", {})
            album_created = album not in albums_map
            existing_set = set(albums_map.get(album, []))

            if album == "建议删" and existing_set:
                req_ids = {sp["localIdentifier"] for sp in specs}
                if existing_set - req_ids:
                    result_path.write_text(json.dumps({
                        "ok": False,
                        "mode": "album-add",
                        "code": "cut_album_not_empty",
                        "authorization": auth,
                        "limited": False,
                        "album": album,
                        "existing_count": len(existing_set),
                    }), encoding="utf-8")
                    return 1

            added_ids = []
            skipped_existing_ids = []
            skipped_modified_ids = []
            not_found_ids = []
            for sp in specs:
                lid = sp["localIdentifier"]
                asset = lib_by_id.get(lid)
                if asset is None:
                    not_found_ids.append(lid)
                    continue
                if sp["modificationDate"] != asset.get("modificationDate"):
                    skipped_modified_ids.append(lid)
                    continue
                if lid in existing_set:
                    skipped_existing_ids.append(lid)
                    continue
                added_ids.append(lid)
                existing_set.add(lid)

            if added_ids:
                albums_map[album] = sorted(existing_set)
                state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
            else:
                album_created = False

            member_ids = sorted(albums_map.get(album, []))
            result_path.write_text(json.dumps({
                "ok": True,
                "mode": "album-add",
                "code": "ok",
                "authorization": auth,
                "limited": False,
                "album": album,
                "album_created": album_created,
                "readback_verified": True,
                "album_total_count": len(member_ids),
                "album_member_ids": member_ids,
                "requested_count": len(specs),
                "added_count": len(added_ids),
                "skipped_count": len(skipped_existing_ids) + len(skipped_modified_ids),
                "skipped_existing_count": len(skipped_existing_ids),
                "skipped_modified_count": len(skipped_modified_ids),
                "not_found_count": len(not_found_ids),
                "added_ids": added_ids,
                "skipped_existing_ids": skipped_existing_ids,
                "skipped_modified_ids": skipped_modified_ids,
                "not_found_ids": not_found_ids,
            }, ensure_ascii=False), encoding="utf-8")
            return 0

        if mode == "export":
            if auth != "authorized":
                result_path.write_text(json.dumps({
                    "ok": False,
                    "mode": "export",
                    "code": f"auth_{auth}",
                    "authorization": auth,
                    "limited": auth == "limited",
                }), encoding="utf-8")
                return 1
            ids_obj = json.loads(Path(opts["ids-file"]).read_text(encoding="utf-8"))
            ids = ids_obj["ids"] if isinstance(ids_obj, dict) else ids_obj
            dest = Path(opts["dest"])
            if not dest.is_dir():
                return 1
            lock_fd = os.open(str(dest / ".app.lock"), os.O_CREAT | os.O_RDWR, 0o600)
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                os.close(lock_fd)
                result_path.write_text(json.dumps({"ok": False, "mode": "export", "code": "busy"}), encoding="utf-8")
                return 1
            try:
                lib_by_id = {a["localIdentifier"]: a for a in state.get("assets", []) if not a.get("deleted")}
                items = []
                serial = 0
                for lid in ids:
                    asset = lib_by_id.get(lid)
                    if asset is None:
                        items.append({"localIdentifier": lid, "ok": False, "code": "asset_not_found", "message": "missing", "resources": []})
                        continue
                    is_live = bool(asset.get("isLivePhoto", False))
                    resources = []
                    serial += 1
                    photo_raw = base64.b64decode(asset["rawB64"])
                    photo_staged = f"{serial:06d}"
                    part = dest / f"{photo_staged}.part"
                    part.write_bytes(photo_raw)
                    os.replace(part, dest / photo_staged)
                    base_name = asset.get("originalFilename", f"IMG_{serial:04d}.HEIC" if is_live else f"IMG_{serial:04d}.JPG")
                    resources.append({
                        "type": "photo",
                        "originalFilename": base_name,
                        "stagedFilename": photo_staged,
                        "bytesWritten": len(photo_raw),
                        "fileSize": len(photo_raw),
                    })
                    if is_live:
                        serial += 1
                        mov_raw = base64.b64decode(asset.get("pairedVideoB64", base64.b64encode(b"FAKE-LIVE-MOV-P07").decode("ascii")))
                        mov_staged = f"{serial:06d}"
                        mpart = dest / f"{mov_staged}.part"
                        mpart.write_bytes(mov_raw)
                        os.replace(mpart, dest / mov_staged)
                        stem = Path(base_name).stem
                        resources.append({
                            "type": "pairedVideo",
                            "originalFilename": f"{stem}.MOV",
                            "stagedFilename": mov_staged,
                            "bytesWritten": len(mov_raw),
                            "fileSize": len(mov_raw),
                        })
                    items.append({
                        "localIdentifier": lid,
                        "creationDate": asset.get("creationDate"),
                        "modificationDate": asset.get("modificationDate"),
                        "mediaType": asset.get("mediaType", "image"),
                        "isLivePhoto": is_live,
                        "ok": True,
                        "code": "ok",
                        "message": "ok",
                        "resources": resources,
                    })
                result_path.write_text(json.dumps({
                    "ok": True,
                    "mode": "export",
                    "code": "ok",
                    "authorization": auth,
                    "limited": False,
                    "stopped_reason": None,
                    "requested_count": len(ids),
                    "exported_count": len(items),
                    "failed_count": 0,
                    "items": items,
                }, ensure_ascii=False), encoding="utf-8")
                return 0
            finally:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
                os.close(lock_fd)
        return 2


    if __name__ == "__main__":
        raise SystemExit(main())
    '''
)


class _ReplayEnv:
    """Isolated synthetic environment for one P07 replay scenario."""

    def __init__(self, root: Path, *, account: dict[str, Any] | None = None, name: str = "env") -> None:
        self.root = root / name
        self.root.mkdir(parents=True, exist_ok=True)
        self.media_root = self.root / "media_root"
        self.media_root.mkdir(parents=True, exist_ok=True)
        self.external_disk = self.root / "ext_disk"
        self.external_disk.mkdir(parents=True, exist_ok=True)
        self.originals_state_dir = self.root / "originals_state"
        self.originals_state_dir.mkdir(parents=True, exist_ok=True)
        self.asset_blobs_dir = self.root / "asset_blobs"
        self.asset_blobs_dir.mkdir(parents=True, exist_ok=True)
        self.fake_home = self.root / "fake_home"
        (self.fake_home / ".agy-account4").mkdir(parents=True, exist_ok=True)
        self.viewing_tmp = self.root / "viewing_tmp"
        self.viewing_tmp.mkdir(parents=True, exist_ok=True)

        self.clock = _FixedClock()
        self.disk_connected = True
        self.disk_uuid = f"SYNTH-UUID-{name.upper()}"
        self.external_free_bytes = 50 * GIB
        self.local_free_bytes = 50 * GIB

        self.desk_state_path = self.root / "desk_state.json"
        self.helper_state_path = self.root / "helper_state.json"
        self.agy_config_path = self.root / "agy_config.json"
        self.agy_log_path = self.root / "agy_log.json"

        self.cli_script = self.root / "fake_mediapilot.py"
        self.cli_script.write_text(FAKE_MEDIAPILOT_SOURCE, encoding="utf-8")
        os.chmod(self.cli_script, 0o700)

        self.helper_script = self.root / "fake_helper.py"
        self.helper_script.write_text(FAKE_HELPER_SOURCE, encoding="utf-8")
        os.chmod(self.helper_script, 0o700)

        self.agy_script = self.root / "fake_agy.py"
        self.agy_script.write_text(FAKE_AGY_SOURCE, encoding="utf-8")
        os.chmod(self.agy_script, 0o700)

        self.cli_wrapper = self.root / "run_cli.py"
        self.cli_wrapper.write_text(
            textwrap.dedent(
                f"""\
                #!/usr/bin/env python3
                import os, subprocess, sys
                env = dict(os.environ)
                env["FAKE_DESK_STATE"] = {str(self.desk_state_path)!r}
                raise SystemExit(subprocess.run([sys.executable, {str(self.cli_script)!r}, *sys.argv[1:]], env=env).returncode)
                """
            ),
            encoding="utf-8",
        )
        os.chmod(self.cli_wrapper, 0o700)

        self.agy_wrapper = self.root / "run_agy.py"
        self.agy_wrapper.write_text(
            textwrap.dedent(
                f"""\
                #!/usr/bin/env python3
                import os, subprocess, sys
                env = dict(os.environ)
                env["FAKE_AGY_CONFIG"] = {str(self.agy_config_path)!r}
                env["FAKE_AGY_LOG"] = {str(self.agy_log_path)!r}
                raise SystemExit(subprocess.run([sys.executable, {str(self.agy_script)!r}, *sys.argv[1:]], env=env).returncode)
                """
            ),
            encoding="utf-8",
        )
        os.chmod(self.agy_wrapper, 0o700)

        acct = copy.deepcopy(ACCOUNT_A if account is None else account)
        self.write_desk_state({
            "activeAccount": acct,
            "batches": {},
            "uploads": {},
            "uploadLog": [],
            "withdrawn": {},
            "results": {},
            "decisionsByAccount": {},
            "rulesByAccount": {},
            "faults": {},
            "calls": [],
        })
        self.write_helper_state({
            "authorization": "authorized",
            "assets": [],
            "write_albums": {},
            "calls": [],
        })
        self.agy_config_path.write_text(json.dumps({"tags": []}, ensure_ascii=False), encoding="utf-8")

        res = phone_originals.set_target(
            self.external_disk,
            state_dir=self.originals_state_dir,
            volume_probe_fn=self.volume_probe,
            now_fn=self.clock,
        )
        assert res["ok"], res

    def write_desk_state(self, data: dict[str, Any]) -> None:
        self.desk_state_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def read_desk_state(self) -> dict[str, Any]:
        return json.loads(self.desk_state_path.read_text(encoding="utf-8"))

    def update_desk_state(self, fn) -> dict[str, Any]:
        st = self.read_desk_state()
        fn(st)
        self.write_desk_state(st)
        return st

    def write_helper_state(self, data: dict[str, Any]) -> None:
        self.helper_state_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def read_helper_state(self) -> dict[str, Any]:
        return json.loads(self.helper_state_path.read_text(encoding="utf-8"))

    def update_helper_state(self, fn) -> dict[str, Any]:
        st = self.read_helper_state()
        fn(st)
        self.write_helper_state(st)
        return st

    def read_agy_log(self) -> list[dict[str, Any]]:
        if not self.agy_log_path.exists():
            return []
        return json.loads(self.agy_log_path.read_text(encoding="utf-8"))

    def set_agy_tags(self, tags: list[dict[str, Any]]) -> None:
        self.agy_config_path.write_text(json.dumps({"tags": tags}, ensure_ascii=False, indent=2), encoding="utf-8")

    def volume_probe(self, path: Path) -> dict[str, Any]:
        if not self.disk_connected:
            return {"connected": False, "code": "disk_disconnected"}
        return {
            "connected": True,
            "mountRoot": str(path),
            "deviceId": 4242,
            "fsid": 4242,
            "volumeUuid": self.disk_uuid,
        }

    def free_bytes(self, path: Path) -> int:
        if str(path.resolve()) == str(self.external_disk.resolve()):
            return self.external_free_bytes
        return self.local_free_bytes

    def launcher(
        self,
        _app_path: Path,
        helper_args: list[str],
        _result_path: Path,
        timeout: int | None,
    ) -> int:
        cmd = [sys.executable, str(self.helper_script), "--state-file", str(self.helper_state_path), *helper_args]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return proc.returncode

    def make_port(self, *, timeout: float | None = 30.0) -> phone_port.PhonePort:
        return phone_port.PhonePort([sys.executable, str(self.cli_wrapper)], timeout=timeout)

    def add_asset(
        self,
        *,
        local_id: str,
        creation_date: str,
        modification_date: str | None = None,
        preview_bytes: bytes,
        raw_bytes: bytes | None = None,
        media_type: str = "image",
        is_live: bool = False,
        is_screenshot: bool = False,
        burst_id: str | None = None,
        albums: list[str] | None = None,
        in_excluded: bool = False,
        has_location: bool = False,
        latitude: float | None = None,
        longitude: float | None = None,
        pixel_width: int = 960,
        pixel_height: int = 720,
        original_filename: str | None = None,
        paired_video_bytes: bytes | None = None,
    ) -> None:
        blob_path = self.asset_blobs_dir / f"{hashlib.sha256(local_id.encode('utf-8')).hexdigest()[:16]}.jpg"
        blob_path.write_bytes(preview_bytes)
        raw_b64 = _b64(raw_bytes if raw_bytes is not None else (preview_bytes + RAW_PHOTO_MARKER))
        asset: dict[str, Any] = {
            "localIdentifier": local_id,
            "creationDate": creation_date,
            "modificationDate": modification_date or creation_date,
            "mediaType": media_type,
            "isLivePhoto": is_live,
            "isScreenshot": is_screenshot,
            "pixelWidth": pixel_width,
            "pixelHeight": pixel_height,
            "burstIdentifier": burst_id,
            "hasLocation": has_location,
            "latitude": latitude,
            "longitude": longitude,
            "albumsReadable": True,
            "albums": albums or [],
            "inExcludedAlbum": in_excluded,
            "originalFilename": original_filename or ("IMG_0001.HEIC" if is_live else "IMG_0001.JPG"),
            "previewFile": str(blob_path),
            "rawB64": raw_b64,
        }
        if paired_video_bytes is not None:
            asset["pairedVideoB64"] = _b64(paired_video_bytes)
        self.update_helper_state(lambda st: st["assets"].append(asset))

    def enqueue_decision(
        self,
        *,
        account_key: str,
        batch_id: str,
        decision_id: str,
        revision: int,
        items: list[dict[str, Any]],
    ) -> None:
        def _mut(st: dict[str, Any]) -> None:
            st.setdefault("decisionsByAccount", {}).setdefault(account_key, []).append({
                "batchId": batch_id,
                "decisionId": decision_id,
                "revision": revision,
                "items": items,
            })
        self.update_desk_state(_mut)

    def sync_once(self, **overrides: Any) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "port": self.make_port(),
            "media_root": self.media_root,
            "originals_state_dir": self.originals_state_dir,
            "archive_state_dir": self.root / "studio_state",
            "launcher": self.launcher,
            "volume_probe_fn": self.volume_probe,
            "free_bytes_fn": self.free_bytes,
            "now_fn": self.clock,
        }
        kwargs.update(overrides)
        return phone_sync.sync_once(**kwargs)

    def clear_helper_calls(self) -> None:
        self.update_helper_state(lambda st: st.__setitem__("calls", []))


def _remap_hex_ids(value: Any, id_map: dict[str, str]) -> Any:
    """Replace scenario-generated random hex32 IDs with deterministic canonical hex32 aliases."""
    if isinstance(value, str):
        return id_map.get(value, value)
    if isinstance(value, list):
        return [_remap_hex_ids(v, id_map) for v in value]
    if isinstance(value, dict):
        return {k: _remap_hex_ids(v, id_map) for k, v in value.items()}
    return value


def _sanitize_pack_items_for_fixture(pack_items: list[dict[str, Any]], id_map: dict[str, str]) -> list[dict[str, Any]]:
    group_map: dict[str, str] = {}
    out = []
    for row in pack_items:
        gk = row["groupKey"]
        if isinstance(gk, str) and gk:
            if gk not in group_map:
                group_map[gk] = f"{row['group']}_group_{len(group_map) + 1:02d}"
            canon_gk: str | None = group_map[gk]
        else:
            canon_gk = None
        out.append({
            "itemId": id_map.get(row["itemId"], row["itemId"]),
            "ordinal": row["ordinal"],
            "kind": row["kind"],
            "tier": row["tier"],
            "group": row["group"],
            "groupKey": canon_gk,
            "keepItemId": None if row["keepItemId"] is None else id_map.get(row["keepItemId"], row["keepItemId"]),
            "reasonText": row["reasonText"],
            **({"ruleId": row["ruleId"]} if "ruleId" in row else {}),
            **({"ruleEdition": row["ruleEdition"]} if "ruleEdition" in row else {}),
            **({"ruleText": row["ruleText"]} if "ruleText" in row else {}),
            **({"event": row["event"]} if "event" in row else {}),
            "judge": row["judge"],
            "unsure": bool(row["unsure"]),
            "hasImages": row["thumbJpeg"] is not None and row["largeJpeg"] is not None,
        })
    return out


def _canon_result_for_fixture(payload: dict[str, Any] | None, id_map: dict[str, str]) -> dict[str, Any] | None:
    if payload is None:
        return None
    return _remap_hex_ids(payload, id_map)


# ---------------------------------------------------------------------------
# Individual Scenario Runners (also reused to build the golden replay fixture)
# ---------------------------------------------------------------------------

def _run_scenario_standard_with_viewing(tmp_root: Path, contract: dict[str, Any]) -> dict[str, Any]:
    """Full pipeline: scan -> fake agy4 view (with M rules) -> judged scan -> pack -> send -> user edits 2 -> sync."""
    env = _ReplayEnv(tmp_root, account=ACCOUNT_A, name="std_viewing")
    acct_key = f"{ACCOUNT_A['tenant_id']}:{ACCOUNT_A['user_id']}"
    contract_rules = contract["agentOperations"]["listPhotoRules"]["response"]["rules"]
    env.update_desk_state(lambda st: st["rulesByAccount"].__setitem__(acct_key, copy.deepcopy(contract_rules)))

    # 6 real photos + 1 screenshot + 1 excluded-album photo.
    # Similarity group "burst-std-1":
    #   1: open eyes, action A (winner)
    #   2: closed eyes, action A (cut: 有人闭眼，留了都睁眼的)
    #   3: open eyes, action B (kept: different action!)
    # Similarity group "burst-std-2":
    #   4: closed eyes, action A (sole shot of action A, model cut -> rescued & capped at 可能有用!)
    #   5: open eyes, action B, uncertain=True -> unsure=True!
    # 6: standalone standout shot -> 特别好 (with Display P3 profile & EXIF GPS/comment to prove stripping!)
    tag_specs = [
        {"name": "open_a", "tagRgb": [220, 20, 20], "tier": "可能有用", "score": 82, "reason": "人像清楚", "eyes": "都睁眼", "action": "A", "sure": True},
        {"name": "closed_a", "tagRgb": [20, 200, 20], "tier": "可能有用", "score": 84, "reason": "光线还行", "eyes": "有人闭眼", "action": "A", "sure": True},
        {"name": "open_b", "tagRgb": [20, 40, 220], "tier": "可能有用", "score": 80, "reason": "换了动作", "eyes": "都睁眼", "action": "B", "sure": True},
        {"name": "sole_closed", "tagRgb": [230, 180, 10], "tier": "建议删", "score": 55, "reason": "闭眼瞬间", "eyes": "有人闭眼", "action": "A", "sure": True},
        {"name": "uncertain_b", "tagRgb": [190, 20, 200], "tier": "可能有用", "score": 68, "reason": "逆光拿不准", "eyes": "看不清", "action": "B", "sure": False, "uncertain": True},
        {"name": "standout", "tagRgb": [10, 190, 190], "tier": "特别好", "score": 95, "reason": "构图光线都很棒", "eyes": "没有人", "action": "A", "sure": True},
        {"name": "ordinary", "tagRgb": [95, 135, 75], "tier": "可能有用", "score": 70, "reason": "普通记录照", "eyes": "没有人", "action": "A", "sure": True},
    ]
    env.set_agy_tags(tag_specs)

    # 10 real photos (+ 1 screenshot + 1 excluded) so the 10% 特别好 cap allows 1 standout photo.
    lids = [_make_local_id("STD", i) for i in range(1, 13)]
    assets_cfg = [
        (lids[0], "2026-12-28T10:00:00Z", tag_specs[0]["tagRgb"], "burst-std-1", False, False, False, False),
        (lids[1], "2026-12-28T10:00:01Z", tag_specs[1]["tagRgb"], "burst-std-1", False, False, False, False),
        (lids[2], "2026-12-28T10:00:02Z", tag_specs[2]["tagRgb"], "burst-std-1", False, False, False, False),
        (lids[3], "2026-12-28T10:05:00Z", tag_specs[3]["tagRgb"], "burst-std-2", False, False, False, False),
        (lids[4], "2026-12-28T10:05:01Z", tag_specs[4]["tagRgb"], "burst-std-2", False, False, False, False),
        (lids[5], "2026-12-28T10:20:00Z", tag_specs[5]["tagRgb"], None, False, False, True, True),
        (lids[6], "2026-12-28T10:21:00Z", tag_specs[6]["tagRgb"], None, False, False, False, False),
        (lids[7], "2026-12-28T10:22:00Z", tag_specs[6]["tagRgb"], None, False, False, False, False),
        (lids[8], "2026-12-28T10:23:00Z", tag_specs[6]["tagRgb"], None, False, False, False, False),
        (lids[9], "2026-12-28T10:24:00Z", tag_specs[6]["tagRgb"], None, False, False, False, False),
        (lids[10], "2026-12-28T10:30:00Z", (120, 120, 120), None, True, False, False, False),   # screenshot (own trip)
        (lids[11], "2026-12-28T10:40:00Z", (90, 90, 90), None, False, True, False, False),     # excluded album (same day trip!)
    ]
    for v_idx, (lid, cdate, rgb, burst, is_shot, is_excl, with_exif, with_p3) in enumerate(assets_cfg):
        env.add_asset(
            local_id=lid,
            creation_date=cdate,
            preview_bytes=_make_encoded_preview(
                tag_rgb=tuple(rgb),
                with_exif_secret=with_exif,
                with_p3_profile=with_p3,
                variant=v_idx + 1 if v_idx >= 6 else 0,
            ),
            burst_id=burst,
            is_screenshot=is_shot,
            albums=[SECRET_ALBUM_NAME] if is_excl else [],
            in_excluded=is_excl,
            has_location=with_exif,
            latitude=39.9042 if with_exif else None,
            longitude=116.4074 if with_exif else None,
        )

    raw_scan = photos_triage.scan_library(
        since="2026-12-26T00:00:00Z",
        until="2026-12-28T23:59:59Z",
        batch_id="p07-std-raw",
        exclude_albums=[SECRET_ALBUM_NAME],
        media_root=env.media_root,
        launcher=env.launcher,
        free_bytes_fn=lambda _: 50 * GIB,
        now_fn=env.clock,
    )
    assert raw_scan["ok"], raw_scan

    view_res = photos_viewing.view_batch(
        "p07-std-raw",
        media_root=env.media_root,
        cli_command=[sys.executable, str(env.agy_wrapper)],
        rules_port=env.make_port(),
        real_home=env.fake_home,
        temp_root=env.viewing_tmp,
        rng=random.Random(20261229),
    )
    assert view_res["ok"], view_res
    assert view_res["rules_count"] == len(contract_rules)
    assert view_res["similarity_group_count"] == 2
    assert view_res["temp_cleaned"] is True

    agy_calls = env.read_agy_log()
    assert len(agy_calls) == 4
    for call in agy_calls:
        assert call["account"] == "4"
        assert call["tool"] == "ags"
        assert call["homeBasename"] == ".agy-account4"
        assert call["hasLocalMediaRoot"] is False
        assert call["leakHits"] == []
        assert call["exifHits"] == []
    assert agy_calls[0]["jpgCount"] == 10 + 3  # 10 eligible + 3 shape canaries (no screenshot/excluded)
    assert agy_calls[0]["hasRulesHeading"] is True
    assert agy_calls[1]["jpgCount"] == 5 + 3  # 5 similarity members + 3 face canaries
    assert agy_calls[2]["jpgCount"] == 2 + 2 + 3  # Pass 3a main: lids[3] (建议删), lids[5] (特别好) + 2 distractors + 3 shape canaries
    assert agy_calls[2]["hasRulesHeading"] is True
    assert agy_calls[3]["jpgCount"] == 3 + 3 + 3  # Pass 3b sim: group 1 (3) + 3 distractors + 3 face canaries

    judged_scan = photos_triage.scan_library(
        since="2026-12-26T00:00:00Z",
        until="2026-12-28T23:59:59Z",
        batch_id="p07-std-judged",
        exclude_albums=[SECRET_ALBUM_NAME],
        model_opinions=view_res["opinions"],
        model_name=view_res["model_name"],
        media_root=env.media_root,
        launcher=env.launcher,
        free_bytes_fn=lambda _: 50 * GIB,
        now_fn=env.clock,
    )
    assert judged_scan["ok"], judged_scan
    judged_batch = json.loads((Path(judged_scan["batch_dir"]) / "batch.json").read_text(encoding="utf-8"))
    by_lid = {it["localIdentifier"]: it for it in judged_batch["items"]}

    # Verify similarity rules (P08/P09).
    assert by_lid[lids[0]]["suggestedTier"] == footage_tiers.TIER_MAYBE
    assert by_lid[lids[1]]["suggestedTier"] == footage_tiers.TIER_CUT
    assert by_lid[lids[1]]["reasonLabel"] == photos_triage.REASON_CLOSED_EYES_KEPT_OPEN
    assert by_lid[lids[1]]["keepAssetId"] == lids[0]
    assert by_lid[lids[2]]["suggestedTier"] == footage_tiers.TIER_MAYBE  # different action B kept!
    assert by_lid[lids[3]]["suggestedTier"] == footage_tiers.TIER_CUT  # sole closed-eyes cut (9240f102)
    assert by_lid[lids[3]]["unsure"] is False
    assert by_lid[lids[4]]["unsure"] is True
    assert by_lid[lids[5]]["suggestedTier"] == footage_tiers.TIER_BEST
    assert by_lid[lids[10]]["modelAllowed"] is False
    assert by_lid[lids[11]]["modelAllowed"] is False

    # Excluded-album photo sits in the SAME trip as the normal photos, is omitted from pack and never sent/written.
    photo_trip_id = by_lid[lids[0]]["tripId"]
    assert by_lid[lids[11]]["tripId"] == photo_trip_id
    pack_res = phone_pack.build_pack("p07-std-judged", trip_id=photo_trip_id, media_root=env.media_root, now_fn=env.clock)
    assert pack_res["ok"], pack_res
    assert pack_res["counts"]["total"] == 10
    assert pack_res["pack"]["sourceKind"] == "icloud_photos"
    assert pack_res["omitted"]["excludedAlbum"] == 1
    pack_items = pack_res["pack"]["items"]
    assert all(isinstance(it["unsure"], bool) for it in pack_items)
    assert sum(1 for it in pack_items if it["unsure"]) == 1
    # Unit B item 9: every member of a similarity group gets groupKey; non-dups keep group="none".
    assert pack_items[0]["group"] == "dup" and pack_items[1]["group"] == "dup" and pack_items[2]["group"] == "none"
    assert pack_items[0]["groupKey"] is not None
    assert pack_items[0]["groupKey"] == pack_items[1]["groupKey"] == pack_items[2]["groupKey"]
    assert pack_items[3]["group"] == "none" and pack_items[4]["group"] == "none"
    assert pack_items[3]["groupKey"] is not None and pack_items[3]["groupKey"] == pack_items[4]["groupKey"]
    assert pack_items[3]["groupKey"] != pack_items[0]["groupKey"]
    assert all(pack_items[idx]["groupKey"] is None for idx in range(5, 10))
    assert len({it["groupKey"] for it in pack_items if it["groupKey"] is not None}) == view_res["similarity_group_count"]
    pack_meta_only = {
        **{k: v for k, v in pack_res["pack"].items() if k != "items"},
        "items": [{k: v for k, v in it.items() if k not in ("thumbJpeg", "largeJpeg")} for it in pack_items],
    }
    _assert_no_privacy_leak(pack_meta_only, local_ids=lids, allow_album_names=True)
    for it in pack_items:
        assert "特别好相册" not in it["reasonText"] and "建议删相册" not in it["reasonText"]

    # Send via 3-stage fake mediapilot CLI.
    send_res = phone_transfer.send_pack(pack_res, port=env.make_port(), media_root=env.media_root, now_fn=env.clock)
    assert send_res["ok"], send_res
    assert send_res["revision"] == 1

    mapping = json.loads(Path(pack_res["mappingFile"]).read_text(encoding="utf-8"))
    iid_by_lid = mapping["itemByLocalId"]
    tier_by_iid = {it["itemId"]: it["tier"] for it in pack_items}

    # Phone confirms: user ONLY edits 2 items (reviewed="viewed"); rest stay untouched ("batch").
    # Edit 1: lids[1] (was cut closed-eyes dup) -> rescued to keep with reason.
    # Edit 2: lids[0] (was keep open_a) -> upgraded to good with toEdit=True.
    decision_id = _canon_hex32("std_viewing:dec:1")
    decision_items = []
    for lid in lids[:10]:
        iid = iid_by_lid[lid]
        if lid == lids[1]:
            decision_items.append({"itemId": iid, "tier": "keep", "reason": "有纪念意义", "reviewed": "viewed", "toEdit": False})
        elif lid == lids[0]:
            decision_items.append({"itemId": iid, "tier": "good", "reason": "想拿去剪", "reviewed": "viewed", "toEdit": True})
        else:
            decision_items.append({"itemId": iid, "tier": tier_by_iid[iid], "reason": None, "reviewed": "batch", "toEdit": False})

    env.enqueue_decision(
        account_key=acct_key,
        batch_id=send_res["batchId"],
        decision_id=decision_id,
        revision=1,
        items=decision_items,
    )
    sync_res = env.sync_once()
    assert sync_res["ok"] is True, sync_res
    assert sync_res["completedCount"] == 1
    batch_out = sync_res["batches"][0]
    assert batch_out["status"] == "done"
    # lids[1] was rescued, while lids[3] stayed cut -> 1 cut target enters 建议删.
    assert batch_out["result"]["cutExpectedCount"] == 1
    assert batch_out["result"]["albumGood"]["added"] == 2  # lids[5] + edited lids[0]
    assert batch_out["result"]["albumCut"]["added"] == 1  # lids[3]
    assert len(batch_out["result"]["originals"]) == 1
    assert batch_out["result"]["originals"][0]["state"] == "done"
    # Excluded-album photo from the same trip must never enter either album.
    write_albums = env.read_helper_state()["write_albums"]
    assert lids[11] not in write_albums.get("特别好", [])
    assert lids[11] not in write_albums.get("建议删", [])

    # Accuracy report separates viewed (2) from untouched batch (8).
    rep = photos_triage.report_batch("p07-std-judged", media_root=env.media_root)
    assert rep["ok"] is True
    assert rep["viewed"]["decided_count"] == 2
    assert rep["viewed"]["overridden_count"] == 2
    assert rep["batch"]["decided_count"] == 8
    assert rep["batch"]["agreed_count"] == 8

    # Check action order recorded on fake server CLI.
    desk_state = env.read_desk_state()
    action_order = [
        f"{c['op']}:{c['status']}" if c["op"] == "result" else c["op"]
        for c in desk_state["calls"]
    ]
    assert action_order == [
        "whoami", "rules",       # view_batch fetched rules
        "whoami", "send",        # send_pack
        "whoami", "decisions",   # sync_once fetched decisions
        "whoami", "result:running",
        "whoami", "result:done",
    ]
    _assert_no_privacy_leak(desk_state["results"][decision_id], local_ids=lids)

    # Canonicalize random IDs for deterministic fixture output.
    id_map = {send_res["batchId"]: _canon_hex32("std_viewing:batch:1")}
    for idx, lid in enumerate(lids[:10], start=1):
        id_map[iid_by_lid[lid]] = _canon_hex32(f"std_viewing:item:{idx}")

    return {
        "scenario": "standard_with_viewing_and_similarity",
        "batchId": id_map[send_res["batchId"]],
        "decisionId": decision_id,
        "rulesCount": view_res["rules_count"],
        "similarityGroupCount": view_res["similarity_group_count"],
        "omittedExcluded": pack_res["omitted"]["excludedAlbum"],
        "counts": pack_res["counts"],
        "items": _sanitize_pack_items_for_fixture(pack_items, id_map),
        "decisionItems": _remap_hex_ids(decision_items, id_map),
        "actionOrder": action_order,
        "finalResult": _canon_result_for_fixture(batch_out["result"], id_map),
        "accuracyReport": {
            "viewed": {k: rep["viewed"][k] for k in ("decided_count", "agreed_count", "overridden_count")},
            "batch": {k: rep["batch"][k] for k in ("decided_count", "agreed_count", "overridden_count")},
            "overall": {k: rep["overall"][k] for k in ("decided_count", "agreed_count", "overridden_count")},
        },
        "expectedSideEffects": {
            "albumGoodCount": 2,
            "albumCutCount": 1,
            "cutExpectedCount": 1,
            "originalsPulledCount": 1,
            "decisionFilesCount": 1,
        },
    }


def _run_scenario_user_edits_two_only(tmp_root: Path) -> dict[str, Any]:
    """Dedicated trip: 10 photos, user edits only 2 (1 cut->keep, 1 keep->good+toEdit), 8 untouched batch."""
    env = _ReplayEnv(tmp_root, account=ACCOUNT_A, name="edits_two")
    acct_key = f"{ACCOUNT_A['tenant_id']}:{ACCOUNT_A['user_id']}"

    tag_specs = [
        {"name": "blur_cut", "tagRgb": [210, 30, 30], "tier": "建议删", "score": 30, "reason": "画面略糊", "eyes": "没有人", "action": "A", "sure": True},
        {"name": "keep_unsure", "tagRgb": [30, 180, 210], "tier": "可能有用", "score": 66, "reason": "光线拿不准", "eyes": "没有人", "action": "A", "sure": False, "uncertain": True},
        {"name": "keep_plain", "tagRgb": [60, 160, 60], "tier": "可能有用", "score": 72, "reason": "普通记录照", "eyes": "没有人", "action": "A", "sure": True},
    ]
    env.set_agy_tags(tag_specs)

    lids = [_make_local_id("E2", i) for i in range(1, 11)]
    for idx, lid in enumerate(lids):
        if idx in (0, 1, 2):
            rgb = tuple(tag_specs[0]["tagRgb"])  # 3 cuts
        elif idx == 3:
            rgb = tuple(tag_specs[1]["tagRgb"])  # 1 unsure keep
        else:
            rgb = tuple(tag_specs[2]["tagRgb"])  # 6 plain keeps
        env.add_asset(
            local_id=lid,
            creation_date=f"2026-12-28T12:{idx * 2:02d}:00Z",
            preview_bytes=_make_encoded_preview(tag_rgb=rgb, variant=idx + 1),
        )

    assert photos_triage.scan_library(
        since="2026-12-28T00:00:00Z", until="2026-12-28T23:59:59Z", batch_id="p07-e2-raw",
        media_root=env.media_root, launcher=env.launcher, free_bytes_fn=lambda _: 50 * GIB, now_fn=env.clock,
    )["ok"]
    view_res = photos_viewing.view_batch(
        "p07-e2-raw", media_root=env.media_root, cli_command=[sys.executable, str(env.agy_wrapper)],
        rules_port=env.make_port(), real_home=env.fake_home, temp_root=env.viewing_tmp, rng=random.Random(20261230),
    )
    assert view_res["ok"], view_res
    assert photos_triage.scan_library(
        since="2026-12-28T00:00:00Z", until="2026-12-28T23:59:59Z", batch_id="p07-e2-judged",
        model_opinions=view_res["opinions"], model_name=view_res["model_name"],
        media_root=env.media_root, launcher=env.launcher, free_bytes_fn=lambda _: 50 * GIB, now_fn=env.clock,
    )["ok"]

    pack_res = phone_pack.build_pack("p07-e2-judged", media_root=env.media_root, now_fn=env.clock)
    assert pack_res["ok"], pack_res
    send_res = phone_transfer.send_pack(pack_res, port=env.make_port(), media_root=env.media_root, now_fn=env.clock)
    assert send_res["ok"], send_res

    mapping = json.loads(Path(pack_res["mappingFile"]).read_text(encoding="utf-8"))
    iid_by_lid = mapping["itemByLocalId"]
    tier_by_iid = {it["itemId"]: it["tier"] for it in pack_res["pack"]["items"]}
    assert sum(1 for it in pack_res["pack"]["items"] if it["unsure"]) == 1

    # User ONLY edits item 0 (cut -> keep) and item 4 (keep -> good + toEdit=True). Rest 8 are untouched "batch".
    decision_id = _canon_hex32("edits_two:dec:1")
    decision_items = []
    for idx, lid in enumerate(lids):
        iid = iid_by_lid[lid]
        if idx == 0:
            decision_items.append({"itemId": iid, "tier": "keep", "reason": "只有这一张", "reviewed": "viewed", "toEdit": False})
        elif idx == 4:
            decision_items.append({"itemId": iid, "tier": "good", "reason": "构图很好", "reviewed": "viewed", "toEdit": True})
        else:
            decision_items.append({"itemId": iid, "tier": tier_by_iid[iid], "reason": None, "reviewed": "batch", "toEdit": False})

    env.enqueue_decision(account_key=acct_key, batch_id=send_res["batchId"], decision_id=decision_id, revision=1, items=decision_items)
    sync_res = env.sync_once()
    assert sync_res["ok"] is True, sync_res
    batch_out = sync_res["batches"][0]
    assert batch_out["result"]["albumGood"]["added"] == 1
    assert batch_out["result"]["albumCut"]["added"] == 2
    assert batch_out["result"]["cutExpectedCount"] == 2
    assert len(batch_out["result"]["originals"]) == 1
    assert batch_out["result"]["originals"][0]["state"] == "done"

    rep = photos_triage.report_batch("p07-e2-judged", media_root=env.media_root)
    assert rep["viewed"]["decided_count"] == 2
    assert rep["viewed"]["overridden_count"] == 2
    assert rep["batch"]["decided_count"] == 8
    assert rep["batch"]["agreed_count"] == 8
    assert rep["overall"]["decided_count"] == 10

    id_map = {send_res["batchId"]: _canon_hex32("edits_two:batch:1")}
    for idx, lid in enumerate(lids, start=1):
        id_map[iid_by_lid[lid]] = _canon_hex32(f"edits_two:item:{idx}")

    return {
        "scenario": "user_edits_two_only_rest_untouched",
        "batchId": id_map[send_res["batchId"]],
        "decisionId": decision_id,
        "itemCount": 10,
        "unsureCount": 1,
        "viewedCount": 2,
        "batchUntouchedCount": 8,
        "finalResult": _canon_result_for_fixture(batch_out["result"], id_map),
        "accuracyReport": {
            "viewed": {k: rep["viewed"][k] for k in ("decided_count", "agreed_count", "overridden_count")},
            "batch": {k: rep["batch"][k] for k in ("decided_count", "agreed_count", "overridden_count")},
            "overall": {k: rep["overall"][k] for k in ("decided_count", "agreed_count", "overridden_count")},
        },
        "expectedSideEffects": {
            "albumGoodCount": 1,
            "albumCutCount": 2,
            "cutExpectedCount": 2,
            "originalsPulledCount": 1,
        },
    }


def _run_scenario_multitenant(tmp_root: Path) -> dict[str, Any]:
    """Two tenants sharing the same fake server: strict local binding + remote 404 isolation."""
    env_a = _ReplayEnv(tmp_root, account=ACCOUNT_A, name="tenant_a")
    env_b = _ReplayEnv(tmp_root, account=ACCOUNT_B, name="tenant_b")
    # Share the same fake server state file across both clients.
    env_b.desk_state_path = env_a.desk_state_path
    env_b.cli_wrapper.write_text(
        textwrap.dedent(
            f"""\
            #!/usr/bin/env python3
            import os, subprocess, sys
            env = dict(os.environ)
            env["FAKE_DESK_STATE"] = {str(env_a.desk_state_path)!r}
            raise SystemExit(subprocess.run([sys.executable, {str(env_b.cli_script)!r}, *sys.argv[1:]], env=env).returncode)
            """
        ),
        encoding="utf-8",
    )

    lid_a = _make_local_id("TA", 1)
    lid_b = _make_local_id("TB", 1)
    env_a.add_asset(local_id=lid_a, creation_date="2026-12-28T09:00:00Z", preview_bytes=_make_encoded_preview(tag_rgb=(50, 90, 150)))
    env_b.add_asset(local_id=lid_b, creation_date="2026-12-28T09:10:00Z", preview_bytes=_make_encoded_preview(tag_rgb=(150, 90, 50)))

    assert photos_triage.scan_library(since="2026-12-28T00:00:00Z", until="2026-12-28T23:59:59Z", batch_id="p07-ta", media_root=env_a.media_root, launcher=env_a.launcher, free_bytes_fn=lambda _: 50 * GIB, now_fn=env_a.clock)["ok"]
    assert photos_triage.scan_library(since="2026-12-28T00:00:00Z", until="2026-12-28T23:59:59Z", batch_id="p07-tb", media_root=env_b.media_root, launcher=env_b.launcher, free_bytes_fn=lambda _: 50 * GIB, now_fn=env_b.clock)["ok"]

    pack_a = phone_pack.build_pack("p07-ta", media_root=env_a.media_root, now_fn=env_a.clock)
    pack_b = phone_pack.build_pack("p07-tb", media_root=env_b.media_root, now_fn=env_b.clock)
    assert pack_a["ok"] and pack_b["ok"]

    send_a = phone_transfer.send_pack(pack_a, port=env_a.make_port(), media_root=env_a.media_root, now_fn=env_a.clock)
    assert send_a["ok"]

    # Switch server active account to B: Account A's local media_root must reject every call with account_mismatch.
    env_a.update_desk_state(lambda st: st.__setitem__("activeAccount", copy.deepcopy(ACCOUNT_B)))
    local_rejects = {}
    for op_name, fn in (
        ("send", lambda: phone_transfer.send_pack(pack_a, port=env_a.make_port(), media_root=env_a.media_root, now_fn=env_a.clock)),
        ("decisions", lambda: phone_transfer.list_decisions(port=env_a.make_port(), media_root=env_a.media_root)),
        ("rules", lambda: phone_transfer.list_rules(port=env_a.make_port(), media_root=env_a.media_root)),
        ("withdraw", lambda: phone_transfer.withdraw(send_a["batchId"], port=env_a.make_port(), media_root=env_a.media_root, now_fn=env_a.clock)),
    ):
        with pytest.raises(phone_transfer.PhoneTransferError) as exc:
            fn()
        local_rejects[op_name] = exc.value.code
        assert exc.value.code == "account_mismatch"

    # Directly targeting Account A's batchId as Account B returns 404 not_found (no existence leak).
    port_b = env_b.make_port()
    remote_404 = {}
    with pytest.raises(DeskNotFound) as exc_send:
        port_b.send_photo_batch(pack_a["pack"])
    remote_404["send"] = exc_send.value.code
    with pytest.raises(DeskNotFound) as exc_res:
        port_b.report_photo_result({
            "batchId": send_a["batchId"],
            "decisionId": _canon_hex32("mt:dec:probe"),
            "status": "running",
            "albumGood": None,
            "albumCut": None,
            "cutExpectedCount": None,
            "skipped": [],
            "originals": [],
        })
    remote_404["result"] = exc_res.value.code
    with pytest.raises(DeskNotFound) as exc_wd:
        port_b.withdraw_photo_batch(send_a["batchId"])
    remote_404["withdraw"] = exc_wd.value.code
    assert all(v == "not_found" for v in remote_404.values())

    # Account B sends its own batch normally on its own media_root without touching A.
    send_b = phone_transfer.send_pack(pack_b, port=port_b, media_root=env_b.media_root, now_fn=env_b.clock)
    assert send_b["ok"]
    st = env_a.read_desk_state()
    assert st["batches"][send_a["batchId"]]["accountKey"] == f"{ACCOUNT_A['tenant_id']}:{ACCOUNT_A['user_id']}"
    assert st["batches"][send_b["batchId"]]["accountKey"] == f"{ACCOUNT_B['tenant_id']}:{ACCOUNT_B['user_id']}"

    return {
        "scenario": "multitenant_isolation",
        "localAccountMismatchCodes": local_rejects,
        "crossAccountRemoteCodes": remote_404,
        "expectedSideEffects": {
            "tenantABatchPreserved": True,
            "tenantBBatchIsolated": True,
        },
    }


def _run_scenario_chunked_1200(tmp_root: Path) -> dict[str, Any]:
    """Real 1200-item triage pack -> 24 parts (50/part) -> interrupt after part 10 -> resume -> finish -> idempotent resend."""
    env = _ReplayEnv(tmp_root, account=ACCOUNT_A, name="chunked_1200")
    item_count = 1200
    # Fast minimal valid 160x120 JPEG shared across synthetic assets.
    small_preview = _make_encoded_preview(tag_rgb=(70, 110, 150), body_color=(90, 130, 170), size=(160, 120), quality=50)
    shared_blob = env.asset_blobs_dir / "shared_1200.jpg"
    shared_blob.write_bytes(small_preview)

    assets = []
    base_dt = datetime(2026, 12, 28, 8, 0, 0, tzinfo=timezone.utc)
    for i in range(1, item_count + 1):
        cdate = (base_dt + timedelta(seconds=i * 2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        assets.append({
            "localIdentifier": _make_local_id("C1200", i),
            "creationDate": cdate,
            "modificationDate": cdate,
            "mediaType": "image",
            "isLivePhoto": False,
            "isScreenshot": False,
            "pixelWidth": 160,
            "pixelHeight": 120,
            "albumsReadable": True,
            "albums": [],
            "inExcludedAlbum": False,
            "originalFilename": f"IMG_{i:04d}.JPG",
            "previewFile": str(shared_blob),
            "rawB64": _b64(b"MINRAW"),
        })
    env.update_helper_state(lambda st: st.__setitem__("assets", assets))

    scan_res = photos_triage.scan_library(
        since="2026-12-28T00:00:00Z", until="2026-12-28T23:59:59Z", limit=1500, batch_id="p07-1200",
        media_root=env.media_root, launcher=env.launcher, free_bytes_fn=lambda _: 50 * GIB, now_fn=env.clock,
    )
    assert scan_res["ok"], scan_res
    assert scan_res["total_count"] == item_count

    pack_res = phone_pack.build_pack("p07-1200", media_root=env.media_root, now_fn=env.clock)
    assert pack_res["ok"], pack_res
    assert pack_res["counts"]["total"] == item_count
    assert all(isinstance(it["unsure"], bool) for it in pack_res["pack"]["items"])

    # Interrupt after part 10.
    env.update_desk_state(lambda st: st.__setitem__("interruptUploadAfterPart", 10))
    with pytest.raises(DeskAway) as exc_int:
        phone_transfer.send_pack(pack_res, port=env.make_port(timeout=60.0), media_root=env.media_root, now_fn=env.clock)
    assert exc_int.value.code == "retry_later"

    mid_state = env.read_desk_state()
    assert pack_res["batchId"] not in mid_state["batches"]
    assert len(mid_state["uploads"][pack_res["batchId"]]["parts"]) == 10

    # Tamper digest on part 11 once -> rejected with 422 desk_photo_digest_mismatch.
    env.update_desk_state(lambda st: st.__setitem__("tamperDigestPart", 11))
    with pytest.raises(DeskRefused) as exc_dig:
        phone_transfer.send_pack(pack_res, port=env.make_port(timeout=60.0), media_root=env.media_root, now_fn=env.clock)
    assert exc_dig.value.code == "desk_photo_digest_mismatch"

    # Resume with same pack -> skips parts 1..10, sends 11..24, finishes at revision 1.
    send_res = phone_transfer.send_pack(pack_res, port=env.make_port(timeout=60.0), media_root=env.media_root, now_fn=env.clock)
    assert send_res["ok"], send_res
    assert send_res["revision"] == 1

    # Idempotent re-send after finish -> returns revision 1 without creating revision 2.
    resend_res = phone_transfer.send_pack(pack_res, port=env.make_port(timeout=60.0), media_root=env.media_root, now_fn=env.clock)
    assert resend_res["ok"] and resend_res["revision"] == 1

    final_state = env.read_desk_state()
    published = final_state["batches"][pack_res["batchId"]]
    assert published["itemCount"] == item_count
    assert published["partCount"] == 24
    assert published["revision"] == 1
    assert pack_res["batchId"] not in final_state["uploads"]

    part_steps = [e for e in final_state["uploadLog"] if e["step"] == "part"]
    # Parts 1..10 sent once before interrupt, parts 11..24 sent once on resume = 24 unique part uploads!
    assert [e["partNo"] for e in part_steps] == list(range(1, 25))
    assert all(e["itemCount"] == MAX_ITEMS_PER_PART for e in part_steps)
    assert all(e["partBytes"] <= MAX_PART_REQUEST_BYTES for e in part_steps)

    return {
        "scenario": "chunked_1200_interrupt_resume",
        "itemCount": item_count,
        "partCount": 24,
        "interruptedAfterPart": 10,
        "tamperErrorCode": exc_dig.value.code,
        "uniquePartsUploaded": len(part_steps),
        "finalRevision": published["revision"],
        "idempotentResendRevision": resend_res["revision"],
        "expectedSideEffects": {
            "publishedOnce": True,
            "allItemsReceived": item_count,
            "noDuplicatePartsUploaded": True,
        },
    }


def _run_scenario_two_trips_sequential(tmp_root: Path) -> dict[str, Any]:
    """Two sequential trips in one triage batch: cut_album_not_empty blocks trip 2 until cleared."""
    env = _ReplayEnv(tmp_root, account=ACCOUNT_A, name="two_trips")
    acct_key = f"{ACCOUNT_A['tenant_id']}:{ACCOUNT_A['user_id']}"

    # Trip 1 on Dec 27 (60 items) and Trip 2 on Dec 29 (20 items) stay as 2 separate trips after P14 merging.
    lid_t1_good, lid_t1_cut = _make_local_id("T1", 1), _make_local_id("T1", 2)
    lid_t2_good, lid_t2_cut = _make_local_id("T2", 1), _make_local_id("T2", 2)
    t1_fillers = [_make_local_id("T1", i) for i in range(3, 61)]
    t2_fillers = [_make_local_id("T2", i) for i in range(3, 21)]
    t1_base = datetime(2026, 12, 27, 10, 0, 0, tzinfo=timezone.utc)
    t2_base = datetime(2026, 12, 29, 10, 0, 0, tzinfo=timezone.utc)
    t1_preview = _make_encoded_preview(tag_rgb=(10, 180, 120))
    t2_preview = _make_encoded_preview(tag_rgb=(40, 120, 200))
    env.add_asset(local_id=lid_t1_good, creation_date=t1_base.isoformat(), preview_bytes=t1_preview)
    env.add_asset(local_id=lid_t1_cut, creation_date=(t1_base + timedelta(seconds=1)).isoformat(), preview_bytes=_make_encoded_preview(tag_rgb=(180, 40, 40)))
    for i, flid in enumerate(t1_fillers, start=2):
        env.add_asset(local_id=flid, creation_date=(t1_base + timedelta(seconds=i)).isoformat(), preview_bytes=t1_preview)
    env.add_asset(local_id=lid_t2_good, creation_date=t2_base.isoformat(), preview_bytes=t2_preview)
    env.add_asset(local_id=lid_t2_cut, creation_date=(t2_base + timedelta(seconds=1)).isoformat(), preview_bytes=_make_encoded_preview(tag_rgb=(200, 100, 30)))
    for i, flid in enumerate(t2_fillers, start=2):
        env.add_asset(local_id=flid, creation_date=(t2_base + timedelta(seconds=i)).isoformat(), preview_bytes=t2_preview)

    scan_res = photos_triage.scan_library(
        since="2026-12-27T00:00:00Z", until="2026-12-29T23:59:59Z", batch_id="p07-two-trips",
        media_root=env.media_root, launcher=env.launcher, free_bytes_fn=lambda _: 50 * GIB, now_fn=env.clock,
    )
    assert scan_res["ok"] and scan_res["trip_count"] == 2
    batch_doc = json.loads((Path(scan_res["batch_dir"]) / "batch.json").read_text(encoding="utf-8"))
    by_lid_trip = {it["localIdentifier"]: it["tripId"] for it in batch_doc["items"]}
    t1_trip_id = by_lid_trip[lid_t1_good]
    t2_trip_id = by_lid_trip[lid_t2_good]
    assert t1_trip_id != t2_trip_id

    pack_1 = phone_pack.build_pack("p07-two-trips", trip_id=t1_trip_id, media_root=env.media_root, now_fn=env.clock)
    pack_2 = phone_pack.build_pack("p07-two-trips", trip_id=t2_trip_id, media_root=env.media_root, now_fn=env.clock)
    assert pack_1["ok"] and pack_2["ok"]

    send_1 = phone_transfer.send_pack(pack_1, port=env.make_port(), media_root=env.media_root, now_fn=env.clock)
    send_2 = phone_transfer.send_pack(pack_2, port=env.make_port(), media_root=env.media_root, now_fn=env.clock)
    assert send_1["ok"] and send_2["ok"]

    m1 = json.loads(Path(pack_1["mappingFile"]).read_text(encoding="utf-8"))["itemByLocalId"]
    m2 = json.loads(Path(pack_2["mappingFile"]).read_text(encoding="utf-8"))["itemByLocalId"]
    dec_1 = _canon_hex32("two_trips:dec:1")
    dec_2 = _canon_hex32("two_trips:dec:2")

    env.enqueue_decision(account_key=acct_key, batch_id=send_1["batchId"], decision_id=dec_1, revision=1, items=[
        {"itemId": m1[lid_t1_good], "tier": "good", "reason": None, "reviewed": "viewed", "toEdit": False},
        {"itemId": m1[lid_t1_cut], "tier": "cut", "reason": None, "reviewed": "batch", "toEdit": False},
        *[{"itemId": m1[flid], "tier": "keep", "reason": None, "reviewed": "batch", "toEdit": False} for flid in t1_fillers],
    ])
    res_1 = env.sync_once()
    assert res_1["ok"] is True
    assert res_1["batches"][0]["result"]["cutExpectedCount"] == 1

    # Trip 2 before clearing 建议删 -> blocked by cut_album_not_empty, cutExpectedCount is None.
    env.enqueue_decision(account_key=acct_key, batch_id=send_2["batchId"], decision_id=dec_2, revision=1, items=[
        {"itemId": m2[lid_t2_good], "tier": "good", "reason": None, "reviewed": "viewed", "toEdit": False},
        {"itemId": m2[lid_t2_cut], "tier": "cut", "reason": None, "reviewed": "batch", "toEdit": False},
        *[{"itemId": m2[flid], "tier": "keep", "reason": None, "reviewed": "batch", "toEdit": False} for flid in t2_fillers],
    ])
    res_2_blocked = env.sync_once()
    assert res_2_blocked["ok"] is False
    b2_blocked = res_2_blocked["batches"][0]
    assert b2_blocked["code"] == "cut_album_not_empty"
    assert b2_blocked["result"]["cutExpectedCount"] is None
    assert env.read_helper_state()["write_albums"]["建议删"] == [lid_t1_cut]

    # User clears 建议删 on phone, retry sync_once -> trip 2 completes cleanly!
    env.update_helper_state(lambda st: st["write_albums"].__setitem__("建议删", []))
    res_2_done = env.sync_once()
    assert res_2_done["ok"] is True
    b2_done = res_2_done["batches"][0]
    assert b2_done["result"]["cutExpectedCount"] == 1
    assert env.read_helper_state()["write_albums"]["建议删"] == [lid_t2_cut]
    assert sorted(env.read_helper_state()["write_albums"]["特别好"]) == sorted([lid_t1_good, lid_t2_good])

    dec_files = sorted(p.name for p in (Path(scan_res["batch_dir"]) / "decisions").glob("*.json"))
    assert len(dec_files) == 2

    return {
        "scenario": "two_trips_sequential_albums",
        "trip1CutExpectedCount": res_1["batches"][0]["result"]["cutExpectedCount"],
        "trip2BlockedCode": b2_blocked["code"],
        "trip2BlockedCutExpectedCount": b2_blocked["result"]["cutExpectedCount"],
        "trip2FinalCutExpectedCount": b2_done["result"]["cutExpectedCount"],
        "decisionFilesCount": len(dec_files),
        "expectedSideEffects": {
            "albumGoodFinalCount": 2,
            "albumCutFinalCount": 1,
            "cutAlbumProtectedBeforeClear": True,
        },
    }


def _run_scenario_ten_live_groups(tmp_root: Path) -> dict[str, Any]:
    """10 similarity groups of Live Photos (20 assets): eyes/action retention + paired HEIC/MOV pull."""
    env = _ReplayEnv(tmp_root, account=ACCOUNT_A, name="ten_live")
    acct_key = f"{ACCOUNT_A['tenant_id']}:{ACCOUNT_A['user_id']}"

    # Encode 20 unique tag RGBs across 10 Live Photo pairs.
    # Groups 1-3: same action A, open vs closed -> open kept, closed cut (有人闭眼，留了都睁眼的)
    # Groups 4-6: different actions A vs B -> both kept!
    # Groups 7-8: same action A, both open -> higher score kept, lower yields to 可能有用 (动作一样，留了更好的一张)
    # Group 9:    sole closed action A (model cut) vs open B -> closed rescued & capped at 可能有用 + unsure=True, open B kept!
    # Group 10:   uncertain (sure=False) -> both kept, unsure=True!
    tags: list[dict[str, Any]] = []
    lids: list[str] = []
    rgb_idx = 0

    def _next_rgb() -> list[int]:
        nonlocal rgb_idx
        rgb_idx += 1
        return [(rgb_idx * 37) % 210 + 15, (rgb_idx * 73) % 210 + 15, (rgb_idx * 109) % 210 + 15]

    base_dt = datetime(2026, 12, 28, 14, 0, 0, tzinfo=timezone.utc)
    for g in range(1, 11):
        burst_id = f"live-group-{g:02d}"
        lid_a = _make_local_id(f"LG{g:02d}", 1)
        lid_b = _make_local_id(f"LG{g:02d}", 2)
        lids.extend([lid_a, lid_b])
        if g <= 3:
            ta = {"tier": "可能有用", "score": 82, "reason": "睁眼清楚", "eyes": "都睁眼", "action": "A", "sure": True}
            tb = {"tier": "可能有用", "score": 86, "reason": "有点眨眼", "eyes": "有人闭眼", "action": "A", "sure": True}
        elif g <= 6:
            ta = {"tier": "可能有用", "score": 80, "reason": "动作一", "eyes": "都睁眼", "action": "A", "sure": True}
            tb = {"tier": "可能有用", "score": 80, "reason": "动作二", "eyes": "都睁眼", "action": "B", "sure": True}
        elif g <= 8:
            ta = {"tier": "可能有用", "score": 88, "reason": "表情更好", "eyes": "都睁眼", "action": "A", "sure": True}
            tb = {"tier": "可能有用", "score": 76, "reason": "重复姿势", "eyes": "都睁眼", "action": "A", "sure": True}
        elif g == 9:
            ta = {"tier": "建议删", "score": 58, "reason": "有人闭眼", "eyes": "有人闭眼", "action": "A", "sure": True}
            tb = {"tier": "特别好", "score": 91, "reason": "动作很自然", "eyes": "都睁眼", "action": "B", "sure": True}
        else:
            ta = {"tier": "可能有用", "score": 70, "reason": "不确定闭眼", "eyes": "看不清", "action": "A", "sure": False, "uncertain": True}
            tb = {"tier": "可能有用", "score": 70, "reason": "不确定动作", "eyes": "看不清", "action": "A", "sure": False, "uncertain": True}

        rgb_a, rgb_b = _next_rgb(), _next_rgb()
        tags.append({**ta, "tagRgb": rgb_a})
        tags.append({**tb, "tagRgb": rgb_b})
        cdate_a = (base_dt + timedelta(minutes=g * 2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        cdate_b = (base_dt + timedelta(minutes=g * 2, seconds=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        env.add_asset(
            local_id=lid_a, creation_date=cdate_a, preview_bytes=_make_encoded_preview(tag_rgb=tuple(rgb_a)),
            is_live=True, burst_id=burst_id, original_filename=f"IMG_{g:02d}A.HEIC",
        )
        env.add_asset(
            local_id=lid_b, creation_date=cdate_b, preview_bytes=_make_encoded_preview(tag_rgb=tuple(rgb_b)),
            is_live=True, burst_id=burst_id, original_filename=f"IMG_{g:02d}B.HEIC",
        )

    env.set_agy_tags(tags)
    assert photos_triage.scan_library(
        since="2026-12-28T00:00:00Z", until="2026-12-28T23:59:59Z", batch_id="p07-live-raw",
        media_root=env.media_root, launcher=env.launcher, free_bytes_fn=lambda _: 50 * GIB, now_fn=env.clock,
    )["ok"]
    view_res = photos_viewing.view_batch(
        "p07-live-raw", media_root=env.media_root, cli_command=[sys.executable, str(env.agy_wrapper)],
        rules_port=env.make_port(), real_home=env.fake_home, temp_root=env.viewing_tmp, rng=random.Random(20261231),
    )
    assert view_res["ok"], view_res
    assert view_res["similarity_group_count"] == 10

    judged = photos_triage.scan_library(
        since="2026-12-28T00:00:00Z", until="2026-12-28T23:59:59Z", batch_id="p07-live-judged",
        model_opinions=view_res["opinions"], model_name=view_res["model_name"],
        media_root=env.media_root, launcher=env.launcher, free_bytes_fn=lambda _: 50 * GIB, now_fn=env.clock,
    )
    assert judged["ok"], judged
    pack_res = phone_pack.build_pack("p07-live-judged", media_root=env.media_root, now_fn=env.clock)
    assert pack_res["ok"], pack_res
    pack_items = pack_res["pack"]["items"]
    assert len(pack_items) == 20
    assert all(it["kind"] == "live" for it in pack_items)
    # No group may be completely cut: 3 closed-eye dup cuts (groups 1-3) + 2 same-action dup cuts (groups 7-8) + 1 sole closed cut (group 9A).
    assert pack_res["counts"]["cut"] == 6
    assert pack_res["counts"]["good"] == 1  # group 9B
    assert pack_res["counts"]["keep"] == 13
    assert sum(1 for it in pack_items if it["unsure"]) == 2  # group 10

    send_res = phone_transfer.send_pack(pack_res, port=env.make_port(), media_root=env.media_root, now_fn=env.clock)
    assert send_res["ok"]

    # Confirm: pull 2 Live Photos (group 1A and group 9B) with toEdit=True.
    mapping = json.loads(Path(pack_res["mappingFile"]).read_text(encoding="utf-8"))["itemByLocalId"]
    tier_by_iid = {it["itemId"]: it["tier"] for it in pack_items}
    pull_lids = {lids[0], lids[17]}  # LG01-1, LG09-2
    dec_items = [
        {
            "itemId": mapping[lid],
            "tier": tier_by_iid[mapping[lid]],
            "reason": None,
            "reviewed": "viewed" if lid in pull_lids else "batch",
            "toEdit": lid in pull_lids,
        }
        for lid in lids
    ]
    env.enqueue_decision(account_key=acct_key, batch_id=send_res["batchId"], decision_id=_canon_hex32("ten_live:dec:1"), revision=1, items=dec_items)
    sync_res = env.sync_once()
    assert sync_res["ok"] is True, sync_res
    assert sync_res["batches"][0]["result"]["cutExpectedCount"] == 6

    # Verify both .HEIC and .MOV paired files landed on external disk with shared 8-hex digest stem.
    landed = sorted(p.name for p in env.external_disk.rglob("*") if p.is_file() and p.suffix.upper() in {".HEIC", ".MOV"})
    heic_stems = {Path(n).stem for n in landed if n.upper().endswith(".HEIC")}
    mov_stems = {Path(n).stem for n in landed if n.upper().endswith(".MOV")}
    assert len(heic_stems) == 2
    assert heic_stems == mov_stems

    return {
        "scenario": "ten_live_photo_groups",
        "groupCount": 10,
        "itemCount": 20,
        "counts": pack_res["counts"],
        "unsureCount": 2,
        "cutExpectedCount": sync_res["batches"][0]["result"]["cutExpectedCount"],
        "pairedLiveExportCount": len(heic_stems),
        "expectedSideEffects": {
            "noGroupCompletelyCut": True,
            "pairedHeicMovMatch": True,
        },
    }


def _run_scenario_disk_unplug_reconnect_full(tmp_root: Path) -> dict[str, Any]:
    """External disk unplugged -> disk_missing, full -> disk_full, reconnect -> done (albums never re-added)."""
    env = _ReplayEnv(tmp_root, account=ACCOUNT_A, name="disk_cycle")
    acct_key = f"{ACCOUNT_A['tenant_id']}:{ACCOUNT_A['user_id']}"
    lid1, lid2 = _make_local_id("DSK", 1), _make_local_id("DSK", 2)
    env.add_asset(local_id=lid1, creation_date="2026-12-28T16:00:00Z", preview_bytes=_make_encoded_preview(tag_rgb=(80, 140, 200)))
    env.add_asset(local_id=lid2, creation_date="2026-12-28T16:05:00Z", preview_bytes=_make_encoded_preview(tag_rgb=(200, 140, 80)))

    assert photos_triage.scan_library(since="2026-12-28T00:00:00Z", until="2026-12-28T23:59:59Z", batch_id="p07-dsk", media_root=env.media_root, launcher=env.launcher, free_bytes_fn=lambda _: 50 * GIB, now_fn=env.clock)["ok"]
    pack_res = phone_pack.build_pack("p07-dsk", media_root=env.media_root, now_fn=env.clock)
    send_res = phone_transfer.send_pack(pack_res, port=env.make_port(), media_root=env.media_root, now_fn=env.clock)
    mapping = json.loads(Path(pack_res["mappingFile"]).read_text(encoding="utf-8"))["itemByLocalId"]

    env.enqueue_decision(account_key=acct_key, batch_id=send_res["batchId"], decision_id=_canon_hex32("disk_cycle:dec:1"), revision=1, items=[
        {"itemId": mapping[lid1], "tier": "good", "reason": None, "reviewed": "viewed", "toEdit": True},
        {"itemId": mapping[lid2], "tier": "cut", "reason": None, "reviewed": "batch", "toEdit": False},
    ])

    # 1. Disk unplugged.
    env.disk_connected = False
    r_missing = env.sync_once()
    assert r_missing["ok"] is False
    b_missing = r_missing["batches"][0]
    assert b_missing["status"] == "partial"
    assert b_missing["result"]["originals"][0]["state"] == "disk_missing"
    assert b_missing["result"]["cutExpectedCount"] == 1
    assert not any(RAW_PHOTO_MARKER in p.read_bytes() for p in env.media_root.rglob("*") if p.is_file())

    # 2. Disk reconnected but full.
    env.clear_helper_calls()
    env.disk_connected = True
    env.external_free_bytes = 100 * 1024 * 1024
    r_full = env.sync_once()
    assert r_full["ok"] is False
    b_full = r_full["batches"][0]
    assert b_full["status"] == "partial"
    assert b_full["result"]["originals"][0]["state"] == "disk_full"
    assert not any(c["mode"] == "album-add" for c in env.read_helper_state()["calls"])

    # 3. Space freed -> drains to done without re-adding albums.
    env.clear_helper_calls()
    env.external_free_bytes = 50 * GIB
    r_done = env.sync_once()
    assert r_done["ok"] is True
    b_done = r_done["batches"][0]
    assert b_done["status"] == "done"
    assert b_done["result"]["originals"][0]["state"] == "done"
    assert not any(c["mode"] == "album-add" for c in env.read_helper_state()["calls"])

    # 4. Replay after done -> empty queue, zero extra writes.
    env.clear_helper_calls()
    r_idle = env.sync_once()
    assert r_idle["ok"] is True and r_idle["code"] == "empty"
    assert env.read_helper_state()["calls"] == []

    return {
        "scenario": "disk_unplug_reconnect_and_full",
        "states": [
            b_missing["result"]["originals"][0]["state"],
            b_full["result"]["originals"][0]["state"],
            b_done["result"]["originals"][0]["state"],
        ],
        "idleCodeAfterDone": r_idle["code"],
        "expectedSideEffects": {
            "noOriginalsOnLocalMediaRoot": True,
            "albumsAppliedOnceOnly": True,
        },
    }


def _run_scenario_lost_response_exact_once(tmp_root: Path) -> dict[str, Any]:
    """Lost responses on send and report_result(done), late progress ignored, withdraw blocks reuse."""
    env = _ReplayEnv(tmp_root, account=ACCOUNT_A, name="lost_resp")
    acct_key = f"{ACCOUNT_A['tenant_id']}:{ACCOUNT_A['user_id']}"
    lid1 = _make_local_id("LR", 1)
    env.add_asset(local_id=lid1, creation_date="2026-12-28T17:00:00Z", preview_bytes=_make_encoded_preview(tag_rgb=(120, 80, 200)))

    assert photos_triage.scan_library(since="2026-12-28T00:00:00Z", until="2026-12-28T23:59:59Z", batch_id="p07-lr", media_root=env.media_root, launcher=env.launcher, free_bytes_fn=lambda _: 50 * GIB, now_fn=env.clock)["ok"]
    pack_res = phone_pack.build_pack("p07-lr", media_root=env.media_root, now_fn=env.clock)
    mapping = json.loads(Path(pack_res["mappingFile"]).read_text(encoding="utf-8"))["itemByLocalId"]
    dec_id = _canon_hex32("lost_resp:dec:1")

    # Lost response AFTER server committed send.
    env.update_desk_state(lambda st: st["faults"].__setitem__("send", [{"code": "result_unknown", "afterCommit": True}]))
    with pytest.raises(phone_transfer.PhoneTransferError) as exc_send:
        phone_transfer.send_pack(pack_res, port=env.make_port(), media_root=env.media_root, now_fn=env.clock)
    assert exc_send.value.code == "send_unsure"
    assert pack_res["batchId"] in env.read_desk_state()["batches"]

    # Retry reconciles to revision 1 (exact once).
    send_res = phone_transfer.send_pack(pack_res, port=env.make_port(), media_root=env.media_root, now_fn=env.clock)
    assert send_res["ok"] and send_res["revision"] == 1

    # Enqueue decision; lose response AFTER server committed report_result(done).
    env.enqueue_decision(account_key=acct_key, batch_id=send_res["batchId"], decision_id=dec_id, revision=1, items=[
        {"itemId": mapping[lid1], "tier": "good", "reason": None, "reviewed": "viewed", "toEdit": True},
    ])
    env.update_desk_state(lambda st: st["faults"].__setitem__("result", [
        {"code": "result_unknown", "whenStatus": "done", "afterCommit": True},
    ]))
    r1 = env.sync_once()
    assert r1["ok"] is False
    b1 = r1["batches"][0]
    assert b1["status"] == "done"
    assert b1["stages"]["albumsApplied"] is True
    assert b1["stages"]["originalsDrained"] is True
    assert b1["stages"]["doneReported"] is False
    # Server ALREADY recorded done on first attempt!
    assert env.read_desk_state()["results"][dec_id]["status"] == "done"

    # Re-enqueue on fake server to simulate client retry polling while server still lists it pending,
    # verifying second sync_once ONLY retries report_result(done) with ZERO extra helper calls!
    env.enqueue_decision(account_key=acct_key, batch_id=send_res["batchId"], decision_id=dec_id, revision=1, items=[
        {"itemId": mapping[lid1], "tier": "good", "reason": None, "reviewed": "viewed", "toEdit": True},
    ])
    env.clear_helper_calls()
    r2 = env.sync_once()
    assert r2["ok"] is True
    assert r2["batches"][0]["stages"]["doneReported"] is True
    assert env.read_helper_state()["calls"] == []

    # Late running progress after done is ignored locally AND remotely.
    late = phone_transfer.report_result(
        {
            "batchId": send_res["batchId"],
            "decisionId": dec_id,
            "status": "running",
            "albumGood": None,
            "albumCut": None,
            "cutExpectedCount": None,
            "skipped": [],
            "originals": [{"itemId": mapping[lid1], "state": "downloading"}],
        },
        port=env.make_port(),
        media_root=env.media_root,
        now_fn=env.clock,
    )
    assert late.get("ignoredLateProgress") is True
    assert env.read_desk_state()["results"][dec_id]["status"] == "done"

    # Withdraw a fresh ready batch, then verify repeat withdraw & resend blocked.
    env3 = _ReplayEnv(tmp_root, account=ACCOUNT_A, name="lost_resp_wd")
    env3.add_asset(local_id=lid1, creation_date="2026-12-28T17:20:00Z", preview_bytes=_make_encoded_preview(tag_rgb=(80, 120, 180)))
    assert photos_triage.scan_library(since="2026-12-28T00:00:00Z", until="2026-12-28T23:59:59Z", batch_id="p07-wd", media_root=env3.media_root, launcher=env3.launcher, free_bytes_fn=lambda _: 50 * GIB, now_fn=env3.clock)["ok"]
    pw = phone_pack.build_pack("p07-wd", media_root=env3.media_root, now_fn=env3.clock)
    sw = phone_transfer.send_pack(pw, port=env3.make_port(), media_root=env3.media_root, now_fn=env3.clock)
    wd_res = phone_transfer.withdraw(sw["batchId"], port=env3.make_port(), media_root=env3.media_root, now_fn=env3.clock)
    assert wd_res["ok"] is True
    with pytest.raises(phone_transfer.PhoneTransferError) as exc_reuse:
        phone_transfer.send_pack(pw, port=env3.make_port(), media_root=env3.media_root, now_fn=env3.clock)
    assert exc_reuse.value.code == "batch_already_withdrawn"
    with pytest.raises(DeskNotFound) as exc_late_res:
        env3.make_port().report_photo_result({
            "batchId": sw["batchId"],
            "decisionId": _canon_hex32("lost_resp:wd:late"),
            "status": "done",
            "albumGood": None,
            "albumCut": None,
            "cutExpectedCount": None,
            "skipped": [],
            "originals": [],
        })
    assert exc_late_res.value.code == "not_found"

    return {
        "scenario": "lost_response_exact_once",
        "sendAfterCommitError": exc_send.value.code,
        "sendRetryRevision": send_res["revision"],
        "doneAfterCommitRetryHelperCalls": 0,
        "lateProgressIgnored": True,
        "withdrawReuseBlockedCode": exc_reuse.value.code,
        "lateResultAfterWithdrawCode": exc_late_res.value.code,
        "expectedSideEffects": {
            "sendCommittedOnce": True,
            "doneStatusImmutable": True,
            "albumsAndOriginalsExecutedOnce": True,
            "withdrawnBatchIdRetired": True,
        },
    }


def _run_scenario_four_tiers_r4(tmp_root: Path) -> dict[str, Any]:
    """r4 four-tier batch (完美/不错/冷处理/删除) with ruleId/ruleEdition/ruleText/event;
    user edits 2 items (不错->完美, 冷处理->删除), leaves other 2 untouched, verifies recorded humanTier.
    """
    env = _ReplayEnv(tmp_root, account=ACCOUNT_A, name="four_tiers_r4")
    acct_key = f"{ACCOUNT_A['tenant_id']}:{ACCOUNT_A['user_id']}"
    batch_title = "四档海边合成行程"

    specs = [
        {
            "lid": _make_local_id("R4", 1),
            "creationDate": "2026-12-28T09:00:00+08:00",
            "rgb": (20, 180, 180),
            "tier4": photos_triage.TIER4_BEST,
            "wireTier": "good",
            "rule": "完1",
            "place": "大鹏",
            "detail": "光影层次丰富",
        },
        {
            "lid": _make_local_id("R4", 2),
            "creationDate": "2026-12-28T09:05:00+08:00",
            "rgb": (40, 140, 210),
            "tier4": photos_triage.TIER4_GOOD,
            "wireTier": "fine",
            "rule": "好1",
            "place": "大鹏",
            "detail": "构图稳当适合配图",
        },
        {
            "lid": _make_local_id("R4", 3),
            "creationDate": "2026-12-28T09:10:00+08:00",
            "rgb": (110, 150, 90),
            "tier4": photos_triage.TIER4_COLD,
            "wireTier": "cold",
            "rule": "冷1",
            "place": "大鹏",
            "detail": "普通场景先留网盘",
        },
        {
            "lid": _make_local_id("R4", 4),
            "creationDate": "2026-12-28T09:15:00+08:00",
            "rgb": (210, 50, 50),
            "tier4": photos_triage.TIER4_CUT,
            "wireTier": "cut",
            "rule": "删1",
            "place": "大鹏",
            "detail": "主体跑焦无法补救",
        },
    ]
    lids = [sp["lid"] for sp in specs]
    for idx, sp in enumerate(specs, start=1):
        env.add_asset(
            local_id=sp["lid"],
            creation_date=sp["creationDate"],
            preview_bytes=_make_encoded_preview(tag_rgb=sp["rgb"], variant=100 + idx),
        )

    scan_res = photos_triage.scan_library(
        since="2026-12-27T00:00:00Z",
        until="2026-12-29T23:59:59Z",
        batch_id="p07-r4-judged",
        media_root=env.media_root,
        launcher=env.launcher,
        free_bytes_fn=lambda _: 50 * GIB,
        now_fn=env.clock,
    )
    assert scan_res["ok"], scan_res
    batch_dir = Path(scan_res["batch_dir"])
    batch_path = batch_dir / "batch.json"
    batch_doc = json.loads(batch_path.read_text(encoding="utf-8"))
    batch_doc["judgePromptVersion"] = "r4"
    batch_doc["model_name"] = "gemini-helium-high"
    spec_by_lid = {sp["lid"]: sp for sp in specs}
    for item in batch_doc["items"]:
        sp = spec_by_lid[item["localIdentifier"]]
        item.update(
            suggestedTier=sp["tier4"],
            rule=sp["rule"],
            place=sp["place"],
            detail=sp["detail"],
            reasonCode="",
            reasonLabel="",
            keepAssetId=None,
            duplicateAdvisory=False,
            modelAllowed=True,
        )
    batch_path.write_text(json.dumps(batch_doc, ensure_ascii=False, indent=2), encoding="utf-8")

    # 样例是第 4 版当天发出的包：把「当前版本」固定在 4，规矩以后升版不改动两边共用的样例。
    _, rules_by_id = phone_pack._load_rulebook_index()
    with mock.patch.object(phone_pack, "_load_rulebook_index", return_value=(4, rules_by_id)):
        pack_res = phone_pack.build_pack(
            "p07-r4-judged",
            title=batch_title,
            media_root=env.media_root,
            now_fn=env.clock,
        )
    assert pack_res["ok"], pack_res
    assert pack_res["pack"]["title"] == batch_title
    assert pack_res["counts"] == {"cut": 1, "cold": 1, "fine": 1, "good": 1, "total": 4}
    pack_items = pack_res["pack"]["items"]
    assert [it["tier"] for it in pack_items] == [sp["wireTier"] for sp in specs]
    assert [it["ruleId"] for it in pack_items] == [sp["rule"] for sp in specs]
    assert all(it["ruleEdition"] == 4 for it in pack_items)
    assert all(isinstance(it.get("ruleText"), str) and 1 <= len(it["ruleText"]) <= phone_pack.MAX_ITEM_RULE_TEXT_LENGTH for it in pack_items)
    assert all(it.get("event") == "12 月 28 日 大鹏" for it in pack_items)
    _, validated_digest = phone_port.validate_photo_batch_payload(pack_res["pack"])
    assert validated_digest == pack_res["digest"]

    send_res = phone_transfer.send_pack(pack_res, port=env.make_port(), media_root=env.media_root, now_fn=env.clock)
    assert send_res["ok"], send_res
    assert send_res["revision"] == 1
    remote_items = env.read_desk_state()["batches"][send_res["batchId"]]["items"]
    assert [it["tier"] for it in remote_items] == ["good", "fine", "cold", "cut"]
    assert [it["ruleId"] for it in remote_items] == ["完1", "好1", "冷1", "删1"]
    assert all(it["ruleEdition"] == 4 and it.get("ruleText") and it.get("event") == "12 月 28 日 大鹏" for it in remote_items)

    mapping = json.loads(Path(pack_res["mappingFile"]).read_text(encoding="utf-8"))
    iid_by_lid = mapping["itemByLocalId"]
    decision_id = _canon_hex32("four_tiers_r4:dec:1")
    # User edits 2 items: item 2 (不错->完美, toEdit=True) and item 3 (冷处理->删除); items 1 & 4 untouched.
    decision_items = [
        {"itemId": iid_by_lid[lids[0]], "tier": "good", "reason": None, "reviewed": "batch", "toEdit": False},
        {"itemId": iid_by_lid[lids[1]], "tier": "good", "reason": "表情很自然", "reviewed": "viewed", "toEdit": True},
        {"itemId": iid_by_lid[lids[2]], "tier": "cut", "reason": "画面太杂用不上", "reviewed": "viewed", "toEdit": False},
        {"itemId": iid_by_lid[lids[3]], "tier": "cut", "reason": None, "reviewed": "batch", "toEdit": False},
    ]
    env.enqueue_decision(
        account_key=acct_key,
        batch_id=send_res["batchId"],
        decision_id=decision_id,
        revision=1,
        items=decision_items,
    )
    sync_res = env.sync_once()
    assert sync_res["ok"] is True, sync_res
    assert sync_res["completedCount"] == 1
    batch_out = sync_res["batches"][0]
    assert batch_out["status"] == "done"
    assert batch_out["result"]["albumGood"]["added"] == 2
    assert batch_out["result"]["albumCut"]["added"] == 2
    assert batch_out["result"]["cutExpectedCount"] == 2
    assert batch_out["result"]["originals"] == [{"itemId": iid_by_lid[lids[1]], "state": "done"}]

    history = photos_triage._read_history(batch_dir, batch_doc)
    assert history is not None
    assert [history.latest[lid]["shownTier"] for lid in lids] == ["完美", "不错", "冷处理", "删除"]
    assert [history.latest[lid]["humanTier"] for lid in lids] == ["完美", "完美", "删除", "删除"]

    rep = photos_triage.report_batch("p07-r4-judged", media_root=env.media_root)
    assert rep["ok"] is True
    assert rep["viewed"]["decided_count"] == 2
    assert rep["viewed"]["overridden_count"] == 2
    assert rep["batch"]["decided_count"] == 2
    assert rep["batch"]["agreed_count"] == 2
    assert rep["overall"]["decided_count"] == 4

    desk_state = env.read_desk_state()
    action_order = [
        f"{c['op']}:{c['status']}" if c["op"] == "result" else c["op"]
        for c in desk_state["calls"]
    ]
    assert action_order == [
        "whoami", "send",
        "whoami", "decisions",
        "whoami", "result:running",
        "whoami", "result:done",
    ]
    _assert_no_privacy_leak(desk_state["results"][decision_id], local_ids=lids)

    id_map = {send_res["batchId"]: _canon_hex32("four_tiers_r4:batch:1")}
    for idx, lid in enumerate(lids, start=1):
        id_map[iid_by_lid[lid]] = _canon_hex32(f"four_tiers_r4:item:{idx}")

    recorded_decisions = [
        {
            "itemId": id_map[iid_by_lid[lid]],
            "shownTier": history.latest[lid]["shownTier"],
            "humanTier": history.latest[lid]["humanTier"],
            "reviewMode": history.latest[lid]["reviewMode"],
            "toEdit": bool(history.latest[lid]["toEdit"]),
        }
        for lid in lids
    ]

    return {
        "scenario": "four_tiers_r4",
        "title": batch_title,
        "sourceKind": pack_res["pack"]["sourceKind"],
        "judgePromptVersion": "r4",
        "batchId": id_map[send_res["batchId"]],
        "decisionId": decision_id,
        "counts": pack_res["counts"],
        "items": _sanitize_pack_items_for_fixture(pack_items, id_map),
        "decisionItems": _remap_hex_ids(decision_items, id_map),
        "recordedDecisions": recorded_decisions,
        "actionOrder": action_order,
        "finalResult": _canon_result_for_fixture(batch_out["result"], id_map),
        "accuracyReport": {
            "viewed": {k: rep["viewed"][k] for k in ("decided_count", "agreed_count", "overridden_count")},
            "batch": {k: rep["batch"][k] for k in ("decided_count", "agreed_count", "overridden_count")},
            "overall": {k: rep["overall"][k] for k in ("decided_count", "agreed_count", "overridden_count")},
        },
        "expectedSideEffects": {
            "albumGoodCount": 2,
            "albumCutCount": 2,
            "cutExpectedCount": 2,
            "originalsPulledCount": 1,
            "decisionFilesCount": 1,
        },
    }


def build_replay_document(tmp_root: Path) -> dict[str, Any]:
    """Run all P07 replay scenarios deterministically and emit the sanitized M12 replay fixture."""
    contract, mirror_sha, recorded_source = _load_verified_contract()

    # Validate M contract samples directly through real P validators.
    send_std = contract["agentOperations"]["sendPhotoBatch"]["cliStdin"]["standard"]
    send_empty = contract["agentOperations"]["sendPhotoBatch"]["cliStdin"]["empty"]
    norm_std, std_digest = phone_port.validate_photo_batch_payload(send_std)
    norm_empty, empty_digest = phone_port.validate_photo_batch_payload(send_empty)
    assert std_digest == contract["agentOperations"]["sendPhotoBatch"]["begin"]["request"]["input"]["digest"]
    assert empty_digest == contract["agentOperations"]["sendPhotoBatch"]["begin"]["emptyRequest"]["input"]["digest"]
    assert norm_std["itemCount"] == 5 and norm_empty["itemCount"] == 0

    validated_decisions = phone_port.validate_decisions_payload(
        contract["agentOperations"]["listPhotoDecisions"]["response"]
    )
    validated_rules = phone_port.validate_rules_payload(
        contract["agentOperations"]["listPhotoRules"]["response"]
    )
    report_op = contract["agentOperations"]["reportPhotoResult"]
    for key in ("request", "runningRequest", "doneRequest", "failedRequest"):
        phone_port.validate_photo_result_payload(report_op[key]["input"])

    scenarios = [
        _run_scenario_standard_with_viewing(tmp_root, contract),
        _run_scenario_user_edits_two_only(tmp_root),
        _run_scenario_multitenant(tmp_root),
        _run_scenario_chunked_1200(tmp_root),
        _run_scenario_two_trips_sequential(tmp_root),
        _run_scenario_ten_live_groups(tmp_root),
        _run_scenario_disk_unplug_reconnect_full(tmp_root),
        _run_scenario_lost_response_exact_once(tmp_root),
        _run_scenario_four_tiers_r4(tmp_root),
    ]

    doc = {
        "schemaVersion": "desk-phone-replay-v1",
        "contractSchemaVersion": contract["schemaVersion"],
        "contractSource": recorded_source,
        "contractMirrorSha256": mirror_sha,
        "contractChecks": {
            "sendStandardDigest": std_digest,
            "sendEmptyDigest": empty_digest,
            "thumbFixtureSha256": contract["fixtures"]["thumbJpeg"]["sha256"],
            "largeFixtureSha256": contract["fixtures"]["largeJpeg"]["sha256"],
            "sampleDecisionCount": len(validated_decisions),
            "sampleRuleCount": len(validated_rules),
        },
        "scenarios": scenarios,
    }
    _assert_no_privacy_leak(doc, allow_album_names=True)
    for sc in scenarios:
        if "finalResult" in sc:
            _assert_no_privacy_leak(sc["finalResult"])
        if "actionOrder" in sc:
            _assert_no_privacy_leak(sc["actionOrder"])
        if "expectedSideEffects" in sc:
            _assert_no_privacy_leak(sc["expectedSideEffects"])
    return doc


def _format_replay_json(doc: dict[str, Any]) -> str:
    return json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=False) + "\n"


# ---------------------------------------------------------------------------
# Pytest Entry Points
# ---------------------------------------------------------------------------

def test_contract_mirror_matches_fixed_sha256() -> None:
    contract, mirror_sha, _ = _load_verified_contract()
    assert contract["schemaVersion"] == "desk-phone-v1"
    assert re.fullmatch(r"[0-9a-f]{64}", mirror_sha)


def test_contract_mirror_matches_source_file_when_configured() -> None:
    raw_source = os.environ.get(CONTRACT_SOURCE_ENV, "").strip()
    if not raw_source:
        pytest.skip(f"未设置 {CONTRACT_SOURCE_ENV}，跳过与策划台原件的逐字节比对（本地镜像与摘要仍已核对）")
    source_bytes = _load_source_bytes_from_env(raw_source)
    parsed = _verify_contract_source_bytes(
        source_bytes,
        MIRROR_JSON_PATH.read_bytes(),
        MIRROR_SHA_PATH.read_text(encoding="utf-8"),
    )
    assert parsed["schemaVersion"] == "desk-phone-v1"


def test_contract_drift_and_missing_source_rejected_without_echo(tmp_path: Path) -> None:
    mirror_bytes = MIRROR_JSON_PATH.read_bytes()
    sha_text = MIRROR_SHA_PATH.read_text(encoding="utf-8")
    secret_thumb_slice = json.loads(mirror_bytes)["fixtures"]["thumbJpeg"]["base64"][:32]

    with pytest.raises(AssertionError) as miss_exc:
        _load_source_bytes_from_env(str(tmp_path / "missing-contract.json"))
    assert CONTRACT_SOURCE_ENV in str(miss_exc.value)
    assert secret_thumb_slice not in str(miss_exc.value)

    tampered_source = mirror_bytes.replace(b"desk-phone-v1", b"desk-phone-vX", 1)
    with pytest.raises(AssertionError) as src_exc:
        _verify_contract_source_bytes(tampered_source, mirror_bytes, sha_text)
    assert "sha256 drift" in str(src_exc.value)
    assert secret_thumb_slice not in str(src_exc.value)

    tampered_mirror = mirror_bytes + b" "
    with pytest.raises(AssertionError) as mir_exc:
        _verify_mirror_sha(tampered_mirror, sha_text)
    assert "sha256 drift" in str(mir_exc.value)
    assert secret_thumb_slice not in str(mir_exc.value)


def test_replay_fixture_matches_recomputed_output_and_has_no_leaks(tmp_path: Path) -> None:
    assert REPLAY_FIXTURE_PATH.is_file(), "tests/fixtures/desk-phone-replay.json missing"
    recomputed = build_replay_document(tmp_path)
    expected_text = REPLAY_FIXTURE_PATH.read_text(encoding="utf-8")
    assert _format_replay_json(recomputed) == expected_text
    _assert_no_privacy_leak(expected_text, allow_album_names=True)
    parsed = json.loads(expected_text)
    assert len(parsed["scenarios"]) == 9
    r4_sc = next(sc for sc in parsed["scenarios"] if sc["scenario"] == "four_tiers_r4")
    assert r4_sc["judgePromptVersion"] == "r4"
    assert [it["tier"] for it in r4_sc["items"]] == ["good", "fine", "cold", "cut"]
    assert all(
        it.get("ruleId") and it.get("ruleEdition") == 4 and it.get("ruleText") and it.get("event")
        for it in r4_sc["items"]
    )
    assert [d["humanTier"] for d in r4_sc["recordedDecisions"]] == ["完美", "完美", "删除", "删除"]
    for sc in parsed["scenarios"]:
        if "finalResult" in sc:
            _assert_no_privacy_leak(sc["finalResult"])
        if "expectedSideEffects" in sc:
            _assert_no_privacy_leak(sc["expectedSideEffects"])


def test_part_size_limit_4mib_splits_even_below_50_items(tmp_path: Path) -> None:
    """Verify fake server enforces <=4 MiB canonical part request limit even when itemCount <= 50."""
    env = _ReplayEnv(tmp_path, account=ACCOUNT_A, name="part_4mib")
    # 30 high-entropy 1080x1080 previews => near MAX_LARGE_BYTES each => >7 MB base64 > 4 MiB while count <= 50.
    for i in range(1, 31):
        raw_prev = _make_encoded_preview(
            tag_rgb=((i * 7) % 240, 120, 200),
            size=(1080, 1080),
            quality=92,
            with_noise_fill=True,
            noise_seed=900 + i,
        )
        env.add_asset(local_id=_make_local_id("BIG", i), creation_date=f"2026-12-28T11:{i:02d}:00Z", preview_bytes=raw_prev)

    assert photos_triage.scan_library(
        since="2026-12-28T00:00:00Z", until="2026-12-28T23:59:59Z", batch_id="p07-4mib",
        media_root=env.media_root, launcher=env.launcher, free_bytes_fn=lambda _: 50 * GIB, now_fn=env.clock,
    )["ok"]
    pack_res = phone_pack.build_pack("p07-4mib", media_root=env.media_root, now_fn=env.clock)
    assert pack_res["ok"], pack_res
    assert pack_res["counts"]["total"] == 30

    send_res = phone_transfer.send_pack(pack_res, port=env.make_port(timeout=60.0), media_root=env.media_root, now_fn=env.clock)
    assert send_res["ok"], send_res

    parts = [e for e in env.read_desk_state()["uploadLog"] if e["step"] == "part"]
    assert len(parts) >= 2, f"expected >=2 parts under 4 MiB limit, got {len(parts)}"
    assert all(e["partBytes"] <= MAX_PART_REQUEST_BYTES for e in parts)
    assert sum(e["itemCount"] for e in parts) == 30


def test_interface_matrix_and_read_only_replay_no_side_effects(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Cover success, empty, auth denied, expired, cross-account, duplicate, conflict, gone, storage full, and RO replay."""
    caplog.set_level(logging.DEBUG)
    contract, _, _ = _load_verified_contract()
    env = _ReplayEnv(tmp_path, account=ACCOUNT_A, name="matrix")
    port = env.make_port()

    # Empty responses (strictly read-only — zero filesystem side effects).
    before = _snapshot_tree(env.media_root)
    dec_empty = phone_transfer.list_decisions(port=port, media_root=env.media_root)
    rules_empty = phone_transfer.list_rules(port=port, media_root=env.media_root)
    assert dec_empty["ok"] and dec_empty["batches"] == []
    assert rules_empty["ok"] and rules_empty["rules"] == []
    assert _snapshot_tree(env.media_root) == before

    # Empty send (partCount=0, itemCount=0).
    empty_pack = copy.deepcopy(contract["agentOperations"]["sendPhotoBatch"]["cliStdin"]["empty"])
    receipt_empty = port.send_photo_batch(empty_pack)
    assert receipt_empty["revision"] == 1 and receipt_empty["state"] == "ready"

    # Auth denied / expired / scope_denied across operations.
    for err_code in ("unauthenticated", "expired", "scope_denied"):
        for op_key, call_fn in (
            ("decisions", lambda: port.list_photo_decisions()),
            ("rules", lambda: port.list_photo_rules()),
            ("withdraw", lambda: port.withdraw_photo_batch(empty_pack["batchId"])),
        ):
            env.update_desk_state(lambda st, k=op_key, c=err_code: st["faults"].__setitem__(k, [{"code": c}]))
            with pytest.raises(DeskDenied) as exc:
                call_fn()
            assert exc.value.code == err_code

    # Version conflict (desk_photo_stale carries currentRevision).
    env.update_desk_state(lambda st: st["faults"].__setitem__("send", [
        {"code": "desk_photo_stale", "extraErr": {"currentRevision": 3}}
    ]))
    with pytest.raises(DeskChanged) as exc_stale:
        port.send_photo_batch(empty_pack)
    assert exc_stale.value.code == "desk_photo_stale"
    assert exc_stale.value.current_version == 3

    # Confirmed / running / idempotency_conflict / digest mismatch / image gone.
    for code in ("desk_photo_confirmed", "idempotency_conflict", "desk_photo_digest_mismatch", "desk_photo_image_gone"):
        env.update_desk_state(lambda st, c=code: st["faults"].__setitem__("send", [{"code": c}]))
        with pytest.raises(DeskRefused) as exc_ref:
            port.send_photo_batch(empty_pack)
        assert exc_ref.value.code == code

    env.update_desk_state(lambda st: st["faults"].__setitem__("withdraw", [{"code": "desk_photo_running"}]))
    with pytest.raises(DeskRefused) as exc_run:
        port.withdraw_photo_batch(empty_pack["batchId"])
    assert exc_run.value.code == "desk_photo_running"

    # Storage full -> DeskAway retry later.
    env.update_desk_state(lambda st: st["faults"].__setitem__("send", [{"code": "desk_photo_storage_full", "retry": "later"}]))
    with pytest.raises(DeskAway) as exc_full:
        port.send_photo_batch(empty_pack)
    assert exc_full.value.code == "desk_photo_storage_full"

    # Unreadable rule text error must never echo rule text.
    secret_rule = "绝密用户判法Sentinel77"
    env.update_desk_state(lambda st: st["rulesByAccount"].__setitem__(
        f"{ACCOUNT_A['tenant_id']}:{ACCOUNT_A['user_id']}",
        [{"ruleId": _canon_hex32("rule:bad"), "text": f"{secret_rule} /Users/secret", "createdAt": "2026-12-28T19:00:00Z"}],
    ))
    with pytest.raises(DeskUnreadable) as exc_rule:
        port.list_photo_rules()
    assert secret_rule not in str(exc_rule.value)
    assert secret_rule not in traceback.format_exc()

    # Logs must carry zero privacy sentinels.
    _assert_no_privacy_leak(caplog.text, extra_forbidden=(secret_rule,))


def test_excluded_album_same_trip_completes_without_writing_excluded(tmp_path: Path) -> None:
    """Same trip containing an excluded-album photo completes cleanly; the excluded photo
    is never packed, never written to either album, never counted, and never deleted.
    """
    env = _ReplayEnv(tmp_path, account=ACCOUNT_A, name="seam_excl")
    acct_key = f"{ACCOUNT_A['tenant_id']}:{ACCOUNT_A['user_id']}"
    lid_ok = _make_local_id("SEAM", 1)
    lid_excl = _make_local_id("SEAM", 2)
    env.add_asset(local_id=lid_ok, creation_date="2026-12-28T10:00:00Z", preview_bytes=_make_encoded_preview(tag_rgb=(50, 120, 180)))
    env.add_asset(
        local_id=lid_excl,
        creation_date="2026-12-28T10:05:00Z",
        preview_bytes=_make_encoded_preview(tag_rgb=(90, 90, 90)),
        albums=[SECRET_ALBUM_NAME],
        in_excluded=True,
    )
    assert photos_triage.scan_library(
        since="2026-12-28T00:00:00Z",
        until="2026-12-28T23:59:59Z",
        batch_id="p07-seam-excl",
        exclude_albums=[SECRET_ALBUM_NAME],
        media_root=env.media_root,
        launcher=env.launcher,
        free_bytes_fn=lambda _: 50 * GIB,
        now_fn=env.clock,
    )["ok"]
    pack_res = phone_pack.build_pack("p07-seam-excl", media_root=env.media_root, now_fn=env.clock)
    assert pack_res["ok"] and pack_res["omitted"]["excludedAlbum"] == 1
    assert pack_res["counts"]["total"] == 1

    send_res = phone_transfer.send_pack(pack_res, port=env.make_port(), media_root=env.media_root, now_fn=env.clock)
    assert send_res["ok"]
    iid_ok = json.loads(Path(pack_res["mappingFile"]).read_text(encoding="utf-8"))["itemByLocalId"][lid_ok]
    dec_id = _canon_hex32("seam_excl:dec:1")
    env.enqueue_decision(
        account_key=acct_key,
        batch_id=send_res["batchId"],
        decision_id=dec_id,
        revision=1,
        items=[{"itemId": iid_ok, "tier": "good", "reason": None, "reviewed": "viewed", "toEdit": False}],
    )
    sync_res = env.sync_once()
    assert sync_res["ok"] is True, sync_res
    assert sync_res["completedCount"] == 1
    assert sync_res["batches"][0]["status"] == "done"

    write_albums = env.read_helper_state()["write_albums"]
    assert write_albums.get("特别好") == [lid_ok]
    assert lid_excl not in write_albums.get("特别好", [])
    assert lid_excl not in write_albums.get("建议删", [])

    apply_doc = json.loads((env.media_root / ".desk-state" / "photos-triage" / "p07-seam-excl" / "apply-result.json").read_text(encoding="utf-8"))
    assert apply_doc["omitted_count"] == 1
    assert apply_doc["added_count"] == 1
    assert apply_doc["kept_count"] == 0
    apply_blob = json.dumps(apply_doc, ensure_ascii=False)
    assert lid_excl not in apply_blob
    assert SECRET_ALBUM_NAME not in apply_blob

    receipt_doc = json.loads(
        (env.media_root / ".desk-state" / "phone-sync" / "decisions" / f"{send_res['batchId']}-{dec_id}.json").read_text(encoding="utf-8")
    )
    assert receipt_doc["omittedCount"] == 1
    _assert_no_privacy_leak(env.read_desk_state()["results"][dec_id], local_ids=[lid_ok, lid_excl])


def test_unit_b_folder_source_full_replay_end_to_end(tmp_path: Path) -> None:
    """Full Unit B replay: folder scan -> fake agy4 view -> apply_opinions -> pack -> send -> sync (no album/originals)."""
    from intake import photos_folder

    env = _ReplayEnv(tmp_path, account=ACCOUNT_A, name="folder_e2e")
    acct_key = f"{ACCOUNT_A['tenant_id']}:{ACCOUNT_A['user_id']}"
    tag_specs = [
        {"name": "standout", "tagRgb": [10, 190, 190], "tier": "特别好", "score": 94, "reason": "构图光线都很棒", "eyes": "没有人", "action": "A", "sure": True},
        {"name": "ordinary", "tagRgb": [95, 135, 75], "tier": "可能有用", "score": 70, "reason": "普通记录照", "eyes": "没有人", "action": "A", "sure": True},
    ]
    env.set_agy_tags(tag_specs)

    src_folder = tmp_path / "私密文件夹原片"
    src_folder.mkdir()
    img1 = src_folder / "01_standout.jpg"
    img2 = src_folder / "02_ordinary.jpg"
    img1.write_bytes(_make_encoded_preview(tag_rgb=(10, 190, 190), with_exif_secret=True, with_p3_profile=True))
    img2.write_bytes(_make_encoded_preview(tag_rgb=(95, 135, 75), variant=2))
    # Identical duplicate file -> judged once.
    (src_folder / "01_standout_dup.jpg").write_bytes(img1.read_bytes())
    # Screenshot -> excluded from viewing & pack.
    (src_folder / "Screenshot_ignore.jpg").write_bytes(_make_encoded_preview(tag_rgb=(120, 120, 120), variant=3))

    scan = photos_folder.scan_photo_folder(
        src_folder,
        title="北京秋游",
        media_root=env.media_root,
        free_bytes_fn=lambda _: 50 * GIB,
        now_fn=env.clock,
        batch_id="p07-folder-e2e",
    )
    assert scan["ok"] is True, scan
    assert scan["total_count"] == 3  # 2 unique normal + 1 screenshot

    view_res = photos_viewing.view_batch(
        "p07-folder-e2e",
        media_root=env.media_root,
        cli_command=[sys.executable, str(env.agy_wrapper)],
        rules_port=env.make_port(),
        real_home=env.fake_home,
        temp_root=env.viewing_tmp,
        rng=random.Random(20261230),
    )
    assert view_res["ok"] is True, view_res
    assert env.read_agy_log()[0]["jpgCount"] == 2 + 3  # 2 unique non-screenshots + 3 canaries

    applied = photos_triage.apply_opinions("p07-folder-e2e", media_root=env.media_root)
    assert applied["ok"] is True, applied

    pack_res = phone_pack.build_pack("p07-folder-e2e", media_root=env.media_root, now_fn=env.clock)
    assert pack_res["ok"] is True, pack_res
    assert pack_res["pack"]["title"] == "北京秋游"
    assert pack_res["pack"]["sourceKind"] == "local_folder"
    assert pack_res["counts"]["total"] == 2
    pack_blob = json.dumps({k: v for k, v in pack_res["pack"].items() if k != "items"}, ensure_ascii=False)
    assert "私密文件夹原片" not in pack_blob and str(src_folder) not in pack_blob

    send_res = phone_transfer.send_pack(pack_res, port=env.make_port(), media_root=env.media_root, now_fn=env.clock)
    assert send_res["ok"] is True, send_res

    dec_id = _canon_hex32("folder_e2e:dec:1")
    env.enqueue_decision(
        account_key=acct_key,
        batch_id=send_res["batchId"],
        decision_id=dec_id,
        revision=1,
        items=[
            {"itemId": it["itemId"], "tier": "good" if idx == 0 else "cut", "reason": "人改判", "reviewed": "viewed", "toEdit": idx == 0}
            for idx, it in enumerate(pack_res["pack"]["items"])
        ],
    )
    sync_res = env.sync_once()
    assert sync_res["ok"] is True, sync_res
    assert sync_res["completedCount"] == 1
    out = sync_res["batches"][0]
    assert out["status"] == "done"
    assert out["stages"]["decisionsRecorded"] is True
    assert out["stages"]["albumsApplied"] is False
    assert out["result"]["albumGood"] is None
    assert out["result"]["albumCut"] is None
    assert out["result"]["cutExpectedCount"] is None
    assert out["result"]["originals"] == []
    assert env.read_helper_state()["calls"] == []
    assert not (env.originals_state_dir / "queue.json").exists()
    assert "私密文件夹原片" not in json.dumps(env.read_desk_state()["results"][dec_id], ensure_ascii=False)

    # Repeat sync when the same decision is redelivered is strictly idempotent.
    env.enqueue_decision(
        account_key=acct_key,
        batch_id=send_res["batchId"],
        decision_id=dec_id,
        revision=1,
        items=[
            {"itemId": it["itemId"], "tier": "good" if idx == 0 else "cut", "reason": "人改判", "reviewed": "viewed", "toEdit": idx == 0}
            for idx, it in enumerate(pack_res["pack"]["items"])
        ],
    )
    sync_repeat = env.sync_once()
    assert sync_repeat["ok"] is True and sync_repeat["skippedAlreadyDoneCount"] == 1


if __name__ == "__main__":
    if "--write-fixture" in sys.argv[1:]:
        with tempfile.TemporaryDirectory(prefix="p07_replay_") as td:
            document = build_replay_document(Path(td))
        REPLAY_FIXTURE_PATH.parent.mkdir(parents=True, exist_ok=True)
        REPLAY_FIXTURE_PATH.write_text(_format_replay_json(document), encoding="utf-8")
        print(f"Wrote {REPLAY_FIXTURE_PATH} ({REPLAY_FIXTURE_PATH.stat().st_size} bytes)")
        raise SystemExit(0)
    raise SystemExit("Usage: python tests/test_phone_replay.py --write-fixture")

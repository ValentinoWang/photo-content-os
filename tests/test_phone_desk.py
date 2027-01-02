#!/usr/bin/env python3
"""Tests for P11: direct intake imports, phone_desk run/sync/status, crash resume, and BE-11 errors."""
from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from PIL import Image, ImageDraw

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_ROOT = REPO_ROOT / "scripts"
for _p in (str(REPO_ROOT), str(SCRIPTS_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from intake import (
    phone_desk,
    phone_pack,
    phone_port,
    phone_sync,
    phone_transfer,
    photos_album_pull,
    photos_triage,
    photos_viewing,
)
from studio.script_sheet.desk_port import DeskAway, DeskDenied, DeskUnreadable

_FORBIDDEN_OUTPUT_RE = re.compile(
    r"(?:/Users/|/Volumes/|/tmp/|triage-[A-Za-z0-9._-]+|trip-[A-Za-z0-9._-]+|\b[0-9a-f]{32}\b|traceback|file\s+\")",
    re.IGNORECASE,
)


def _assert_clean_sentence(msg: str, *, excluded_albums: tuple[str, ...] = ()) -> None:
    assert isinstance(msg, str) and msg.strip()
    assert "\n" not in msg
    assert not _FORBIDDEN_OUTPUT_RE.search(msg), f"leaked internal token in: {msg!r}"
    for album in excluded_albums:
        assert album not in msg, f"leaked album name {album!r} in: {msg!r}"


def _make_sharp_jpeg(seed: int = 1, size: tuple[int, int] = (960, 720)) -> bytes:
    img = Image.new("RGB", size, (40 + seed * 13 % 180, 90 + seed * 29 % 140, 150 + seed * 17 % 90))
    draw = ImageDraw.Draw(img)
    for x in range(0, size[0], 48):
        draw.line([(x, 0), (x, size[1])], fill=(250, 250, 250), width=2)
    for y in range(0, size[1], 48):
        x0 = 40 if (y // 48) % 2 else 20
        draw.rectangle([x0, y, x0 + 140, y + 24], fill=(15, 25, 35))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def _make_fake_home(tmp_path: Path) -> Path:
    home = tmp_path / "fake-home"
    acct4 = home / ".agy-account4" / ".gemini" / "antigravity-cli"
    acct4.mkdir(parents=True, mode=0o700)
    return home


def _write_fake_agy(path: Path, *, mode_file: Path, log_file: Path) -> Path:
    script = f"""#!{sys.executable}
import csv, json, os, sys
from pathlib import Path
from PIL import Image

mode = Path({str(mode_file)!r}).read_text(encoding="utf-8").strip() if Path({str(mode_file)!r}).exists() else "ok"
log_path = Path({str(log_file)!r})
calls = json.loads(log_path.read_text(encoding="utf-8")) if log_path.exists() else []
calls.append({{"mode": mode, "argv": sys.argv[1:]}})
log_path.write_text(json.dumps(calls, ensure_ascii=False), encoding="utf-8")

if mode == "not_logged_in":
    sys.stderr.write("Authentication required: not logged in\\n")
    sys.exit(1)
if mode == "quota_exhausted":
    sys.stderr.write("429 resource_exhausted quota limit reached\\n")
    sys.exit(1)
if mode == "timeout":
    sys.stderr.write("print-timeout deadline exceeded\\n")
    sys.exit(1)
if mode == "invalid_json":
    Path("结果.json").write_text("{{not-json", encoding="utf-8")
    sys.exit(0)
if mode == "crash_after_call":
    os.kill(os.getpid(), 9)

def describe_canary(img_path: Path) -> str:
    img = Image.open(img_path).convert("RGB")
    cx, cy = img.size[0] // 2, img.size[1] // 2
    r, g, b = img.getpixel((cx, cy))
    colors = [
        ("红", (220, 38, 38)),
        ("蓝", (30, 90, 230)),
        ("绿", (28, 165, 65)),
        ("黄", (240, 205, 20)),
        ("紫", (148, 52, 202)),
    ]
    cname = min(colors, key=lambda item: sum((a - b_) ** 2 for a, b_ in zip((r, g, b), item[1])))[0]
    w, h = img.size
    fg = []
    for y in range(0, h, 4):
        for x in range(0, w, 4):
            pr, pg, pb = img.getpixel((x, y))
            if (pr - 245) ** 2 + (pg - 245) ** 2 + (pb - 245) ** 2 > 1200:
                fg.append((x, y))
    if not fg:
        return cname + "圆形"
    xs = [p[0] for p in fg]
    ys = [p[1] for p in fg]
    bw = max(xs) - min(xs)
    bh = max(ys) - min(ys)
    ratio = len(fg) * 16.0 / max(1, bw * bh)
    if ratio > 0.90:
        shape = "方形"
    elif ratio > 0.65:
        shape = "圆形"
    elif ratio > 0.43:
        shape = "三角"
    else:
        shape = "星"
    return cname + shape

with Path("清单.csv").open("r", encoding="utf-8") as fh:
    rows = list(csv.DictReader(fh))

if rows and "组号" in rows[0]:
    out = []
    for idx, row in enumerate(rows):
        n = row["编号"]
        g = int(row["组号"])
        out.append({{"n": n, "g": g, "eyes": "都睁眼", "action": "A", "act": "站着", "sure": True}})
    Path("结果.json").write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    sys.exit(0)

out = []
for idx, row in enumerate(rows):
    n = row["编号"]
    img_path = Path("图") / f"{{n}}.jpg"
    if mode == "canary_failed":
        seen = "错的假图"
    elif row.get("类型") == "照片" and img_path.exists():
        im = Image.open(img_path).convert("RGB")
        # Canary images have a clean near-white background in all four corners.
        corners = [im.getpixel((2, 2)), im.getpixel((im.size[0]-3, 2)), im.getpixel((2, im.size[1]-3)), im.getpixel((im.size[0]-3, im.size[1]-3))]
        if all(sum(abs(c - 245) for c in px) < 25 for px in corners):
            seen = describe_canary(img_path)
        else:
            seen = "旅行风景"
    else:
        seen = "旅行风景"
    tier = "特别好" if idx == 0 else "可能有用"
    out.append({{"n": n, "flaw": "无", "picture": "山路穿过树林", "seen": seen, "tier": tier, "score": 88 if tier == "特别好" else 60, "reason": "画面清楚", "uncertain": False}})
Path("结果.json").write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
"""
    path.write_text(script, encoding="utf-8")
    path.chmod(0o755)
    return path


def _make_fake_scan_launcher(assets: list[dict[str, Any]], *, calls_log: list[dict[str, Any]], auth: str = "authorized"):
    def _launcher(app_path: Path, helper_args: list[str], result_path: Path, timeout: int | None = None) -> int:
        call_entry: dict[str, Any] = {"args": list(helper_args)}
        calls_log.append(call_entry)
        mode = helper_args[helper_args.index("--mode") + 1]
        if mode == "preview":
            dest = Path(helper_args[helper_args.index("--dest") + 1])
            limit = int(helper_args[helper_args.index("--limit") + 1]) if "--limit" in helper_args else 200
            since_dt = photos_triage._parse_datetime(helper_args[helper_args.index("--since") + 1]) if "--since" in helper_args else None
            until_dt = photos_triage._parse_datetime(helper_args[helper_args.index("--until") + 1]) if "--until" in helper_args else None
            excluded_albums: set[str] = set()
            if "--exclude-albums-file" in helper_args:
                ex_file = Path(helper_args[helper_args.index("--exclude-albums-file") + 1])
                excluded_albums = set(json.loads(ex_file.read_text(encoding="utf-8")).get("albums") or [])
            excluded_ids: set[str] = set()
            if "--exclude-ids-file" in helper_args:
                ex_id_file = Path(helper_args[helper_args.index("--exclude-ids-file") + 1])
                call_entry["excludeIdsFile"] = ex_id_file
                call_entry["excludeIdsFileMode"] = ex_id_file.stat().st_mode & 0o777
                excluded_ids = set(json.loads(ex_id_file.read_text(encoding="utf-8")).get("ids") or [])
                call_entry["excludeIds"] = set(excluded_ids)
            if auth != "authorized":
                result_path.write_text(
                    json.dumps({"ok": False, "authorization": auth, "code": f"auth_{auth}", "items": []}),
                    encoding="utf-8",
                )
                return 0
            items = []
            excluded_count = 0
            already_seen_count = 0
            has_more_unseen = False
            exported_ids: list[str] = []
            for idx, asset in enumerate(assets, start=1):
                c_dt = photos_triage._parse_datetime(asset.get("creationDate"))
                if c_dt is not None:
                    if (since_dt is not None and c_dt < since_dt) or (until_dt is not None and c_dt > until_dt):
                        continue
                albums = list(asset.get("albums") or [])
                if asset.get("albumsReadable", True) and (set(albums) & excluded_albums):
                    excluded_count += 1
                    continue
                if asset["localIdentifier"] in excluded_ids:
                    already_seen_count += 1
                    continue
                if len(items) >= limit:
                    has_more_unseen = True
                    break
                fname = f"preview_{idx:04d}.jpg"
                jpg = _make_sharp_jpeg(idx)
                (dest / fname).write_bytes(jpg)
                exported_ids.append(asset["localIdentifier"])
                items.append({
                    "localIdentifier": asset["localIdentifier"],
                    "creationDate": asset["creationDate"],
                    "modificationDate": asset["modificationDate"],
                    "mediaType": asset.get("mediaType", "image"),
                    "isLivePhoto": bool(asset.get("isLivePhoto", False)),
                    "isScreenshot": bool(asset.get("isScreenshot", False)),
                    "albumsReadable": bool(asset.get("albumsReadable", True)),
                    "albums": albums if asset.get("albumsReadable", True) else None,
                    "pixelWidth": 4032,
                    "pixelHeight": 3024,
                    "previewWidth": 960,
                    "previewHeight": 720,
                    "ok": True,
                    "code": "ok",
                    "previewFilename": fname,
                })
            call_entry["exportedIds"] = exported_ids
            result_path.write_text(
                json.dumps({
                    "ok": True,
                    "authorization": "authorized",
                    "excluded_count": excluded_count,
                    "already_seen_count": already_seen_count,
                    "truncated": has_more_unseen,
                    "items": items,
                }),
                encoding="utf-8",
            )
            return 0
        if mode == "album-add":
            album = helper_args[helper_args.index("--album") + 1]
            ids_file = Path(helper_args[helper_args.index("--ids-file") + 1])
            entries = json.loads(ids_file.read_text(encoding="utf-8")).get("assets") or []
            ids = [e["localIdentifier"] for e in entries]
            result_path.write_text(
                json.dumps({
                    "ok": True,
                    "authorization": "authorized",
                    "album": album,
                    "added_count": len(ids),
                    "skipped_existing_count": 0,
                    "skipped_modified_count": 0,
                    "not_found_count": 0,
                    "total_count": len(ids),
                    "member_ids": ids,
                }),
                encoding="utf-8",
            )
            return 0
        return 1

    return _launcher


class _FakeDeskPort:
    def __init__(self, *, account_key: str = "t1:u1") -> None:
        self.tenant_id, self.user_id = account_key.split(":", 1)
        self.account_key = account_key
        self.sent_calls: list[dict[str, Any]] = []
        self.sent_batches: dict[str, dict[str, Any]] = {}
        self.decisions: list[dict[str, Any]] = []
        self.reports: list[dict[str, Any]] = []
        self.error_on_version: Exception | None = None
        self.error_on_whoami: Exception | None = None
        self.error_on_login: Exception | None = None
        self.error_on_send: Exception | None = None
        self.error_on_decisions: Exception | None = None
        self.login_response: dict[str, Any] | None = None
        self.login_calls: list[dict[str, Any]] = []

    def ensure_photos_supported(self, *, timeout: float | None = None) -> None:
        if self.error_on_version is not None:
            raise self.error_on_version

    def login_studio(self, *, agent_dir: str | Path, name: str | None = "制作台", timeout: float | None = None) -> dict[str, Any]:
        self.login_calls.append({"agent_dir": str(agent_dir), "name": name})
        if self.error_on_login is not None:
            raise self.error_on_login
        assert self.login_response is not None
        return dict(self.login_response)

    def whoami(self, *, timeout: float | None = None) -> dict[str, Any]:
        if self.error_on_whoami is not None:
            raise self.error_on_whoami
        return {
            "accountKey": self.account_key,
            "tenantId": self.tenant_id,
            "userId": self.user_id,
            "grantId": "grant-1",
            "deviceName": "测试电脑",
        }

    def send_photo_batch(self, payload: dict[str, Any], *, expected_digest: str | None = None, timeout: float | None = None) -> dict[str, Any]:
        if self.error_on_send is not None:
            raise self.error_on_send
        self.sent_calls.append({"batchId": payload["batchId"], "itemCount": len(payload["items"])})
        self.sent_batches[payload["batchId"]] = payload
        return {"batchId": payload["batchId"], "revision": 1, "state": "ready"}

    def list_photo_decisions(self, *, timeout: float | None = None) -> list[dict[str, Any]]:
        if self.error_on_decisions is not None:
            raise self.error_on_decisions
        return list(self.decisions)

    def list_photo_rules(self, *, timeout: float | None = None) -> list[dict[str, str]]:
        return []

    def report_photo_result(self, payload: dict[str, Any], *, timeout: float | None = None) -> dict[str, Any]:
        self.reports.append(dict(payload))
        return {"ok": True}

    def withdraw_photo_batch(self, batch_id: str, *, timeout: float | None = None) -> dict[str, Any]:
        return {"ok": True}


def test_all_intake_phone_and_photos_scripts_run_without_pythonpath(tmp_path: Path) -> None:
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env["PYTHONPATH"] = ""
    targets = sorted((REPO_ROOT / "scripts" / "intake").glob("phone_*.py")) + sorted(
        (REPO_ROOT / "scripts" / "intake").glob("photos_*.py")
    )
    assert len(targets) >= 9
    for script in targets:
        src = script.read_text(encoding="utf-8")
        if 'if __name__ == "__main__":' in src:
            cmd = [sys.executable, str(script), "--help"]
        else:
            cmd = [
                sys.executable,
                "-c",
                f"import runpy; runpy.run_path({str(script)!r}, run_name='probe_import')",
            ]
        proc = subprocess.run(cmd, cwd=str(tmp_path), env=env, capture_output=True, text=True, timeout=20)
        assert proc.returncode == 0, f"{script.name} failed (rc={proc.returncode}): {proc.stderr[-300:]}"


def test_run_resume_after_every_step_has_single_view_and_single_send(tmp_path: Path) -> None:
    tz = timezone(timedelta(hours=8))
    t1_base = datetime(2026, 12, 24, 10, 0, 0, tzinfo=tz)
    t2_base = datetime(2026, 12, 28, 10, 0, 0, tzinfo=tz)
    # 60 + 25 items stay as 2 separate trips after P14 trip merging, preserving multi-trip resume coverage.
    # 30s spacing stays well inside one raw trip while keeping items outside the 10s burst similarity window.
    assets = [
        {"localIdentifier": f"TRIP1-{i:02d}", "creationDate": (t1_base + timedelta(seconds=i * 30)).isoformat(), "modificationDate": (t1_base + timedelta(seconds=i * 30)).isoformat(), "albums": ["日常"]}
        for i in range(60)
    ] + [
        {"localIdentifier": f"TRIP2-{i:02d}", "creationDate": (t2_base + timedelta(seconds=i * 30)).isoformat(), "modificationDate": (t2_base + timedelta(seconds=i * 30)).isoformat(), "albums": ["日常"]}
        for i in range(25)
    ]
    fixed_now = datetime(2026, 12, 29, 12, 0, 0, tzinfo=timezone(timedelta(hours=8)))
    fake_home = _make_fake_home(tmp_path)

    for crash_after in ("scanned", "viewed_unrecorded", "viewed", "opinions_applied", "packed", "sent_one_unrecorded"):
        sub = tmp_path / f"case-{crash_after}"
        media_root = sub / "media"
        media_root.mkdir(parents=True)
        mode_file = sub / "agy-mode.txt"
        mode_file.write_text("ok", encoding="utf-8")
        log_file = sub / "agy-log.json"
        fake_agy = _write_fake_agy(sub / "fake_agy.py", mode_file=mode_file, log_file=log_file)
        scan_calls: list[dict[str, Any]] = []
        launcher = _make_fake_scan_launcher(assets, calls_log=scan_calls)
        port = _FakeDeskPort()

        real_save = phone_desk._save_state
        real_send = phone_transfer.send_pack
        real_view = photos_viewing.view_batch
        view_calls = {"n": 0}
        send_calls = {"n": 0}

        def _counting_view(*args: Any, **kwargs: Any) -> dict[str, Any]:
            view_calls["n"] += 1
            res = real_view(*args, **kwargs)
            if crash_after == "viewed_unrecorded":
                raise RuntimeError("simulated kill right after viewing wrote opinions.json")
            return res

        def _counting_send(*args: Any, **kwargs: Any) -> dict[str, Any]:
            send_calls["n"] += 1
            res = real_send(*args, **kwargs)
            if crash_after == "sent_one_unrecorded" and send_calls["n"] == 1:
                raise RuntimeError("simulated kill right after first trip sent before state saved")
            return res

        def _crashing_save(mr: Path, vi: Any, state: Any) -> None:
            real_save(mr, vi, state)
            cur = state.get("currentRun")
            if isinstance(cur, dict) and cur.get("stage") == crash_after:
                raise RuntimeError(f"simulated kill at {crash_after}")

        with (
            patch.object(phone_desk, "_save_state", side_effect=_crashing_save),
            patch.object(photos_viewing, "view_batch", side_effect=_counting_view),
            patch.object(phone_transfer, "send_pack", side_effect=_counting_send),
        ):
            with pytest.raises(RuntimeError, match="simulated kill"):
                phone_desk.run_once(
                    media_root=media_root,
                    port=port,
                    scan_launcher=launcher,
                    view_cli_command=[sys.executable, str(fake_agy)],
                    view_real_home=fake_home,
                    view_temp_root=sub / "view-tmp",
                    free_bytes_fn=lambda _: 50 * 1024**3,
                    now_fn=lambda: fixed_now,
                )

        # Resume without mocks crashing.
        with (
            patch.object(photos_viewing, "view_batch", side_effect=lambda *a, **kw: (view_calls.__setitem__("n", view_calls["n"] + 1) or real_view(*a, **kw))),
            patch.object(phone_transfer, "send_pack", side_effect=lambda *a, **kw: (send_calls.__setitem__("n", send_calls["n"] + 1) or real_send(*a, **kw))),
        ):
            res = phone_desk.run_once(
                media_root=media_root,
                port=port,
                scan_launcher=launcher,
                view_cli_command=[sys.executable, str(fake_agy)],
                view_real_home=fake_home,
                view_temp_root=sub / "view-tmp",
                free_bytes_fn=lambda _: 50 * 1024**3,
                now_fn=lambda: fixed_now,
            )

        assert res["ok"] is True, f"{crash_after}: {res}"
        assert res["sentTrips"] == 2
        _assert_clean_sentence(res["message"])
        assert len(scan_calls) == 1, f"{crash_after}: duplicate scan"
        assert view_calls["n"] == 1, f"{crash_after}: duplicate view"
        assert send_calls["n"] == 2, f"{crash_after}: duplicate send"
        assert len(port.sent_calls) == 2, f"{crash_after}: server got duplicate send"
        total_items = sum(len(b["items"]) for b in port.sent_batches.values())
        assert total_items == 85


def test_viewing_failures_stop_before_send_and_resume_at_view(tmp_path: Path) -> None:
    assets = [
        {"localIdentifier": "VF-1", "creationDate": "2026-12-28T10:00:00+08:00", "modificationDate": "2026-12-28T10:00:00+08:00", "albums": ["日常"]},
    ]
    fixed_now = datetime(2026, 12, 29, 12, 0, 0, tzinfo=timezone(timedelta(hours=8)))
    fake_home = _make_fake_home(tmp_path)
    seen_messages: dict[str, str] = {}

    for mode in ("not_logged_in", "quota_exhausted", "timeout", "canary_failed", "invalid_json"):
        sub = tmp_path / f"vf-{mode}"
        media_root = sub / "media"
        media_root.mkdir(parents=True)
        mode_file = sub / "agy-mode.txt"
        mode_file.write_text(mode, encoding="utf-8")
        log_file = sub / "agy-log.json"
        fake_agy = _write_fake_agy(sub / "fake_agy.py", mode_file=mode_file, log_file=log_file)
        scan_calls: list[dict[str, Any]] = []
        launcher = _make_fake_scan_launcher(assets, calls_log=scan_calls)
        port = _FakeDeskPort()

        res = phone_desk.run_once(
            media_root=media_root,
            port=port,
            scan_launcher=launcher,
            view_cli_command=[sys.executable, str(fake_agy)],
            view_real_home=fake_home,
            view_temp_root=sub / "view-tmp",
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: fixed_now,
        )
        assert res["ok"] is False
        assert res["step"] == "view"
        assert len(port.sent_calls) == 0
        _assert_clean_sentence(res["message"])
        seen_messages[mode] = res["message"]

        # Switch fake agy to ok and resume -> does NOT re-scan, finishes send.
        mode_file.write_text("ok", encoding="utf-8")
        res2 = phone_desk.run_once(
            media_root=media_root,
            port=port,
            scan_launcher=launcher,
            view_cli_command=[sys.executable, str(fake_agy)],
            view_real_home=fake_home,
            view_temp_root=sub / "view-tmp",
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: fixed_now,
        )
        assert res2["ok"] is True, res2
        assert len(scan_calls) == 1
        assert len(port.sent_calls) == 1

    # BE-11: distinct failure causes must produce distinct messages.
    assert len(set(seen_messages.values())) == 5, seen_messages


def test_settings_exclude_albums_overlap_dedup_dry_run_and_no_new_photos(tmp_path: Path) -> None:
    media_root = tmp_path / "media"
    media_root.mkdir()
    desk_dir = media_root / ".desk-state" / "phone-desk"
    desk_dir.mkdir(parents=True, mode=0o700)
    secret_album = "私密家庭相册"
    fake_home = _make_fake_home(tmp_path)
    mode_file = tmp_path / "mode.txt"
    mode_file.write_text("ok", encoding="utf-8")
    fake_agy = _write_fake_agy(tmp_path / "fake_agy.py", mode_file=mode_file, log_file=tmp_path / "agy.json")
    port = _FakeDeskPort()

    # Corrupt settings.json must stop (BE-11), never treated as empty.
    settings_path = desk_dir / "settings.json"
    settings_path.write_text("{corrupt", encoding="utf-8")
    bad = phone_desk.run_once(media_root=media_root, port=port, free_bytes_fn=lambda _: 50 * 1024**3)
    assert bad["ok"] is False and bad["code"] == "settings_unreadable"
    _assert_clean_sentence(bad["message"], excluded_albums=(secret_album,))

    # Symlink settings.json must also stop.
    outside = tmp_path / "outside.json"
    outside.write_text('{"excludeAlbums": []}', encoding="utf-8")
    settings_path.unlink()
    settings_path.symlink_to(outside)
    bad_sym = phone_desk.run_once(media_root=media_root, port=port, free_bytes_fn=lambda _: 50 * 1024**3)
    assert bad_sym["ok"] is False and bad_sym["code"] == "settings_unreadable"
    settings_path.unlink()

    # Valid settings with excludeAlbums.
    settings_path.write_text(json.dumps({"excludeAlbums": [secret_album]}, ensure_ascii=False), encoding="utf-8")

    # Run 1 (dry-run) -> packs, does not send, does not advance lastSuccessUntil.
    t1 = datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone(timedelta(hours=8)))
    assets_r1 = [
        {"localIdentifier": "IMG-1", "creationDate": "2026-12-19T10:00:00+08:00", "modificationDate": "2026-12-19T10:00:00+08:00", "albums": ["日常"]},
        {"localIdentifier": "IMG-SECRET", "creationDate": "2026-12-19T11:00:00+08:00", "modificationDate": "2026-12-19T11:00:00+08:00", "albums": [secret_album]},
    ]
    calls_r1: list[dict[str, Any]] = []
    dry = phone_desk.run_once(
        media_root=media_root,
        dry_run=True,
        port=port,
        scan_launcher=_make_fake_scan_launcher(assets_r1, calls_log=calls_r1),
        view_cli_command=[sys.executable, str(fake_agy)],
        view_real_home=fake_home,
        view_temp_root=tmp_path / "vt",
        free_bytes_fn=lambda _: 50 * 1024**3,
        now_fn=lambda: t1,
    )
    assert dry["ok"] is True and dry["code"] == "dry_run_done"
    assert len(port.sent_calls) == 0
    _assert_clean_sentence(dry["message"], excluded_albums=(secret_album,))
    since_arg = calls_r1[0]["args"][calls_r1[0]["args"].index("--since") + 1]
    assert since_arg == (t1 - timedelta(days=7)).isoformat()

    # Follow-up real run resumes from packed and sends without re-scanning.
    sent_r1 = phone_desk.run_once(
        media_root=media_root,
        port=port,
        scan_launcher=_make_fake_scan_launcher(assets_r1, calls_log=calls_r1),
        view_cli_command=[sys.executable, str(fake_agy)],
        view_real_home=fake_home,
        view_temp_root=tmp_path / "vt",
        free_bytes_fn=lambda _: 50 * 1024**3,
        now_fn=lambda: t1,
    )
    assert sent_r1["ok"] is True and sent_r1["sentTrips"] == 1
    assert len(calls_r1) == 1
    assert len(port.sent_calls) == 1
    assert len(next(iter(port.sent_batches.values()))["items"]) == 1  # secret album excluded
    _assert_clean_sentence(sent_r1["message"], excluded_albums=(secret_album,))

    # Run 2 (no --since, --now to bypass 7-day hold-back): uses 30d lookback clamped to firstSince, skips IMG-1, sends IMG-2.
    t2 = datetime(2026, 12, 25, 12, 0, 0, tzinfo=timezone(timedelta(hours=8)))
    assets_r2 = [
        {"localIdentifier": "IMG-1", "creationDate": "2026-12-19T10:00:00+08:00", "modificationDate": "2026-12-19T10:00:00+08:00", "albums": ["日常"]},
        {"localIdentifier": "IMG-2", "creationDate": "2026-12-24T10:00:00+08:00", "modificationDate": "2026-12-24T10:00:00+08:00", "albums": ["日常"]},
    ]
    calls_r2: list[dict[str, Any]] = []
    res_r2 = phone_desk.run_once(
        now=True,
        media_root=media_root,
        port=port,
        scan_launcher=_make_fake_scan_launcher(assets_r2, calls_log=calls_r2),
        view_cli_command=[sys.executable, str(fake_agy)],
        view_real_home=fake_home,
        view_temp_root=tmp_path / "vt",
        free_bytes_fn=lambda _: 50 * 1024**3,
        now_fn=lambda: t2,
    )
    assert res_r2["ok"] is True and res_r2["sentTrips"] == 1
    since_r2 = calls_r2[0]["args"][calls_r2[0]["args"].index("--since") + 1]
    # 30-day lookback clamped to firstSince (t1 - 7 days).
    assert since_r2 == (t1 - timedelta(days=7)).isoformat()
    assert sum(len(b["items"]) for b in port.sent_batches.values()) == 2  # IMG-1 once, IMG-2 once

    # Run 3: only already-sent IMG-2 returned -> counts as success, says 没有新照片.
    t3 = datetime(2026, 12, 26, 12, 0, 0, tzinfo=timezone(timedelta(hours=8)))
    res_r3 = phone_desk.run_once(
        media_root=media_root,
        port=port,
        scan_launcher=_make_fake_scan_launcher([assets_r2[1]], calls_log=[]),
        view_cli_command=[sys.executable, str(fake_agy)],
        view_real_home=fake_home,
        view_temp_root=tmp_path / "vt",
        free_bytes_fn=lambda _: 50 * 1024**3,
        now_fn=lambda: t3,
    )
    assert res_r3["ok"] is True and res_r3["code"] == "no_new_photos"
    assert res_r3["message"] == "没有新照片。"


def test_single_run_lock_and_distinct_errors_and_status_be11(tmp_path: Path) -> None:
    media_root = tmp_path / "media"
    media_root.mkdir()

    # 1) Read-only status on empty dir does NOT create .desk-state.
    st_empty = phone_desk.status(media_root=media_root)
    assert st_empty["ok"] is True
    assert st_empty["paired"] is False
    assert st_empty["waitingExecuteTrips"] is None
    assert "没配对" in st_empty["message"]
    _assert_clean_sentence(st_empty["message"])
    assert not (media_root / ".desk-state").exists()

    # 2) Distinct messages: disk disconnected, photos auth denied, desk unpaired/timeout/unreadable.
    missing_disk = tmp_path / "no-such-disk"
    d_err = phone_desk.run_once(media_root=missing_disk)
    unpaired_port = _FakeDeskPort()
    unpaired_port.error_on_decisions = DeskDenied("not paired", code="unauthenticated")
    st_unpaired = phone_desk.status(media_root=media_root, port=unpaired_port)
    timeout_port = _FakeDeskPort()
    timeout_port.error_on_decisions = DeskAway("timeout", code="timeout")
    st_timeout = phone_desk.status(media_root=media_root, port=timeout_port)
    unreadable_port = _FakeDeskPort()
    unreadable_port.error_on_decisions = DeskUnreadable("bad json", code="response_unreadable")
    st_unreadable = phone_desk.status(media_root=media_root, port=unreadable_port)
    a_err = phone_desk.run_once(
        media_root=media_root,
        port=_FakeDeskPort(),
        scan_launcher=_make_fake_scan_launcher([], calls_log=[], auth="denied"),
        free_bytes_fn=lambda _: 50 * 1024**3,
    )

    assert d_err["code"] == "disk_disconnected" and "外接盘" in d_err["message"]
    assert a_err["code"] == "auth_denied" and "权限" in a_err["message"]
    assert st_unpaired["deskErrorCode"] == "unauthenticated" and st_unpaired["waitingExecuteTrips"] is None and "phone_desk.py connect" in st_unpaired["message"] and "配对" not in st_unpaired["message"]
    assert st_timeout["deskErrorCode"] == "timeout" and st_timeout["waitingExecuteTrips"] is None and "超时" in st_timeout["message"]
    assert st_unreadable["deskErrorCode"] == "response_unreadable" and st_unreadable["waitingExecuteTrips"] is None and "读不懂" in st_unreadable["message"]
    assert len({d_err["message"], a_err["message"], st_unpaired["message"], st_timeout["message"], st_unreadable["message"]}) == 5

    # 3) Single-run lock blocks both run_once and sync.
    desk_root = media_root / ".desk-state" / "phone-desk"
    desk_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with photos_album_pull.acquire_file_lock(desk_root / ".desk.lock") as acquired:
        assert acquired is True
        r_busy = phone_desk.run_once(media_root=media_root, free_bytes_fn=lambda _: 50 * 1024**3)
        s_busy = phone_desk.sync(media_root=media_root, port=_FakeDeskPort())
    assert r_busy["ok"] is False and r_busy["code"] == "busy"
    assert s_busy["ok"] is False and s_busy["code"] == "busy"

    # 4) Corrupt state.json stops status instead of faking empty.
    (desk_root / "state.json").write_text("{bad", encoding="utf-8")
    st_bad = phone_desk.status(media_root=media_root)
    assert st_bad["ok"] is False and st_bad["code"] == "state_unreadable"


def test_cli_end_to_end_run_status_sync_via_subprocess(tmp_path: Path) -> None:
    media_root = tmp_path / "media"
    media_root.mkdir()
    fake_site = tmp_path / "fake_site"
    fake_site.mkdir()
    fake_bin = tmp_path / "fake_bin"
    fake_bin.mkdir()
    fake_home = _make_fake_home(tmp_path)
    desk_db = tmp_path / "desk-db.json"
    mode_file = tmp_path / "agy-mode.txt"
    mode_file.write_text("ok", encoding="utf-8")
    agy_log = tmp_path / "agy-log.json"

    _write_fake_agy(fake_bin / "agy", mode_file=mode_file, log_file=agy_log)

    # Fake mediapilot.cli subprocess speaking DeskPort JSON envelope.
    mp_dir = fake_site / "mediapilot"
    mp_dir.mkdir()
    (mp_dir / "__init__.py").write_text("", encoding="utf-8")
    (mp_dir / "cli.py").write_text(
        f"""
import json, sys
from pathlib import Path

db_path = Path({str(desk_db)!r})
db = json.loads(db_path.read_text(encoding="utf-8")) if db_path.exists() else {{"batches": {{}}, "decisions": [], "reports": [], "send_count": 0}}
args = [a for a in sys.argv[1:] if a not in ("--json", "--input", "-")]
raw_in = sys.stdin.read().strip() if not sys.stdin.isatty() else ""
payload = json.loads(raw_in) if raw_in else None

def ok(val):
    print(json.dumps({{"ok": True, "data": val, "next": [], "waiting": None, "cost": None}}, ensure_ascii=False))
    sys.exit(0)

if args == ["--version"]:
    print(json.dumps({{"name": "mediapilot", "version": "0.6.0", "capabilities": ["footage_text_v1", "desk_photos_v1"]}}, ensure_ascii=False))
    sys.exit(0)
if args == ["whoami"]:
    ok({{
        "tenant_id": "t_plain",
        "user_id": "u_plain",
        "grant_id": "g_plain",
        "device_name": "普通连接",
        "expires_at": "2027-12-29T00:00:00+00:00",
        "scopes": ["photos:read"],
    }})
if args == ["whoami", "--studio"]:
    ok({{
        "tenant_id": "t1",
        "user_id": "u1",
        "grant_id": "g1",
        "device_name": "测试电脑",
        "expires_at": "2027-12-29T00:00:00+00:00",
        "scopes": ["photos:read", "photos:write"],
    }})
if args == ["photos", "rules"]:
    ok({{"rules": []}})
if args == ["photos", "send"]:
    bid = payload["batchId"]
    db["batches"][bid] = payload
    db["send_count"] = db.get("send_count", 0) + 1
    db_path.write_text(json.dumps(db, ensure_ascii=False), encoding="utf-8")
    ok({{"batchId": bid, "revision": 1, "state": "ready"}})
if args == ["photos", "decisions"]:
    ok({{"batches": db.get("decisions", [])}})
if args == ["photos", "result"]:
    db["reports"].append(payload)
    if payload.get("status") == "done":
        db["decisions"] = [d for d in db.get("decisions", []) if d["batchId"] != payload["batchId"]]
    db_path.write_text(json.dumps(db, ensure_ascii=False), encoding="utf-8")
    ok({{"ok": True}})
print(json.dumps({{"ok": False, "error": {{"code": "unsupported", "say": "unknown"}}}}))
sys.exit(2)
""",
        encoding="utf-8",
    )

    # sitecustomize injects only the fake PhotoKit helper launcher (no production test hooks).
    (fake_site / "sitecustomize.py").write_text(
        f"""
import io, json, sys
from pathlib import Path
from PIL import Image, ImageDraw

repo_root = {str(REPO_ROOT)!r}
scripts_root = {str(SCRIPTS_ROOT)!r}
for p in (repo_root, scripts_root):
    if p not in sys.path:
        sys.path.insert(0, p)

from intake import photos_album_pull

def _sharp_jpeg():
    img = Image.new("RGB", (960, 720), (80, 120, 160))
    d = ImageDraw.Draw(img)
    for x in range(0, 960, 48):
        d.line([(x, 0), (x, 720)], fill=(250, 250, 250), width=2)
    b = io.BytesIO()
    img.save(b, format="JPEG", quality=90)
    return b.getvalue()

def _fake_invoke_helper(helper_args, *, result_path, build_root=None, launcher=None, timeout=None):
    mode = helper_args[helper_args.index("--mode") + 1]
    if mode == "preview":
        dest = Path(helper_args[helper_args.index("--dest") + 1])
        fname = "preview_0001.jpg"
        (dest / fname).write_bytes(_sharp_jpeg())
        return {{
            "ok": True,
            "authorization": "authorized",
            "excluded_count": 0,
            "already_seen_count": 0,
            "truncated": False,
            "items": [{{
                "localIdentifier": "CLI-ITEM-1",
                "creationDate": "2026-12-28T10:00:00+08:00",
                "modificationDate": "2026-12-28T10:00:00+08:00",
                "mediaType": "image",
                "isLivePhoto": False,
                "isScreenshot": False,
                "albumsReadable": True,
                "albums": ["日常"],
                "pixelWidth": 4032,
                "pixelHeight": 3024,
                "previewWidth": 960,
                "previewHeight": 720,
                "ok": True,
                "code": "ok",
                "previewFilename": fname,
            }}],
        }}
    if mode == "album-add":
        album = helper_args[helper_args.index("--album") + 1]
        ids_file = Path(helper_args[helper_args.index("--ids-file") + 1])
        entries = json.loads(ids_file.read_text(encoding="utf-8")).get("items") or []
        ids = [e["localIdentifier"] for e in entries]
        return {{
            "ok": True,
            "authorization": "authorized",
            "album": album,
            "added_count": len(ids),
            "skipped_existing_count": 0,
            "skipped_modified_count": 0,
            "not_found_count": 0,
            "added_ids": ids,
            "skipped_existing_ids": [],
            "skipped_modified_ids": [],
            "not_found_ids": [],
            "album_total_count": len(ids),
            "readback_verified": True,
            "total_count": len(ids),
            "member_ids": ids,
        }}
    return {{"ok": False, "code": "invalid_argument"}}

photos_album_pull.invoke_helper = _fake_invoke_helper
""",
        encoding="utf-8",
    )

    env = dict(os.environ)
    env["PYTHONPATH"] = f"{fake_site}:{REPO_ROOT}:{SCRIPTS_ROOT}"
    env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"
    env["AGY_REAL_HOME"] = str(fake_home)
    script = str(REPO_ROOT / "scripts" / "intake" / "phone_desk.py")

    def _run_cli(*cli_args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, script, "--media-root", str(media_root), *cli_args],
            cwd=str(tmp_path),
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )

    # 1) CLI run
    p_run = _run_cli("run", "--since", "2026-12-27", "--floor-bytes", "0")
    assert p_run.returncode == 0, f"stdout={p_run.stdout} stderr={p_run.stderr}"
    run_line = p_run.stdout.strip()
    _assert_clean_sentence(run_line)

    # 2) Confirm batch in fake desk DB.
    db = json.loads(desk_db.read_text(encoding="utf-8"))
    assert db["send_count"] == 1
    bid, pack = next(iter(db["batches"].items()))
    db["decisions"] = [{
        "batchId": bid,
        "decisionId": "d" * 32,
        "revision": 1,
        "items": [
            {
                "itemId": it["itemId"],
                "tier": "good",
                "reason": "好看",
                "reviewed": "viewed",
                "toEdit": False,
            }
            for it in pack["items"]
        ],
    }]
    desk_db.write_text(json.dumps(db, ensure_ascii=False), encoding="utf-8")

    # 3) CLI status --json shows waitingExecuteTrips == 1, default status prints one clean sentence.
    p_st_json = _run_cli("status", "--json")
    assert p_st_json.returncode == 0, p_st_json.stderr
    st_data = json.loads(p_st_json.stdout)
    assert st_data["waitingExecuteTrips"] == 1
    assert st_data["waitingReviewTrips"] == 0
    _assert_clean_sentence(st_data["message"])

    # 4) CLI sync executes decision and reports done.
    p_sync = _run_cli("sync")
    assert p_sync.returncode == 0, f"stdout={p_sync.stdout} stderr={p_sync.stderr}"
    _assert_clean_sentence(p_sync.stdout.strip())

    # 5) Second CLI sync has nothing left; status shows 0/0.
    p_st_after = _run_cli("status", "--json")
    assert p_st_after.returncode == 0, p_st_after.stderr
    after_data = json.loads(p_st_after.stdout)
    assert after_data["waitingExecuteTrips"] == 0
    assert after_data["waitingReviewTrips"] == 0
    _assert_clean_sentence(after_data["message"])


def _make_paginated_scan_launcher(
    assets: list[dict[str, Any]],
    *,
    calls_log: list[dict[str, Any]],
    preview_size: tuple[int, int] = (160, 120),
):
    """Simulate PhotoKit helper: filter [since, until] (keep undated), sort oldest->newest, take [:limit]."""
    sample_jpg = _make_sharp_jpeg(7, size=preview_size)

    def _parse_dt(raw: Any) -> datetime | None:
        return photos_triage._parse_datetime(raw)

    def _launcher(app_path: Path, helper_args: list[str], result_path: Path, timeout: int | None = None) -> int:
        mode = helper_args[helper_args.index("--mode") + 1]
        if mode != "preview":
            return 1
        since_s = helper_args[helper_args.index("--since") + 1]
        until_s = helper_args[helper_args.index("--until") + 1]
        limit = int(helper_args[helper_args.index("--limit") + 1])
        dest = Path(helper_args[helper_args.index("--dest") + 1])
        excluded_ids: set[str] = set()
        ex_id_path: Path | None = None
        ex_id_mode: int | None = None
        if "--exclude-ids-file" in helper_args:
            ex_id_path = Path(helper_args[helper_args.index("--exclude-ids-file") + 1])
            ex_id_mode = ex_id_path.stat().st_mode & 0o777
            excluded_ids = set(json.loads(ex_id_path.read_text(encoding="utf-8")).get("ids") or [])
        since_dt = _parse_dt(since_s)
        until_dt = _parse_dt(until_s)
        call_entry: dict[str, Any] = {
            "since": since_s,
            "until": until_s,
            "limit": limit,
            "excludeIds": set(excluded_ids),
            "excludeIdsFile": ex_id_path,
            "excludeIdsFileMode": ex_id_mode,
        }
        calls_log.append(call_entry)

        selected: list[dict[str, Any]] = []
        already_seen_count = 0
        has_more_unseen = False
        for asset in assets:
            dt = _parse_dt(asset.get("creationDate"))
            if dt is not None:
                if (since_dt is not None and dt < since_dt) or (until_dt is not None and dt > until_dt):
                    continue
            if asset["localIdentifier"] in excluded_ids:
                already_seen_count += 1
                continue
            if len(selected) >= limit:
                has_more_unseen = True
                break
            selected.append(asset)
        call_entry["exportedIds"] = [a["localIdentifier"] for a in selected]
        items = []
        for idx, asset in enumerate(selected, start=1):
            fname = f"preview_{idx:04d}.jpg"
            (dest / fname).write_bytes(sample_jpg)
            items.append({
                "localIdentifier": asset["localIdentifier"],
                "creationDate": asset.get("creationDate"),
                "modificationDate": asset.get("modificationDate"),
                "mediaType": asset.get("mediaType", "image"),
                "isLivePhoto": bool(asset.get("isLivePhoto", False)),
                "isScreenshot": bool(asset.get("isScreenshot", False)),
                "albumsReadable": True,
                "albums": list(asset.get("albums") or []),
                "pixelWidth": 4032,
                "pixelHeight": 3024,
                "previewWidth": preview_size[0],
                "previewHeight": preview_size[1],
                "ok": True,
                "code": "ok",
                "previewFilename": fname,
            })
        result_path.write_text(
            json.dumps({
                "ok": True,
                "authorization": "authorized",
                "excluded_count": 0,
                "already_seen_count": already_seen_count,
                "truncated": has_more_unseen,
                "items": items,
            }),
            encoding="utf-8",
        )
        return 0

    return _launcher


def _fast_fake_view_batch(batch_id: str, *, media_root: Path | str | None = None, **kwargs: Any) -> dict[str, Any]:
    root = Path(media_root) if media_root is not None else Path(".")
    batch_dir = root / ".desk-state" / "photos-triage" / batch_id
    batch = json.loads((batch_dir / "batch.json").read_text(encoding="utf-8"))
    opinions = {
        it["localIdentifier"]: {"tier": "可能有用", "score": 65, "reason": "清晰", "uncertain": False}
        for it in batch["items"]
        if it.get("modelAllowed") is True
    }
    viewing_dir = batch_dir / "viewing"
    viewing_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    (viewing_dir / "opinions.json").write_text(json.dumps(opinions, ensure_ascii=False), encoding="utf-8")
    (viewing_dir / "id-map.json").write_text(
        json.dumps({"account": 4, "modelName": "gemini-helium-high", "main": {}, "similarity": {}}),
        encoding="utf-8",
    )
    return {"ok": True, "code": "ok", "account": 4, "model_name": "gemini-helium-high", "opinions": opinions}


def _build_dated_assets(day_counts: list[tuple[int, int]], *, prefix: str = "P") -> list[dict[str, Any]]:
    tz = timezone(timedelta(hours=8))
    assets: list[dict[str, Any]] = []
    seq = 1
    for day, count in day_counts:
        base = datetime(2026, 12, day, 10, 0, 0, tzinfo=tz)
        for i in range(count):
            ts = (base + timedelta(seconds=i * 5)).isoformat()
            assets.append({
                "localIdentifier": f"{prefix}-D{day}-{i+1:03d}-{seq:04d}",
                "creationDate": ts,
                "modificationDate": ts,
                "albums": ["日常"],
            })
            seq += 1
    return assets


def _sent_local_ids_from_port(media_root: Path, port: _FakeDeskPort) -> list[str]:
    ids: list[str] = []
    by_batch = media_root / ".desk-state" / "phone-packs" / "by-batch"
    for call in port.sent_calls:
        bid = call["batchId"]
        mapping = json.loads((by_batch / f"{bid}.json").read_text(encoding="utf-8"))
        for item in port.sent_batches[bid]["items"]:
            ids.append(mapping["itemsByItemId"][item["itemId"]]["localIdentifier"])
    return ids


def test_pagination_500_across_6_days_no_split_no_loss(tmp_path: Path) -> None:
    media_root = tmp_path / "media"
    media_root.mkdir()
    assets = _build_dated_assets([(23, 83), (24, 83), (25, 84), (26, 83), (27, 84), (28, 83)], prefix="W")
    assert len(assets) == 500
    calls: list[dict[str, Any]] = []
    port = _FakeDeskPort()
    now_dt = datetime(2026, 12, 29, 12, 0, 0, tzinfo=timezone(timedelta(hours=8)))

    with patch.object(photos_viewing, "view_batch", side_effect=_fast_fake_view_batch):
        res = phone_desk.run_once(
            limit=200,
            media_root=media_root,
            port=port,
            scan_launcher=_make_paginated_scan_launcher(assets, calls_log=calls),
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: now_dt,
        )

    assert res["ok"] is True and res["code"] == "ok" and res["morePending"] is False
    assert len(calls) == 3
    sent_ids = _sent_local_ids_from_port(media_root, port)
    assert len(sent_ids) == 500
    assert set(sent_ids) == {a["localIdentifier"] for a in assets}
    # 6 days -> exactly 6 intact packs, zero split trips.
    assert sorted(call["itemCount"] for call in port.sent_calls) == [83, 83, 83, 83, 84, 84]
    state = json.loads((media_root / ".desk-state" / "phone-desk" / "state.json").read_text(encoding="utf-8"))
    assert state["lastSuccessUntil"] == now_dt.isoformat()
    assert state["resumeSince"] is None
    # Verify batch.json carries truncated and last_creation_date.
    triage_root = media_root / ".desk-state" / "photos-triage"
    batches = [json.loads((p / "batch.json").read_text(encoding="utf-8")) for p in triage_root.iterdir() if p.is_dir()]
    assert any(b["truncated"] is True and b["last_creation_date"] is not None for b in batches)
    assert any(b["truncated"] is False for b in batches)


def test_pagination_same_day_450_no_loss_no_dup_no_overlap_loop(tmp_path: Path) -> None:
    media_root = tmp_path / "media"
    media_root.mkdir()
    tz = timezone(timedelta(hours=8))
    base = datetime(2026, 12, 28, 10, 0, 0, tzinfo=tz)
    assets: list[dict[str, Any]] = []
    # Include same-second clusters (2 photos per second across 225 seconds = 450).
    for i in range(450):
        ts = (base + timedelta(seconds=i // 2)).isoformat()
        assets.append({
            "localIdentifier": f"SD-{i+1:04d}",
            "creationDate": ts,
            "modificationDate": ts,
            "albums": ["日常"],
        })
    calls: list[dict[str, Any]] = []
    port = _FakeDeskPort()
    now_dt = datetime(2026, 12, 29, 12, 0, 0, tzinfo=timezone(timedelta(hours=8)))

    with patch.object(photos_viewing, "view_batch", side_effect=_fast_fake_view_batch):
        res = phone_desk.run_once(
            limit=200,
            media_root=media_root,
            port=port,
            scan_launcher=_make_paginated_scan_launcher(assets, calls_log=calls),
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: now_dt,
        )

    assert res["ok"] is True and res["code"] == "ok" and res["morePending"] is False
    assert res["roundsRun"] == 3
    # Round 2 and 3 must advance strictly without subtracting 1 day.
    assert photos_triage._parse_datetime(calls[1]["since"]) > photos_triage._parse_datetime(calls[0]["since"])
    assert photos_triage._parse_datetime(calls[2]["since"]) > photos_triage._parse_datetime(calls[1]["since"])
    assert photos_triage._parse_datetime(calls[1]["since"]).date() == base.date()
    sent_ids = _sent_local_ids_from_port(media_root, port)
    assert len(sent_ids) == 450
    assert set(sent_ids) == {a["localIdentifier"] for a in assets}


def test_pagination_exactly_200_and_mid_trip_cut(tmp_path: Path) -> None:
    now_dt = datetime(2026, 12, 29, 12, 0, 0, tzinfo=timezone(timedelta(hours=8)))

    # Case A: Exactly 200 photos across 3 trips (70, 70, 60).
    mr_a = tmp_path / "exact-multi"
    mr_a.mkdir()
    assets_a = _build_dated_assets([(26, 70), (27, 70), (28, 60)], prefix="EA")
    port_a = _FakeDeskPort()
    calls_a: list[dict[str, Any]] = []
    with patch.object(photos_viewing, "view_batch", side_effect=_fast_fake_view_batch):
        res_a = phone_desk.run_once(
            limit=200,
            media_root=mr_a,
            port=port_a,
            scan_launcher=_make_paginated_scan_launcher(assets_a, calls_log=calls_a),
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: now_dt,
        )
    assert res_a["ok"] is True and res_a["code"] == "ok" and res_a["morePending"] is False
    # Helper explicitly reports truncated=False when exactly 200 fit with none remaining.
    assert len(calls_a) == 1
    assert sorted(c["itemCount"] for c in port_a.sent_calls) == [60, 70, 70]
    assert set(_sent_local_ids_from_port(mr_a, port_a)) == {a["localIdentifier"] for a in assets_a}

    # Case B: Exactly 200 photos in 1 single trip.
    mr_b = tmp_path / "exact-single"
    mr_b.mkdir()
    assets_b = _build_dated_assets([(28, 200)], prefix="EB")
    port_b = _FakeDeskPort()
    calls_b: list[dict[str, Any]] = []
    with patch.object(photos_viewing, "view_batch", side_effect=_fast_fake_view_batch):
        res_b = phone_desk.run_once(
            limit=200,
            media_root=mr_b,
            port=port_b,
            scan_launcher=_make_paginated_scan_launcher(assets_b, calls_log=calls_b),
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: now_dt,
        )
    assert res_b["ok"] is True and res_b["code"] == "ok" and res_b["morePending"] is False
    assert res_b["message"] != "没有新照片。"
    assert len(calls_b) == 1
    sent_b = _sent_local_ids_from_port(mr_b, port_b)
    assert len(sent_b) == 200 and set(sent_b) == {a["localIdentifier"] for a in assets_b}

    # Case C: 200th photo sits right in the middle of trip 3 (80, 90, 60 -> 200 cuts trip 3 at 30/60).
    mr_c = tmp_path / "mid-trip"
    mr_c.mkdir()
    assets_c = _build_dated_assets([(26, 80), (27, 90), (28, 60)], prefix="MC")
    port_c = _FakeDeskPort()
    calls_c: list[dict[str, Any]] = []
    with patch.object(photos_viewing, "view_batch", side_effect=_fast_fake_view_batch):
        res_c = phone_desk.run_once(
            limit=200,
            media_root=mr_c,
            port=port_c,
            scan_launcher=_make_paginated_scan_launcher(assets_c, calls_log=calls_c),
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: now_dt,
        )
    assert res_c["ok"] is True and res_c["code"] == "ok" and res_c["morePending"] is False
    assert len(calls_c) == 2
    assert [c["itemCount"] for c in port_c.sent_calls] == [80, 90, 60]
    sent_c = _sent_local_ids_from_port(mr_c, port_c)
    assert len(sent_c) == 230 and set(sent_c) == {a["localIdentifier"] for a in assets_c}


def test_pagination_killed_mid_way_resumes_without_resending_prior_rounds(tmp_path: Path) -> None:
    media_root = tmp_path / "media"
    media_root.mkdir()
    assets = _build_dated_assets([(23, 83), (24, 83), (25, 84), (26, 83), (27, 84), (28, 83)], prefix="KR")
    calls: list[dict[str, Any]] = []
    port = _FakeDeskPort()
    now_dt = datetime(2026, 12, 29, 12, 0, 0, tzinfo=timezone(timedelta(hours=8)))

    real_save = phone_desk._save_state
    crashed = {"done": False}
    scanned_count = {"n": 0}

    def _crash_on_round2_scan(mr: Path, vi: Any, state: Any) -> None:
        real_save(mr, vi, state)
        cur = state.get("currentRun")
        if isinstance(cur, dict) and cur.get("stage") == "scanned":
            scanned_count["n"] += 1
            if scanned_count["n"] == 2 and not crashed["done"]:
                crashed["done"] = True
                raise RuntimeError("simulated kill at round 2 scanned")

    with (
        patch.object(phone_desk, "_save_state", side_effect=_crash_on_round2_scan),
        patch.object(photos_viewing, "view_batch", side_effect=_fast_fake_view_batch),
    ):
        with pytest.raises(RuntimeError, match="round 2"):
            phone_desk.run_once(
                limit=200,
                media_root=media_root,
                port=port,
                scan_launcher=_make_paginated_scan_launcher(assets, calls_log=calls),
                free_bytes_fn=lambda _: 50 * 1024**3,
                now_fn=lambda: now_dt,
            )

    assert len(port.sent_calls) == 2  # Round 1 sent T1 and T2.

    with patch.object(photos_viewing, "view_batch", side_effect=_fast_fake_view_batch):
        res = phone_desk.run_once(
            limit=200,
            media_root=media_root,
            port=port,
            scan_launcher=_make_paginated_scan_launcher(assets, calls_log=calls),
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: now_dt,
        )

    assert res["ok"] is True and res["code"] == "ok" and res["morePending"] is False
    assert len(calls) == 3  # Round 2 did NOT re-scan after resuming.
    sent_ids = _sent_local_ids_from_port(media_root, port)
    assert len(sent_ids) == 500
    assert set(sent_ids) == {a["localIdentifier"] for a in assets}
    assert sorted(c["itemCount"] for c in port.sent_calls) == [83, 83, 83, 83, 84, 84]


def test_pagination_six_round_cap_stall_and_undated_safety(tmp_path: Path) -> None:
    now_dt = datetime(2026, 12, 29, 12, 0, 0, tzinfo=timezone(timedelta(hours=8)))
    tz = timezone(timedelta(hours=8))

    # 1) 6-round cap: 150 photos on same day, limit=20 -> needs 8 rounds (> 6).
    mr_cap = tmp_path / "cap"
    mr_cap.mkdir()
    assets_cap = _build_dated_assets([(28, 150)], prefix="CAP")
    port_cap = _FakeDeskPort()
    calls_cap: list[dict[str, Any]] = []
    with patch.object(photos_viewing, "view_batch", side_effect=_fast_fake_view_batch):
        r1 = phone_desk.run_once(
            limit=20,
            media_root=mr_cap,
            port=port_cap,
            scan_launcher=_make_paginated_scan_launcher(assets_cap, calls_log=calls_cap),
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: now_dt,
        )
    assert r1["ok"] is True and r1["code"] == "more_pending" and r1["morePending"] is True
    assert r1["roundsRun"] == 6
    assert r1["message"] == "还有照片没看完，再跑一次接着来。"
    _assert_clean_sentence(r1["message"])
    st_mid = phone_desk.status(media_root=mr_cap, port=port_cap)
    assert st_mid["morePending"] is True and "还有照片没看完" in st_mid["message"]
    _assert_clean_sentence(st_mid["message"])

    with patch.object(photos_viewing, "view_batch", side_effect=_fast_fake_view_batch):
        r2 = phone_desk.run_once(
            limit=20,
            media_root=mr_cap,
            port=port_cap,
            scan_launcher=_make_paginated_scan_launcher(assets_cap, calls_log=calls_cap),
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: now_dt,
        )
    assert r2["ok"] is True and r2["code"] == "ok" and r2["morePending"] is False
    sent_cap = _sent_local_ids_from_port(mr_cap, port_cap)
    assert len(sent_cap) == 150 and set(sent_cap) == {a["localIdentifier"] for a in assets_cap}

    # 2) Progress stall: 6 photos all sharing the exact same timestamp as --since, limit=5.
    mr_stall = tmp_path / "stall"
    mr_stall.mkdir()
    same_ts = datetime(2026, 12, 28, 10, 0, 0, tzinfo=tz).isoformat()
    stall_assets = [
        {"localIdentifier": f"STALL-{i}", "creationDate": same_ts, "modificationDate": same_ts, "albums": ["日常"]}
        for i in range(6)
    ]
    port_stall = _FakeDeskPort()
    res_stall = phone_desk.run_once(
        since=same_ts,
        limit=5,
        media_root=mr_stall,
        port=port_stall,
        scan_launcher=_make_paginated_scan_launcher(stall_assets, calls_log=[]),
        free_bytes_fn=lambda _: 50 * 1024**3,
        now_fn=lambda: now_dt,
    )
    assert res_stall["ok"] is False and res_stall["code"] == "pagination_stalled"
    _assert_clean_sentence(res_stall["message"])

    # 3) Undated photos at beginning AND end of a truncated list never rewind cursor or get dropped.
    for pos in ("start", "end"):
        mr_u = tmp_path / f"undated-{pos}"
        mr_u.mkdir()
        dated = _build_dated_assets([(26, 4), (27, 4), (28, 4)], prefix=f"U{pos[0]}")
        undated = [
            {"localIdentifier": f"UND-{pos}-1", "creationDate": None, "modificationDate": None, "albums": ["日常"]},
            {"localIdentifier": f"UND-{pos}-2", "creationDate": None, "modificationDate": None, "albums": ["日常"]},
        ]
        ordered = (undated + dated) if pos == "start" else (dated + undated)
        port_u = _FakeDeskPort()
        calls_u: list[dict[str, Any]] = []
        with patch.object(photos_viewing, "view_batch", side_effect=_fast_fake_view_batch):
            res_u = phone_desk.run_once(
                limit=8,
                media_root=mr_u,
                port=port_u,
                scan_launcher=_make_paginated_scan_launcher(ordered, calls_log=calls_u),
                free_bytes_fn=lambda _: 50 * 1024**3,
                now_fn=lambda: now_dt,
            )
        assert res_u["ok"] is True and res_u["code"] == "ok", f"{pos}: {res_u}"
        sent_u = _sent_local_ids_from_port(mr_u, port_u)
        expected_u = {a["localIdentifier"] for a in ordered}
        assert len(sent_u) == len(expected_u), f"{pos}: dup/miss sent={len(sent_u)} expected={len(expected_u)}"
        assert set(sent_u) == expected_u

    # 4) All undated & truncated -> stops cleanly with pagination_stalled (no infinite loop).
    mr_all_u = tmp_path / "all-undated"
    mr_all_u.mkdir()
    all_u = [
        {"localIdentifier": f"AU-{i}", "creationDate": None, "modificationDate": None, "albums": ["日常"]}
        for i in range(6)
    ]
    res_au = phone_desk.run_once(
        limit=5,
        media_root=mr_all_u,
        port=_FakeDeskPort(),
        scan_launcher=_make_paginated_scan_launcher(all_u, calls_log=[]),
        free_bytes_fn=lambda _: 50 * 1024**3,
        now_fn=lambda: now_dt,
    )
    assert res_au["ok"] is False and res_au["code"] == "pagination_stalled"


def test_p12_desk_pass3_killed_stops_send_and_resumes_from_pass3(tmp_path: Path) -> None:
    """When Pass 3 is killed, phone_desk stops before send and resumes from Pass 3 without re-running Pass 1/2."""
    assets = [
        {"localIdentifier": "P12D-1", "creationDate": "2026-12-28T10:00:00+08:00", "modificationDate": "2026-12-28T10:00:00+08:00", "albums": ["日常"], "burstIdentifier": "BP12"},
        {"localIdentifier": "P12D-2", "creationDate": "2026-12-28T10:00:01+08:00", "modificationDate": "2026-12-28T10:00:01+08:00", "albums": ["日常"], "burstIdentifier": "BP12"},
    ]
    fixed_now = datetime(2026, 12, 29, 12, 0, 0, tzinfo=timezone(timedelta(hours=8)))
    fake_home = _make_fake_home(tmp_path)
    media_root = tmp_path / "media"
    media_root.mkdir()
    mode_file = tmp_path / "agy-mode.txt"
    mode_file.write_text("ok", encoding="utf-8")
    log_file = tmp_path / "agy-log.json"
    fake_agy = tmp_path / "fake_agy_p12.py"
    fake_agy.write_text(
        f"""#!/usr/bin/env python3
import csv, json, os, signal, sys
from pathlib import Path
from PIL import Image
log_p = Path({str(log_file)!r})
calls = json.loads(log_p.read_text(encoding="utf-8")) if log_p.exists() else []
with Path("清单.csv").open("r", encoding="utf-8") as fh:
    rows = list(csv.DictReader(fh))
is_sim = bool(rows and "组号" in rows[0])
kind = "sim" if is_sim else "main"
calls.append({{"kind": kind}})
log_p.write_text(json.dumps(calls), encoding="utf-8")
mode = Path({str(mode_file)!r}).read_text(encoding="utf-8").strip()
if mode == "kill_pass3" and is_sim and sum(1 for c in calls if c["kind"] == "sim") >= 2:
    os.kill(os.getpid(), signal.SIGTERM)
    sys.exit(143)
def _canary(img_path):
    im = Image.open(img_path).convert("RGB")
    cx, cy = im.size[0]//2, im.size[1]//2
    r, g, b = im.getpixel((cx, cy))
    colors = [("红",(220,38,38)),("蓝",(30,90,230)),("绿",(28,165,65)),("黄",(240,205,20)),("紫",(148,52,202))]
    cname = min(colors, key=lambda kv: sum((a-b_)**2 for a,b_ in zip((r,g,b), kv[1])))[0]
    fg = [(x,y) for y in range(0,im.height,4) for x in range(0,im.width,4) if sum(abs(c-245) for c in im.getpixel((x,y))) > 45]
    if not fg: return cname+"圆形"
    xs=[p[0] for p in fg]; ys=[p[1] for p in fg]
    br = len(fg)*16.0/max(1,(max(xs)-min(xs))*(max(ys)-min(ys)))
    shape = "方形" if br > 0.90 else ("圆形" if br > 0.65 else ("三角" if br > 0.43 else "星"))
    return cname+shape
def _face(img_path):
    im = Image.open(img_path).convert("RGB"); px = im.load()
    wp = sum(1 for y in range(160,260,4) for x in range(490,590,4) if sum(abs(c-245) for c in px[x,y]) > 45)
    we = sum(1 for y in range(248,282,2) for x in range(248,288,2) if px[x,y][0]>240 and px[x,y][1]>240 and px[x,y][2]>240)
    return ("都睁眼" if we > 25 else "有人闭眼"), ("B" if wp > 40 else "A")
out = []
best_assigned = False
for r in rows:
    n = r["编号"]; ip = Path("图") / f"{{n}}.jpg"
    im = Image.open(ip).convert("RGB")
    is_can = all(sum(abs(c-245) for c in im.getpixel(pt)) < 25 for pt in ((2,2),(im.width-3,2)))
    if not is_sim:
        if is_can:
            out.append({{"n": n, "flaw": "无", "picture": "山路穿过树林", "seen": _canary(ip), "tier": "可能有用", "score": 50, "reason": "假图", "uncertain": False}})
        else:
            tier = "可能有用" if best_assigned else "特别好"
            best_assigned = True
            out.append({{"n": n, "flaw": "无", "picture": "山路穿过树林", "seen": "风景", "tier": tier, "score": 90 if tier == "特别好" else 70, "reason": "清楚", "uncertain": False}})
    else:
        g = int(r["组号"])
        if is_can and im.size == (640, 640):
            eyes, act = _face(ip)
            out.append({{"n": n, "g": g, "eyes": eyes, "action": act, "act": "姿势", "sure": True}})
        else:
            out.append({{"n": n, "g": g, "eyes": "都睁眼", "action": "A", "act": "站着", "sure": True}})
Path("结果.json").write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
""",
        encoding="utf-8",
    )
    fake_agy.chmod(0o755)
    scan_calls: list[dict[str, Any]] = []
    launcher = _make_fake_scan_launcher(assets, calls_log=scan_calls)
    port = _FakeDeskPort()

    mode_file.write_text("kill_pass3", encoding="utf-8")
    res1 = phone_desk.run_once(
        media_root=media_root,
        port=port,
        scan_launcher=launcher,
        view_cli_command=[sys.executable, str(fake_agy)],
        view_real_home=fake_home,
        view_temp_root=tmp_path / "view-tmp",
        free_bytes_fn=lambda _: 50 * 1024**3,
        now_fn=lambda: fixed_now,
    )
    assert res1["ok"] is False
    assert res1["step"] == "view"
    assert len(port.sent_calls) == 0
    _assert_clean_sentence(res1["message"])
    calls1 = json.loads(log_file.read_text(encoding="utf-8"))
    assert [c["kind"] for c in calls1] == ["main", "sim", "main", "sim"]

    mode_file.write_text("ok", encoding="utf-8")
    res2 = phone_desk.run_once(
        media_root=media_root,
        port=port,
        scan_launcher=launcher,
        view_cli_command=[sys.executable, str(fake_agy)],
        view_real_home=fake_home,
        view_temp_root=tmp_path / "view-tmp",
        free_bytes_fn=lambda _: 50 * 1024**3,
        now_fn=lambda: fixed_now,
    )
    assert res2["ok"] is True, res2
    assert len(scan_calls) == 1
    assert len(port.sent_calls) == 1
    calls2 = json.loads(log_file.read_text(encoding="utf-8"))
    assert [c["kind"] for c in calls2] == ["main", "sim", "main", "sim", "sim"]
    assert sum(1 for c in calls2 if c["kind"] == "main") == 2


def test_p13_late_arriving_photos_first_since_clamp_and_no_reexport(tmp_path: Path) -> None:
    """Late-arriving photos shot 5 days ago appear on next run; sent photos aren't re-exported; pre-firstSince stay hidden."""
    media_root = tmp_path / "media"
    media_root.mkdir()
    tz = timezone(timedelta(hours=8))
    port = _FakeDeskPort()

    # Run 1 on Dec 20: firstSince = Dec 13 12:00 (t1 - 7d). One photo on Dec 19.
    t1 = datetime(2026, 12, 20, 12, 0, 0, tzinfo=tz)
    assets_r1 = [
        {"localIdentifier": "P13-SENT-1", "creationDate": "2026-12-19T10:00:00+08:00", "modificationDate": "2026-12-19T10:00:00+08:00", "albums": ["日常"]},
    ]
    calls_r1: list[dict[str, Any]] = []
    with patch.object(photos_viewing, "view_batch", side_effect=_fast_fake_view_batch):
        r1 = phone_desk.run_once(
            media_root=media_root,
            port=port,
            scan_launcher=_make_fake_scan_launcher(assets_r1, calls_log=calls_r1),
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: t1,
        )
    assert r1["ok"] is True and r1["sentTrips"] == 1
    state1 = json.loads((media_root / ".desk-state" / "phone-desk" / "state.json").read_text(encoding="utf-8"))
    assert state1["firstSince"] == (t1 - timedelta(days=7)).isoformat()
    assert calls_r1[0]["excludeIdsFileMode"] == 0o600
    assert not calls_r1[0]["excludeIdsFile"].exists()

    # Run 2 on Dec 25: 3 late-arriving photos shot 5 days before Run 1 (Dec 15, >= firstSince Dec 13),
    # 1 old photo before firstSince (Dec 10), and the already-sent P13-SENT-1.
    t2 = datetime(2026, 12, 25, 12, 0, 0, tzinfo=tz)
    assets_r2 = [
        {"localIdentifier": "P13-BEFORE-FIRST", "creationDate": "2026-12-10T10:00:00+08:00", "modificationDate": "2026-12-10T10:00:00+08:00", "albums": ["日常"]},
        {"localIdentifier": "P13-LATE-1", "creationDate": "2026-12-15T10:00:00+08:00", "modificationDate": "2026-12-15T10:00:00+08:00", "albums": ["日常"]},
        {"localIdentifier": "P13-LATE-2", "creationDate": "2026-12-15T10:01:00+08:00", "modificationDate": "2026-12-15T10:01:00+08:00", "albums": ["日常"]},
        {"localIdentifier": "P13-LATE-3", "creationDate": "2026-12-15T10:02:00+08:00", "modificationDate": "2026-12-15T10:02:00+08:00", "albums": ["日常"]},
        {"localIdentifier": "P13-SENT-1", "creationDate": "2026-12-19T10:00:00+08:00", "modificationDate": "2026-12-19T10:00:00+08:00", "albums": ["日常"]},
    ]
    calls_r2: list[dict[str, Any]] = []
    with patch.object(photos_viewing, "view_batch", side_effect=_fast_fake_view_batch):
        r2 = phone_desk.run_once(
            now=True,
            media_root=media_root,
            port=port,
            scan_launcher=_make_fake_scan_launcher(assets_r2, calls_log=calls_r2),
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: t2,
        )
    assert r2["ok"] is True and r2["sentTrips"] == 1
    assert calls_r2[0]["excludeIds"] == {"P13-SENT-1"}
    assert calls_r2[0]["excludeIdsFileMode"] == 0o600
    assert not calls_r2[0]["excludeIdsFile"].exists()
    assert calls_r2[0]["exportedIds"] == ["P13-LATE-1", "P13-LATE-2", "P13-LATE-3"]
    sent_ids = _sent_local_ids_from_port(media_root, port)
    assert sorted(sent_ids) == ["P13-LATE-1", "P13-LATE-2", "P13-LATE-3", "P13-SENT-1"]
    assert "P13-BEFORE-FIRST" not in sent_ids

    # Run 3 with explicit earlier --since moves firstSince earlier and surfaces P13-BEFORE-FIRST.
    t3 = datetime(2026, 12, 26, 12, 0, 0, tzinfo=tz)
    calls_r3: list[dict[str, Any]] = []
    with patch.object(photos_viewing, "view_batch", side_effect=_fast_fake_view_batch):
        r3 = phone_desk.run_once(
            since="2026-12-09T00:00:00+08:00",
            now=True,
            media_root=media_root,
            port=port,
            scan_launcher=_make_fake_scan_launcher(assets_r2, calls_log=calls_r3),
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: t3,
        )
    assert r3["ok"] is True and r3["sentTrips"] == 1
    state3 = json.loads((media_root / ".desk-state" / "phone-desk" / "state.json").read_text(encoding="utf-8"))
    assert state3["firstSince"] == "2026-12-09T00:00:00+08:00"
    assert calls_r3[0]["exportedIds"] == ["P13-BEFORE-FIRST"]

    # Run 4 with explicit later --since does NOT push firstSince forward.
    t4 = datetime(2026, 12, 27, 12, 0, 0, tzinfo=tz)
    with patch.object(photos_viewing, "view_batch", side_effect=_fast_fake_view_batch):
        r4 = phone_desk.run_once(
            since="2026-12-26T00:00:00+08:00",
            media_root=media_root,
            port=port,
            scan_launcher=_make_fake_scan_launcher(assets_r2, calls_log=[]),
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: t4,
        )
    assert r4["ok"] is True and r4["code"] == "no_new_photos"
    state4 = json.loads((media_root / ".desk-state" / "phone-desk" / "state.json").read_text(encoding="utf-8"))
    assert state4["firstSince"] == "2026-12-09T00:00:00+08:00"

    # Run 5 on 2027-02-10: lastSuccessUntil is t4 (2026-12-27), so t4 - 30d < firstSince (2026-12-09) -> still clamped.
    t5 = datetime(2027, 2, 10, 12, 0, 0, tzinfo=tz)
    calls_r5: list[dict[str, Any]] = []
    with patch.object(photos_viewing, "view_batch", side_effect=_fast_fake_view_batch):
        r5 = phone_desk.run_once(
            media_root=media_root,
            port=port,
            scan_launcher=_make_fake_scan_launcher(assets_r2, calls_log=calls_r5),
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: t5,
        )
    assert r5["ok"] is True and r5["code"] == "no_new_photos"
    since_r5 = calls_r5[0]["args"][calls_r5[0]["args"].index("--since") + 1]
    assert since_r5 == "2026-12-09T00:00:00+08:00"

    # Run 6 on 2027-02-12: now lastSuccessUntil is t5 (2027-02-10), so t5 - 30d > firstSince -> slides to 30-day lookback.
    t6 = datetime(2027, 2, 12, 12, 0, 0, tzinfo=tz)
    calls_r6: list[dict[str, Any]] = []
    with patch.object(photos_viewing, "view_batch", side_effect=_fast_fake_view_batch):
        r6 = phone_desk.run_once(
            media_root=media_root,
            port=port,
            scan_launcher=_make_fake_scan_launcher(assets_r2, calls_log=calls_r6),
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: t6,
        )
    assert r6["ok"] is True and r6["code"] == "no_new_photos"
    since_r6 = calls_r6[0]["args"][calls_r6[0]["args"].index("--since") + 1]
    assert since_r6 == (t5 - timedelta(days=30)).isoformat()


def test_p13_first_since_backfill_and_seen_not_sent_and_withdrawn(tmp_path: Path) -> None:
    """Backfill firstSince from earliest batch (or computed since); skip unreadable/skipped trips; keep withdrawn retryable."""
    tz = timezone(timedelta(hours=8))

    # A) Existing state without firstSince, NO existing batches -> uses computed 30d lookback.
    mr_no_batch = tmp_path / "no-batch"
    desk_dir_a = mr_no_batch / ".desk-state" / "phone-desk"
    desk_dir_a.mkdir(parents=True, mode=0o700)
    last_u = datetime(2026, 12, 20, 12, 0, 0, tzinfo=tz)
    (desk_dir_a / "state.json").write_text(
        json.dumps({
            "schemaVersion": 1,
            "lastSuccessUntil": last_u.isoformat(),
            "resumeSince": None,
            "resumeUntil": None,
            "currentRun": None,
        }),
        encoding="utf-8",
    )
    calls_a: list[dict[str, Any]] = []
    res_a = phone_desk.run_once(
        media_root=mr_no_batch,
        port=_FakeDeskPort(),
        scan_launcher=_make_fake_scan_launcher([], calls_log=calls_a),
        free_bytes_fn=lambda _: 50 * 1024**3,
        now_fn=lambda: datetime(2026, 12, 25, 12, 0, 0, tzinfo=tz),
    )
    assert res_a["ok"] is True
    expected_30d = (last_u - timedelta(days=30)).isoformat()
    assert calls_a[0]["args"][calls_a[0]["args"].index("--since") + 1] == expected_30d
    assert json.loads((desk_dir_a / "state.json").read_text(encoding="utf-8"))["firstSince"] == expected_30d

    # B) Existing state without firstSince WITH existing batch -> backfills from earliest batch since,
    #    AND includes unreadable-album / excluded-album / skipped-trip items in --exclude-ids-file.
    mr_bf = tmp_path / "backfill"
    desk_dir_b = mr_bf / ".desk-state" / "phone-desk"
    desk_dir_b.mkdir(parents=True, mode=0o700)
    (desk_dir_b / "settings.json").write_text(json.dumps({"excludeAlbums": ["隐私"]}), encoding="utf-8")
    (desk_dir_b / "state.json").write_text(
        json.dumps({
            "schemaVersion": 1,
            "lastSuccessUntil": last_u.isoformat(),
            "resumeSince": None,
            "resumeUntil": None,
            "currentRun": None,
        }),
        encoding="utf-8",
    )
    triage_b = mr_bf / ".desk-state" / "photos-triage" / "triage-20261210-000001-aaaa1111"
    triage_b.mkdir(parents=True, mode=0o700)
    earliest_iso = "2026-12-10T08:00:00+08:00"
    (triage_b / "batch.json").write_text(
        json.dumps({
            "schema_version": 1,
            "batch_id": "triage-20261210-000001-aaaa1111",
            "exclude_albums": ["隐私"],
            "since": earliest_iso,
            "until": last_u.isoformat(),
            "items": [
                {
                    "localIdentifier": "UNREADABLE-1",
                    "tripId": "trip-skip-1",
                    "modelAllowed": False,
                    "inExcludedAlbum": False,
                    "albumsReadable": False,
                    "albums": None,
                    "isScreenshot": False,
                },
                {
                    "localIdentifier": "EXCLUDED-1",
                    "tripId": "trip-skip-1",
                    "modelAllowed": False,
                    "inExcludedAlbum": True,
                    "albumsReadable": True,
                    "albums": ["隐私"],
                    "isScreenshot": False,
                },
                {
                    "localIdentifier": "WITHDRAWN-SHOT-1",
                    "tripId": "trip-wd-1",
                    "modelAllowed": False,
                    "inExcludedAlbum": False,
                    "albumsReadable": True,
                    "albums": ["日常"],
                    "isScreenshot": True,
                },
            ],
        }),
        encoding="utf-8",
    )
    # Mark WITHDRAWN-SHOT-1 as belonging to a withdrawn pack so it MUST remain retryable.
    wd_bid = "ab" * 16
    tx_dir = mr_bf / ".desk-state" / "phone-transfers" / "batches"
    tx_dir.mkdir(parents=True, mode=0o700)
    (tx_dir / f"{wd_bid}.json").write_text(
        json.dumps({
            "schemaVersion": 1,
            "batchId": wd_bid,
            "digest": "cd" * 32,
            "accountKey": "t1:u1",
            "state": "withdrawn",
            "triageBatchId": "triage-20261210-000001-aaaa1111",
            "tripId": "trip-wd-1",
            "itemCount": 1,
            "partCount": 1,
            "pending": None,
            "sentReceipt": None,
            "withdrawnReceipt": {"batchId": wd_bid, "withdrawnAt": "2026-12-21T00:00:00+08:00"},
            "resultReceipts": {},
        }),
        encoding="utf-8",
    )
    pk_dir = mr_bf / ".desk-state" / "phone-packs" / "by-batch"
    pk_dir.mkdir(parents=True, mode=0o700)
    (pk_dir / f"{wd_bid}.json").write_text(
        json.dumps({
            "schemaVersion": 1,
            "batchId": wd_bid,
            "digest": "cd" * 32,
            "triageBatchId": "triage-20261210-000001-aaaa1111",
            "tripId": "trip-wd-1",
            "itemsByItemId": {"11" * 16: {"localIdentifier": "WITHDRAWN-SHOT-1"}},
        }),
        encoding="utf-8",
    )

    calls_b: list[dict[str, Any]] = []
    res_b = phone_desk.run_once(
        media_root=mr_bf,
        port=_FakeDeskPort(),
        scan_launcher=_make_fake_scan_launcher([], calls_log=calls_b),
        free_bytes_fn=lambda _: 50 * 1024**3,
        now_fn=lambda: datetime(2026, 12, 25, 12, 0, 0, tzinfo=tz),
    )
    assert res_b["ok"] is True
    assert calls_b[0]["args"][calls_b[0]["args"].index("--since") + 1] == earliest_iso
    assert json.loads((desk_dir_b / "state.json").read_text(encoding="utf-8"))["firstSince"] == earliest_iso
    assert calls_b[0]["excludeIds"] == {"UNREADABLE-1", "EXCLUDED-1"}

    # C) Corrupt existing batch.json stops loudly (BE-11) instead of pretending nothing was seen.
    (triage_b / "batch.json").write_text("{corrupt", encoding="utf-8")
    res_corrupt = phone_desk.run_once(
        media_root=mr_bf,
        port=_FakeDeskPort(),
        scan_launcher=_make_fake_scan_launcher([], calls_log=[]),
        free_bytes_fn=lambda _: 50 * 1024**3,
        now_fn=lambda: datetime(2026, 12, 25, 12, 0, 0, tzinfo=tz),
    )
    assert res_corrupt["ok"] is False and res_corrupt["code"] == "batch_unreadable"
    _assert_clean_sentence(res_corrupt["message"])


def test_p13_500_seen_plus_2_new_in_one_round(tmp_path: Path) -> None:
    """500 already-seen photos + 2 new photos finish in exactly 1 round without re-exporting any of the 500."""
    media_root = tmp_path / "media"
    media_root.mkdir()
    tz = timezone(timedelta(hours=8))
    port = _FakeDeskPort()
    seen_500 = _build_dated_assets([(26, 250), (27, 250)], prefix="SEEN")
    assert len(seen_500) == 500
    t1 = datetime(2026, 12, 28, 12, 0, 0, tzinfo=tz)

    with patch.object(photos_viewing, "view_batch", side_effect=_fast_fake_view_batch):
        r1 = phone_desk.run_once(
            limit=200,
            media_root=media_root,
            port=port,
            scan_launcher=_make_paginated_scan_launcher(seen_500, calls_log=[]),
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: t1,
        )
    assert r1["ok"] is True and r1["morePending"] is False
    assert len(_sent_local_ids_from_port(media_root, port)) == 500

    # Add 2 brand-new photos shot 2 days earlier (inside 30d window and >= firstSince).
    new_2 = [
        {"localIdentifier": "NEW-001", "creationDate": "2026-12-26T09:00:00+08:00", "modificationDate": "2026-12-26T09:00:00+08:00", "albums": ["日常"]},
        {"localIdentifier": "NEW-002", "creationDate": "2026-12-26T09:05:00+08:00", "modificationDate": "2026-12-26T09:05:00+08:00", "albums": ["日常"]},
    ]
    all_assets = new_2 + seen_500
    calls_r2: list[dict[str, Any]] = []
    t2 = datetime(2026, 12, 29, 12, 0, 0, tzinfo=tz)
    with patch.object(photos_viewing, "view_batch", side_effect=_fast_fake_view_batch):
        r2 = phone_desk.run_once(
            limit=200,
            now=True,
            media_root=media_root,
            port=port,
            scan_launcher=_make_paginated_scan_launcher(all_assets, calls_log=calls_r2),
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: t2,
        )
    assert r2["ok"] is True and r2["roundsRun"] == 1 and r2["morePending"] is False
    assert len(calls_r2) == 1
    assert len(calls_r2[0]["excludeIds"]) == 500
    assert calls_r2[0]["excludeIdsFileMode"] == 0o600
    assert not calls_r2[0]["excludeIdsFile"].exists()
    assert calls_r2[0]["exportedIds"] == ["NEW-001", "NEW-002"]
    assert len(_sent_local_ids_from_port(media_root, port)) == 502


def test_p13_disk_full_mid_export_resumes_and_outdated_helper_errors(tmp_path: Path) -> None:
    """Mid-export no_space leaves progress untouched so next run grabs remaining photos; outdated helper stops loudly."""
    media_root = tmp_path / "media"
    media_root.mkdir()
    tz = timezone(timedelta(hours=8))
    port = _FakeDeskPort()
    t1 = datetime(2026, 12, 20, 12, 0, 0, tzinfo=tz)
    assets_r1 = [
        {"localIdentifier": "DF-1", "creationDate": "2026-12-19T10:00:00+08:00", "modificationDate": "2026-12-19T10:00:00+08:00", "albums": ["日常"]},
    ]
    with patch.object(photos_viewing, "view_batch", side_effect=_fast_fake_view_batch):
        r1 = phone_desk.run_once(
            media_root=media_root,
            port=port,
            scan_launcher=_make_fake_scan_launcher(assets_r1, calls_log=[]),
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: t1,
        )
    assert r1["ok"] is True

    t2 = datetime(2026, 12, 25, 12, 0, 0, tzinfo=tz)
    assets_r2 = [
        assets_r1[0],
        {"localIdentifier": "DF-2", "creationDate": "2026-12-22T10:00:00+08:00", "modificationDate": "2026-12-22T10:00:00+08:00", "albums": ["日常"]},
        {"localIdentifier": "DF-3", "creationDate": "2026-12-22T10:01:00+08:00", "modificationDate": "2026-12-22T10:01:00+08:00", "albums": ["日常"]},
        {"localIdentifier": "DF-4", "creationDate": "2026-12-22T10:02:00+08:00", "modificationDate": "2026-12-22T10:02:00+08:00", "albums": ["日常"]},
    ]

    def _nospace_mid_launcher(app_path: Path, helper_args: list[str], result_path: Path, timeout: int | None = None) -> int:
        result_path.write_text(json.dumps({
            "ok": False,
            "mode": "preview",
            "code": "no_space",
            "authorization": "authorized",
            "stopped_reason": "no_space",
            "truncated": True,
            "items": [
                {"localIdentifier": "DF-2", "ok": True, "code": "ok"},
                {"localIdentifier": "DF-3", "ok": False, "code": "no_space"},
            ],
        }), encoding="utf-8")
        return 1

    r_full = phone_desk.run_once(
        media_root=media_root,
        port=port,
        scan_launcher=_nospace_mid_launcher,
        free_bytes_fn=lambda _: 50 * 1024**3,
        now_fn=lambda: t2,
    )
    assert r_full["ok"] is False and r_full["code"] == "no_space"
    _assert_clean_sentence(r_full["message"])
    state_full = json.loads((media_root / ".desk-state" / "phone-desk" / "state.json").read_text(encoding="utf-8"))
    assert state_full["lastSuccessUntil"] == t1.isoformat()

    # Next run after freeing space picks up ALL 3 remaining photos (DF-2, DF-3, DF-4).
    t3 = datetime(2026, 12, 26, 12, 0, 0, tzinfo=tz)
    calls_r3: list[dict[str, Any]] = []
    with patch.object(photos_viewing, "view_batch", side_effect=_fast_fake_view_batch):
        r3 = phone_desk.run_once(
            now=True,
            media_root=media_root,
            port=port,
            scan_launcher=_make_fake_scan_launcher(assets_r2, calls_log=calls_r3),
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: t3,
        )
    assert r3["ok"] is True and r3["sentTrips"] == 1
    assert calls_r3[0]["exportedIds"] == ["DF-2", "DF-3", "DF-4"]
    assert sorted(_sent_local_ids_from_port(media_root, port)) == ["DF-1", "DF-2", "DF-3", "DF-4"]
    state_after = json.loads((media_root / ".desk-state" / "phone-desk" / "state.json").read_text(encoding="utf-8"))
    assert state_after["lastSuccessUntil"] == t3.isoformat()

    # Outdated helper rejecting --exclude-ids-file surfaces helper_outdated (never "没有新照片").
    def _outdated_launcher(app_path: Path, helper_args: list[str], result_path: Path, timeout: int | None = None) -> int:
        result_path.write_text(json.dumps({
            "ok": False,
            "code": "invalid_argument",
            "message": "unknown argument: --exclude-ids-file",
        }), encoding="utf-8")
        return 2

    r_old = phone_desk.run_once(
        media_root=media_root,
        port=port,
        scan_launcher=_outdated_launcher,
        free_bytes_fn=lambda _: 50 * 1024**3,
        now_fn=lambda: t3,
    )
    assert r_old["ok"] is False and r_old["code"] == "helper_outdated"
    assert "重新编译" in r_old["message"]
    _assert_clean_sentence(r_old["message"])


def test_p13_manual_earlier_since_moves_first_since_no_dup_no_miss(tmp_path: Path) -> None:
    """After firstSince is saved, manual earlier --since moves it earlier; subsequent no-arg run has no dup and no miss."""
    media_root = tmp_path / "media"
    media_root.mkdir()
    tz = timezone(timedelta(hours=8))
    port = _FakeDeskPort()

    # Run 1 (no --since): firstSince = Dec 13 12:00. Sends A (Dec 19).
    t1 = datetime(2026, 12, 20, 12, 0, 0, tzinfo=tz)
    asset_a = {"localIdentifier": "ES-A", "creationDate": "2026-12-19T10:00:00+08:00", "modificationDate": "2026-12-19T10:00:00+08:00", "albums": ["日常"]}
    with patch.object(photos_viewing, "view_batch", side_effect=_fast_fake_view_batch):
        r1 = phone_desk.run_once(
            media_root=media_root,
            port=port,
            scan_launcher=_make_fake_scan_launcher([asset_a], calls_log=[]),
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: t1,
        )
    assert r1["ok"] is True and r1["sentTrips"] == 1
    assert json.loads((media_root / ".desk-state" / "phone-desk" / "state.json").read_text(encoding="utf-8"))["firstSince"] == (t1 - timedelta(days=7)).isoformat()

    # Run 2 (manual earlier --since=2026-12-01): moves firstSince earlier, sends B (Dec 05), skips A.
    t2 = datetime(2026, 12, 21, 12, 0, 0, tzinfo=tz)
    asset_b = {"localIdentifier": "ES-B", "creationDate": "2026-12-05T10:00:00+08:00", "modificationDate": "2026-12-05T10:00:00+08:00", "albums": ["日常"]}
    calls_r2: list[dict[str, Any]] = []
    with patch.object(photos_viewing, "view_batch", side_effect=_fast_fake_view_batch):
        r2 = phone_desk.run_once(
            since="2026-12-01T00:00:00+08:00",
            now=True,
            media_root=media_root,
            port=port,
            scan_launcher=_make_fake_scan_launcher([asset_b, asset_a], calls_log=calls_r2),
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: t2,
        )
    assert r2["ok"] is True and r2["sentTrips"] == 1
    assert calls_r2[0]["exportedIds"] == ["ES-B"]
    assert calls_r2[0]["excludeIds"] == {"ES-A"}
    state2 = json.loads((media_root / ".desk-state" / "phone-desk" / "state.json").read_text(encoding="utf-8"))
    assert state2["firstSince"] == "2026-12-01T00:00:00+08:00"

    # Run 3 (no --since): late photo C (Dec 03, between old Dec 13 and new Dec 01 firstSince) arrives.
    # Older photo OLD (Nov 25, before Dec 01) stays hidden. A and B are NOT re-sent or re-exported.
    t3 = datetime(2026, 12, 22, 12, 0, 0, tzinfo=tz)
    asset_old = {"localIdentifier": "ES-OLD", "creationDate": "2026-11-25T10:00:00+08:00", "modificationDate": "2026-11-25T10:00:00+08:00", "albums": ["日常"]}
    asset_c = {"localIdentifier": "ES-C", "creationDate": "2026-12-03T10:00:00+08:00", "modificationDate": "2026-12-03T10:00:00+08:00", "albums": ["日常"]}
    calls_r3: list[dict[str, Any]] = []
    with patch.object(photos_viewing, "view_batch", side_effect=_fast_fake_view_batch):
        r3 = phone_desk.run_once(
            now=True,
            media_root=media_root,
            port=port,
            scan_launcher=_make_fake_scan_launcher([asset_old, asset_c, asset_b, asset_a], calls_log=calls_r3),
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: t3,
        )
    assert r3["ok"] is True and r3["sentTrips"] == 1
    assert calls_r3[0]["args"][calls_r3[0]["args"].index("--since") + 1] == "2026-12-01T00:00:00+08:00"
    assert calls_r3[0]["excludeIds"] == {"ES-A", "ES-B"}
    assert calls_r3[0]["exportedIds"] == ["ES-C"]
    sent_all = _sent_local_ids_from_port(media_root, port)
    assert len(sent_all) == 3 and set(sent_all) == {"ES-A", "ES-B", "ES-C"}


def test_p13_late_photo_before_resume_cursor_caught_on_next_run(tmp_path: Path) -> None:
    """When a truncated run leaves resumeSince and a late photo before resumeSince arrives, the next run catches it."""
    media_root = tmp_path / "media"
    media_root.mkdir()
    tz = timezone(timedelta(hours=8))
    port = _FakeDeskPort()
    # 150 photos on Dec 28, limit=20 -> Run 1 stops at 6-round cap with resumeSince mid-Dec 28.
    assets_150 = _build_dated_assets([(28, 150)], prefix="RES")
    t1 = datetime(2026, 12, 29, 12, 0, 0, tzinfo=tz)

    with patch.object(photos_viewing, "view_batch", side_effect=_fast_fake_view_batch):
        r1 = phone_desk.run_once(
            limit=20,
            media_root=media_root,
            port=port,
            scan_launcher=_make_paginated_scan_launcher(assets_150, calls_log=[]),
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: t1,
        )
    assert r1["ok"] is True and r1["code"] == "more_pending" and r1["morePending"] is True
    state1 = json.loads((media_root / ".desk-state" / "phone-desk" / "state.json").read_text(encoding="utf-8"))
    resume_cursor = state1["resumeSince"]
    assert resume_cursor is not None
    assert state1["firstSince"] == (t1 - timedelta(days=7)).isoformat()

    # Late photo arrives shot on Dec 26 (strictly before resumeSince, still >= firstSince Dec 22).
    late_before = {
        "localIdentifier": "RES-LATE-BEFORE-CURSOR",
        "creationDate": "2026-12-26T10:00:00+08:00",
        "modificationDate": "2026-12-26T10:00:00+08:00",
        "albums": ["日常"],
    }
    assert photos_triage._parse_datetime(late_before["creationDate"]) < photos_triage._parse_datetime(resume_cursor)
    assets_with_late = [late_before] + assets_150

    # Run 2 resumes from resumeSince and finishes the remaining 30 photos of Dec 28.
    calls_r2: list[dict[str, Any]] = []
    t2 = datetime(2026, 12, 29, 13, 0, 0, tzinfo=tz)
    with patch.object(photos_viewing, "view_batch", side_effect=_fast_fake_view_batch):
        r2 = phone_desk.run_once(
            limit=20,
            media_root=media_root,
            port=port,
            scan_launcher=_make_paginated_scan_launcher(assets_with_late, calls_log=calls_r2),
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: t2,
        )
    assert r2["ok"] is True and r2["code"] == "ok" and r2["morePending"] is False
    assert calls_r2[0]["since"] == resume_cursor
    assert len(_sent_local_ids_from_port(media_root, port)) == 150

    # Run 3 (next run, no --since): looks back 30d clamped to firstSince (Dec 22), skips all 150, catches the late photo!
    calls_r3: list[dict[str, Any]] = []
    t3 = datetime(2026, 12, 30, 12, 0, 0, tzinfo=tz)
    with patch.object(photos_viewing, "view_batch", side_effect=_fast_fake_view_batch):
        r3 = phone_desk.run_once(
            limit=20,
            now=True,
            media_root=media_root,
            port=port,
            scan_launcher=_make_paginated_scan_launcher(assets_with_late, calls_log=calls_r3),
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: t3,
        )
    assert r3["ok"] is True and r3["code"] == "ok" and r3["roundsRun"] == 1
    assert calls_r3[0]["since"] == (t1 - timedelta(days=7)).isoformat()
    assert len(calls_r3[0]["excludeIds"]) == 150
    assert calls_r3[0]["exportedIds"] == ["RES-LATE-BEFORE-CURSOR"]
    sent_final = _sent_local_ids_from_port(media_root, port)
    assert len(sent_final) == 151
    assert set(sent_final) == {a["localIdentifier"] for a in assets_with_late}


def test_p14_hold_back_rules_and_resume_exempt(tmp_path: Path) -> None:
    """Hold <30 photos when last send <7d; first send, day 8, --now, and resumed runs send immediately."""
    media_root = tmp_path / "media"
    media_root.mkdir()
    tz = timezone(timedelta(hours=8))
    port = _FakeDeskPort()
    t1 = datetime(2026, 12, 10, 12, 0, 0, tzinfo=tz)

    # 1) Never sent before -> sends even with <30 photos.
    first_assets = [
        {
            "localIdentifier": f"H-FIRST-{i:02d}",
            "creationDate": (t1 - timedelta(hours=1) + timedelta(seconds=i)).isoformat(),
            "modificationDate": (t1 - timedelta(hours=1) + timedelta(seconds=i)).isoformat(),
            "albums": ["日常"],
        }
        for i in range(5)
    ]
    with patch.object(photos_viewing, "view_batch", side_effect=_fast_fake_view_batch):
        r1 = phone_desk.run_once(
            media_root=media_root,
            port=port,
            scan_launcher=_make_fake_scan_launcher(first_assets, calls_log=[]),
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: t1,
        )
    assert r1["ok"] is True and r1["code"] == "ok" and r1["sentTrips"] == 1
    state_after_r1 = (media_root / ".desk-state" / "phone-desk" / "state.json").read_text(encoding="utf-8")
    triage_root = media_root / ".desk-state" / "photos-triage"
    batches_before_hold = {p.name for p in triage_root.iterdir() if p.is_dir()}

    # 2) 12 new photos on day 3 (<30 and <7 days) -> held, exit 0, no view, no state advance, no leftover batch dir.
    t2 = t1 + timedelta(days=3)
    twelve_assets = [
        {
            "localIdentifier": f"H-NEW-{i:02d}",
            "creationDate": (t1 + timedelta(days=1, seconds=i)).isoformat(),
            "modificationDate": (t1 + timedelta(days=1, seconds=i)).isoformat(),
            "albums": ["日常"],
        }
        for i in range(12)
    ]
    all_assets = first_assets + twelve_assets
    view_calls = {"n": 0}

    def _spy_view(*args: Any, **kwargs: Any) -> dict[str, Any]:
        view_calls["n"] += 1
        return _fast_fake_view_batch(*args, **kwargs)

    with patch.object(photos_viewing, "view_batch", side_effect=_spy_view):
        r_held = phone_desk.run_once(
            media_root=media_root,
            port=port,
            scan_launcher=_make_fake_scan_launcher(all_assets, calls_log=[]),
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: t2,
        )
    assert r_held["ok"] is True and r_held["code"] == "held" and r_held["sentTrips"] == 0
    assert r_held["message"] == "才 12 张新照片，先攒着。"
    assert view_calls["n"] == 0
    assert (media_root / ".desk-state" / "phone-desk" / "state.json").read_text(encoding="utf-8") == state_after_r1
    assert {p.name for p in triage_root.iterdir() if p.is_dir()} == batches_before_hold

    # 3) Re-run with --now -> sends all 12 without losing a single photo.
    calls_now: list[dict[str, Any]] = []
    with patch.object(photos_viewing, "view_batch", side_effect=_spy_view):
        r_now = phone_desk.run_once(
            now=True,
            media_root=media_root,
            port=port,
            scan_launcher=_make_fake_scan_launcher(all_assets, calls_log=calls_now),
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: t2,
        )
    assert r_now["ok"] is True and r_now["code"] == "ok" and r_now["sentTrips"] == 1
    assert view_calls["n"] == 1
    assert calls_now[0]["exportedIds"] == [a["localIdentifier"] for a in twelve_assets]
    assert set(_sent_local_ids_from_port(media_root, port)) == {a["localIdentifier"] for a in all_assets}

    # 4) Day 8 after last send (>=7 days) with only 2 new photos -> sends automatically.
    t3 = t2 + timedelta(days=8)
    later_assets = [
        {
            "localIdentifier": "H-DAY8-1",
            "creationDate": (t2 + timedelta(days=7)).isoformat(),
            "modificationDate": (t2 + timedelta(days=7)).isoformat(),
            "albums": ["日常"],
        },
        {
            "localIdentifier": "H-DAY8-2",
            "creationDate": (t2 + timedelta(days=7, seconds=10)).isoformat(),
            "modificationDate": (t2 + timedelta(days=7, seconds=10)).isoformat(),
            "albums": ["日常"],
        },
    ]
    with patch.object(photos_viewing, "view_batch", side_effect=_spy_view):
        r_day8 = phone_desk.run_once(
            media_root=media_root,
            port=port,
            scan_launcher=_make_fake_scan_launcher(all_assets + later_assets, calls_log=[]),
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: t3,
        )
    assert r_day8["ok"] is True and r_day8["code"] == "ok" and r_day8["sentTrips"] == 1
    assert view_calls["n"] == 2
    assert set(_sent_local_ids_from_port(media_root, port)) == {a["localIdentifier"] for a in (all_assets + later_assets)}

    # 5) Resume with resumeSince set ignores hold-back even with <30 photos and <7d.
    state_obj = json.loads((media_root / ".desk-state" / "phone-desk" / "state.json").read_text(encoding="utf-8"))
    state_obj["resumeSince"] = (t3 - timedelta(hours=1)).isoformat()
    (media_root / ".desk-state" / "phone-desk" / "state.json").write_text(json.dumps(state_obj), encoding="utf-8")
    t4 = t3 + timedelta(hours=2)
    resume_asset = {
        "localIdentifier": "H-RESUME-1",
        "creationDate": (t3 + timedelta(minutes=10)).isoformat(),
        "modificationDate": (t3 + timedelta(minutes=10)).isoformat(),
        "albums": ["日常"],
    }
    with patch.object(photos_viewing, "view_batch", side_effect=_spy_view):
        r_resume = phone_desk.run_once(
            media_root=media_root,
            port=port,
            scan_launcher=_make_fake_scan_launcher([resume_asset], calls_log=[]),
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: t4,
        )
    assert r_resume["ok"] is True and r_resume["code"] == "ok" and r_resume["sentTrips"] == 1
    assert view_calls["n"] == 3


def test_p14_screenshots_excluded_counted_and_marked_seen(tmp_path: Path) -> None:
    """Screenshots never enter any trip or phone pack, are reported in closing sentence, and marked seen."""
    media_root = tmp_path / "media"
    media_root.mkdir()
    tz = timezone(timedelta(hours=8))
    port = _FakeDeskPort()
    t1 = datetime(2026, 12, 20, 12, 0, 0, tzinfo=tz)

    assets = [
        {
            "localIdentifier": f"SC-PHOTO-{i:02d}",
            "creationDate": (t1 - timedelta(hours=2) + timedelta(seconds=i)).isoformat(),
            "modificationDate": (t1 - timedelta(hours=2) + timedelta(seconds=i)).isoformat(),
            "albums": ["日常"],
        }
        for i in range(4)
    ] + [
        {
            "localIdentifier": f"SC-SHOT-{i:02d}",
            "creationDate": (t1 - timedelta(hours=1) + timedelta(seconds=i)).isoformat(),
            "modificationDate": (t1 - timedelta(hours=1) + timedelta(seconds=i)).isoformat(),
            "isScreenshot": True,
            "albums": ["日常"],
        }
        for i in range(7)
    ]

    with patch.object(photos_viewing, "view_batch", side_effect=_fast_fake_view_batch):
        r1 = phone_desk.run_once(
            media_root=media_root,
            port=port,
            scan_launcher=_make_fake_scan_launcher(assets, calls_log=[]),
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: t1,
        )
    assert r1["ok"] is True and r1["sentTrips"] == 1
    assert r1["screenshotCount"] == 7
    assert "另有 7 张截屏没放进来" in r1["message"]
    sent_ids = _sent_local_ids_from_port(media_root, port)
    assert len(sent_ids) == 4
    assert all(lid.startswith("SC-PHOTO-") for lid in sent_ids)

    # Next run: all 4 photos AND all 7 screenshots are skipped as seen, 0 screenshots -> suffix omitted.
    calls_r2: list[dict[str, Any]] = []
    t2 = t1 + timedelta(days=1)
    r2 = phone_desk.run_once(
        media_root=media_root,
        port=port,
        scan_launcher=_make_fake_scan_launcher(assets, calls_log=calls_r2),
        free_bytes_fn=lambda _: 50 * 1024**3,
        now_fn=lambda: t2,
    )
    assert r2["ok"] is True and r2["code"] == "no_new_photos"
    assert r2["screenshotCount"] == 0
    assert "截屏" not in r2["message"]
    assert calls_r2[0]["excludeIds"] == {a["localIdentifier"] for a in assets}

    # New screenshots only -> no_new_photos message mentions count and marks them seen.
    new_shots = [
        {
            "localIdentifier": f"SC-NEW-SHOT-{i}",
            "creationDate": (t2 - timedelta(minutes=10) + timedelta(seconds=i)).isoformat(),
            "modificationDate": (t2 - timedelta(minutes=10) + timedelta(seconds=i)).isoformat(),
            "isScreenshot": True,
            "albums": ["日常"],
        }
        for i in range(3)
    ]
    r3 = phone_desk.run_once(
        media_root=media_root,
        port=port,
        scan_launcher=_make_fake_scan_launcher(assets + new_shots, calls_log=[]),
        free_bytes_fn=lambda _: 50 * 1024**3,
        now_fn=lambda: t2,
    )
    assert r3["ok"] is True and r3["code"] == "no_new_photos"
    assert r3["screenshotCount"] == 3
    assert "另有 3 张截屏没放进来" in r3["message"]


def test_p14_hold_unreadable_transfer_state_be11_and_cli_now_flag(tmp_path: Path) -> None:
    """Unreadable transfer state fails loudly instead of assuming never-sent; CLI accepts --now."""
    parser = phone_desk._build_parser()
    args = parser.parse_args(["run", "--now"])
    assert args.now is True
    assert parser.parse_args(["run"]).now is False

    media_root = tmp_path / "media"
    media_root.mkdir()
    tz = timezone(timedelta(hours=8))
    t1 = datetime(2026, 12, 20, 12, 0, 0, tzinfo=tz)
    tx_dir = media_root / ".desk-state" / "phone-transfers" / "batches"
    tx_dir.mkdir(parents=True, mode=0o700)
    (tx_dir / f"{'aa' * 16}.json").write_text("{corrupt", encoding="utf-8")
    # _collect_seen_and_earliest_since fails first with transfer_state_unreadable (BE-11).
    res = phone_desk.run_once(
        media_root=media_root,
        port=_FakeDeskPort(),
        scan_launcher=_make_fake_scan_launcher([], calls_log=[]),
        free_bytes_fn=lambda _: 50 * 1024**3,
        now_fn=lambda: t1,
    )
    assert res["ok"] is False and res["code"] == "transfer_state_unreadable"

    # Also exercise _last_sent_at_strict directly with a corrupt sentAt receipt.
    (tx_dir / f"{'aa' * 16}.json").write_text(
        json.dumps({
            "schemaVersion": 1,
            "batchId": "aa" * 16,
            "digest": "bb" * 32,
            "accountKey": "t1:u1",
            "state": "sent",
            "itemCount": 1,
            "partCount": 1,
            "pending": None,
            "sentReceipt": {"sentAt": "not-a-timestamp"},
            "resultReceipts": {},
        }),
        encoding="utf-8",
    )
    last_dt, err = phone_desk._last_sent_at_strict(media_root)
    assert last_dt is None and err == "transfer_state_unreadable"


def test_p15_view_failure_message_reports_completed_chunks(tmp_path: Path) -> None:
    """When viewing stops mid-batch, phone_desk reports exact chunk progress sentence."""
    media_root = tmp_path / "media"
    media_root.mkdir()
    tz = timezone(timedelta(hours=8))
    fixed_now = datetime(2026, 12, 29, 12, 0, 0, tzinfo=tz)
    assets = [
        {"localIdentifier": "P15-MSG-1", "creationDate": "2026-12-28T10:00:00+08:00", "modificationDate": "2026-12-28T10:00:00+08:00", "albums": ["日常"]},
    ]
    launcher = _make_fake_scan_launcher(assets, calls_log=[])
    port = _FakeDeskPort()
    fake_view_fail = {
        "ok": False,
        "code": "canary_failed",
        "message": "看图没通过核对，已看完 2 份，下次接着看。",
        "chunks_completed": 2,
        "chunks_total": 3,
    }
    with patch.object(photos_viewing, "view_batch", return_value=fake_view_fail):
        res = phone_desk.run_once(
            media_root=media_root,
            port=port,
            scan_launcher=launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: fixed_now,
        )
    assert res["ok"] is False
    assert res["step"] == "view"
    assert res["code"] == "canary_failed"
    assert res["message"] == "看图没通过核对，已看完 2 份，下次接着看。"
    _assert_clean_sentence(res["message"])


def test_desktop_version_gate_for_run_sync_and_dry_run(tmp_path: Path) -> None:
    """run/sync reject old desktop before scanning/viewing with exact message; dry-run bypasses; unreadable/server stay distinct."""
    from studio.script_sheet.desk_port import DeskUnreadable, DeskUnsupported

    media_root = tmp_path / "media"
    media_root.mkdir()
    tz = timezone(timedelta(hours=8))
    fixed_now = datetime(2026, 12, 29, 12, 0, 0, tzinfo=tz)
    assets = [
        {"localIdentifier": "VER-1", "creationDate": "2026-12-28T10:00:00+08:00", "modificationDate": "2026-12-28T10:00:00+08:00", "albums": ["日常"]},
    ]
    scan_calls: list[list[str]] = []
    launcher = _make_fake_scan_launcher(assets, calls_log=scan_calls)

    # 1) Old desktop stops run BEFORE scanning/viewing and does NOT write progress.
    old_port = _FakeDeskPort()
    old_port.error_on_version = DeskUnsupported("电脑端版本旧了，升级后再发照片", code="desktop_outdated")
    with patch.object(photos_viewing, "view_batch") as mock_view:
        res_run = phone_desk.run_once(
            media_root=media_root,
            port=old_port,
            scan_launcher=launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: fixed_now,
        )
    assert res_run["ok"] is False
    assert res_run["code"] == "desktop_outdated"
    assert res_run["message"] == "电脑端版本旧了，升级后再发照片"
    assert scan_calls == []
    mock_view.assert_not_called()
    assert not (media_root / ".desk-state" / "phone-desk" / "state.json").exists()

    # 2) Old desktop stops sync with the exact same message.
    res_sync = phone_desk.sync(media_root=media_root, port=old_port)
    assert res_sync["ok"] is False
    assert res_sync["code"] == "desktop_outdated"
    assert res_sync["message"] == "电脑端版本旧了，升级后再发照片"

    # 3) --dry-run is NOT blocked by old desktop.
    with patch.object(photos_viewing, "view_batch", return_value={"ok": False, "code": "cli_failed"}):
        res_dry = phone_desk.run_once(
            dry_run=True,
            media_root=media_root,
            port=old_port,
            scan_launcher=launcher,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: fixed_now,
        )
    assert res_dry["code"] != "desktop_outdated"
    assert len(scan_calls) > 0

    # 4) Unreadable version is distinct from old desktop.
    unreadable_port = _FakeDeskPort()
    unreadable_port.error_on_version = DeskUnreadable("读不到电脑端版本信息，先停下来排查。", code="version_unreadable")
    res_unreadable = phone_desk.sync(media_root=media_root, port=unreadable_port)
    assert res_unreadable["ok"] is False
    assert res_unreadable["code"] == "version_unreadable"
    assert "旧了" not in res_unreadable["message"]

    # 5) Capability passes, server lacks photos API -> distinct server message.
    srv_port = _FakeDeskPort()
    srv_port.error_on_decisions = DeskUnsupported("策划台还没更新到能收照片的版本", code="unsupported_operation")
    res_srv = phone_desk.sync(media_root=media_root, port=srv_port)
    assert res_srv["ok"] is False
    assert res_srv["code"] == "unsupported_operation"
    assert res_srv["message"] == "策划台还没更新到能收照片的版本"

    # 6) CLI main() exits non-zero when desktop is outdated.
    with patch.object(phone_desk, "sync", return_value=res_sync):
        assert phone_desk.main(["--media-root", str(media_root), "sync"]) == 1
    with patch.object(phone_desk, "run_once", return_value=res_run):
        assert phone_desk.main(["--media-root", str(media_root), "run"]) == 1


def _make_fake_studio_connect_cli(tmp_path: Path, state_path: Path) -> list[str]:
    wrapper = tmp_path / "fake_mediapilot_connect.py"
    wrapper.write_text(
        f"""#!/usr/bin/env python3
import json, sys
from pathlib import Path

state_path = Path({str(state_path)!r})
state = json.loads(state_path.read_text(encoding="utf-8"))
raw_args = sys.argv[1:]
args = [a for a in raw_args if a != "--json"]
calls = state.setdefault("calls", [])
calls.append(raw_args)
state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")

if args == ["--version"]:
    print(json.dumps({{
        "name": "mediapilot",
        "version": state.get("version", "0.6.0"),
        "capabilities": state.get("capabilities", ["footage_text_v1", "desk_photos_v1"]),
    }}, ensure_ascii=False))
    sys.exit(0)

if args == ["whoami"]:
    print(json.dumps({{
        "ok": True,
        "data": {{
            "tenant_id": "t_plain_secret",
            "user_id": "u_plain_secret",
            "grant_id": "g_plain_secret",
            "device_name": "普通连接",
            "expires_at": "2027-12-29T00:00:00+00:00",
            "scopes": ["photos:read"],
        }},
        "next": [],
        "waiting": None,
        "cost": None,
    }}, ensure_ascii=False))
    sys.exit(0)

if args == ["whoami", "--studio"]:
    mode = state.get("whoami_mode", "connected")
    if mode == "expired":
        print(json.dumps({{
            "ok": False,
            "error": {{"code": "expired", "say": "连接过期"}},
            "next": [{{"cmd": "mediapilot login --studio"}}],
        }}, ensure_ascii=False))
        sys.exit(3)
    if mode == "unauthenticated":
        print(json.dumps({{
            "ok": False,
            "error": {{"code": "unauthenticated", "say": "请先连接制作台"}},
            "next": [{{"cmd": "mediapilot login --studio"}}],
        }}, ensure_ascii=False))
        sys.exit(3)
    if mode == "device_not_paired":
        print(json.dumps({{
            "ok": False,
            "error": {{"code": "device_not_paired", "say": "这台电脑还没和策划台配对，请先在制作台里填配对码"}},
            "next": [],
        }}, ensure_ascii=False))
        sys.exit(3)
    if mode == "old_flag":
        sys.stderr.write("usage: mediapilot whoami\\nmediapilot: error: unrecognized arguments: --studio\\n")
        sys.exit(2)
    print(json.dumps({{
        "ok": True,
        "data": {{
            "tenant_id": "t_studio_secret",
            "user_id": "u_studio_secret",
            "grant_id": "g_studio_secret",
            "device_name": "制作台",
            "expires_at": state.get("expires_at", "2027-12-29T20:00:00+00:00"),
            "scopes": ["photos:read", "photos:write"],
        }},
        "next": [],
        "waiting": None,
        "cost": None,
    }}, ensure_ascii=False))
    sys.exit(0)

if args[:1] == ["login"]:
    mode = state.get("login_mode", "waiting")
    if mode == "old_flag":
        sys.stderr.write("usage: mediapilot login\\nmediapilot: error: unrecognized arguments: --studio\\n")
        sys.exit(2)
    if mode == "old_json_unsupported":
        print(json.dumps({{
            "ok": False,
            "error": {{"code": "unsupported_operation", "say": "unknown option --studio"}},
            "next": [],
        }}, ensure_ascii=False))
        sys.exit(2)
    if mode == "device_not_paired":
        print(json.dumps({{
            "ok": False,
            "error": {{"code": "device_not_paired", "say": "这台电脑还没和策划台配对，请先在制作台里填配对码"}},
            "next": [],
        }}, ensure_ascii=False))
        sys.exit(3)
    if mode == "expired":
        print(json.dumps({{
            "ok": False,
            "error": {{"code": "expired", "say": "连接已过期"}},
            "next": [{{"cmd": "mediapilot login --studio"}}],
        }}, ensure_ascii=False))
        sys.exit(3)
    if mode in ("waiting", "waiting_exit0"):
        exit_code = 4 if mode == "waiting" else 0
        print(json.dumps({{
            "ok": True if mode == "waiting_exit0" else False,
            "data": {{"user_code": "123456"}},
            "waiting": {{"on": "user", "url": "https://desk.example/pair?code=verify-9988"}},
            "next": [],
            "cost": None,
        }}, ensure_ascii=False))
        sys.exit(exit_code)
    print(json.dumps({{
        "ok": True,
        "data": {{
            "tenant_id": "t_studio_secret",
            "user_id": "u_studio_secret",
            "grant_id": "g_studio_secret",
            "device_name": "制作台",
            "expires_at": state.get("expires_at", "2027-12-29T20:00:00+00:00"),
            "scopes": ["photos:read", "photos:write"],
        }},
        "next": [],
        "waiting": None,
        "cost": None,
    }}, ensure_ascii=False))
    sys.exit(0)

print(json.dumps({{"ok": False, "error": {{"code": "unsupported_operation", "say": "unknown"}}}}, ensure_ascii=False))
sys.exit(2)
""",
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    return [sys.executable, str(wrapper)]


def test_p24_connect_and_studio_connection_matrix(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Cover plain-vs-studio whoami, not-paired, corrupt binding, waiting, connected, expired, old CLI, and --agent-dir."""
    from studio.script_sheet import desk_port as _desk_port

    state_file = tmp_path / "cli_state.json"
    state_file.write_text(json.dumps({"calls": [], "login_mode": "waiting"}), encoding="utf-8")
    cli_cmd = _make_fake_studio_connect_cli(tmp_path, state_file)

    studio_state = tmp_path / "studio-state"
    agent_dir = (tmp_path / "agent-pair-dir").resolve()
    agent_dir.mkdir(parents=True)
    workspace_dir = (tmp_path / "agent-workspace").resolve()
    workspace_dir.mkdir(parents=True)
    device_id = "dev_secret_machine_9876"

    def _write_binding(payload: str | bytes) -> Path:
        binding_path = studio_state / "device" / "binding.json"
        binding_path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(payload, bytes):
            binding_path.write_bytes(payload)
        else:
            binding_path.write_text(payload, encoding="utf-8")
        return binding_path

    def _assert_no_secrets(text: str) -> None:
        for secret in ("t_studio_secret", "u_studio_secret", "g_studio_secret", "t_plain_secret", "u_plain_secret", device_id, str(agent_dir)):
            assert secret not in text

    # 1) whoami uses --studio and never returns the plain connection account.
    _desk_port.clear_footage_caches()
    port = phone_port.PhonePort(cli_cmd)
    acct = port.whoami()
    assert acct["tenantId"] == "t_studio_secret"
    assert acct["userId"] == "u_studio_secret"
    assert json.loads(state_file.read_text(encoding="utf-8"))["calls"][-1] == ["whoami", "--studio", "--json"]

    # 2) Not paired: missing binding.json -> exit 1, exact guidance to fill pairing code.
    res_unpaired = phone_desk.connect(state_dir=studio_state, desk_command=cli_cmd)
    assert res_unpaired["ok"] is False
    assert res_unpaired["exitCode"] == 1
    assert res_unpaired["code"] == "device_not_paired"
    assert res_unpaired["message"] == "先在制作台设置里填配对码。"
    _assert_no_secrets(json.dumps(res_unpaired, ensure_ascii=False))

    # 3) Corrupt / invalid / non-UTF8 / symlink binding.json -> binding_unreadable (never "not paired").
    for bad in ("{broken json", b"\xff\xfe", json.dumps({"agentDir": "relative"})):
        _write_binding(bad)
        res_bad = phone_desk.connect(state_dir=studio_state, desk_command=cli_cmd)
        assert res_bad["ok"] is False
        assert res_bad["exitCode"] == 1
        assert res_bad["code"] == "binding_unreadable"
        assert "读不了" in res_bad["message"]
        assert "没配对" not in res_bad["message"]
        assert "配对码" not in res_bad["message"]
        _assert_no_secrets(json.dumps(res_bad, ensure_ascii=False))

    real_binding = tmp_path / "real_binding.json"
    real_binding.write_text("{}", encoding="utf-8")
    link_binding = studio_state / "device" / "binding.json"
    link_binding.unlink()
    link_binding.symlink_to(real_binding)
    res_sym = phone_desk.connect(state_dir=studio_state, desk_command=cli_cmd)
    assert res_sym["ok"] is False
    assert res_sym["code"] == "binding_unreadable"
    assert "配对码" not in res_sym["message"]
    link_binding.unlink()

    # Write valid binding.json for subsequent connect tests.
    _write_binding(json.dumps({
        "agentDir": str(agent_dir),
        "workspace": str(workspace_dir),
        "destination": "https://desk.example",
        "deviceId": device_id,
        "enabled": True,
    }))

    # 4a) Waiting for approval (exit 4): exit 3, prints URL + 3-3 grouped code + instruction, no secrets.
    _real_phone_port = phone_port.PhonePort
    _desk_port.clear_footage_caches()
    state_file.write_text(json.dumps({"calls": [], "login_mode": "waiting"}), encoding="utf-8")
    with patch.object(phone_port, "PhonePort", side_effect=lambda *a, **kw: _real_phone_port(cli_cmd)):
        rc_wait = phone_desk.main(["connect", "--state-dir", str(studio_state)])
    out_wait = capsys.readouterr().out
    assert rc_wait == 3
    assert "https://desk.example/pair?code=verify-9988" in out_wait
    assert "123 456" in out_wait
    assert "在手机上核对后点允许，再跑一次这条命令" in out_wait
    _assert_no_secrets(out_wait)
    calls = json.loads(state_file.read_text(encoding="utf-8"))["calls"]
    assert ["login", "--studio", "--agent-dir", str(agent_dir), "--name", "制作台", "--json"] in calls

    # 4b) Waiting for approval (exit 0 envelope) also returns exit 3 and JSON omits secrets.
    _desk_port.clear_footage_caches()
    state_file.write_text(json.dumps({"calls": [], "login_mode": "waiting_exit0"}), encoding="utf-8")
    with patch.object(phone_port, "PhonePort", side_effect=lambda *a, **kw: _real_phone_port(cli_cmd)):
        rc_wait_json = phone_desk.main(["connect", "--state-dir", str(studio_state), "--json"])
    out_wait_json = capsys.readouterr().out
    assert rc_wait_json == 3
    parsed_wait = json.loads(out_wait_json)
    assert parsed_wait["userCode"] == "123 456"
    assert parsed_wait["url"] == "https://desk.example/pair?code=verify-9988"
    _assert_no_secrets(out_wait_json)

    # 5) Connected after approval: UTC 2027-12-29T20:00:00+00:00 -> Taipei 2027-12-30, exit 0, no secrets.
    _desk_port.clear_footage_caches()
    state_file.write_text(json.dumps({"calls": [], "login_mode": "connected", "expires_at": "2027-12-29T20:00:00+00:00"}), encoding="utf-8")
    with patch.object(phone_port, "PhonePort", side_effect=lambda *a, **kw: _real_phone_port(cli_cmd)):
        rc_ok = phone_desk.main(["connect", "--state-dir", str(studio_state)])
    out_ok = capsys.readouterr().out
    assert rc_ok == 0
    assert "已连接" in out_ok
    assert "2027-12-30" in out_ok
    _assert_no_secrets(out_ok)

    # 6) Expired and unauthenticated say "先运行 phone_desk.py connect" (distinct from not paired).
    _desk_port.clear_footage_caches()
    state_file.write_text(json.dumps({"calls": [], "login_mode": "expired", "whoami_mode": "expired"}), encoding="utf-8")
    res_exp = phone_desk.connect(state_dir=studio_state, desk_command=cli_cmd)
    assert res_exp["ok"] is False
    assert res_exp["exitCode"] == 1
    assert res_exp["code"] == "expired"
    assert "先运行 phone_desk.py connect" in res_exp["message"]
    assert "配对码" not in res_exp["message"]
    _assert_no_secrets(json.dumps(res_exp, ensure_ascii=False))

    media_root = tmp_path / "media"
    media_root.mkdir()
    res_sync_exp = phone_desk.sync(media_root=media_root, desk_command=cli_cmd)
    assert res_sync_exp["ok"] is False
    assert res_sync_exp["code"] == "expired"
    assert "先运行 phone_desk.py connect" in res_sync_exp["message"]
    assert "配对码" not in res_sync_exp["message"]

    # Remote device_not_paired (exit 3) stays distinct from expired.
    _desk_port.clear_footage_caches()
    state_file.write_text(json.dumps({"calls": [], "login_mode": "device_not_paired"}), encoding="utf-8")
    res_remote_unpaired = phone_desk.connect(agent_dir=agent_dir, desk_command=cli_cmd)
    assert res_remote_unpaired["ok"] is False
    assert res_remote_unpaired["exitCode"] == 1
    assert res_remote_unpaired["code"] == "device_not_paired"
    assert res_remote_unpaired["message"] == "先在制作台设置里填配对码。"

    # 7) Old desktop CLI that does not recognize --studio (stderr and JSON forms) and missing desk_photos_v1.
    for old_state in (
        {"calls": [], "login_mode": "old_flag", "whoami_mode": "old_flag"},
        {"calls": [], "login_mode": "old_json_unsupported"},
        {"calls": [], "version": "0.5.0", "capabilities": ["footage_text_v1"]},
    ):
        _desk_port.clear_footage_caches()
        state_file.write_text(json.dumps(old_state), encoding="utf-8")
        res_old = phone_desk.connect(state_dir=studio_state, desk_command=cli_cmd)
        assert res_old["ok"] is False
        assert res_old["exitCode"] == 1
        assert res_old["code"] == "desktop_outdated"
        assert res_old["message"] == "电脑端版本旧了，升级后再发照片"

    # 8) --agent-dir skips reading binding.json even when binding.json is corrupted.
    _desk_port.clear_footage_caches()
    _write_binding("{not-json")
    state_file.write_text(json.dumps({"calls": [], "login_mode": "waiting"}), encoding="utf-8")
    res_override = phone_desk.connect(state_dir=studio_state, agent_dir=agent_dir, desk_command=cli_cmd)
    assert res_override["exitCode"] == 3
    assert res_override["code"] == "waiting_approval"
    override_calls = json.loads(state_file.read_text(encoding="utf-8"))["calls"]
    assert ["login", "--studio", "--agent-dir", str(agent_dir), "--name", "制作台", "--json"] in override_calls


def test_unit_b_folder_run_end_to_end_isolation_pagination_and_hash_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Folder --folder flow: CLI guards, dedup, screenshot/unreadable counts, pagination, mid-view hash stop, iCloud isolation."""
    monkeypatch.setenv("STUDIO_STATE_DIR", str(tmp_path / "studio_state"))
    media_root = tmp_path / "media"
    media_root.mkdir()
    tz = timezone(timedelta(hours=8))
    t_now = datetime(2026, 12, 30, 12, 0, 0, tzinfo=tz)

    # 1) CLI argument validation: --folder + --since refused; --title without --folder refused.
    parser = phone_desk._build_parser()
    parsed_f = parser.parse_args(["run", "--folder", str(tmp_path), "--title", "测试标题"])
    assert parsed_f.folder == tmp_path and parsed_f.title == "测试标题"

    r_conflict = phone_desk.run_once(since="2026-12-20", folder=tmp_path, media_root=media_root, now_fn=lambda: t_now)
    assert r_conflict["ok"] is False and r_conflict["code"] == "invalid_argument"
    r_orphan_title = phone_desk.run_once(title="孤立标题", media_root=media_root, now_fn=lambda: t_now)
    assert r_orphan_title["ok"] is False and r_orphan_title["code"] == "invalid_argument"

    # 2) Build folder with:
    #    - 3 unique photos (one duplicated in nested dir -> 4 files -> 3 unique!) with OLD dates (2020-01-01)
    #    - 1 screenshot (PNG without camera model)
    #    - 1 corrupt unreadable jpg
    src_folder = tmp_path / "私密老照片文件夹"
    src_folder.mkdir()
    old_ts = datetime(2020, 1, 1, 10, 0, 0, tzinfo=tz).timestamp()
    for i in range(3):
        p = src_folder / f"photo_{i}.jpg"
        p.write_bytes(_make_sharp_jpeg(seed=100 + i))
        os.utime(p, (old_ts + i * 60, old_ts + i * 60))
    # Identical copy in subfolder -> deduped to 1!
    dup_copy = src_folder / "sub" / "photo_0_copy.jpg"
    dup_copy.parent.mkdir(parents=True)
    dup_copy.write_bytes((src_folder / "photo_0.jpg").read_bytes())
    os.utime(dup_copy, (old_ts, old_ts))

    # PNG without camera model -> screenshot (never sent to model or phone!).
    shot_png = src_folder / "capture.png"
    Image.new("RGB", (800, 600), (120, 150, 180)).save(shot_png, format="PNG")
    os.utime(shot_png, (old_ts + 300, old_ts + 300))

    # Corrupt jpg -> unreadable counted!
    (src_folder / "broken.jpg").write_bytes(b"corrupt-bytes-not-jpeg")

    port = _FakeDeskPort()
    viewed_lids: list[str] = []

    def _recording_fake_view(batch_id: str, **kwargs: Any) -> dict[str, Any]:
        bdir = photos_triage._resolve_batch_dir(batch_id, media_root)
        assert bdir is not None
        bdoc = json.loads((bdir / "batch.json").read_text(encoding="utf-8"))
        for it in bdoc["items"]:
            if it.get("modelAllowed") is True:
                viewed_lids.append(it["localIdentifier"])
        return _fast_fake_view_batch(batch_id, **kwargs)

    # Run with limit=2 so pagination runs across 2 rounds (2 + 2 including screenshot -> 3 unique photos sent!).
    with patch.object(photos_viewing, "view_batch", side_effect=_recording_fake_view):
        r_run = phone_desk.run_once(
            folder=src_folder,
            title="老照片整理",
            limit=2,
            media_root=media_root,
            port=port,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: t_now,
        )
    assert r_run["ok"] is True, r_run
    assert r_run["sourceKind"] == photos_triage.SOURCE_KIND_FOLDER
    assert r_run["sentTrips"] == 2
    assert r_run["screenshotCount"] == 1
    assert r_run["unreadableCount"] == 1
    assert "截屏" in r_run["message"]
    assert "读不出来" in r_run["message"]
    assert len(viewed_lids) == 3  # deduped duplicate copy & excluded screenshot!

    # Zero path leakage in run_once output and sent phone packs.
    run_blob = json.dumps(r_run, ensure_ascii=False)
    pack_blob = json.dumps(port.sent_batches, ensure_ascii=False)
    for secret in (str(src_folder), "私密老照片文件夹", "photo_0.jpg", "photo_0_copy.jpg", "folder:sha256:"):
        assert secret not in run_blob
        assert secret not in pack_blob
    for sent_pack in port.sent_batches.values():
        assert sent_pack["title"] == "老照片整理"

    # Re-running the same folder skips all already-sent photos and screenshot -> no_new_photos, 0 new sends.
    sent_count_before = len(port.sent_calls)
    r_again = phone_desk.run_once(
        folder=src_folder,
        title="老照片整理",
        limit=2,
        media_root=media_root,
        port=port,
        free_bytes_fn=lambda _: 50 * 1024**3,
        now_fn=lambda: t_now,
    )
    assert r_again["ok"] is True and r_again["code"] == "no_new_photos"
    assert len(port.sent_calls) == sent_count_before

    # 3) Sync back confirmed phone decision for one sent folder batch -> done with null albums, empty originals.
    first_batch_id, first_pack = next(iter(port.sent_batches.items()))
    dec_id = "ab" * 16
    port.decisions = [
        {
            "batchId": first_batch_id,
            "decisionId": dec_id,
            "revision": 1,
            "items": [
                {"itemId": it["itemId"], "tier": "good", "reason": "留着", "reviewed": "viewed", "toEdit": True}
                for it in first_pack["items"]
            ],
        }
    ]
    r_sync = phone_desk.sync(media_root=media_root, port=port, now_fn=lambda: t_now)
    assert r_sync["ok"] is True, r_sync
    assert r_sync["detail"]["completedCount"] == 1
    assert len(port.reports) == 1
    assert port.reports[0] == {
        "batchId": first_batch_id,
        "decisionId": dec_id,
        "status": "done",
        "albumGood": None,
        "albumCut": None,
        "cutExpectedCount": None,
        "skipped": [],
        "originals": [],
    }

    # 4) iCloud Photos state & backfill cursor are completely unaffected by the 2020-01-01 folder run!
    assert not (media_root / ".desk-state" / "phone-desk" / "state.json").exists()
    icloud_calls: list[dict[str, Any]] = []
    icloud_assets = [
        {
            "localIdentifier": "ICLOUD-FRESH-01",
            "creationDate": (t_now - timedelta(days=2)).isoformat(),
            "modificationDate": (t_now - timedelta(days=2)).isoformat(),
            "albums": ["日常"],
        }
    ]
    with patch.object(photos_viewing, "view_batch", side_effect=_fast_fake_view_batch):
        r_icloud = phone_desk.run_once(
            media_root=media_root,
            port=port,
            scan_launcher=_make_fake_scan_launcher(icloud_assets, calls_log=icloud_calls),
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: t_now,
        )
    assert r_icloud["ok"] is True and r_icloud["sentTrips"] == 1
    icloud_state = json.loads((media_root / ".desk-state" / "phone-desk" / "state.json").read_text(encoding="utf-8"))
    # Default 7-day lookback (2026-12-23), NOT dragged back to folder's 2020-01-01!
    assert icloud_state["firstSince"] == (t_now - timedelta(days=7)).isoformat()
    assert icloud_calls[0]["excludeIds"] == set()

    # 5) Mutating a source file DURING viewing stops with source_file_changed and never packs/sends.
    mut_folder = tmp_path / "mid_mutate_folder"
    mut_folder.mkdir()
    mut_photo = mut_folder / "live_edit.jpg"
    mut_photo.write_bytes(_make_sharp_jpeg(seed=222))
    sends_before_mut = len(port.sent_calls)

    def _mutating_view(batch_id: str, **kwargs: Any) -> dict[str, Any]:
        res = _fast_fake_view_batch(batch_id, **kwargs)
        mut_photo.write_bytes(mut_photo.read_bytes() + b"\x00")
        return res

    with patch.object(photos_viewing, "view_batch", side_effect=_mutating_view):
        r_mut = phone_desk.run_once(
            folder=mut_folder,
            media_root=media_root,
            port=port,
            free_bytes_fn=lambda _: 50 * 1024**3,
            now_fn=lambda: t_now,
        )
    assert r_mut["ok"] is False
    assert r_mut["code"] == "source_file_changed"
    assert r_mut["step"] == "view"
    assert len(port.sent_calls) == sends_before_mut
    assert str(mut_folder) not in json.dumps(r_mut, ensure_ascii=False)

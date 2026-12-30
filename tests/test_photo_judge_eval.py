"""Unit E tests: photo_judge_eval.py (collect, run, compare, activate, resume, gates)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import os
import random
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from intake import photo_judge_eval, photos_triage, photos_viewing
from media import stable_json_hash

FAKE_EVAL_AGY = textwrap.dedent(
    '''\
    #!/usr/bin/env python3
    """Deterministic fake agy CLI for photo_judge_eval tests.

    Reads FAKE_EVAL_SPEC JSON file:
      - fail_on_call: optional 0-indexed call number to exit non-zero (simulating interruption)
      - tier_by_rgb: {"r,g,b": {"tier": ..., "flaw": ...}} or default_tier
      - log_file: path to append call metadata JSON list
    """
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
        w, h = img.size
        corners = (px[5, 5], px[w - 6, 5], px[5, h - 6])
        return all(abs(c[0] - 245) < 12 and abs(c[1] - 245) < 12 and abs(c[2] - 245) < 12 for c in corners)

    def _decode_tag(img: Image.Image) -> int:
        # Read 8-bit binary bar encoded across x=[40..200], y=[0..20]: bright=1, dark=0.
        px = img.load()
        val = 0
        for bit in range(8):
            cx = 50 + bit * 20
            cy = 10
            r, g, b = px[cx, cy]
            if r + g + b > 380:
                val |= (1 << bit)
        return val

    def main() -> int:
        cwd = Path.cwd()
        spec = json.loads(Path(os.environ["FAKE_EVAL_SPEC"]).read_text(encoding="utf-8"))
        log_path = Path(spec["log_file"])
        calls = json.loads(log_path.read_text(encoding="utf-8")) if log_path.exists() else []
        call_no = len(calls)

        task_text = (cwd / "任务.md").read_text(encoding="utf-8")
        is_sim = "只填四种之一：`都睁眼`" in task_text
        needs_flaw = '"flaw"' in task_text

        with (cwd / "清单.csv").open("r", encoding="utf-8", newline="") as fh:
            rows = list(csv.DictReader(fh))

        calls.append({
            "callNo": call_no,
            "isSim": is_sim,
            "needsFlaw": needs_flaw,
            "rowCount": len(rows),
            "taskSnippet": task_text[-200:],
        })
        log_path.write_text(json.dumps(calls, ensure_ascii=False), encoding="utf-8")

        fail_calls = set(spec.get("fail_on_calls") or [])
        if call_no in fail_calls:
            sys.stderr.write("simulated interruption\\n")
            return 1

        if is_sim:
            out = []
            for row in rows:
                n = row["编号"]
                g = int(row["组号"])
                out.append({
                    "n": n,
                    "g": g,
                    "eyes": "都睁眼",
                    "action": "A",
                    "act": "站立看镜头",
                    "sure": True,
                })
            (cwd / "结果.json").write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
            return 0

        tier_by_tag = spec.get("tier_by_tag") or {}
        default_tier = spec.get("default_tier", "可能有用")
        out = []
        for row in rows:
            n = row["编号"]
            img = Image.open(cwd / "图" / f"{n}.jpg").convert("RGB")
            if _is_plain_canary_bg(img):
                w, h = img.size
                color = _detect_color(img.getpixel((w // 2, h // 2)))
                shape = _detect_shape(img)
                item = {
                    "n": n,
                    "seen": f"{color}色{shape}形",
                    "tier": "可能有用",
                    "score": 55,
                    "reason": "核验假图保留",
                    "uncertain": False,
                    "picture": f"白底{color}色{shape}形",
                }
                if needs_flaw:
                    item["flaw"] = "无"
            else:
                tag = str(_decode_tag(img))
                cfg = tier_by_tag.get(tag)
                if isinstance(cfg, dict):
                    tier = cfg["tier"]
                    flaw = cfg.get("flaw", "糊" if tier == "建议删" else "无")
                elif isinstance(cfg, str):
                    tier = cfg
                    flaw = "糊" if tier == "建议删" else "无"
                else:
                    tier = default_tier
                    flaw = "糊" if tier == "建议删" else "无"
                score = 88 if tier == "特别好" else (20 if tier == "建议删" else 60)
                reason = "构图清晰主体突出" if tier == "特别好" else ("画面模糊失焦" if tier == "建议删" else "常规清晰画面")
                item = {
                    "n": n,
                    "seen": f"编号{tag}号风景彩条",
                    "tier": tier,
                    "score": score,
                    "reason": reason,
                    "uncertain": False,
                    "picture": f"风景图{tag}",
                }
                if needs_flaw:
                    item["flaw"] = flaw
            out.append(item)
        (cwd / "结果.json").write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
        return 0

    if __name__ == "__main__":
        raise SystemExit(main())
    '''
)


def _make_tagged_jpeg(tag: int, *, size: tuple[int, int] = (960, 720)) -> bytes:
    """Create a bright, sharp, unique synthetic JPEG with an 8-bit visual tag in top-left."""
    img = Image.new("RGB", size, (110 + (tag * 17) % 100, 140 + (tag * 29) % 80, 160 + (tag * 37) % 70))
    draw = ImageDraw.Draw(img)
    # High-contrast checkerboard so sharpness probe never flags blur or emptyDark.
    for y in range(60, size[1] - 40, 40):
        for x in range(40, size[0] - 40, 40):
            if ((x // 40) + (y // 40) + tag) % 2 == 0:
                draw.rectangle((x, y, x + 28, y + 28), fill=(240, 235, 220))
            else:
                draw.rectangle((x, y, x + 28, y + 28), fill=(40 + (tag * 7) % 80, 60, 90))
    # Draw 8-bit tag blocks at y=[0..20], x=[40..200], leaving all 4 corners non-white.
    for bit in range(8):
        x0 = 40 + bit * 20
        color = (245, 245, 245) if ((tag >> bit) & 1) else (15, 15, 15)
        draw.rectangle((x0, 0, x0 + 19, 20), fill=color)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def _setup_fake_account4_home(tmp: Path) -> Path:
    real_home = tmp / "fake-home"
    acc4 = real_home / ".agy-account4"
    log_dir = acc4 / ".gemini" / "antigravity-cli" / "log"
    log_dir.mkdir(parents=True, exist_ok=True)
    (log_dir / "cli-20261230.log").write_text("logged in as user@example.com\n", encoding="utf-8")
    return real_home


def _create_triage_batch(
    media_root: Path,
    batch_id: str,
    specs: list[dict[str, Any]],
    *,
    source_kind: str = photos_triage.SOURCE_KIND_ICLOUD,
    prompt_version: str = "v1.1",
) -> Path:
    """Create a realistic triage batch with previews, batch.json, and optional human decisions."""
    batch_dir = photos_triage._triage_root(media_root) / batch_id
    batch_dir.mkdir(parents=True, exist_ok=True)
    base_dt = datetime(2026, 12, 1, 8, 0, 0, tzinfo=timezone.utc)

    raw_items: list[dict[str, Any]] = []
    batch_items: list[dict[str, Any]] = []
    for idx, spec in enumerate(specs, start=1):
        lid = spec["localIdentifier"]
        tag = int(spec["tag"])
        preview_name = f"preview_{idx:04d}.jpg"
        jpeg_bytes = spec.get("jpeg_bytes") or _make_tagged_jpeg(tag)
        (batch_dir / preview_name).write_bytes(jpeg_bytes)
        is_shot = bool(spec.get("isScreenshot", False))
        model_allowed = bool(spec.get("modelAllowed", not is_shot))
        cdate = spec.get("creationDate", (base_dt + timedelta(hours=idx * 3)).isoformat())
        mdate = spec.get("modificationDate", cdate)
        raw_items.append({
            "localIdentifier": lid,
            "creationDate": cdate,
            "modificationDate": mdate,
            "mediaType": "image",
            "isLivePhoto": False,
            "isScreenshot": is_shot,
            "albumsReadable": True if source_kind == photos_triage.SOURCE_KIND_ICLOUD else None,
            "albums": [] if source_kind == photos_triage.SOURCE_KIND_ICLOUD else None,
            "inExcludedAlbum": not model_allowed and not is_shot,
            "hasLocation": False,
            "latitude": None,
            "longitude": None,
            "pixelWidth": 960,
            "pixelHeight": 720,
            "previewWidth": 960,
            "previewHeight": 720,
            "durationSec": None,
            "burstIdentifier": None,
            "ok": True,
            "code": "ok",
            "message": "",
            "previewFilename": preview_name,
        })
        batch_items.append({
            "localIdentifier": lid,
            "flaw": "糊" if spec.get("suggestedTier") == "建议删" else "无",
            "picture": f"合成图{tag}",
            "creationDate": cdate,
            "modificationDate": mdate,
            "mediaType": "image",
            "isLivePhoto": False,
            "isScreenshot": is_shot,
            "albumsReadable": True if source_kind == photos_triage.SOURCE_KIND_ICLOUD else None,
            "albums": [] if source_kind == photos_triage.SOURCE_KIND_ICLOUD else None,
            "inExcludedAlbum": not model_allowed and not is_shot,
            "modelAllowed": model_allowed,
            "hasLocation": False,
            "latitude": None,
            "longitude": None,
            "pixelWidth": 960,
            "pixelHeight": 720,
            "previewWidth": 960,
            "previewHeight": 720,
            "judgedImageWidth": 960,
            "judgedImageHeight": 720,
            "judgedImageLongEdge": 960,
            "durationSec": None,
            "burstIdentifier": None,
            "previewOk": True,
            "previewCode": "ok",
            "previewMessage": "",
            "previewFilename": preview_name,
            "tripId": spec.get("tripId", f"trip-{batch_id}"),
            "suggestedTier": spec.get("suggestedTier", "可能有用"),
            "reasonCode": "",
            "reasonLabel": "",
            "detail": spec.get("suggestedReason", "初判理由"),
            "keepAssetId": None,
            "duplicateAdvisory": False,
            "unsure": False,
        })

    batch_doc = {
        "schema_version": photos_triage.BATCH_SCHEMA_VERSION,
        "batch_id": batch_id,
        "sourceKind": source_kind,
        "created_at": "2026-12-25T10:00:00+00:00",
        "since": "2026-12-01T00:00:00+00:00",
        "until": "2026-12-30T00:00:00+00:00",
        "limit": len(batch_items),
        "exclude_albums": [],
        "excluded_count": 0,
        "model_name": photos_viewing.VIEWING_MODEL,
        "judgePromptVersion": prompt_version,
        "judgeRulesSha256": stable_json_hash([]),
        "previews_cleaned_at": None,
        "truncated": False,
        "last_creation_date": None,
        "deferred_trip_id": None,
        "next_since": None,
        "trips": [],
        "items": batch_items,
    }
    (batch_dir / "batch.json").write_text(json.dumps(batch_doc, ensure_ascii=False, indent=2), encoding="utf-8")
    (batch_dir / "raw-items.json").write_text(
        json.dumps(
            {
                "schema_version": photos_triage.BATCH_SCHEMA_VERSION,
                "batch_id": batch_id,
                "created_at": "2026-12-25T10:00:00+00:00",
                "items": raw_items,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    # Record human decisions via real record_decisions helper so fingerprints & schema match production.
    decision_rows = []
    for spec in specs:
        if "humanTier" not in spec:
            continue
        decision_rows.append({
            "localIdentifier": spec["localIdentifier"],
            "modificationDate": spec.get("modificationDate", spec.get("creationDate", "2026-12-02T10:00:00+00:00")),
            "humanTier": spec["humanTier"],
            "overrideReason": spec.get("overrideReason", ""),
            "reviewMode": spec.get("reviewMode", "viewed"),
            "decidedAt": spec.get("decidedAt", "2026-12-26T10:00:00+00:00"),
        })
    if decision_rows:
        # Align modificationDate with batch_items
        mod_by_lid = {it["localIdentifier"]: it["modificationDate"] for it in batch_items}
        for row in decision_rows:
            row["modificationDate"] = mod_by_lid[row["localIdentifier"]]
        sid = hashlib.sha256(f"{batch_id}-sub".encode("utf-8")).hexdigest()[:32]
        rec = photos_triage.record_decisions(
            batch_id,
            {
                "batchId": batch_id,
                "submissionId": sid,
                "decisions": decision_rows,
            },
            media_root=media_root,
        )
        assert rec["ok"], f"record_decisions failed: {rec}"
    return batch_dir


class PhotoJudgeEvalTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)
        self.media_root = self.tmp / "media-root"
        self.media_root.mkdir(mode=0o700)
        self.real_home = _setup_fake_account4_home(self.tmp)
        self.temp_root = self.tmp / "viewing-temp"
        self.temp_root.mkdir(mode=0o700)
        self.fake_agy = self.tmp / "fake_agy.py"
        self.fake_agy.write_text(FAKE_EVAL_AGY, encoding="utf-8")
        os.chmod(self.fake_agy, 0o700)
        self.spec_path = self.tmp / "fake_spec.json"
        self.log_path = self.tmp / "fake_log.json"

    def tearDown(self) -> None:
        self._td.cleanup()

    def _configure_fake_agy(
        self,
        *,
        tier_by_tag: dict[str, Any] | None = None,
        default_tier: str = "可能有用",
        fail_on_calls: list[int] | None = None,
        reset_log: bool = True,
    ) -> list[str]:
        if reset_log and self.log_path.exists():
            self.log_path.unlink()
        self.spec_path.write_text(
            json.dumps(
                {
                    "log_file": str(self.log_path),
                    "tier_by_tag": tier_by_tag or {},
                    "default_tier": default_tier,
                    "fail_on_calls": fail_on_calls or [],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        os.environ["FAKE_EVAL_SPEC"] = str(self.spec_path)
        return [sys.executable, str(self.fake_agy)]

    def test_collect_viewed_only_latest_wins_excludes_ineligible_and_permissions(self) -> None:
        folder_id = f"folder:sha256:{'a' * 64}"
        _create_triage_batch(
            self.media_root,
            "batch-1",
            [
                {
                    "localIdentifier": "ASSET-AGREE/L0/001",
                    "tag": 1,
                    "suggestedTier": "可能有用",
                    "humanTier": "可能有用",
                    "reviewMode": "viewed",
                    "decidedAt": "2026-12-20T10:00:00+00:00",
                },
                {
                    "localIdentifier": "ASSET-MULTI/L0/001",
                    "tag": 2,
                    "suggestedTier": "建议删",
                    "humanTier": "可能有用",
                    "overrideReason": "第一次改留",
                    "reviewMode": "viewed",
                    "decidedAt": "2026-12-20T11:00:00+00:00",
                },
                {
                    "localIdentifier": "ASSET-BATCHMODE/L0/001",
                    "tag": 3,
                    "suggestedTier": "可能有用",
                    "humanTier": "可能有用",
                    "reviewMode": "batch",
                    "decidedAt": "2026-12-20T12:00:00+00:00",
                },
                {
                    "localIdentifier": "ASSET-SHOT/L0/001",
                    "tag": 4,
                    "isScreenshot": True,
                    "modelAllowed": False,
                    "suggestedTier": "可能有用",
                    "humanTier": "建议删",
                    "reviewMode": "viewed",
                    "decidedAt": "2026-12-20T13:00:00+00:00",
                },
                {
                    "localIdentifier": "ASSET-EXCL/L0/001",
                    "tag": 5,
                    "isScreenshot": False,
                    "modelAllowed": False,
                    "suggestedTier": "可能有用",
                    "humanTier": "特别好",
                    "reviewMode": "viewed",
                    "decidedAt": "2026-12-20T14:00:00+00:00",
                },
            ],
            prompt_version="v1.1",
        )
        # Newer trip with same ASSET-MULTI and a local_folder item
        _create_triage_batch(
            self.media_root,
            "batch-2",
            [
                {
                    "localIdentifier": "ASSET-MULTI/L0/001",
                    "tag": 2,
                    "suggestedTier": "可能有用",
                    "humanTier": "特别好",
                    "overrideReason": "第二次改特别好",
                    "reviewMode": "viewed",
                    "decidedAt": "2026-12-22T15:00:00+00:00",
                },
            ],
            prompt_version="v1.3",
        )
        _create_triage_batch(
            self.media_root,
            "batch-3-folder",
            [
                {
                    "localIdentifier": folder_id,
                    "tag": 6,
                    "suggestedTier": "建议删",
                    "humanTier": "建议删",
                    "reviewMode": "viewed",
                    "decidedAt": "2026-12-23T09:00:00+00:00",
                },
            ],
            source_kind=photos_triage.SOURCE_KIND_FOLDER,
            prompt_version="v1.3",
        )

        res = photo_judge_eval.collect_cases(media_root=self.media_root)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["total_count"], 3)
        self.assertEqual(res["added_count"], 3)
        self.assertEqual(res["skipped_batch_mode_count"], 1)
        self.assertEqual(res["skipped_ineligible_count"], 2)
        self.assertEqual(res["unreadable_batch_count"], 0)

        eval_root = self.media_root / ".desk-state" / "photo-judge-eval"
        cases_path = eval_root / "cases.json"
        self.assertEqual(stat.S_IMODE(eval_root.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((eval_root / "previews").stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(cases_path.stat().st_mode), 0o600)

        cases_doc = json.loads(cases_path.read_text(encoding="utf-8"))
        by_lid = {c["localIdentifier"]: c for c in cases_doc["cases"]}
        self.assertEqual(set(by_lid.keys()), {"ASSET-AGREE/L0/001", "ASSET-MULTI/L0/001", folder_id})
        # Same photo across multiple trips keeps latest decision
        self.assertEqual(by_lid["ASSET-MULTI/L0/001"]["humanTier"], "特别好")
        self.assertEqual(by_lid["ASSET-MULTI/L0/001"]["overrideReason"], "第二次改特别好")
        self.assertEqual(by_lid["ASSET-MULTI/L0/001"]["promptVersion"], "v1.3")
        self.assertEqual(by_lid["ASSET-MULTI/L0/001"]["batchId"], "batch-2")
        self.assertEqual(by_lid[folder_id]["sourceKind"], photos_triage.SOURCE_KIND_FOLDER)
        for c in cases_doc["cases"]:
            for key in (
                "sourceKind", "localIdentifier", "modificationDate", "suggestedTier",
                "humanTier", "overrideReason", "promptVersion", "tripId",
                "creationDate", "previewFilename", "previewSha256",
            ):
                self.assertIn(key, c)
            pfile = eval_root / "previews" / f"{c['previewSha256']}.jpg"
            self.assertTrue(pfile.is_file())
            self.assertEqual(stat.S_IMODE(pfile.stat().st_mode), 0o600)

        # Repeat collect produces no duplicates and identical hash
        res2 = photo_judge_eval.collect_cases(media_root=self.media_root)
        self.assertTrue(res2["ok"])
        self.assertEqual(res2["total_count"], 3)
        self.assertEqual(res2["added_count"], 0)
        self.assertEqual(res2["updated_count"], 0)
        self.assertEqual(res2["preserved_count"], 3)
        self.assertEqual(res2["cases_sha256"], res["cases_sha256"])

    def test_collect_preserves_cleaned_batch_and_runs_eval_plus_honest_unreadable_count(self) -> None:
        b1 = _create_triage_batch(
            self.media_root,
            "batch-clean-me",
            [
                {
                    "localIdentifier": f"ASSET-CLN-{i}/L0/001",
                    "tag": i,
                    "suggestedTier": "可能有用",
                    "humanTier": "特别好" if i == 1 else "可能有用",
                    "reviewMode": "viewed",
                    "decidedAt": f"2026-12-20T10:0{i}:00+00:00",
                }
                for i in range(1, 5)
            ],
        )
        first = photo_judge_eval.collect_cases(media_root=self.media_root)
        self.assertTrue(first["ok"])
        self.assertEqual(first["total_count"], 4)

        # Clean original batch previews AND remove the entire batch directory; add 3 unreadable batches.
        shutil.rmtree(b1)
        triage_root = photos_triage._triage_root(self.media_root)
        bad_json_dir = triage_root / "batch-corrupt-json"
        bad_json_dir.mkdir()
        (bad_json_dir / "batch.json").write_text("{not-json", encoding="utf-8")

        bad_dec_dir = _create_triage_batch(
            self.media_root,
            "batch-corrupt-decisions",
            [{"localIdentifier": "X/L0/001", "tag": 9, "suggestedTier": "可能有用"}],
        )
        (bad_dec_dir / "decisions").mkdir(exist_ok=True)
        (bad_dec_dir / "decisions" / "000001-deadbeefdeadbeefdeadbeefdeadbeef.json").write_text("bad", encoding="utf-8")

        symlink_target = self.tmp / "outside"
        symlink_target.mkdir()
        (triage_root / "batch-symlink").symlink_to(symlink_target)

        second = photo_judge_eval.collect_cases(media_root=self.media_root)
        self.assertTrue(second["ok"])
        self.assertEqual(second["total_count"], 4)
        self.assertEqual(second["preserved_count"], 4)
        self.assertEqual(second["unreadable_batch_count"], 3)
        self.assertIn("3 个批次读不出", second["message"])

        # Can still run evaluation using archived previews even after original batch was deleted!
        cli = self._configure_fake_agy(tier_by_tag={"1": "特别好"}, default_tier="可能有用")
        run_res = photo_judge_eval.run_version(
            "v1.3",
            media_root=self.media_root,
            cli_command=cli,
            real_home=self.real_home,
            temp_root=self.temp_root,
            rng=random.Random(7),
        )
        self.assertTrue(run_res["ok"], run_res)
        self.assertEqual(run_res["metrics"]["effectiveCount"], 4)
        self.assertEqual(run_res["metrics"]["matchedCount"], 4)
        self.assertEqual(run_res["metrics"]["cutFalsePositiveRateLabel"], "没有样本")

    def test_run_resumes_after_chunk_interruption_and_isolates_desk(self) -> None:
        # 76 items -> photos_viewing splits main pass into 2 chunks (60 + 16, since MIN_TAIL_CHUNK_SIZE=15).
        base_dt = datetime(2026, 11, 1, 8, 0, 0, tzinfo=timezone.utc)
        specs = [
            {
                "localIdentifier": f"ASSET-R-{i:03d}/L0/001",
                "tag": i,
                "creationDate": (base_dt + timedelta(hours=i * 4)).isoformat(),
                "suggestedTier": "可能有用",
                "humanTier": "特别好" if i <= 3 else "可能有用",
                "reviewMode": "viewed",
                "decidedAt": "2026-12-25T10:00:00+00:00",
            }
            for i in range(1, 77)
        ]
        _create_triage_batch(self.media_root, "batch-76", specs)
        c_res = photo_judge_eval.collect_cases(media_root=self.media_root)
        self.assertTrue(c_res["ok"], c_res)
        self.assertEqual(c_res["total_count"], 76)

        triage_before = sorted(p.name for p in photos_triage._triage_root(self.media_root).iterdir())

        # callNo starts at 0: call 0 is chunk 1 (succeeds); call 1 is chunk 2 (cli_failed is non-retryable, stops immediately).
        tier_map = {str(i): "特别好" for i in range(1, 4)}
        cli = self._configure_fake_agy(tier_by_tag=tier_map, fail_on_calls=[1], reset_log=True)
        interrupted = photo_judge_eval.run_version(
            "v1.3",
            media_root=self.media_root,
            cli_command=cli,
            real_home=self.real_home,
            temp_root=self.temp_root,
            rng=random.Random(11),
        )
        self.assertFalse(interrupted["ok"], interrupted)
        self.assertTrue(interrupted["resumable"], interrupted)
        self.assertEqual(interrupted["chunks_total"], 2, interrupted)
        self.assertEqual(interrupted["chunks_completed"], 1, interrupted)
        calls_after_interrupt = json.loads(self.log_path.read_text(encoding="utf-8"))
        self.assertEqual([c["callNo"] for c in calls_after_interrupt], [0, 1])
        self.assertEqual(calls_after_interrupt[0]["rowCount"], 60 + photos_viewing.CANARY_MAIN_COUNT)
        self.assertEqual(calls_after_interrupt[1]["rowCount"], 16 + photos_viewing.CANARY_MAIN_COUNT)

        # Resume same version without resetting log; chunk 1 must NOT run again!
        cli_resume = self._configure_fake_agy(tier_by_tag=tier_map, fail_on_calls=[], reset_log=False)
        with mock.patch("intake.photos_viewing.view_batch", wraps=photos_viewing.view_batch) as spy_view, \
                mock.patch("intake.photos_triage.apply_opinions", wraps=photos_triage.apply_opinions) as spy_apply:
            resumed = photo_judge_eval.run_version(
                "v1.3",
                media_root=self.media_root,
                cli_command=cli_resume,
                real_home=self.real_home,
                temp_root=self.temp_root,
                rng=random.Random(11),
            )
        self.assertTrue(resumed["ok"], resumed)
        self.assertTrue(resumed["resumed"])
        self.assertFalse(resumed["reused"])
        self.assertEqual(spy_view.call_count, 1)
        self.assertEqual(spy_apply.call_count, 1)

        calls_total = json.loads(self.log_path.read_text(encoding="utf-8"))
        # Retry chunk 2, then recheck three best photos with three distractors.
        self.assertEqual([c["callNo"] for c in calls_total], [0, 1, 2, 3])
        self.assertEqual(calls_total[2]["rowCount"], 16 + photos_viewing.CANARY_MAIN_COUNT)
        self.assertEqual(calls_total[3]["rowCount"], 6 + photos_viewing.CANARY_MAIN_COUNT)
        self.assertEqual(resumed["metrics"]["effectiveCount"], 76)
        self.assertEqual(resumed["metrics"]["matchedCount"], 76)

        # Isolated desk: real media_root triage directory was never touched!
        triage_after = sorted(p.name for p in photos_triage._triage_root(self.media_root).iterdir())
        self.assertEqual(triage_before, triage_after)

    def test_compare_rejects_mismatched_rules_or_cases_and_changed_cases_requires_rerun(self) -> None:
        specs = [
            {
                "localIdentifier": f"ASSET-CMP-{i:02d}/L0/001",
                "tag": i,
                "suggestedTier": "可能有用",
                "humanTier": "可能有用",
                "reviewMode": "viewed",
                "decidedAt": "2026-12-25T10:00:00+00:00",
            }
            for i in range(1, 6)
        ]
        _create_triage_batch(self.media_root, "batch-cmp", specs)
        self.assertTrue(photo_judge_eval.collect_cases(media_root=self.media_root)["ok"])

        rule_a = [{"ruleId": "a" * 32, "text": "逆光剪影也保留", "createdAt": "2026-12-20T00:00:00Z"}]
        rule_b = [{"ruleId": "b" * 32, "text": "模糊一律建议删", "createdAt": "2026-12-21T00:00:00Z"}]
        cli = self._configure_fake_agy(default_tier="可能有用")

        r1 = photo_judge_eval.run_version(
            "v1.1",
            media_root=self.media_root,
            rules=rule_a,
            cli_command=cli,
            real_home=self.real_home,
            temp_root=self.temp_root,
            rng=random.Random(3),
        )
        r3 = photo_judge_eval.run_version(
            "v1.3",
            media_root=self.media_root,
            rules=rule_b,
            cli_command=cli,
            real_home=self.real_home,
            temp_root=self.temp_root,
            rng=random.Random(3),
        )
        self.assertTrue(r1["ok"] and r3["ok"])

        # Mismatched rules snapshot -> refused
        cmp_bad_rules = photo_judge_eval.compare_versions("v1.1", "v1.3", media_root=self.media_root)
        self.assertFalse(cmp_bad_rules["ok"])
        self.assertEqual(cmp_bad_rules["code"], "rules_mismatch")
        self.assertIn("规则快照不同", cmp_bad_rules["message"])

        # Re-run v1.3 with rule_a -> compare succeeds
        r3_same = photo_judge_eval.run_version(
            "v1.3",
            media_root=self.media_root,
            rules=rule_a,
            cli_command=cli,
            real_home=self.real_home,
            temp_root=self.temp_root,
            rng=random.Random(3),
        )
        self.assertTrue(r3_same["ok"])
        self.assertEqual(r3_same.get("restarted_reason"), "rules_changed")
        cmp_ok = photo_judge_eval.compare_versions("v1.1", "v1.3", media_root=self.media_root)
        self.assertTrue(cmp_ok["ok"], cmp_ok)

        # Now add a new case -> cases.json changes -> compare & activate MUST reject stale results!
        _create_triage_batch(
            self.media_root,
            "batch-cmp-extra",
            [{
                "localIdentifier": "ASSET-CMP-99/L0/001",
                "tag": 99,
                "suggestedTier": "可能有用",
                "humanTier": "特别好",
                "reviewMode": "viewed",
                "decidedAt": "2026-12-26T10:00:00+00:00",
            }],
        )
        self.assertTrue(photo_judge_eval.collect_cases(media_root=self.media_root)["ok"])
        cmp_stale = photo_judge_eval.compare_versions("v1.1", "v1.3", media_root=self.media_root)
        self.assertFalse(cmp_stale["ok"])
        self.assertEqual(cmp_stale["code"], "cases_changed")

        # Re-run only v1.3 on new cases -> v1.1 vs v1.3 now differ in casesSha256 -> cases_mismatch!
        r3_new = photo_judge_eval.run_version(
            "v1.3",
            media_root=self.media_root,
            rules=rule_a,
            cli_command=cli,
            real_home=self.real_home,
            temp_root=self.temp_root,
            rng=random.Random(3),
        )
        self.assertTrue(r3_new["ok"])
        self.assertFalse(r3_new["reused"])
        self.assertEqual(r3_new.get("restarted_reason"), "cases_changed")
        cmp_diff_cases = photo_judge_eval.compare_versions("v1.1", "v1.3", media_root=self.media_root)
        self.assertFalse(cmp_diff_cases["ok"])
        self.assertEqual(cmp_diff_cases["code"], "cases_mismatch")
        self.assertIn("对照集不同", cmp_diff_cases["message"])

    def test_activate_gates_count_regression_missing_results_and_2pct_warning(self) -> None:
        # Start with 29 cases -> insufficient_cases (short by 1).
        specs_29 = [
            {
                "localIdentifier": f"ASSET-G-{i:02d}/L0/001",
                "tag": i,
                "suggestedTier": "可能有用",
                "humanTier": (
                    "特别好" if i <= 2 else ("建议删" if i in (3, 4, 5) else "可能有用")
                ),
                "reviewMode": "viewed",
                "decidedAt": "2026-12-25T10:00:00+00:00",
            }
            for i in range(1, 30)
        ]
        _create_triage_batch(self.media_root, "batch-29", specs_29)
        self.assertTrue(photo_judge_eval.collect_cases(media_root=self.media_root)["ok"])

        # Seed active-version.json as v1.1 so activate compares v1.3 against v1.1.
        eval_root = self.media_root / ".desk-state" / "photo-judge-eval"
        (eval_root / "active-version.json").write_text(
            json.dumps({"schemaVersion": 1, "version": "v1.1"}, ensure_ascii=False),
            encoding="utf-8",
        )
        os.chmod(eval_root / "active-version.json", 0o600)

        cli = self._configure_fake_agy(default_tier="可能有用")
        r29_1 = photo_judge_eval.run_version("v1.1", media_root=self.media_root, cli_command=cli, real_home=self.real_home, temp_root=self.temp_root, rng=random.Random(1))
        self.assertTrue(r29_1["ok"], r29_1)
        r29_3 = photo_judge_eval.run_version("v1.3", media_root=self.media_root, cli_command=cli, real_home=self.real_home, temp_root=self.temp_root, rng=random.Random(1))
        self.assertTrue(r29_3["ok"], r29_3)

        act_29 = photo_judge_eval.activate_version("v1.3", media_root=self.media_root)
        self.assertFalse(act_29["ok"])
        self.assertEqual(act_29["code"], "insufficient_cases")
        self.assertEqual(act_29["short_by"], 1)
        self.assertIn("还差 1 张", act_29["message"])

        # Add 30th case -> reaches 30 threshold.
        _create_triage_batch(
            self.media_root,
            "batch-30",
            [{
                "localIdentifier": "ASSET-G-30/L0/001",
                "tag": 30,
                "suggestedTier": "可能有用",
                "humanTier": "可能有用",
                "reviewMode": "viewed",
                "decidedAt": "2026-12-25T11:00:00+00:00",
            }],
        )
        c30 = photo_judge_eval.collect_cases(media_root=self.media_root)
        self.assertTrue(c30["ok"], c30)

        # Run v1.1 (baseline): tags 1,2=特别好, tags 3,4,5=建议删, tag 6=建议删 (1 FP out of 4 cuts = 25% > 2%), rest=可能有用 -> 29/30 matched, 1 cut FP.
        base_map = {"1": "特别好", "2": "特别好", "3": "建议删", "4": "建议删", "5": "建议删", "6": "建议删"}
        cli_base = self._configure_fake_agy(tier_by_tag=base_map, default_tier="可能有用")
        r_base = photo_judge_eval.run_version("v1.1", media_root=self.media_root, cli_command=cli_base, real_home=self.real_home, temp_root=self.temp_root, rng=random.Random(2))
        self.assertTrue(r_base["ok"], r_base)
        self.assertEqual(r_base["metrics"]["matchedCount"], 29)
        self.assertEqual(r_base["metrics"]["cutFalsePositiveCount"], 1)

        # Case A: v1.3 has lower match rate (28/30) -> refused!
        worse_map = {"1": "特别好", "2": "可能有用", "3": "建议删", "4": "建议删", "5": "建议删", "6": "建议删"}
        cli_worse = self._configure_fake_agy(tier_by_tag=worse_map, default_tier="可能有用")
        r_worse = photo_judge_eval.run_version("v1.3", media_root=self.media_root, cli_command=cli_worse, real_home=self.real_home, temp_root=self.temp_root, rng=random.Random(2), rerun=True)
        self.assertTrue(r_worse["ok"], r_worse)
        act_worse = photo_judge_eval.activate_version("v1.3", media_root=self.media_root)
        self.assertFalse(act_worse["ok"])
        self.assertEqual(act_worse["code"], "regression_detected")

        # Case B: v1.3 has MORE cut false positives (2 > 1) -> refused!
        more_fp_map = {"1": "特别好", "2": "特别好", "3": "建议删", "4": "建议删", "5": "建议删", "6": "建议删", "7": "建议删"}
        cli_fp = self._configure_fake_agy(tier_by_tag=more_fp_map, default_tier="可能有用")
        r_fp = photo_judge_eval.run_version("v1.3", media_root=self.media_root, cli_command=cli_fp, real_home=self.real_home, temp_root=self.temp_root, rng=random.Random(2), rerun=True)
        self.assertTrue(r_fp["ok"], r_fp)
        act_fp = photo_judge_eval.activate_version("v1.3", media_root=self.media_root)
        self.assertFalse(act_fp["ok"])
        self.assertEqual(act_fp["code"], "regression_detected")

        # Case C: v1.3 matches 29/30 with 1 cut FP (rate 25% > 2%, same FP count as base, also tests missedCut + best over-report).
        # Let's make tag 1=特别好, tag 2=特别好, tag 10=特别好 (1 best over-report -> wait, keep 29/30 by fixing tag 6? No: tag 1,2=特别好, tag 3,4=建议删, tag 5=可能有用 (1 missed cut), tag 6=建议删 (1 FP) -> 28/30, so instead keep 29/30: tag 1,2=特别好, tag 3,4,5=建议删, tag 6=建议删 -> 29/30, 1 FP/4 cuts = 25% > 2%!).
        cli_ok_warn = self._configure_fake_agy(tier_by_tag=base_map, default_tier="可能有用")
        r_ok = photo_judge_eval.run_version("v1.3", media_root=self.media_root, cli_command=cli_ok_warn, real_home=self.real_home, temp_root=self.temp_root, rng=random.Random(2), rerun=True)
        self.assertTrue(r_ok["ok"], r_ok)
        self.assertTrue(r_ok["metrics"]["cutFalsePositiveOver2Pct"])

        # Sub-case: simulate 1 missing model result in results.json -> MUST block activate!
        v13_res_path = eval_root / "runs" / "v1.3" / "results.json"
        orig_doc = json.loads(v13_res_path.read_text(encoding="utf-8"))
        tampered = json.loads(json.dumps(orig_doc))
        tampered["items"][-1]["modelResultMissing"] = True
        tampered["items"][-1]["predictedTier"] = None
        v13_res_path.write_text(json.dumps(tampered, ensure_ascii=False, indent=2), encoding="utf-8")
        act_missing = photo_judge_eval.activate_version("v1.3", media_root=self.media_root)
        self.assertFalse(act_missing["ok"])
        self.assertEqual(act_missing["code"], "missing_model_results")
        # Restore intact results.json
        v13_res_path.write_text(json.dumps(orig_doc, ensure_ascii=False, indent=2), encoding="utf-8")

        # Now activate succeeds even with >2% warning (warn only, never block!)
        act_ok = photo_judge_eval.activate_version("v1.3", media_root=self.media_root)
        self.assertTrue(act_ok["ok"], act_ok)
        self.assertTrue(act_ok["warnings"])
        self.assertIn("超过 2%", act_ok["message"])

        active_doc = json.loads((eval_root / "active-version.json").read_text(encoding="utf-8"))
        self.assertEqual(stat.S_IMODE((eval_root / "active-version.json").stat().st_mode), 0o600)
        self.assertEqual(active_doc["version"], "v1.3")
        self.assertEqual(active_doc["previousVersion"], "v1.1")
        self.assertIn("activatedAt", active_doc)
        self.assertEqual(active_doc["baseMetrics"]["matchedCount"], 29)
        self.assertEqual(active_doc["newMetrics"]["matchedCount"], 29)

    def test_metrics_missed_cut_best_over_report_and_zero_cut_denominator(self) -> None:
        items = [
            {"humanTier": "特别好", "predictedTier": "特别好", "modelResultMissing": False},
            {"humanTier": "可能有用", "predictedTier": "特别好", "modelResultMissing": False},  # best over-predicted
            {"humanTier": "建议删", "predictedTier": "可能有用", "modelResultMissing": False},  # missed cut
            {"humanTier": "可能有用", "predictedTier": None, "modelResultMissing": True},       # missing result
        ]
        m = photo_judge_eval._compute_metrics(items)
        self.assertEqual(m["totalCases"], 4)
        self.assertEqual(m["effectiveCount"], 3)
        self.assertEqual(m["missingResultCount"], 1)
        self.assertEqual(m["matchedCount"], 1)
        self.assertEqual(m["predictedCutCount"], 0)
        self.assertIsNone(m["cutFalsePositiveRate"])
        self.assertEqual(m["cutFalsePositiveRateLabel"], "没有样本")
        self.assertEqual(m["missedCutCount"], 1)
        self.assertEqual(m["bestMatchedCount"], 1)
        self.assertEqual(m["bestOverPredictedCount"], 1)

    def test_cli_help_collect_json_and_one_sentence_output(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        help_proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "intake" / "photo_judge_eval.py"), "--help"],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        self.assertEqual(help_proc.returncode, 0, help_proc.stderr)

        _create_triage_batch(
            self.media_root,
            "batch-cli",
            [{
                "localIdentifier": "ASSET-CLI-1/L0/001",
                "tag": 1,
                "suggestedTier": "可能有用",
                "humanTier": "可能有用",
                "reviewMode": "viewed",
                "decidedAt": "2026-12-25T10:00:00+00:00",
            }],
        )
        plain = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "intake" / "photo_judge_eval.py"),
                "collect",
                "--media-root",
                str(self.media_root),
            ],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        self.assertEqual(plain.returncode, 0, plain.stderr)
        lines = [ln for ln in plain.stdout.splitlines() if ln.strip()]
        self.assertEqual(len(lines), 1)

        as_json = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "intake" / "photo_judge_eval.py"),
                "collect",
                "--media-root",
                str(self.media_root),
                "--json",
            ],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        self.assertEqual(as_json.returncode, 0, as_json.stderr)
        payload = json.loads(as_json.stdout)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["total_count"], 1)


if __name__ == "__main__":
    unittest.main()

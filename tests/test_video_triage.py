"""Tests for scripts/intake/video_triage.py (Unit C: video segment triage)."""
from __future__ import annotations

import csv
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from media import file_sha256

FAKE_VIDEO_VIEWER_CLI = textwrap.dedent(
    '''\
    #!/usr/bin/env python3
    """Fake viewer CLI for video_triage tests: inspects contact sheets & writes 结果.json."""
    from __future__ import annotations

    import csv
    import json
    import os
    import sys
    from pathlib import Path

    from PIL import Image

    PALETTE = {
        "红": (220, 38, 38),
        "蓝": (30, 90, 230),
        "绿": (28, 165, 65),
        "黄": (240, 205, 20),
        "紫": (148, 52, 202),
    }

    def _detect_color(rgb: tuple[int, int, int]) -> str:
        return min(
            PALETTE.items(),
            key=lambda kv: sum((kv[1][i] - rgb[i]) ** 2 for i in range(3)),
        )[0]

    def _detect_cell_color_and_shape(img: Image.Image) -> tuple[str, str]:
        # Sample the first cell (top-left 1/4 x 1/4 of the 4x4 sheet)
        cw = img.width // 4
        ch = img.height // 4
        px = img.load()
        fg = [
            (x, y, px[x, y])
            for y in range(28, ch - 6, 2)
            for x in range(6, cw - 6, 2)
            if abs(px[x, y][0] - 245) + abs(px[x, y][1] - 245) + abs(px[x, y][2] - 245) > 55
        ]
        if not fg:
            return "红", "圆"
        mid = fg[len(fg) // 2]
        cname = _detect_color(mid[2])
        xs = [p[0] for p in fg]
        ys = [p[1] for p in fg]
        bw = max(1, max(xs) - min(xs))
        bh = max(1, max(ys) - min(ys))
        ratio = (len(fg) * 4.0) / float(bw * bh)
        top_w = len({x for x, y, _ in fg if y < min(ys) + bh * 0.2})
        bot_w = len({x for x, y, _ in fg if y > max(ys) - bh * 0.2})
        if ratio > 0.90:
            sname = "方"
        elif ratio > 0.65:
            sname = "圆"
        elif bot_w > top_w * 2.2 and ratio > 0.40:
            sname = "三角"
        else:
            sname = "星"
        return cname, sname

    def _build_valid_segments(range_start: int, range_end: int, *, seam_merge: bool = False) -> list[dict]:
        total = range_end - range_start
        if total <= 60_000:
            mid = range_start + total // 2
            return [{
                "startMs": range_start,
                "endMs": range_end,
                "line": "跑道热身准备",
                "tier": "可能有用",
                "reason": "画面清楚动作完整可作铺垫",
                "flaw": "无",
                "bestMs": mid,
            }]
        segs = []
        cursor = range_start
        idx = 0
        # For 25-min seam merge verification, make segments right before/after 768000 share line/tier/flaw
        # with combined length <= 120_000 ms (e.g. 48s + 48s = 96s).
        step = 60_000
        while cursor < range_end:
            if seam_merge and range_end == 768_000 and cursor == 720_000:
                end = 768_000
                segs.append({
                    "startMs": cursor,
                    "endMs": end,
                    "line": "海边日落慢走",
                    "tier": "特别好",
                    "reason": "光线构图很稳表情自然",
                    "flaw": "无",
                    "bestMs": 744_000,
                })
                cursor = end
                continue
            if seam_merge and range_start == 768_000 and cursor == 768_000:
                end = min(range_end, 768_000 + 48_000)
                segs.append({
                    "startMs": cursor,
                    "endMs": end,
                    "line": "海边日落慢走",
                    "tier": "特别好",
                    "reason": "光线构图很稳表情自然",
                    "flaw": "无",
                    "bestMs": 790_000,
                })
                cursor = end
                continue
            end = min(range_end, cursor + step)
            if seam_merge and range_end == 768_000 and end > 720_000 and cursor < 720_000:
                end = 720_000
            idx += 1
            segs.append({
                "startMs": cursor,
                "endMs": end,
                "line": f"第{idx}段户外记录",
                "tier": "可能有用" if idx % 3 != 0 else "特别好",
                "reason": "动作完整画面清楚",
                "flaw": "无",
                "bestMs": cursor + (end - cursor) // 2,
            })
            cursor = end
        return segs

    def main() -> int:
        cwd = Path.cwd()
        log_path = Path(os.environ["FAKE_VT_LOG"])
        mode = os.environ.get("FAKE_VT_MODE", "normal")
        calls = json.loads(log_path.read_text(encoding="utf-8")) if log_path.exists() else []

        with (cwd / "清单.csv").open("r", encoding="utf-8", newline="") as fh:
            rows = list(csv.DictReader(fh))

        real_rows = [r for r in rows if r.get("用途") == "视频拼图"]
        canary_rows = [r for r in rows if r.get("用途") == "核对图"]
        range_start = min(int(r["开始毫秒"]) for r in real_rows)
        range_end = max(int(r["结束毫秒"]) for r in real_rows)

        exif_nonempty = []
        image_sizes = []
        for r in rows:
            p = cwd / "图" / f"{r['编号']}.jpg"
            with Image.open(p) as im:
                im.load()
                image_sizes.append(list(im.size))
                if len(im.getexif()) > 0:
                    exif_nonempty.append(r["编号"])

        call_no = len(calls) + 1
        calls.append({
            "callNo": call_no,
            "mode": mode,
            "totalImages": len(rows),
            "realSheets": len(real_rows),
            "canarySheets": len(canary_rows),
            "codes": [r["编号"] for r in rows],
            "rangeStart": range_start,
            "rangeEnd": range_end,
            "exifNonEmpty": exif_nonempty,
            "imageSizes": image_sizes,
            "csvText": (cwd / "清单.csv").read_text(encoding="utf-8"),
            "tool": os.environ.get("HARNESS_AGENT_TOOL"),
            "account": os.environ.get("HARNESS_AGENT_ACCOUNT"),
            "hasLocalMediaRoot": "LOCAL_MEDIA_ROOT" in os.environ,
        })
        log_path.write_text(json.dumps(calls, ensure_ascii=False, indent=2), encoding="utf-8")

        if mode == "interrupt_on_second_call" and call_no == 2:
            return 130

        sheets_out = []
        for r in rows:
            code = r["编号"]
            p = cwd / "图" / f"{code}.jpg"
            if r.get("用途") == "核对图":
                with Image.open(p) as im:
                    im.load()
                    cname, sname = _detect_cell_color_and_shape(im)
                if mode == "canary_wrong":
                    cname = "黑"
                sheets_out.append({"n": code, "seen": f"{cname}色{sname}形拼图"})
            else:
                sheets_out.append({"n": code, "seen": "户外运动拼图"})

        if mode == "gap":
            segs = [
                {
                    "startMs": range_start,
                    "endMs": range_start + 15_000,
                    "line": "开头准备",
                    "tier": "可能有用",
                    "reason": "清楚",
                    "flaw": "无",
                    "bestMs": range_start + 7_000,
                },
                {
                    "startMs": range_start + 20_000,
                    "endMs": range_end,
                    "line": "后段继续",
                    "tier": "可能有用",
                    "reason": "清楚",
                    "flaw": "无",
                    "bestMs": range_start + 25_000,
                },
            ]
        elif mode == "gap_then_valid":
            if call_no == 1:
                segs = [
                    {
                        "startMs": range_start,
                        "endMs": range_start + 10_000,
                        "line": "缺漏片段",
                        "tier": "可能有用",
                        "reason": "清楚",
                        "flaw": "无",
                        "bestMs": range_start + 5_000,
                    }
                ]
            else:
                segs = _build_valid_segments(range_start, range_end)
        elif mode == "overlap":
            segs = [
                {
                    "startMs": range_start,
                    "endMs": range_start + 25_000,
                    "line": "前段",
                    "tier": "可能有用",
                    "reason": "清楚",
                    "flaw": "无",
                    "bestMs": range_start + 10_000,
                },
                {
                    "startMs": range_start + 20_000,
                    "endMs": range_end,
                    "line": "重叠后段",
                    "tier": "可能有用",
                    "reason": "清楚",
                    "flaw": "无",
                    "bestMs": range_start + 30_000,
                },
            ]
        elif mode == "too_long":
            segs = [
                {
                    "startMs": range_start,
                    "endMs": range_start + 130_000,
                    "line": "超长单段",
                    "tier": "可能有用",
                    "reason": "清楚",
                    "flaw": "无",
                    "bestMs": range_start + 60_000,
                },
                {
                    "startMs": range_start + 130_000,
                    "endMs": range_end,
                    "line": "尾段",
                    "tier": "可能有用",
                    "reason": "清楚",
                    "flaw": "无",
                    "bestMs": range_start + 150_000,
                },
            ]
        elif mode == "exceeds_duration":
            segs = [
                {
                    "startMs": range_start,
                    "endMs": range_end + 5_000,
                    "line": "超出时长段",
                    "tier": "可能有用",
                    "reason": "清楚",
                    "flaw": "无",
                    "bestMs": range_start + 10_000,
                }
            ]
        elif mode == "delete_without_flaw":
            segs = [
                {
                    "startMs": range_start,
                    "endMs": range_end,
                    "line": "普通走路",
                    "tier": "建议删",
                    "reason": "普通",
                    "flaw": "无",
                    "bestMs": range_start + 1_000,
                }
            ]
        elif mode == "bad_best_ms":
            segs = [
                {
                    "startMs": range_start,
                    "endMs": range_end,
                    "line": "普通走路",
                    "tier": "可能有用",
                    "reason": "清楚",
                    "flaw": "无",
                    "bestMs": range_end + 500,
                }
            ]
        elif mode == "delete_with_ground_flaw":
            segs = [
                {
                    "startMs": range_start,
                    "endMs": range_end,
                    "line": "镜头一直朝地",
                    "tier": "建议删",
                    "reason": "全程拍地面无有效画面",
                    "flaw": "朝地",
                    "bestMs": range_start + (range_end - range_start) // 2,
                }
            ]
        elif mode == "seam_merge":
            segs = _build_valid_segments(range_start, range_end, seam_merge=True)
        else:
            segs = _build_valid_segments(range_start, range_end)

        payload = {"sheets": sheets_out, "segments": segs}
        (cwd / "结果.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return 0

    if __name__ == "__main__":
        raise SystemExit(main())
    '''
)


def _make_synthetic_video(dest: Path, *, duration_s: float, fps: int = 2, color: str = "blue") -> Path:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise unittest.SkipTest("ffmpeg is required")
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg,
        "-y",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        f"color=c={color}:s=96x64:r={fps}:d={duration_s}",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-g",
        str(max(1, fps * 4)),
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        str(dest),
    ]
    subprocess.run(cmd, check=True, capture_output=True)
    return dest


class VideoTriageTests(unittest.TestCase):
    _shared_td: tempfile.TemporaryDirectory[str]
    _shared_clips: dict[str, Path]

    @classmethod
    def setUpClass(cls) -> None:
        cls._shared_td = tempfile.TemporaryDirectory()
        base = Path(cls._shared_td.name)
        cls._shared_clips = {
            "6s": _make_synthetic_video(base / "clip_6s.mp4", duration_s=6.0, fps=2, color="blue"),
            "6s_alt": _make_synthetic_video(base / "clip_6s_alt.mp4", duration_s=6.0, fps=2, color="red"),
            "40s": _make_synthetic_video(base / "clip_40s.mp4", duration_s=40.0, fps=2, color="green"),
            "3m": _make_synthetic_video(base / "clip_3m.mp4", duration_s=180.0, fps=1, color="orange"),
            "24m": _make_synthetic_video(base / "clip_24m.mp4", duration_s=1440.0, fps=1, color="purple"),
            "25m": _make_synthetic_video(base / "clip_25m.mp4", duration_s=1500.0, fps=1, color="cyan"),
        }

    @classmethod
    def tearDownClass(cls) -> None:
        cls._shared_td.cleanup()

    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)
        self.media_root = self.tmp / "media-root"
        self.media_root.mkdir(mode=0o700)
        self.temp_root = self.tmp / "vt-temp"
        self.real_home = self.tmp / "fake-home"
        (self.real_home / ".agy-account4").mkdir(parents=True)
        (self.real_home / ".claude-account3").mkdir(parents=True)
        (self.real_home / ".codex-account2").mkdir(parents=True)
        self.fake_cli = self.tmp / "fake_vt_cli.py"
        self.fake_cli.write_text(FAKE_VIDEO_VIEWER_CLI, encoding="utf-8")
        self.fake_cli.chmod(0o755)
        self.log_path = self.tmp / "vt_log.json"

    def tearDown(self) -> None:
        self._td.cleanup()

    def _install_clip(self, key: str, rel_path: str) -> Path:
        dest = self.media_root / rel_path
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(self._shared_clips[key], dest)
        return dest

    def _write_manifest(self, items: list[dict[str, Any]], name: str = "videos.json") -> Path:
        path = self.tmp / name
        path.write_text(json.dumps({"items": items}, ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    def _run_with_mode(
        self,
        list_path: Path,
        batch_id: str,
        *,
        mode: str = "normal",
        viewer_id: str | None = None,
        rerun: bool = False,
        retry_failed: bool = False,
    ) -> dict[str, Any]:
        from intake import video_triage

        prev_log = os.environ.get("FAKE_VT_LOG")
        prev_mode = os.environ.get("FAKE_VT_MODE")
        os.environ["FAKE_VT_LOG"] = str(self.log_path)
        os.environ["FAKE_VT_MODE"] = mode
        kwargs: dict[str, Any] = {
            "media_root": self.media_root,
            "viewer_id": viewer_id,
            "rerun": rerun,
            "cli_command": [sys.executable, str(self.fake_cli)],
            "real_home": self.real_home,
            "temp_root": self.temp_root,
            "rng_seed": 42,
            "use_agent_proxy": False,
        }
        if retry_failed:
            kwargs["retry_failed"] = True
        try:
            return video_triage.run_batch(list_path, batch_id, **kwargs)
        finally:
            if prev_log is None:
                os.environ.pop("FAKE_VT_LOG", None)
            else:
                os.environ["FAKE_VT_LOG"] = prev_log
            if prev_mode is None:
                os.environ.pop("FAKE_VT_MODE", None)
            else:
                os.environ["FAKE_VT_MODE"] = prev_mode

    def _read_calls(self) -> list[dict[str, Any]]:
        if not self.log_path.exists():
            return []
        return json.loads(self.log_path.read_text(encoding="utf-8"))

    def test_four_durations_sheet_counts_seam_merge_and_export(self) -> None:
        from intake import video_triage

        p6 = self._install_clip("6s", "clips/s01_6s.mp4")
        p40 = self._install_clip("40s", "clips/s02_40s.mp4")
        p3m = self._install_clip("3m", "clips/s03_3m.mp4")
        p25m = self._install_clip("25m", "clips/s04_25m.mp4")
        hashes_before = {p: file_sha256(p) for p in (p6, p40, p3m, p25m)}

        manifest = self._write_manifest([
            {"source": "local", "relativePath": "clips/s01_6s.mp4", "durationMs": 6_000},
            {"source": "local", "relativePath": "clips/s02_40s.mp4", "durationMs": 40_000},
            {"source": "local", "relativePath": "clips/s03_3m.mp4", "durationMs": 180_000},
            {"source": "local", "relativePath": "clips/s04_25m.mp4", "durationMs": 1_500_000},
        ])

        res = self._run_with_mode(manifest, "batch-4dur", mode="seam_merge")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["counts"]["total"], 4)
        self.assertEqual(res["counts"]["done"], 4)
        self.assertEqual(res["counts"]["unreadable"], 0)
        self.assertEqual(res["viewerId"], "ags-4")
        self.assertEqual(res["promptVersion"], "v1")
        self.assertFalse(res["audioReviewed"])

        # Original files untouched
        for p, h in hashes_before.items():
            self.assertEqual(file_sha256(p), h)

        # Call sheet counts: 6s -> 1 sheet, 40s -> 2 sheets, 3m -> 6 sheets, 25m -> 2 parts (12 + 12 sheets)
        calls = self._read_calls()
        self.assertEqual(len(calls), 5)
        self.assertEqual([c["realSheets"] for c in calls], [1, 2, 6, 12, 12])
        self.assertEqual([c["canarySheets"] for c in calls], [1, 1, 1, 1, 1])
        for c in calls:
            self.assertLessEqual(c["realSheets"], 40)
            self.assertEqual(c["exifNonEmpty"], [])
            self.assertFalse(c["hasLocalMediaRoot"])
            self.assertNotIn(str(self.media_root), c["csvText"])
            self.assertNotIn("s01_6s.mp4", c["csvText"])
            self.assertNotIn("s04_25m.mp4", c["csvText"])
        # Verify 25m split ranges meet cleanly at 768_000
        self.assertEqual((calls[3]["rangeStart"], calls[3]["rangeEnd"]), (0, 768_000))
        self.assertEqual((calls[4]["rangeStart"], calls[4]["rangeEnd"]), (768_000, 1_500_000))

        # Verify persisted batch.json under .desk-state/video-triage/<batch>/
        batch_file = self.media_root / ".desk-state" / "video-triage" / "batch-4dur" / "batch.json"
        self.assertTrue(batch_file.is_file())
        saved = json.loads(batch_file.read_text(encoding="utf-8"))
        self.assertEqual(saved["promptVersion"], "v1")
        self.assertEqual(saved["viewerId"], "ags-4")
        self.assertEqual(saved["model"], "gemini-helium-high")
        self.assertFalse(saved["audioReviewed"])

        by_path = {v["relativePath"]: v for v in saved["videos"]}
        # Check 25m seam merge: [720_000, 768_000] + [768_000, 816_000] merged into [720_000, 816_000]
        segs_25m = by_path["clips/s04_25m.mp4"]["segments"]
        self.assertEqual(segs_25m[0]["startMs"], 0)
        self.assertEqual(segs_25m[-1]["endMs"], 1_500_000)
        merged_seam = [s for s in segs_25m if s["startMs"] == 720_000 and s["endMs"] == 816_000]
        self.assertEqual(len(merged_seam), 1)
        self.assertEqual(merged_seam[0]["line"], "海边日落慢走")
        for seg in segs_25m:
            self.assertLessEqual(seg["endMs"] - seg["startMs"], 120_000)

        # Verify status & export without local absolute paths
        st = video_triage.batch_status("batch-4dur", media_root=self.media_root)
        self.assertTrue(st["ok"])
        self.assertEqual(st["counts"]["done"], 4)

        exp = video_triage.export_batch("batch-4dur", media_root=self.media_root)
        self.assertTrue(exp["ok"])
        exp_path = self.media_root / ".desk-state" / "video-triage" / "batch-4dur" / "export.json"
        self.assertTrue(exp_path.is_file())
        exp_text = exp_path.read_text(encoding="utf-8")
        self.assertNotIn(str(self.media_root), exp_text)
        self.assertNotIn(str(self.tmp), exp_text)
        exp_doc = json.loads(exp_text)
        self.assertEqual(exp_doc["batchId"], "batch-4dur")
        self.assertEqual(exp_doc["promptVersion"], "v1")
        self.assertFalse(exp_doc["audioReviewed"])
        self.assertEqual(len(exp_doc["videos"]), 4)

        # Temp workspaces cleaned up
        if self.temp_root.exists():
            leftovers = [p for p in self.temp_root.iterdir() if p.name.startswith("run-")]
            self.assertEqual(leftovers, [])

    def test_invalid_segments_gap_overlap_too_long_exceeds_duration(self) -> None:
        self._install_clip("40s", "clips/v40.mp4")
        self._install_clip("3m", "clips/v3m.mp4")

        cases = [
            ("gap", "clips/v40.mp4", 40_000, "segment_gap"),
            ("overlap", "clips/v40.mp4", 40_000, "segment_overlap"),
            ("too_long", "clips/v3m.mp4", 180_000, "segment_too_long"),
            ("exceeds_duration", "clips/v40.mp4", 40_000, "segment_out_of_bounds"),
        ]
        for mode, rel_path, dur_ms, expected_err in cases:
            with self.subTest(mode=mode):
                if self.log_path.exists():
                    self.log_path.unlink()
                manifest = self._write_manifest(
                    [{"source": "local", "relativePath": rel_path, "durationMs": dur_ms}],
                    name=f"list_{mode}.json",
                )
                res = self._run_with_mode(manifest, f"batch-{mode}", mode=mode)
                self.assertTrue(res["ok"], res)
                self.assertEqual(res["counts"]["unparsed"], 1)
                self.assertEqual(res["counts"]["done"], 0)
                # Retried once => 2 total viewing calls
                self.assertEqual(len(self._read_calls()), 2)
                vid = res["videos"][0]
                self.assertEqual(vid["status"], "unparsed")
                self.assertEqual(vid["reason"], "没看懂在哪切")
                self.assertEqual(vid["errorCode"], expected_err)
                self.assertEqual(vid["attempts"], 2)
                # Never fabricates fake even splits
                self.assertEqual(vid["segments"], [])

    def test_retry_once_recovers_and_flaw_bestms_rules(self) -> None:
        self._install_clip("40s", "clips/v40.mp4")
        manifest = self._write_manifest([
            {"source": "local", "relativePath": "clips/v40.mp4", "durationMs": 40_000},
        ])

        # First attempt has gap, second succeeds
        res = self._run_with_mode(manifest, "batch-retry-ok", mode="gap_then_valid")
        self.assertTrue(res["ok"])
        self.assertEqual(res["counts"]["done"], 1)
        self.assertEqual(res["videos"][0]["attempts"], 2)
        self.assertEqual(len(self._read_calls()), 2)

        # tier="建议删" with flaw="无" rejected
        self.log_path.unlink(missing_ok=True)
        res_flaw = self._run_with_mode(manifest, "batch-bad-flaw", mode="delete_without_flaw")
        self.assertEqual(res_flaw["videos"][0]["status"], "unparsed")
        self.assertEqual(res_flaw["videos"][0]["errorCode"], "segment_invalid_flaw_tier")

        # bestMs outside [startMs, endMs] rejected
        self.log_path.unlink(missing_ok=True)
        res_best = self._run_with_mode(manifest, "batch-bad-best", mode="bad_best_ms")
        self.assertEqual(res_best["videos"][0]["status"], "unparsed")
        self.assertEqual(res_best["videos"][0]["errorCode"], "segment_invalid_best_ms")

        # tier="建议删" with flaw="朝地" accepted
        self.log_path.unlink(missing_ok=True)
        res_del = self._run_with_mode(manifest, "batch-del-ok", mode="delete_with_ground_flaw")
        self.assertEqual(res_del["videos"][0]["status"], "done")
        self.assertEqual(res_del["videos"][0]["segments"][0]["tier"], "建议删")
        self.assertEqual(res_del["videos"][0]["segments"][0]["flaw"], "朝地")

    def test_canary_wrong_invalidates_and_retries_once(self) -> None:
        self._install_clip("6s", "clips/c1.mp4")
        manifest = self._write_manifest([
            {"source": "local", "relativePath": "clips/c1.mp4", "durationMs": 6_000},
        ])
        res = self._run_with_mode(manifest, "batch-canary-bad", mode="canary_wrong")
        self.assertTrue(res["ok"])
        self.assertEqual(len(self._read_calls()), 2)
        self.assertEqual(res["videos"][0]["status"], "failed")
        self.assertEqual(res["videos"][0]["errorCode"], "canary_failed")
        self.assertEqual(res["videos"][0]["segments"], [])

    def test_unreadable_duration_mismatch_and_cloud_not_downloaded(self) -> None:
        self._install_clip("6s", "clips/good.mp4")
        self._install_clip("6s", "clips/wrong_dur.mp4")
        empty = self.media_root / "clips" / "empty.mp4"
        empty.write_bytes(b"")

        manifest = self._write_manifest([
            {"source": "local", "relativePath": "clips/missing.mp4", "durationMs": 6_000},
            {"source": "local", "relativePath": "clips/empty.mp4", "durationMs": 6_000},
            {"source": "local", "relativePath": "clips/wrong_dur.mp4", "durationMs": 40_000},
            {"source": "网盘", "relativePath": "cloud/pending_dl.mp4", "durationMs": 30_000},
            {"source": "local", "relativePath": "clips/good.mp4", "durationMs": 6_000},
        ])

        res = self._run_with_mode(manifest, "batch-be11", mode="normal")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["counts"]["total"], 5)
        self.assertEqual(res["counts"]["unreadable"], 3)
        self.assertEqual(res["counts"]["notDownloaded"], 1)
        self.assertEqual(res["counts"]["done"], 1)
        # Viewer called only once for good.mp4
        self.assertEqual(len(self._read_calls()), 1)

        by_path = {v["relativePath"]: v for v in res["videos"]}
        self.assertEqual(by_path["clips/missing.mp4"]["status"], "unreadable")
        self.assertEqual(by_path["clips/missing.mp4"]["errorCode"], "file_missing")
        self.assertEqual(by_path["clips/empty.mp4"]["status"], "unreadable")
        self.assertEqual(by_path["clips/empty.mp4"]["errorCode"], "empty_file")
        self.assertEqual(by_path["clips/wrong_dur.mp4"]["status"], "unreadable")
        self.assertEqual(by_path["clips/wrong_dur.mp4"]["errorCode"], "duration_mismatch")
        self.assertEqual(by_path["cloud/pending_dl.mp4"]["status"], "not_downloaded")
        self.assertEqual(by_path["cloud/pending_dl.mp4"]["errorCode"], "not_downloaded")
        self.assertEqual(by_path["clips/good.mp4"]["status"], "done")

    def test_interrupt_and_resume_only_runs_unfinished_videos(self) -> None:
        self._install_clip("6s", "clips/r1.mp4")
        self._install_clip("6s", "clips/r2.mp4")
        self._install_clip("6s", "clips/r3.mp4")
        manifest = self._write_manifest([
            {"source": "local", "relativePath": "clips/r1.mp4", "durationMs": 6_000},
            {"source": "local", "relativePath": "clips/r2.mp4", "durationMs": 6_000},
            {"source": "local", "relativePath": "clips/r3.mp4", "durationMs": 6_000},
        ])

        # First run: video 1 succeeds, video 2 interrupted (rc=130)
        res1 = self._run_with_mode(manifest, "batch-resume", mode="interrupt_on_second_call")
        self.assertFalse(res1["ok"])
        self.assertEqual(res1["code"], "interrupted")
        self.assertEqual(res1["counts"]["done"], 1)
        self.assertEqual(res1["counts"]["pending"], 2)
        self.assertEqual(len(self._read_calls()), 2)

        # Resume: skips r1, only runs r2 and r3 (2 more calls -> 4 total)
        res2 = self._run_with_mode(manifest, "batch-resume", mode="normal")
        self.assertTrue(res2["ok"], res2)
        self.assertEqual(res2["counts"]["done"], 3)
        self.assertEqual(res2["counts"]["pending"], 0)
        self.assertEqual(len(self._read_calls()), 4)

    def test_unauthorized_viewer_rejected_without_fallback(self) -> None:
        self._install_clip("6s", "clips/u1.mp4")
        manifest = self._write_manifest([
            {"source": "local", "relativePath": "clips/u1.mp4", "durationMs": 6_000},
        ])
        for blocked_id in ("ccs-3", "cdx-2"):
            with self.subTest(viewer_id=blocked_id):
                res = self._run_with_mode(manifest, f"batch-{blocked_id}", viewer_id=blocked_id)
                self.assertFalse(res["ok"])
                self.assertEqual(res["code"], "viewer_not_authorized")
                self.assertEqual(self._read_calls(), [])
                batch_dir = self.media_root / ".desk-state" / "video-triage" / f"batch-{blocked_id}"
                self.assertFalse(batch_dir.exists())

    def test_three_consecutive_failures_stops_batch(self) -> None:
        items = []
        for idx in range(1, 5):
            rel = f"clips/f{idx}.mp4"
            self._install_clip("40s", rel)
            items.append({"source": "local", "relativePath": rel, "durationMs": 40_000})
        manifest = self._write_manifest(items)

        res = self._run_with_mode(manifest, "batch-stop3", mode="gap")
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "consecutive_failures")
        self.assertEqual(res["status"], "stopped_consecutive_failures")
        self.assertEqual(res["counts"]["unparsed"], 3)
        self.assertEqual(res["counts"]["pending"], 1)
        # 3 failed videos * 2 attempts each = 6 calls; 4th video never called
        self.assertEqual(len(self._read_calls()), 6)
        self.assertEqual(len(res["failedVideos"]), 3)
        for fv in res["failedVideos"]:
            self.assertTrue(fv["videoId"])
            self.assertEqual(fv["errorCode"], "segment_gap")

    def test_corrupt_batch_file_fails_honestly_on_status_and_resume(self) -> None:
        from intake import video_triage

        bdir = self.media_root / ".desk-state" / "video-triage" / "batch-corrupt"
        bdir.mkdir(parents=True)
        (bdir / "batch.json").write_text("{broken json", encoding="utf-8")

        st = video_triage.batch_status("batch-corrupt", media_root=self.media_root)
        self.assertFalse(st["ok"])
        self.assertEqual(st["code"], "batch_unreadable")

        exp = video_triage.export_batch("batch-corrupt", media_root=self.media_root)
        self.assertFalse(exp["ok"])
        self.assertEqual(exp["code"], "batch_unreadable")

        self._install_clip("6s", "clips/c.mp4")
        manifest = self._write_manifest([
            {"source": "local", "relativePath": "clips/c.mp4", "durationMs": 6_000},
        ])
        res = self._run_with_mode(manifest, "batch-corrupt")
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "batch_unreadable")

    def test_cli_run_status_export(self) -> None:
        from intake import video_triage

        self._install_clip("6s", "clips/cli_clip.mp4")
        manifest = self._write_manifest([
            {"source": "local", "relativePath": "clips/cli_clip.mp4", "durationMs": 6_000},
        ])
        # Unauthorized viewer via CLI run returns exit code 1
        rc_blocked = video_triage.main([
            "run",
            "--list", str(manifest),
            "--batch", "batch-cli-blocked",
            "--viewer", "ccs-3",
            "--media-root", str(self.media_root),
            "--json",
        ])
        self.assertEqual(rc_blocked, 1)

        # Populate a completed batch, then exercise CLI status & export
        res = self._run_with_mode(manifest, "batch-cli-ok", mode="normal")
        self.assertTrue(res["ok"])
        rc_status = video_triage.main([
            "status",
            "--batch", "batch-cli-ok",
            "--media-root", str(self.media_root),
            "--json",
        ])
        self.assertEqual(rc_status, 0)
        rc_export = video_triage.main([
            "export",
            "--batch", "batch-cli-ok",
            "--media-root", str(self.media_root),
            "--json",
        ])
        self.assertEqual(rc_export, 0)
        exp_path = self.media_root / ".desk-state" / "video-triage" / "batch-cli-ok" / "export.json"
        self.assertTrue(exp_path.is_file())
        exp_text = exp_path.read_text(encoding="utf-8")
        self.assertNotIn(str(self.media_root), exp_text)
        self.assertNotIn(str(self.tmp), exp_text)

    def test_export_never_overwrites_non_export_originals_or_batch_json(self) -> None:
        from intake import video_triage

        orig = self._install_clip("6s", "clips/keep_orig.mp4")
        orig_sha = file_sha256(orig)
        manifest = self._write_manifest([
            {"source": "local", "relativePath": "clips/keep_orig.mp4", "durationMs": 6_000},
        ])
        res = self._run_with_mode(manifest, "batch-exp-guard", mode="normal")
        self.assertTrue(res["ok"], res)

        bdir = self.media_root / ".desk-state" / "video-triage" / "batch-exp-guard"
        batch_json = bdir / "batch.json"
        batch_before = batch_json.read_text(encoding="utf-8")

        # 1. Existing non-export file outside media_root -> export_path_exists, untouched
        foreign_out = self.tmp / "existing_notes.json"
        foreign_out.write_text('{"note": "user data"}', encoding="utf-8")
        r_exists = video_triage.export_batch("batch-exp-guard", media_root=self.media_root, output_path=foreign_out)
        self.assertFalse(r_exists["ok"])
        self.assertEqual(r_exists["code"], "export_path_exists")
        self.assertEqual(foreign_out.read_text(encoding="utf-8"), '{"note": "user data"}')

        # 2. New file outside media_root succeeds and second export overwrites own export
        own_out = self.tmp / "review_export.json"
        r_new = video_triage.export_batch("batch-exp-guard", media_root=self.media_root, output_path=own_out)
        self.assertTrue(r_new["ok"], r_new)
        self.assertTrue(own_out.is_file())
        exported_doc = json.loads(own_out.read_text(encoding="utf-8"))
        self.assertEqual(exported_doc.get("exportedBy"), video_triage.EXPORT_MARKER_VALUE)
        r_again = video_triage.export_batch("batch-exp-guard", media_root=self.media_root, output_path=own_out)
        self.assertTrue(r_again["ok"], r_again)

        # 3. Original video inside media_root -> refused, sha256 unchanged
        r_orig = video_triage.export_batch("batch-exp-guard", media_root=self.media_root, output_path=orig)
        self.assertFalse(r_orig["ok"])
        self.assertEqual(file_sha256(orig), orig_sha)

        # 4. batch.json (inside batch_dir and outside media_root) -> refused
        r_bj = video_triage.export_batch("batch-exp-guard", media_root=self.media_root, output_path=batch_json)
        self.assertFalse(r_bj["ok"])
        self.assertEqual(batch_json.read_text(encoding="utf-8"), batch_before)
        ext_bj = self.tmp / "batch.json"
        r_ext_bj = video_triage.export_batch("batch-exp-guard", media_root=self.media_root, output_path=ext_bj)
        self.assertFalse(r_ext_bj["ok"])
        self.assertFalse(ext_bj.exists())

        # 5. Inside media_root only batch_dir/export*.json is allowed
        bad_in_root = self.media_root / "clips" / "export_bad.json"
        r_bad_root = video_triage.export_batch("batch-exp-guard", media_root=self.media_root, output_path=bad_in_root)
        self.assertFalse(r_bad_root["ok"])
        self.assertFalse(bad_in_root.exists())

        bad_in_bdir = bdir / "other.json"
        r_bad_bdir = video_triage.export_batch("batch-exp-guard", media_root=self.media_root, output_path=bad_in_bdir)
        self.assertFalse(r_bad_bdir["ok"])
        self.assertFalse(bad_in_bdir.exists())

        good_in_bdir = bdir / "export-v2.json"
        r_good_bdir = video_triage.export_batch("batch-exp-guard", media_root=self.media_root, output_path=good_in_bdir)
        self.assertTrue(r_good_bdir["ok"], r_good_bdir)
        self.assertTrue(good_in_bdir.is_file())

        foreign_in_bdir = bdir / "export-foreign.json"
        foreign_in_bdir.write_text('{"other": true}', encoding="utf-8")
        r_fb = video_triage.export_batch("batch-exp-guard", media_root=self.media_root, output_path=foreign_in_bdir)
        self.assertFalse(r_fb["ok"])
        self.assertEqual(r_fb["code"], "export_path_exists")
        self.assertEqual(foreign_in_bdir.read_text(encoding="utf-8"), '{"other": true}')

    def test_dataless_placeholder_marked_not_downloaded_without_probe_or_hash(self) -> None:
        from intake import archive_batch, video_triage

        placeholder = self._install_clip("6s", "clips/cloud_stub.mp4")
        manifest = self._write_manifest([
            {"source": "local", "relativePath": "clips/cloud_stub.mp4", "durationMs": 6_000},
        ])
        real_stat = os.stat
        target_abs = os.path.abspath(os.fspath(placeholder))
        target_resolved = str(placeholder.resolve())

        def fake_stat(p: Any, *args: Any, **kwargs: Any) -> Any:
            st = real_stat(p, *args, **kwargs)
            if isinstance(p, (str, os.PathLike)) and os.path.abspath(os.fspath(p)) in (target_abs, target_resolved):
                return SimpleNamespace(st_flags=archive_batch._SF_DATALESS, st_mode=st.st_mode, st_size=st.st_size)
            return st

        real_subproc_run = subprocess.run
        ffprobe_called: list[Any] = []

        def spy_subproc(cmd: Any, *args: Any, **kwargs: Any) -> Any:
            if isinstance(cmd, (list, tuple)) and cmd and str(cmd[0]) == "ffprobe":
                ffprobe_called.append(cmd)
            return real_subproc_run(cmd, *args, **kwargs)

        with (
            mock.patch.object(os, "stat", side_effect=fake_stat),
            mock.patch.object(video_triage.subprocess, "run", side_effect=spy_subproc),
            mock.patch.object(video_triage, "file_sha256", side_effect=AssertionError("must not hash dataless placeholder")),
        ):
            res = self._run_with_mode(manifest, "batch-dataless", mode="normal")

        self.assertTrue(res["ok"], res)
        self.assertEqual(res["counts"]["notDownloaded"], 1)
        self.assertEqual(res["counts"]["done"], 0)
        self.assertEqual(res["videos"][0]["status"], "not_downloaded")
        self.assertEqual(res["videos"][0]["errorCode"], "not_downloaded")
        self.assertEqual(ffprobe_called, [])
        self.assertEqual(self._read_calls(), [])

    def test_resume_preserves_failed_until_retry_failed_and_resets_consecutive_streak(self) -> None:
        items = []
        for idx in range(1, 5):
            rel = f"clips/rf{idx}.mp4"
            self._install_clip("40s", rel)
            items.append({"source": "local", "relativePath": rel, "durationMs": 40_000})
        manifest = self._write_manifest(items)

        # Run 1: 3 consecutive failures stop batch; 4th stays pending (6 calls)
        res1 = self._run_with_mode(manifest, "batch-rf", mode="gap")
        self.assertFalse(res1["ok"])
        self.assertEqual(res1["code"], "consecutive_failures")
        self.assertEqual(len(self._read_calls()), 6)

        # Run 2: normal resume keeps 1..3 as unparsed (0 new calls for them) and runs only 4th (+1 call)
        res2 = self._run_with_mode(manifest, "batch-rf", mode="normal")
        self.assertTrue(res2["ok"], res2)
        self.assertEqual(res2["counts"]["done"], 1)
        self.assertEqual(res2["counts"]["unparsed"], 3)
        self.assertEqual(res2["counts"]["pending"], 0)
        self.assertEqual(len(self._read_calls()), 7)

        # Run 3: --retry-failed re-runs 1..3 (+3 calls) and skips already-done 4th
        res3 = self._run_with_mode(manifest, "batch-rf", mode="normal", retry_failed=True)
        self.assertTrue(res3["ok"], res3)
        self.assertEqual(res3["counts"]["done"], 4)
        self.assertEqual(res3["counts"]["unparsed"], 0)
        self.assertEqual(len(self._read_calls()), 10)

    def test_resume_rechecks_done_content_invalidates_changed_and_marks_missing(self) -> None:
        pa = self._install_clip("6s", "clips/ca.mp4")
        pb = self._install_clip("6s", "clips/cb.mp4")
        pc = self._install_clip("6s", "clips/cc.mp4")
        manifest = self._write_manifest([
            {"source": "local", "relativePath": "clips/ca.mp4", "durationMs": 6_000},
            {"source": "local", "relativePath": "clips/cb.mp4", "durationMs": 6_000},
            {"source": "local", "relativePath": "clips/cc.mp4", "durationMs": 6_000},
        ])

        res1 = self._run_with_mode(manifest, "batch-recheck", mode="normal")
        self.assertTrue(res1["ok"], res1)
        self.assertEqual(len(self._read_calls()), 3)
        old_a_sha = res1["videos"][0]["sha256"]
        old_b_segments = res1["videos"][1]["segments"]
        self.assertTrue(old_b_segments)

        # Replace ca.mp4 with different 6s content; delete cb.mp4; keep cc.mp4 unchanged
        shutil.copy2(self._shared_clips["6s_alt"], pa)
        new_a_sha = file_sha256(pa)
        self.assertNotEqual(old_a_sha, new_a_sha)
        pb.unlink()

        res2 = self._run_with_mode(manifest, "batch-recheck", mode="normal")
        self.assertTrue(res2["ok"], res2)
        self.assertEqual(res2["invalidatedCount"], 1)
        # Only ca.mp4 was re-viewed (+1 call => 4 total)
        self.assertEqual(len(self._read_calls()), 4)
        by_path = {v["relativePath"]: v for v in res2["videos"]}
        self.assertEqual(by_path["clips/ca.mp4"]["status"], "done")
        self.assertEqual(by_path["clips/ca.mp4"]["sha256"], new_a_sha)
        self.assertFalse(by_path["clips/ca.mp4"].get("sourceMissing", False))
        # cb.mp4 kept old done result & segments, marked sourceMissing=True
        self.assertEqual(by_path["clips/cb.mp4"]["status"], "done")
        self.assertTrue(by_path["clips/cb.mp4"]["sourceMissing"])
        self.assertEqual(by_path["clips/cb.mp4"]["segments"], old_b_segments)
        # cc.mp4 untouched
        self.assertEqual(by_path["clips/cc.mp4"]["status"], "done")
        self.assertFalse(by_path["clips/cc.mp4"].get("sourceMissing", False))

    def test_resume_changed_list_keeps_removed_videos_and_rerun_archives_batch(self) -> None:
        self._install_clip("6s", "clips/l1.mp4")
        self._install_clip("6s", "clips/l2.mp4")
        self._install_clip("6s", "clips/l3.mp4")
        list1 = self._write_manifest([
            {"source": "local", "relativePath": "clips/l1.mp4", "durationMs": 6_000},
            {"source": "local", "relativePath": "clips/l2.mp4", "durationMs": 6_000},
        ], name="list1.json")
        res1 = self._run_with_mode(list1, "batch-listchg", mode="normal")
        self.assertTrue(res1["ok"], res1)
        self.assertEqual(len(self._read_calls()), 2)

        # Resume with changed list: drops l1, keeps l2, adds l3
        list2 = self._write_manifest([
            {"source": "local", "relativePath": "clips/l2.mp4", "durationMs": 6_000},
            {"source": "local", "relativePath": "clips/l3.mp4", "durationMs": 6_000},
        ], name="list2.json")
        res2 = self._run_with_mode(list2, "batch-listchg", mode="normal")
        self.assertTrue(res2["ok"], res2)
        self.assertEqual(len(self._read_calls()), 3)
        self.assertEqual(res2["counts"]["total"], 3)
        self.assertEqual(res2["counts"]["notInCurrentList"], 1)
        by_path = {v["relativePath"]: v for v in res2["videos"]}
        self.assertIn("clips/l1.mp4", by_path)
        self.assertFalse(by_path["clips/l1.mp4"]["inCurrentList"])
        self.assertEqual(by_path["clips/l1.mp4"]["status"], "done")
        self.assertTrue(by_path["clips/l1.mp4"]["segments"])
        self.assertTrue(by_path["clips/l2.mp4"]["inCurrentList"])
        self.assertTrue(by_path["clips/l3.mp4"]["inCurrentList"])

        # --rerun archives old batch.json to batch.<timestamp>.json before overwriting
        list3 = self._write_manifest([
            {"source": "local", "relativePath": "clips/l2.mp4", "durationMs": 6_000},
        ], name="list3.json")
        res3 = self._run_with_mode(list3, "batch-listchg", mode="normal", rerun=True)
        self.assertTrue(res3["ok"], res3)
        bdir = self.media_root / ".desk-state" / "video-triage" / "batch-listchg"
        archived = sorted(p for p in bdir.glob("batch.*.json") if p.name != "batch.json")
        self.assertEqual(len(archived), 1)
        archived_doc = json.loads(archived[0].read_text(encoding="utf-8"))
        self.assertEqual(len(archived_doc["videos"]), 3)
        current_doc = json.loads((bdir / "batch.json").read_text(encoding="utf-8"))
        self.assertEqual(len(current_doc["videos"]), 1)

    def test_resume_blocks_when_prompt_content_changes_same_version(self) -> None:
        from intake import video_triage

        self._install_clip("6s", "clips/p1.mp4")
        self._install_clip("6s", "clips/p2.mp4")
        manifest = self._write_manifest([
            {"source": "local", "relativePath": "clips/p1.mp4", "durationMs": 6_000},
            {"source": "local", "relativePath": "clips/p2.mp4", "durationMs": 6_000},
        ])
        tmp_prompts = self.tmp / "prompts"
        tmp_prompts.mkdir()
        orig_prompt = (SCRIPTS / "prompt-templates" / "video-segment-judge" / "v1.md").read_text(encoding="utf-8")
        (tmp_prompts / "v1.md").write_text(orig_prompt, encoding="utf-8")

        with mock.patch.object(video_triage, "_PROMPT_DIR", tmp_prompts):
            res1 = self._run_with_mode(manifest, "batch-promptsha", mode="interrupt_on_second_call")
            self.assertFalse(res1["ok"])
            self.assertEqual(res1["code"], "interrupted")
            calls_after_1 = len(self._read_calls())

            # Modify v1.md content while keeping version == "v1"
            (tmp_prompts / "v1.md").write_text(orig_prompt + "\n补充一条新规则。\n", encoding="utf-8")
            res2 = self._run_with_mode(manifest, "batch-promptsha", mode="normal")
            self.assertFalse(res2["ok"])
            self.assertEqual(res2["code"], "resume_config_mismatch")
            self.assertEqual(len(self._read_calls()), calls_after_1)

    def test_concurrent_batch_lock_returns_busy_without_blocking_status_or_export(self) -> None:
        from intake import photos_album_pull, video_triage

        self._install_clip("6s", "clips/lk1.mp4")
        manifest = self._write_manifest([
            {"source": "local", "relativePath": "clips/lk1.mp4", "durationMs": 6_000},
        ])
        res1 = self._run_with_mode(manifest, "batch-lock", mode="normal")
        self.assertTrue(res1["ok"], res1)
        bdir = self.media_root / ".desk-state" / "video-triage" / "batch-lock"
        batch_before = (bdir / "batch.json").read_text(encoding="utf-8")
        lock_path = self.media_root / ".desk-state" / "video-triage" / ".batch-lock.lock"

        with photos_album_pull.acquire_file_lock(lock_path) as acquired:
            self.assertTrue(acquired)
            res_busy = self._run_with_mode(manifest, "batch-lock", mode="normal", rerun=True)
            self.assertFalse(res_busy["ok"])
            self.assertEqual(res_busy["code"], "busy")
            self.assertEqual((bdir / "batch.json").read_text(encoding="utf-8"), batch_before)
            self.assertEqual(len(self._read_calls()), 1)

            # status and export are unaffected by the run lock
            st = video_triage.batch_status("batch-lock", media_root=self.media_root)
            self.assertTrue(st["ok"], st)
            exp = video_triage.export_batch("batch-lock", media_root=self.media_root)
            self.assertTrue(exp["ok"], exp)

    def test_permission_denied_distinguished_from_missing_and_corrupt(self) -> None:
        from intake import video_triage

        perm_file = self._install_clip("6s", "clips/perm_denied.mp4")
        corrupt_file = self.media_root / "clips" / "corrupt_bytes.mp4"
        corrupt_file.write_bytes(b"not a valid mp4 stream at all")
        manifest = self._write_manifest([
            {"source": "local", "relativePath": "clips/perm_denied.mp4", "durationMs": 6_000},
            {"source": "local", "relativePath": "clips/corrupt_bytes.mp4", "durationMs": 6_000},
            {"source": "local", "relativePath": "clips/vanished.mp4", "durationMs": 6_000},
        ])

        real_open = open
        denied_target = str(perm_file.resolve())

        def fake_open(p: Any, *args: Any, **kwargs: Any) -> Any:
            if str(Path(p).resolve()) == denied_target:
                raise PermissionError("simulated permission denied")
            return real_open(p, *args, **kwargs)

        real_subproc_run = subprocess.run
        ffprobe_targets: list[str] = []

        def spy_subproc(cmd: Any, *args: Any, **kwargs: Any) -> Any:
            if isinstance(cmd, (list, tuple)) and cmd and str(cmd[0]) == "ffprobe":
                ffprobe_targets.append(str(cmd[-1]))
            return real_subproc_run(cmd, *args, **kwargs)

        with (
            mock.patch.object(video_triage, "_open_binary", side_effect=fake_open),
            mock.patch.object(video_triage.subprocess, "run", side_effect=spy_subproc),
        ):
            res = self._run_with_mode(manifest, "batch-perm", mode="normal")

        self.assertTrue(res["ok"], res)
        by_path = {v["relativePath"]: v for v in res["videos"]}
        self.assertEqual(by_path["clips/perm_denied.mp4"]["status"], "unreadable")
        self.assertEqual(by_path["clips/perm_denied.mp4"]["errorCode"], "permission_denied")
        self.assertEqual(by_path["clips/corrupt_bytes.mp4"]["status"], "unreadable")
        self.assertEqual(by_path["clips/corrupt_bytes.mp4"]["errorCode"], "invalid_video")
        self.assertEqual(by_path["clips/vanished.mp4"]["status"], "unreadable")
        self.assertEqual(by_path["clips/vanished.mp4"]["errorCode"], "file_missing")
        # ffprobe must not have been called for perm_denied.mp4
        self.assertFalse(any("perm_denied.mp4" in t for t in ffprobe_targets))

    def test_exact_24_minutes_splits_into_multiple_parts(self) -> None:
        from intake import video_triage

        windows = video_triage._sheet_windows_for_video(1_440_000)
        parts = video_triage._split_video_parts(windows, 1_440_000)
        self.assertEqual(len(parts), 2)
        self.assertEqual([len(p) for p in parts], [12, 11])

        self._install_clip("24m", "clips/exact_24m.mp4")
        manifest = self._write_manifest([
            {"source": "local", "relativePath": "clips/exact_24m.mp4", "durationMs": 1_440_000},
        ])
        res = self._run_with_mode(manifest, "batch-24m", mode="normal")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["videos"][0]["partCount"], 2)
        calls = self._read_calls()
        self.assertEqual(len(calls), 2)
        self.assertEqual([c["realSheets"] for c in calls], [12, 11])
        self.assertEqual((calls[0]["rangeStart"], calls[0]["rangeEnd"]), (0, 768_000))
        self.assertEqual((calls[1]["rangeStart"], calls[1]["rangeEnd"]), (768_000, 1_440_000))
        segs = res["videos"][0]["segments"]
        self.assertEqual(segs[0]["startMs"], 0)
        self.assertEqual(segs[-1]["endMs"], 1_440_000)

    def test_r4_four_tier_segment_validation_and_prompt_digest(self) -> None:
        from intake import video_triage

        # Ruling 1 & 2: r4 four-tier segment validation (tier/rule/fix/hit/flaw).
        valid_segs = [
            {
                "startMs": 0,
                "endMs": 3000,
                "line": "跑道冲刺特写",
                "tier": "完美",
                "reason": "逆光和动作都很到位",
                "flaw": "无",
                "rule": "片3",
                "fix": "无",
                "hit": "光影好看",
                "bestMs": 1500,
            },
            {
                "startMs": 3000,
                "endMs": 6000,
                "line": "手抖跑焦片段",
                "tier": "删除",
                "reason": "整段跑焦救不回来",
                "flaw": "跑焦",
                "rule": "删1",
                "fix": "无",
                "hit": "无",
                "bestMs": 4000,
            },
        ]
        parsed, err = video_triage._validate_segments(valid_segs, 0, 6000, prompt_version="r4")
        self.assertIsNone(err)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual([s["tier"] for s in parsed], ["完美", "删除"])
        self.assertEqual(parsed[0]["hit"], "光影好看")
        self.assertEqual(parsed[1]["flaw"], "跑焦")

        # 完美 missing hit -> rejected.
        bad_hit = [dict(valid_segs[0], hit="无"), valid_segs[1]]
        _, err = video_triage._validate_segments(bad_hit, 0, 6000, prompt_version="r4")
        self.assertEqual(err, "segment_schema_invalid")

        # Unknown rule and human-only (forAI=false) or photo-only rule -> rejected.
        for bad_rule_id in ("无效99", "总1", "完2", "好3", "片5", "选1", "实1"):
            bad_rule = [dict(valid_segs[0], rule=bad_rule_id), valid_segs[1]]
            _, err = video_triage._validate_segments(bad_rule, 0, 6000, prompt_version="r4")
            self.assertEqual(err, "segment_schema_invalid", bad_rule_id)

        # Non-删除 with non-无 flaw -> rejected.
        bad_flaw = [dict(valid_segs[0], tier="不错", flaw="表情差", rule="好1", hit="无"), valid_segs[1]]
        _, err = video_triage._validate_segments(bad_flaw, 0, 6000, prompt_version="r4")
        self.assertEqual(err, "segment_invalid_flaw_tier")

        # 删除 with fix != 无 -> rejected; 不错 with fix != 无 -> accepted.
        bad_fix = [valid_segs[0], dict(valid_segs[1], fix="后期调亮")]
        _, err = video_triage._validate_segments(bad_fix, 0, 6000, prompt_version="r4")
        self.assertEqual(err, "segment_invalid_flaw_tier")
        ok_fix = [dict(valid_segs[0], tier="不错", rule="好4", fix="调亮一点", hit="无"), valid_segs[1]]
        _, err = video_triage._validate_segments(ok_fix, 0, 6000, prompt_version="r4")
        self.assertIsNone(err)

        # Old v1 still rejects four-tier names.
        _, err_v1 = video_triage._validate_segments(valid_segs, 0, 6000, prompt_version="v1")
        self.assertEqual(err_v1, "segment_schema_invalid")

    def test_r5_video_segments_require_info_and_truncate_over_6000_bytes(self) -> None:
        from intake import video_triage

        sample_info = {
            "scene": "室内篮球训练",
            "place": "体育馆东场",
            "place_why": "记分牌和篮架",
            "text": ["校队训练", "主场 88"],
            "numbers": ["比分 88:76"],
            "address": "",
            "people": [
                {
                    "where": "右侧三分线",
                    "look": "高个男生白色球衣",
                    "doing": "跳投出手",
                    "face": "专注",
                    "name": "",
                    "is_main": True,
                }
            ],
            "count": "6人",
            "objects": ["篮球", "计分牌"],
            "time_hint": "傍晚室内灯",
            "event": "校队对抗赛",
            "use": "过场",
            "note": "",
        }
        seg1 = {
            "startMs": 0,
            "endMs": 3000,
            "line": "三分线跳投",
            "tier": "不错",
            "reason": "动作完整清晰",
            "flaw": "无",
            "rule": "好1",
            "fix": "无",
            "hit": "无",
            "bestMs": 1500,
            "info": sample_info,
        }
        parsed, err = video_triage._validate_segments([seg1], 0, 3000, prompt_version="r5")
        self.assertIsNone(err)
        assert parsed is not None
        self.assertEqual(parsed[0]["info"]["event"], "校队对抗赛")
        self.assertNotIn("infoTruncated", parsed[0])

        # Missing info or invalid info rejected for r5.
        seg_no_info = {k: v for k, v in seg1.items() if k != "info"}
        _, err_missing = video_triage._validate_segments([seg_no_info], 0, 3000, prompt_version="r5")
        self.assertEqual(err_missing, "segment_schema_invalid")
        _, err_bad = video_triage._validate_segments(
            [dict(seg1, info=dict(sample_info, numbers="不是数组"))], 0, 3000, prompt_version="r5"
        )
        self.assertEqual(err_bad, "segment_schema_invalid")

        # Over 6000 bytes truncates text, marks infoTruncated=True, and survives _merge_part_segments.
        huge_info = dict(sample_info, text=["超长字幕条目" * 600])
        seg_big = dict(seg1, info=huge_info)
        parsed_big, err_big = video_triage._validate_segments([seg_big], 0, 3000, prompt_version="r5")
        self.assertIsNone(err_big)
        assert parsed_big is not None
        self.assertTrue(parsed_big[0].get("infoTruncated"))
        self.assertLessEqual(
            len(json.dumps(parsed_big[0]["info"], ensure_ascii=False, separators=(",", ":")).encode("utf-8")),
            6000,
        )
        seg_next = dict(seg1, startMs=3000, endMs=6000, bestMs=4500)
        parsed_next, err_next = video_triage._validate_segments([seg_next], 3000, 6000, prompt_version="r5")
        self.assertIsNone(err_next)
        assert parsed_next is not None
        merged, err_merge = video_triage._merge_part_segments([parsed_big, parsed_next], 6000, prompt_version="r5")
        self.assertIsNone(err_merge)
        assert merged is not None
        self.assertTrue(merged[0].get("infoTruncated"))


if __name__ == "__main__":
    unittest.main()

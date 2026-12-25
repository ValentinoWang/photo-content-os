#!/usr/bin/env python3
"""Tests for pipeline.shot_segments."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from atomic_write import write_json_atomic
from intake import asset_library_index as ali
from intake import project_usage
from intake import take_assets as ta
from intake import text_search
import media
from media import file_sha256
from pipeline import select_shots, shot_segments
from studio.project_store import ProjectStore


def _ffmpeg_clip(dest: Path, *, color: str = "blue", duration: float = 0.5) -> bytes:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg is required for test_shot_segments")
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg,
        "-y",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        f"color=c={color}:s=160x120:d={duration}:r=15",
        "-pix_fmt",
        "yuv420p",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-movflags",
        "+faststart",
        str(dest),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if res.returncode != 0 or not dest.is_file():
        raise RuntimeError(f"ffmpeg failed ({res.returncode}): {res.stderr}")
    return dest.read_bytes()


def _make_asset_record(
    *,
    asset_id: str,
    rel_path: str,
    sha256: str,
    size: int,
    title: str = "测试片段",
    project_id: str = "proj-src",
    segments: list[dict] | None = None,
) -> dict:
    return {
        "asset_id": asset_id,
        "assetId": asset_id,
        "title": title,
        "category": "video",
        "public_status": "可公开",
        "card_path": f"cards/{asset_id}.asset.md",
        "icloud_copy": None,
        "source_project": project_id,
        "source": project_id,
        "source_relative_path": rel_path,
        "source_sha256": sha256,
        "sha256": sha256,
        "source_size": size,
        "notes": "",
        "tags": [],
        "uses": [],
        "cuts": [],
        "version": 1,
        "versions": [
            {
                "version": 1,
                "sha256": sha256,
                "size": size,
                "tags": [],
                "facts": "",
                "story": "",
                "fit": "",
                "annotations": [],
                "segments": list(segments or []),
                "thumbnails": [],
                "locations": [
                    {
                        "path": rel_path,
                        "locationId": "local",
                        "kind": "original",
                        "verified": True,
                        "sha256": sha256,
                    }
                ],
                "processing": [],
                "speech": [],
                "usage": {"favorites": [], "added": [], "used": []},
                "tier": None,
                "tierBy": None,
                "tierReason": None,
                "livePhotoId": None,
                "originalAssetId": None,
                "part": None,
            }
        ],
    }


def _make_shot(
    *,
    shot_id: str,
    source_relative_path: str = "clip.mp4",
    kind: str = "video",
    asset_id: str | None = None,
    sha256: str | None = None,
    start_sec: float | None = 0.0,
    end_sec: float | None = 3.0,
    shake: float | None = 0.004,
    model_decision: str | None = "精选",
    model_reason: str | None = "人物清晰",
    visual: str | None = None,
    speech: str | None = None,
) -> dict:
    row = select_shots.empty_row(shot_id, kind, source_relative_path, start_sec, end_sec)
    if asset_id is not None:
        row["assetId"] = asset_id
    if sha256 is not None:
        row["sha256"] = sha256
    if kind == "video":
        row["metrics"]["shake_high_frequency"] = shake
    row["model_decision"] = model_decision
    row["model_reason"] = model_reason
    if visual is not None:
        row["visual"] = visual
    if speech is not None:
        row["speech"] = speech
    return row


class ShotIdTests(unittest.TestCase):
    def test_shot_id_stability_and_uniqueness(self) -> None:
        schema = json.loads((ROOT / "schemas" / "shots.schema.json").read_text(encoding="utf-8"))
        pattern = schema["properties"]["shots"]["items"]["properties"]["id"]["pattern"]

        # Same asset, two different time ranges -> different IDs.
        s1 = shot_segments.shot_id("assetA", 0, 2000)
        s2 = shot_segments.shot_id("assetA", 2000, 4000)
        self.assertNotEqual(s1, s2)

        # Two different assets, same time range -> different IDs.
        s3 = shot_segments.shot_id("assetB", 0, 2000)
        self.assertNotEqual(s1, s3)

        # Photo with None timestamps matches schema pattern.
        p1 = shot_segments.shot_id("photoA", None, None)
        p2 = shot_segments.shot_id("photoB", None, None)
        self.assertNotEqual(p1, p2)

        for sid in (s1, s2, s3, p1, p2):
            self.assertRegex(sid, pattern)
            self.assertTrue(re.fullmatch(r"S[0-9a-f]{10}", sid), sid)

        # Renaming or moving a file does not change identity (assetId or sha256:<digest>).
        fp_identity = "sha256:" + "a" * 64
        self.assertEqual(
            shot_segments.shot_id(fp_identity, 500, 2500),
            shot_segments.shot_id(fp_identity, 500, 2500),
        )
        self.assertEqual(
            shot_segments.shot_id("assetA", 0, 2000),
            shot_segments.shot_id("assetA", 0, 2000),
        )

    def test_shot_id_rejects_invalid_inputs(self) -> None:
        with self.assertRaises(ValueError):
            shot_segments.shot_id("", 0, 1000)
        with self.assertRaises(ValueError):
            shot_segments.shot_id("assetA", 0, None)
        with self.assertRaises(ValueError):
            shot_segments.shot_id("assetA", None, 1000)
        with self.assertRaises(ValueError):
            shot_segments.shot_id("assetA", -1, 1000)
        with self.assertRaises(ValueError):
            shot_segments.shot_id("assetA", 2000, 2000)
        with self.assertRaises(ValueError):
            shot_segments.shot_id("assetA", True, 2000)  # type: ignore[arg-type]


class UsedInputsAndRelocateTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.tmp = Path(self._tmpdir.name)
        self.media_root = self.tmp / "media-root"
        self.media_root.mkdir()
        self.state_dir = self.tmp / "state"
        self.state_dir.mkdir()
        self.index_path = self.state_dir / "asset-library" / ali.INDEX_NAME
        self.store = ProjectStore(self.state_dir / "projects.json")
        self.app = SimpleNamespace(
            store=self.store,
            media_root=self.media_root,
            asset_index_path=self.index_path,
        )
        self._old_media_env = os.environ.get("LOCAL_MEDIA_ROOT")
        os.environ["LOCAL_MEDIA_ROOT"] = str(self.media_root)
        self.addCleanup(self._restore_env)

    def _restore_env(self) -> None:
        if self._old_media_env is None:
            os.environ.pop("LOCAL_MEDIA_ROOT", None)
        else:
            os.environ["LOCAL_MEDIA_ROOT"] = self._old_media_env

    def _seed_index_with_clips(self, specs: list[tuple[str, str, str]]) -> dict[str, dict]:
        index = ali.empty_index()
        meta: dict[str, dict] = {}
        for asset_id, color, rel_name in specs:
            src = self.media_root / rel_name
            data = _ffmpeg_clip(src, color=color, duration=0.5)
            sha = file_sha256(src)
            rec = _make_asset_record(
                asset_id=asset_id,
                rel_path=rel_name,
                sha256=sha,
                size=len(data),
                title=f"素材-{asset_id}",
            )
            index, _ = ali.upsert_asset(index, rec)
            meta[asset_id] = {"sha256": sha, "size": len(data), "rel": rel_name}
        ali.save_index(self.index_path, index)
        return meta

    def test_manifest_missing_empty_corrupted_distinguished(self) -> None:
        ws = self.tmp / "work-states"
        ws.mkdir()

        # 1. Missing manifest -> None
        self.assertIsNone(shot_segments.used_inputs(ws))

        # 2. Empty manifest -> {"revision": ..., "items": []} (distinct from None)
        usage_path = ws / project_usage.MATERIAL_USAGE_RELPATH
        write_json_atomic(
            usage_path,
            {"schema_version": 1, "revision": 2, "updated_at": None, "items": []},
            random_temp=True,
        )
        empty_res = shot_segments.used_inputs(ws)
        self.assertIsNotNone(empty_res)
        self.assertEqual(empty_res, {"revision": 2, "items": []})

        # 3. Corrupted manifest -> raises UsageUnreadable
        usage_path.write_text("{broken json", encoding="utf-8")
        with self.assertRaises(project_usage.UsageUnreadable) as ctx:
            shot_segments.used_inputs(ws)
        self.assertEqual(ctx.exception.status, 503)
        self.assertEqual(ctx.exception.code, "usage_unreadable")

        # Relocate also propagates UsageUnreadable and returns untouched copy when missing.
        with self.assertRaises(project_usage.UsageUnreadable):
            shot_segments.relocate({"shots": []}, ws)
        usage_path.unlink()
        doc = {"shots": [_make_shot(shot_id="S0000000001", asset_id="a1", source_relative_path="orig.mp4")]}
        relocated, missing = shot_segments.relocate(doc, ws)
        self.assertEqual(missing, set())
        self.assertEqual(relocated["shots"][0]["source_relative_path"], "orig.mp4")

    def test_take_assets_rename_move_delete_and_relocate(self) -> None:
        meta = self._seed_index_with_clips(
            [
                ("clip1", "blue", "archive/2026/a_clip1.mp4"),
                ("clip2", "green", "archive/2026/a_clip2.mp4"),
                ("clip3", "red", "archive/2026/a_clip3.mp4"),
            ]
        )
        work = ta.new_work(self.app, "素材找回测试")
        ta.take_assets(
            self.app,
            work["id"],
            [
                {
                    "assetId": "clip1",
                    "ranges": [
                        {"startMs": 0, "endMs": 1000},
                        {"startMs": 800, "endMs": 2000},
                        {"startMs": 2000, "endMs": 3000},
                        {"startMs": 4000, "endMs": 5000},
                    ],
                },
                {"assetId": "clip2", "ranges": []},
                {"assetId": "clip3", "ranges": []},
            ],
            key="take-e03a-1",
        )
        ws = self.store.local_workspace_path(work["id"])
        _, usage_doc = project_usage.load_material_usage(ws)
        rel_by_id = {item["assetId"]: item["relPath"] for item in usage_doc["items"]}

        # 1. Rename clip1 in place.
        old1 = ws / rel_by_id["clip1"]
        renamed1 = old1.with_name("renamed_clip1.mp4")
        old1.rename(renamed1)

        # 2. Move clip2 into a different folder.
        old2 = ws / rel_by_id["clip2"]
        moved_dir = ws / "reorganized" / "sprint"
        moved_dir.mkdir(parents=True)
        moved2 = moved_dir / "moved_clip2.mp4"
        old2.rename(moved2)

        # 3. Delete clip3 (and place decoy copies inside ai-analysis and output).
        old3 = ws / rel_by_id["clip3"]
        decoy_ai = ws / "ai-analysis" / "decoy_clip3.mp4"
        decoy_out = ws / "output" / "decoy_clip3.mp4"
        decoy_ai.parent.mkdir(parents=True, exist_ok=True)
        decoy_out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(old3, decoy_ai)
        shutil.copy2(old3, decoy_out)
        old3.unlink()

        found = shot_segments.used_inputs(ws)
        self.assertIsNotNone(found)
        assert found is not None
        self.assertEqual(found["revision"], usage_doc["revision"])
        by_id = {item["assetId"]: item for item in found["items"]}

        self.assertFalse(by_id["clip1"]["missing"])
        self.assertEqual(by_id["clip1"]["path"], renamed1.relative_to(ws).as_posix())
        self.assertEqual(by_id["clip1"]["sha256"], meta["clip1"]["sha256"])
        self.assertEqual(by_id["clip1"]["ranges"], [(0, 3000), (4000, 5000)])

        self.assertFalse(by_id["clip2"]["missing"])
        self.assertEqual(by_id["clip2"]["path"], moved2.relative_to(ws).as_posix())
        self.assertEqual(by_id["clip2"]["ranges"], [])

        self.assertTrue(by_id["clip3"]["missing"])
        self.assertIsNone(by_id["clip3"]["path"])

        # Relocate returns a deep copy without mutating original or touching disk.
        orig_doc = {
            "shots": [
                _make_shot(shot_id="S0000000001", asset_id="clip1", source_relative_path=rel_by_id["clip1"]),
                _make_shot(shot_id="S0000000002", asset_id="clip2", source_relative_path=rel_by_id["clip2"]),
                _make_shot(shot_id="S0000000003", asset_id="clip3", source_relative_path=rel_by_id["clip3"]),
                _make_shot(shot_id="S0000000004", asset_id=None, source_relative_path="manual/untracked.mp4"),
            ]
        }
        snapshot_before = deepcopy(orig_doc)
        relocated, missing_ids = shot_segments.relocate(orig_doc, ws)

        self.assertEqual(orig_doc, snapshot_before)
        self.assertEqual(missing_ids, {"S0000000003"})
        rel_shots = {s["id"]: s["source_relative_path"] for s in relocated["shots"]}
        self.assertEqual(rel_shots["S0000000001"], renamed1.relative_to(ws).as_posix())
        self.assertEqual(rel_shots["S0000000002"], moved2.relative_to(ws).as_posix())
        self.assertEqual(rel_shots["S0000000003"], rel_by_id["clip3"])
        self.assertEqual(rel_shots["S0000000004"], "manual/untracked.mp4")

    def test_used_inputs_unmoved_sparse_2gb_skips_hashing(self) -> None:
        ws = self.tmp / "sparse-ws"
        ws.mkdir()
        sparse_size = 2 * 1024 * 1024 * 1024
        items = []
        for idx in range(1, 6):
            rel = f"unclassified/day1/sparse_{idx}.mp4"
            path = ws / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("wb") as handle:
                handle.write(f"SPARSE-HEADER-{idx}".encode("ascii"))
                handle.truncate(sparse_size)
            items.append(
                {
                    "relPath": rel,
                    "assetId": f"sp{idx}",
                    "sha256": f"{idx}" * 64,
                    "size": sparse_size,
                    "ranges": [],
                    "receiptIds": ["r-sparse"],
                }
            )
        write_json_atomic(
            ws / project_usage.MATERIAL_USAGE_RELPATH,
            {"schema_version": 1, "revision": 1, "updated_at": None, "items": items},
            random_temp=True,
        )

        calls: list[Path] = []

        def spy_hash(path: Path, **kwargs):
            calls.append(Path(path))
            return "0" * 64

        with mock.patch.object(media, "file_sha256", side_effect=spy_hash):
            started = time.perf_counter()
            found = shot_segments.used_inputs(ws)
            elapsed = time.perf_counter() - started

        self.assertEqual(calls, [])
        self.assertLess(elapsed, 0.5)
        self.assertIsNotNone(found)
        assert found is not None
        self.assertEqual(len(found["items"]), 5)
        for idx, item in enumerate(found["items"], start=1):
            self.assertFalse(item["missing"])
            self.assertEqual(item["path"], f"unclassified/day1/sparse_{idx}.mp4")

    def test_used_inputs_rename_hashes_only_same_size_and_caches(self) -> None:
        ws = self.tmp / "cache-ws"
        (ws / "clips").mkdir(parents=True)
        data_a = b"A" * 16 + b"\x00" * 1008
        data_b = b"B" * 16 + b"\x00" * 1008  # same size as A, different content
        data_c = b"C" * 16 + b"\x00" * 2032  # different size (2048)

        # a.mp4 is renamed on disk; b.mp4 and c.mp4 stay at their original relPath.
        renamed_a = ws / "clips" / "renamed_a.mp4"
        file_b = ws / "clips" / "b.mp4"
        file_c = ws / "clips" / "c.mp4"
        renamed_a.write_bytes(data_a)
        file_b.write_bytes(data_b)
        file_c.write_bytes(data_c)

        sha_a = file_sha256(renamed_a)
        sha_b = file_sha256(file_b)
        sha_c = file_sha256(file_c)
        items = [
            {
                "relPath": "clips/a.mp4",
                "assetId": "aidA",
                "sha256": sha_a,
                "size": len(data_a),
                "ranges": [],
                "receiptIds": ["r-cache"],
            },
            {
                "relPath": "clips/b.mp4",
                "assetId": "aidB",
                "sha256": sha_b,
                "size": len(data_b),
                "ranges": [],
                "receiptIds": ["r-cache"],
            },
            {
                "relPath": "clips/c.mp4",
                "assetId": "aidC",
                "sha256": sha_c,
                "size": len(data_c),
                "ranges": [],
                "receiptIds": ["r-cache"],
            },
        ]
        write_json_atomic(
            ws / project_usage.MATERIAL_USAGE_RELPATH,
            {"schema_version": 1, "revision": 1, "updated_at": None, "items": items},
            random_temp=True,
        )

        with media._SHA256_CACHE_LOCK:
            media._SHA256_CACHE.clear()

        hashed_first: list[str] = []
        orig_hash = media.file_sha256

        def spy_first(path: Path, **kwargs):
            hashed_first.append(Path(path).name)
            return orig_hash(path, **kwargs)

        with mock.patch.object(media, "file_sha256", side_effect=spy_first):
            res1 = shot_segments.used_inputs(ws)

        self.assertIsNotNone(res1)
        assert res1 is not None
        by_id1 = {it["assetId"]: it for it in res1["items"]}
        self.assertFalse(by_id1["aidA"]["missing"])
        self.assertEqual(by_id1["aidA"]["path"], "clips/renamed_a.mp4")
        self.assertNotIn("c.mp4", hashed_first)
        self.assertIn("renamed_a.mp4", hashed_first)

        # Second call with no file changes must reuse process cache and not re-hash.
        hashed_second: list[str] = []

        def spy_second(path: Path, **kwargs):
            hashed_second.append(Path(path).name)
            return orig_hash(path, **kwargs)

        with mock.patch.object(media, "file_sha256", side_effect=spy_second):
            res2 = shot_segments.used_inputs(ws)

        self.assertEqual(hashed_second, [])
        self.assertEqual(res2, res1)

    def test_used_inputs_replaced_with_different_size_not_matched(self) -> None:
        ws = self.tmp / "replaced-ws"
        (ws / "clips").mkdir(parents=True)
        orig_data = b"ORIG" * 256  # 1024 bytes
        temp_orig = self.tmp / "orig_tmp.mp4"
        temp_orig.write_bytes(orig_data)
        orig_sha = file_sha256(temp_orig)

        # Replace same relPath with a different file of a different size (2048 bytes).
        replaced = ws / "clips" / "target.mp4"
        replaced.write_bytes(b"DIFF" * 512)
        write_json_atomic(
            ws / project_usage.MATERIAL_USAGE_RELPATH,
            {
                "schema_version": 1,
                "revision": 1,
                "updated_at": None,
                "items": [
                    {
                        "relPath": "clips/target.mp4",
                        "assetId": "aidTarget",
                        "sha256": orig_sha,
                        "size": len(orig_data),
                        "ranges": [],
                        "receiptIds": ["r-rep"],
                    }
                ],
            },
            random_temp=True,
        )

        found = shot_segments.used_inputs(ws)
        self.assertIsNotNone(found)
        assert found is not None
        item = found["items"][0]
        self.assertTrue(item["missing"])
        self.assertIsNone(item["path"])

    def test_used_inputs_legacy_record_without_size_falls_back_to_hash(self) -> None:
        ws = self.tmp / "legacy-ws"
        (ws / "clips").mkdir(parents=True)
        target = ws / "clips" / "legacy.mp4"
        target.write_bytes(b"LEGACY-CLIP-DATA")
        sha = file_sha256(target)
        write_json_atomic(
            ws / project_usage.MATERIAL_USAGE_RELPATH,
            {
                "schema_version": 1,
                "revision": 1,
                "updated_at": None,
                "items": [
                    {
                        "relPath": "clips/legacy.mp4",
                        "assetId": "aidLegacy",
                        "sha256": sha,
                        "ranges": [],
                        "receiptIds": ["r-legacy"],
                    }
                ],
            },
            random_temp=True,
        )
        with media._SHA256_CACHE_LOCK:
            media._SHA256_CACHE.clear()

        hashed: list[str] = []
        orig_hash = media.file_sha256

        def spy(path: Path, **kwargs):
            hashed.append(Path(path).name)
            return orig_hash(path, **kwargs)

        with mock.patch.object(media, "file_sha256", side_effect=spy):
            found = shot_segments.used_inputs(ws)

        self.assertEqual(hashed, ["legacy.mp4"])
        self.assertIsNotNone(found)
        assert found is not None
        self.assertFalse(found["items"][0]["missing"])
        self.assertEqual(found["items"][0]["path"], "clips/legacy.mp4")


class LookPlanTests(unittest.TestCase):
    def test_look_plan_with_real_make_sheets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            out = project / "ai-analysis" / "shots"
            (out / "sheets").mkdir(parents=True)
            frame_rel = "ai-analysis/shots/frames/sample.jpg"
            frame_path = project / frame_rel
            frame_path.parent.mkdir(parents=True)
            Image.new("RGB", (64, 64), "red").save(frame_path)

            # 3 separate scenes -> 3 sheets from real make_sheets, each with 1 main + 3 corner detail images.
            rows = []
            for idx, scene in enumerate(("scene-a", "scene-b", "scene-c"), start=1):
                r = _make_shot(
                    shot_id=f"S{idx:010d}",
                    source_relative_path=f"{scene}/clip.mp4",
                    model_decision="精选" if idx == 1 else None,
                    model_reason="清楚" if idx == 1 else None,
                )
                r["frames"] = [frame_rel]
                r["total_score"] = 5.0
                rows.append(r)

            sheets = select_shots.make_sheets(rows, project, out, select_shots.DEFAULT_CONFIG)
            self.assertEqual(len(sheets), 3)
            for s in sheets:
                self.assertEqual(len(s["detail_paths"]), 3)

            doc = {"shots": rows, "sheets": sheets, "hook_candidates": []}
            plan = shot_segments.look_plan(doc)
            # 2 pending sheets -> 2 calls, 2*(1+3)=8 images; plus 1 hooks call with 3 sheet images.
            self.assertEqual(plan, {"calls": 3, "frames": 11, "pendingSheets": 2, "hooks": True})

            # Once hooks exist, only the 2 pending sheets remain.
            doc["hook_candidates"] = [{"id": rows[0]["id"], "reason": "开场好"}]
            self.assertEqual(
                shot_segments.look_plan(doc),
                {"calls": 2, "frames": 8, "pendingSheets": 2, "hooks": False},
            )

            # Once all sheets have decisions, only hooks remains if empty.
            for r in rows:
                r["model_decision"] = "可用"
            doc["hook_candidates"] = []
            self.assertEqual(
                shot_segments.look_plan(doc),
                {"calls": 1, "frames": 3, "pendingSheets": 0, "hooks": True},
            )

            # All decided and hooks populated -> zero work left.
            doc["hook_candidates"] = [{"id": rows[0]["id"], "reason": "开场好"}]
            self.assertEqual(
                shot_segments.look_plan(doc),
                {"calls": 0, "frames": 0, "pendingSheets": 0, "hooks": False},
            )


class WriteSegmentsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.tmp = Path(self._tmpdir.name)
        self.index_path = self.tmp / "asset-library" / ali.INDEX_NAME
        self.sha1 = "1" * 64
        self.sha2 = "2" * 64
        self.human_seg = {
            "startMs": 1000,
            "endMs": 3000,
            "visual": "人工标注的起跑画面",
            "speech": "人工备注",
            "stable": True,
            "decision": "精选",
            "by": "human",
            "shotId": "MANUAL1",
            "projectId": "proj-other",
        }
        self.other_ai_seg = {
            "startMs": 5000,
            "endMs": 7000,
            "visual": "另一件作品写的画面",
            "speech": "",
            "stable": False,
            "decision": "可用",
            "by": "ai",
            "shotId": "S9999999999",
            "projectId": "proj-other",
        }
        index = ali.empty_index()
        index, _ = ali.upsert_asset(
            index,
            _make_asset_record(
                asset_id="asset1",
                rel_path="2026/a1.mp4",
                sha256=self.sha1,
                size=100,
                title="训练录像1",
                segments=[deepcopy(self.human_seg), deepcopy(self.other_ai_seg)],
            ),
        )
        index, _ = ali.upsert_asset(
            index,
            _make_asset_record(
                asset_id="asset2",
                rel_path="2026/a2.mp4",
                sha256=self.sha2,
                size=200,
                title="训练录像2",
            ),
        )
        ali.save_index(self.index_path, index)

    def test_write_segments_idempotent_protects_human_and_searchable(self) -> None:
        doc = {
            "config": {"shake_threshold": 0.008},
            "shots": [
                # Same start/end as human segment -> must NOT overwrite.
                _make_shot(
                    shot_id="S0000000001",
                    asset_id="asset1",
                    sha256=self.sha1,
                    start_sec=1.0,
                    end_sec=3.0,
                    shake=0.003,
                    model_decision="可用",
                    visual="AI尝试覆盖人工段",
                ),
                # Normal stable video shot -> written and searchable.
                _make_shot(
                    shot_id="S0000000002",
                    asset_id="asset1",
                    sha256=self.sha1,
                    start_sec=3.0,
                    end_sec=6.0,
                    shake=0.008,  # equal to threshold -> stable True
                    model_decision="精选",
                    visual="红跑道上运动员弯道加速起跑",
                    speech="准备出发",
                ),
                # Shaky video shot -> stable False.
                _make_shot(
                    shot_id="S0000000003",
                    asset_id="asset2",
                    sha256=self.sha2,
                    start_sec=0.0,
                    end_sec=2.5,
                    shake=0.015,
                    model_decision="可用",
                    model_reason="终点冲线背影",
                ),
                # Unmeasured shake -> stable None.
                _make_shot(
                    shot_id="S0000000004",
                    asset_id="asset2",
                    sha256=self.sha2,
                    start_sec=2.5,
                    end_sec=5.0,
                    shake=None,
                    model_decision="不用",
                    visual="静止看台",
                ),
                # Skipped: photo.
                _make_shot(
                    shot_id="S0000000005",
                    asset_id="asset1",
                    sha256=self.sha1,
                    kind="photo",
                    start_sec=None,
                    end_sec=None,
                    model_decision="精选",
                ),
                # Skipped: missing assetId.
                _make_shot(
                    shot_id="S0000000006",
                    asset_id=None,
                    sha256=self.sha1,
                    start_sec=0.0,
                    end_sec=1.0,
                    model_decision="精选",
                ),
                # Skipped: sha256 mismatch.
                _make_shot(
                    shot_id="S0000000007",
                    asset_id="asset1",
                    sha256="9" * 64,
                    start_sec=7.0,
                    end_sec=9.0,
                    model_decision="精选",
                ),
                # Skipped: missing sha256.
                _make_shot(
                    shot_id="S0000000008",
                    asset_id="asset1",
                    sha256=None,
                    start_sec=9.0,
                    end_sec=11.0,
                    model_decision="精选",
                ),
                # Ignored: not looked at yet (no model_decision).
                _make_shot(
                    shot_id="S0000000009",
                    asset_id="asset2",
                    sha256=self.sha2,
                    start_sec=6.0,
                    end_sec=8.0,
                    model_decision=None,
                ),
            ],
        }

        res1 = shot_segments.write_segments(self.index_path, doc, project_id="proj-run")
        self.assertEqual(res1["written"], 3)
        skip_map = {item["shotId"]: item["reason"] for item in res1["skipped"]}
        self.assertEqual(
            skip_map,
            {
                "S0000000001": "protected_segment",
                "S0000000005": "photo",
                "S0000000006": "missing_asset_id",
                "S0000000007": "sha256_mismatch",
                "S0000000008": "missing_sha256",
            },
        )

        loaded1 = ali.load_index(self.index_path)
        a1_segs1 = ali.get_asset(loaded1, "asset1")["versions"][-1]["segments"]
        a2_segs1 = ali.get_asset(loaded1, "asset2")["versions"][-1]["segments"]
        self.assertEqual(a1_segs1[0], self.human_seg)
        self.assertEqual(a1_segs1[1], self.other_ai_seg)
        self.assertEqual(
            a1_segs1[2],
            {
                "startMs": 3000,
                "endMs": 6000,
                "visual": "红跑道上运动员弯道加速起跑",
                "speech": "准备出发",
                "stable": True,
                "decision": "精选",
                "by": "ai",
                "shotId": "S0000000002",
                "projectId": "proj-run",
            },
        )
        self.assertEqual(a2_segs1[0]["stable"], False)
        self.assertEqual(a2_segs1[0]["visual"], "")
        self.assertIsNone(a2_segs1[1]["stable"])

        # Searchable via intake.text_search.find_segments using visual keywords.
        found = text_search.find_segments(
            loaded1,
            "弯道加速",
            assetVersions=[{"assetId": "asset1", "version": 1}],
        )
        self.assertTrue(found["segments"])
        hit = found["segments"][0]
        self.assertEqual(hit["assetId"], "asset1")
        self.assertEqual(hit["startMs"], 3000)
        self.assertEqual(hit["endMs"], 6000)
        self.assertIn("弯道加速", hit["引用"])

        # Write a second time: count and revision remain unchanged.
        rev_before = loaded1["revision"]
        res2 = shot_segments.write_segments(self.index_path, doc, project_id="proj-run")
        self.assertEqual(res2["written"], 3)
        loaded2 = ali.load_index(self.index_path)
        self.assertEqual(loaded2["revision"], rev_before)
        self.assertEqual(
            len(ali.get_asset(loaded2, "asset1")["versions"][-1]["segments"]),
            len(a1_segs1),
        )
        self.assertEqual(
            len(ali.get_asset(loaded2, "asset2")["versions"][-1]["segments"]),
            len(a2_segs1),
        )

        # Updating with fewer shots drops only this project's stale AI segments.
        smaller_doc = {"config": {"shake_threshold": 0.008}, "shots": []}
        res3 = shot_segments.write_segments(self.index_path, smaller_doc, project_id="proj-run")
        self.assertEqual(res3["written"], 0)
        loaded3 = ali.load_index(self.index_path)
        self.assertEqual(
            ali.get_asset(loaded3, "asset1")["versions"][-1]["segments"],
            [self.human_seg, self.other_ai_seg],
        )
        self.assertEqual(ali.get_asset(loaded3, "asset2")["versions"][-1]["segments"], [])

    def test_write_segments_crash_mid_write_preserves_old_index(self) -> None:
        raw_before = self.index_path.read_bytes()
        doc = {
            "config": {"shake_threshold": 0.008},
            "shots": [
                _make_shot(
                    shot_id="S0000000010",
                    asset_id="asset1",
                    sha256=self.sha1,
                    start_sec=3.0,
                    end_sec=5.0,
                    visual="不会写进去的新段",
                )
            ],
        }
        helper = (
            "import json, os, signal, sys\n"
            f"sys.path.insert(0, {str(SCRIPTS)!r})\n"
            "from pathlib import Path\n"
            "from pipeline import shot_segments\n"
            "orig_dump = json.dump\n"
            "def crash_dump(obj, fp, *args, **kwargs):\n"
            "    fp.write('{\"partial\": ')\n"
            "    fp.flush()\n"
            "    os.kill(os.getpid(), signal.SIGKILL)\n"
            "json.dump = crash_dump\n"
            f"shot_segments.write_segments(Path({str(self.index_path)!r}), {doc!r}, project_id='proj-crash')\n"
        )
        proc = subprocess.run([sys.executable, "-c", helper], capture_output=True, check=False)
        self.assertEqual(proc.returncode, -signal.SIGKILL)

        # Original index file is byte-for-byte intact and still readable.
        self.assertEqual(self.index_path.read_bytes(), raw_before)
        loaded = ali.load_index(self.index_path)
        self.assertEqual(
            ali.get_asset(loaded, "asset1")["versions"][-1]["segments"],
            [self.human_seg, self.other_ai_seg],
        )

    def test_write_segments_missing_and_corrupted_index_raise(self) -> None:
        missing = self.tmp / "does-not-exist" / ali.INDEX_NAME
        with self.assertRaises(OSError):
            shot_segments.write_segments(missing, {"shots": []}, project_id="p1")

        bad = self.tmp / "bad" / ali.INDEX_NAME
        bad.parent.mkdir(parents=True)
        bad.write_text("{corrupt", encoding="utf-8")
        with self.assertRaises(ali.AssetIndexError):
            shot_segments.write_segments(bad, {"shots": []}, project_id="p1")

    def test_write_segments_reason_not_used_as_visual(self) -> None:
        doc = {
            "config": {"shake_threshold": 0.008},
            "shots": [
                _make_shot(
                    shot_id="S0000000020",
                    asset_id="asset2",
                    sha256=self.sha2,
                    start_sec=1.5,
                    end_sec=4.0,
                    shake=0.005,
                    model_decision="精选",
                    model_reason="节奏稳适合开头",
                    visual=None,
                    speech="",
                )
            ],
        }
        res = shot_segments.write_segments(self.index_path, doc, project_id="proj-empty-visual")
        self.assertEqual(res, {"written": 1, "skipped": []})

        loaded = ali.load_index(self.index_path)
        segs = ali.get_asset(loaded, "asset2")["versions"][-1]["segments"]
        self.assertEqual(len(segs), 1)
        self.assertEqual(segs[0]["startMs"], 1500)
        self.assertEqual(segs[0]["endMs"], 4000)
        self.assertEqual(segs[0]["visual"], "")
        self.assertEqual(segs[0]["speech"], "")
        self.assertTrue(segs[0]["stable"])

        for term in ("节奏稳", "适合开头"):
            found = text_search.find_segments(
                loaded,
                term,
                assetVersions=[{"assetId": "asset2", "version": 1}],
            )
            self.assertEqual(found["segments"], [])


if __name__ == "__main__":
    unittest.main()

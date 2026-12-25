"""End-to-end tests for intake.take_assets using real ffmpeg clips and archive_batch."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from atomic_write import write_bytes_atomic, write_json_atomic
from intake import archive_batch as ab
from intake import asset_library_index as ali
from intake import clone_copy, project_usage, take_assets as ta
from media import file_sha256, stable_json_hash
from pipeline import select_shots
from studio.desk.policy import needs_approval
from studio.desk.registry import Registry
from studio.project_store import ProjectStore
from studio.routes import footage


def _ffmpeg_clip(dest: Path, *, color: str = "blue", duration: float = 0.6) -> bytes:
    """Generate a real short MP4 clip using ffmpeg (no mock media)."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg is required for test_take_assets")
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


def _assert_safe_chinese_message(testcase: unittest.TestCase, message: str) -> None:
    for banned in ("assetId", "projectId", "receiptId", "relPath", "sha256", "Traceback", "/Volumes/", "/tmp/"):
        testcase.assertNotIn(banned, message)
    testcase.assertTrue(any("\u4e00" <= ch <= "\u9fff" for ch in message), message)


class TakeAssetsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.tmp = Path(self._tmpdir.name)
        self.media_root = self.tmp / "media-root"
        self.media_root.mkdir()
        self.ext_src = self.tmp / "camera-card"
        self.ext_src.mkdir()
        self.ext_disk = self.tmp / "archive-disk"
        self.ext_disk.mkdir()
        self.state_dir = self.tmp / "state"
        self.state_dir.mkdir()
        self.index_path = self.state_dir / "asset-library" / ali.INDEX_NAME
        self.store = ProjectStore(self.state_dir / "projects.json")
        self.plans: dict[str, dict] = {}
        self.scans: dict[str, dict] = {}
        self.disk_online = True
        self.app = SimpleNamespace(
            store=self.store,
            media_root=self.media_root,
            asset_index_path=self.index_path,
            plan_loader=self.plans.get,
            scan_loader=self.scans.get,
            resolve_archive_location=lambda loc_id: self.ext_disk if (loc_id == "ext-1" and self.disk_online) else None,
        )
        self._old_media_env = os.environ.get("LOCAL_MEDIA_ROOT")
        os.environ["LOCAL_MEDIA_ROOT"] = str(self.media_root)
        self.addCleanup(self._restore_env)

    def _restore_env(self) -> None:
        if self._old_media_env is None:
            os.environ.pop("LOCAL_MEDIA_ROOT", None)
        else:
            os.environ["LOCAL_MEDIA_ROOT"] = self._old_media_env

    def _archive_video_batch(
        self,
        *,
        tag: str,
        place: str,
        date: str,
        specs: list[dict],
        external: bool = False,
        location_id: str | None = None,
    ) -> dict:
        scan_id = stable_json_hash(["scan", tag])
        revision = 2
        plan_id = stable_json_hash([scan_id, revision, [s["asset_id"] for s in specs]])
        scan_items = []
        plan_names = []
        facts = {}
        story = {}
        fit = {}
        for idx, spec in enumerate(specs, start=1):
            aid = spec["asset_id"]
            src_dir = self.ext_src if external else (self.media_root / "inbox" / tag)
            src_dir.mkdir(parents=True, exist_ok=True)
            filename = spec.get("original", f"{tag}_{idx:02d}.mp4")
            src_path = src_dir / filename
            data = _ffmpeg_clip(src_path, color=spec.get("color", "blue"), duration=spec.get("duration", 0.5))
            sha = file_sha256(src_path)
            planned = spec.get("planned", f"{date.replace('-', '')}_{place}_{idx:02d}.mp4")
            scan_items.append({
                "assetId": aid,
                "media_id": aid,
                "filename": filename,
                "relative_path": filename,
                "absolute_path": str(src_path),
                "media_type": "video",
                "sha256": sha,
                "size": len(data),
                "captured_local": f"{date}T09:0{idx}:00",
            })
            plan_names.append({
                "assetId": aid,
                "original": filename,
                "name": planned,
                "directory": f"{date[:4]}/{date.replace('-', '')}_{place}",
                "directoryOnly": False,
                "date": date,
                "place": place,
                "scene": "01 开场",
                "sha256": sha,
                "tier": spec.get("tier", "精选"),
                "tierReason": "画面清楚",
                "tags": [place],
                "note": "",
            })
            facts[aid] = f"{place}第{idx}段"
            story[aid] = "行程记录"
            fit[aid] = "适合主线"

        self.scans[scan_id] = {"manifest_version": 1, "items": scan_items}
        self.plans[plan_id] = {
            "planId": plan_id,
            "scanId": scan_id,
            "revision": revision,
            "members": [s["asset_id"] for s in specs],
            "names": plan_names,
            "place": place,
            "scene": "01 开场",
            "note": f"{place}批次",
            "facts": facts,
            "story": story,
            "fit": fit,
        }
        return ab.archive_batch(
            plan_id=plan_id,
            batch_revision=revision,
            members=[s["asset_id"] for s in specs],
            app=self.app,
            location_id=location_id,
            target_root=self.ext_disk if location_id else None,
            local_root=self.media_root,
            key=f"arch-{tag}",
            _thumb_generator=lambda *a, **k: False,
        )

    def _snapshot_tree(self, root: Path) -> dict[str, tuple[int, str]]:
        snap: dict[str, tuple[int, str]] = {}
        if not root.exists():
            return snap
        for path in sorted(root.rglob("*")):
            if path.is_file() and not path.is_symlink():
                snap[path.relative_to(root).as_posix()] = (path.stat().st_size, file_sha256(path))
        return snap

    def test_two_real_batches_into_existing_and_new_work_then_undo(self) -> None:
        batch_a = self._archive_video_batch(
            tag="mountain-a",
            place="进山",
            date="2026-05-15",
            specs=[
                {"asset_id": "clipA1", "color": "blue"},
                {"asset_id": "clipA2", "color": "green"},
            ],
        )
        batch_b = self._archive_video_batch(
            tag="camp-b",
            place="露营",
            date="2026-05-16",
            specs=[
                {"asset_id": "clipB1", "color": "red"},
            ],
            external=True,
            location_id="ext-1",
        )

        # Existing work (initially unconnected, no workspace directory yet).
        existing_work = self.store.create_project(title="已有作品 · 进山")
        # Two newly created works with the exact same title must both succeed by ID.
        new_one = ta.new_work(self.app, "两天一夜 · 进山")
        new_dup = ta.new_work(self.app, "两天一夜 · 进山")
        self.assertNotEqual(new_one["id"], new_dup["id"])
        self.assertEqual(new_one["title"], "两天一夜 · 进山")
        self.assertEqual(new_dup["title"], "两天一夜 · 进山")
        ws_new_one = self.store.local_workspace_path(new_one["id"])
        ws_new_dup = self.store.local_workspace_path(new_dup["id"])
        self.assertNotEqual(ws_new_one, ws_new_dup)

        # Take batch A into existing work (triggers auto workspace creation + ensure_structure + connect_workspace).
        res_existing = ta.take_assets(
            self.app,
            existing_work["id"],
            [
                {"assetId": "clipA1", "ranges": [{"startMs": 0, "endMs": 200}]},
                {"assetId": "clipA2", "ranges": []},
            ],
            key="take-existing-1",
        )
        self.assertEqual(res_existing["projectId"], existing_work["id"])
        self.assertEqual(len(res_existing["copies"]), 2)
        self.assertEqual(res_existing["skipped"], [])
        ws_existing = self.store.local_workspace_path(existing_work["id"])
        self.assertTrue(ws_existing.is_relative_to(self.media_root / "projects"))

        # Take batch B into new work.
        res_new = ta.take_assets(
            self.app,
            new_one["id"],
            [{"assetId": "clipB1", "ranges": [{"startMs": 100, "endMs": 400}]}],
            key="take-new-1",
        )
        self.assertEqual(len(res_new["copies"]), 1)

        # Verify discover_media sees every placed file in both works.
        selected_existing, counts_existing = select_shots.discover_media(ws_existing)
        found_existing = {p.relative_to(ws_existing).as_posix() for _, p in selected_existing}
        self.assertEqual(counts_existing["video"], 2)
        for item in res_existing["copies"]:
            self.assertIn(item["path"], found_existing)
            self.assertTrue(item["path"].startswith("unclassified/20260515_进山/"))
            placed = ws_existing / item["path"]
            self.assertFalse(placed.is_symlink())
            self.assertEqual(placed.stat().st_nlink, 1)
            self.assertIn(item["how"], ("cloned", "copied"))

        selected_new, counts_new = select_shots.discover_media(ws_new_one)
        found_new = {p.relative_to(ws_new_one).as_posix() for _, p in selected_new}
        self.assertEqual(counts_new["video"], 1)
        self.assertIn(res_new["copies"][0]["path"], found_new)

        # Check asset library index usage.added and archive eviction blocker.
        idx_after = ali.load_index(self.index_path)
        for aid, work_id, rcpt_id in (
            ("clipA1", existing_work["id"], res_existing["receiptId"]),
            ("clipA2", existing_work["id"], res_existing["receiptId"]),
            ("clipB1", new_one["id"], res_new["receiptId"]),
        ):
            asset = ali.get_asset(idx_after, aid)
            added = asset["versions"][-1]["usage"]["added"]
            self.assertTrue(any(
                ref.get("projectId") == work_id and ref.get("receiptId") == rcpt_id and ref.get("at") and ref.get("projectTitle")
                for ref in added
            ))

        in_use_map = project_usage.assets_in_use(self.app)
        self.assertIn("已有作品 · 进山", in_use_map["clipA1"])
        self.assertIn("两天一夜 · 进山", in_use_map["clipB1"])

        # Archive undo must be blocked while assets are referenced by works.
        with self.assertRaises(ab.ArchiveBatchError) as ctx_block:
            ab.undo_archive_batch(batch_a["receiptId"], app=self.app, key="try-undo-arch-a")
        self.assertEqual(ctx_block.exception.code, "in_use")

        # Undo existing work take -> files, manifest, and index entries all removed.
        undo_existing = ta.undo_take(self.app, res_existing["receiptId"])
        self.assertFalse(undo_existing["alreadyUndone"])
        self.assertEqual(len(undo_existing["removed"]), 2)
        self.assertEqual(undo_existing["kept"], [])
        self.assertIsNone(undo_existing["removedWork"])
        self.assertFalse((ws_existing / project_usage.MATERIAL_USAGE_RELPATH).exists())
        self.assertEqual(list((ws_existing / "unclassified").rglob("*.mp4")), [])

        idx_undone_a = ali.load_index(self.index_path)
        self.assertEqual(ali.get_asset(idx_undone_a, "clipA1")["versions"][-1]["usage"]["added"], [])
        self.assertEqual(ali.get_asset(idx_undone_a, "clipA2")["versions"][-1]["usage"]["added"], [])

        # Undo a second time is an idempotent no-op.
        undo_existing_2 = ta.undo_take(self.app, res_existing["receiptId"])
        self.assertTrue(undo_existing_2["alreadyUndone"])
        self.assertEqual(undo_existing_2["removed"], [])
        self.assertEqual(undo_existing_2["kept"], [])

        # Now archive batch A can be withdrawn cleanly.
        arch_undo = ab.undo_archive_batch(batch_a["receiptId"], app=self.app, key="undo-arch-a-ok")
        self.assertEqual(arch_undo["state"], "undone")

        # Undo new untouched work -> workspace folder and store entry are cleaned up.
        undo_new = ta.undo_take(self.app, res_new["receiptId"])
        self.assertEqual(undo_new["removedWork"], new_one["id"])
        self.assertFalse(ws_new_one.exists())
        self.assertEqual([d["id"] for d in self.store.deleted_projects() if d["id"] == new_one["id"]], [])
        remaining_ids = {p["id"] for p in self.store.list_projects()}
        self.assertNotIn(new_one["id"], remaining_ids)
        self.assertIn(new_dup["id"], remaining_ids)
        # External archive original is still intact.
        self.assertEqual(len(list((self.ext_disk / batch_b["publishedDir"]).glob("*.mp4"))), 1)

    def test_same_clip_two_ranges_creates_one_file_and_merges(self) -> None:
        self._archive_video_batch(
            tag="single-range",
            place="湖边",
            date="2026-05-17",
            specs=[{"asset_id": "clipR1", "color": "yellow", "duration": 1.0}],
        )
        work = ta.new_work(self.app, "剪段测试")
        ws = self.store.local_workspace_path(work["id"])

        # Same asset twice in one call with two distinct ranges -> ONE file, both ranges recorded.
        r1 = ta.take_assets(
            self.app,
            work["id"],
            [
                {"assetId": "clipR1", "ranges": [{"startMs": 0, "endMs": 300}]},
                {"assetId": "clipR1", "ranges": [{"startMs": 500, "endMs": 800}]},
            ],
            key="range-k1",
        )
        self.assertEqual(len(r1["copies"]), 1)
        mp4s = list((ws / "unclassified").rglob("*.mp4"))
        self.assertEqual(len(mp4s), 1)
        _, usage1 = project_usage.load_material_usage(ws)
        self.assertEqual(len(usage1["items"]), 1)
        self.assertEqual(usage1["items"][0]["ranges"], [
            {"startMs": 0, "endMs": 300},
            {"startMs": 500, "endMs": 800},
        ])

        # Second call with same asset and a third range -> skipped copy, range merged.
        r2 = ta.take_assets(
            self.app,
            work["id"],
            [{"assetId": "clipR1", "ranges": [{"startMs": 800, "endMs": 950}]}],
            key="range-k2",
        )
        self.assertEqual(r2["copies"], [])
        self.assertEqual(len(r2["skipped"]), 1)
        self.assertEqual(r2["skipped"][0]["assetId"], "clipR1")
        _assert_safe_chinese_message(self, r2["skipped"][0]["why"])
        self.assertEqual(len(list((ws / "unclassified").rglob("*.mp4"))), 1)
        _, usage2 = project_usage.load_material_usage(ws)
        self.assertEqual(usage2["items"][0]["ranges"], [
            {"startMs": 0, "endMs": 300},
            {"startMs": 500, "endMs": 800},
            {"startMs": 800, "endMs": 950},
        ])
        self.assertEqual(usage2["revision"], usage1["revision"] + 1)

        # Undoing r2 removes only r2's range and keeps r1's file + first two ranges.
        u2 = ta.undo_take(self.app, r2["receiptId"])
        self.assertEqual(u2["removed"], [])
        self.assertEqual(len(list((ws / "unclassified").rglob("*.mp4"))), 1)
        _, usage3 = project_usage.load_material_usage(ws)
        self.assertEqual(usage3["items"][0]["ranges"], [
            {"startMs": 0, "endMs": 300},
            {"startMs": 500, "endMs": 800},
        ])
        self.assertEqual(usage3["items"][0]["receiptIds"], [r1["receiptId"]])

    def test_interrupted_take_resumes_with_same_key_without_duplicates(self) -> None:
        self._archive_video_batch(
            tag="resume-batch",
            place="山谷",
            date="2026-05-18",
            specs=[
                {"asset_id": "clipS1", "color": "cyan"},
                {"asset_id": "clipS2", "color": "magenta"},
            ],
        )
        work = ta.new_work(self.app, "断点续放")
        ws = self.store.local_workspace_path(work["id"])
        items = [{"assetId": "clipS1", "ranges": []}, {"assetId": "clipS2", "ranges": []}]

        def crash_after_first(aid: str, dest: Path) -> None:
            if aid == "clipS1":
                raise RuntimeError("simulated crash after first copy")

        with self.assertRaisesRegex(RuntimeError, "simulated crash"):
            ta.take_assets(self.app, work["id"], items, key="resume-key-1", _after_copy_hook=crash_after_first)

        # First file is on disk, journal recorded it, second file is not copied yet.
        self.assertEqual(len(list((ws / "unclassified").rglob("*.mp4"))), 1)
        self.assertTrue(ta._journal_path(self.app, "resume-key-1").is_file())

        # Resume with the same key -> completes second file cleanly, zero duplicates.
        resumed = ta.take_assets(self.app, work["id"], items, key="resume-key-1")
        self.assertEqual(len(resumed["copies"]), 2)
        self.assertEqual(len(list((ws / "unclassified").rglob("*.mp4"))), 2)

        # Replaying the completed key returns the exact same result without extra work.
        replay = ta.take_assets(self.app, work["id"], items, key="resume-key-1")
        self.assertEqual(replay, resumed)

        # Reusing the same key with different items is rejected with 409 key_conflict.
        with self.assertRaises(ta.TakeAssetsError) as ctx:
            ta.take_assets(self.app, work["id"], [{"assetId": "clipS1", "ranges": []}], key="resume-key-1")
        self.assertEqual((ctx.exception.status, ctx.exception.code), (409, "key_conflict"))

    def test_cross_volume_copy_checks_space_and_verifies_hash(self) -> None:
        self._archive_video_batch(
            tag="xvol",
            place="海边",
            date="2026-05-19",
            specs=[{"asset_id": "clipX1", "color": "orange"}],
        )
        work = ta.new_work(self.app, "跨卷复制")
        with mock.patch.object(clone_copy, "_same_device", return_value=False):
            with self.assertRaises(ta.TakeAssetsError) as ctx_space:
                ta.take_assets(
                    self.app,
                    work["id"],
                    [{"assetId": "clipX1", "ranges": []}],
                    key="xvol-nospace",
                    _disk_usage=lambda _p: SimpleNamespace(free=1),
                )
            self.assertEqual((ctx_space.exception.status, ctx_space.exception.code), (507, "no_space"))
            _assert_safe_chinese_message(self, ctx_space.exception.message)

            # Retry same key with sufficient space succeeds as "copied".
            res = ta.take_assets(
                self.app,
                work["id"],
                [{"assetId": "clipX1", "ranges": []}],
                key="xvol-nospace",
                _disk_usage=lambda _p: SimpleNamespace(free=10 * 1024 * 1024),
            )
            self.assertEqual(res["copies"][0]["how"], "copied")

    def test_undo_keeps_modified_file_and_blocks_when_in_use(self) -> None:
        self._archive_video_batch(
            tag="protect",
            place="古城",
            date="2026-05-20",
            specs=[
                {"asset_id": "clipP1", "color": "white"},
                {"asset_id": "clipP2", "color": "gray"},
            ],
        )
        work = ta.new_work(self.app, "保护测试")
        ws = self.store.local_workspace_path(work["id"])
        res = ta.take_assets(
            self.app,
            work["id"],
            [{"assetId": "clipP1", "ranges": []}, {"assetId": "clipP2", "ranges": []}],
            key="protect-k1",
        )
        by_id = {c["assetId"]: c for c in res["copies"]}
        p1_file = ws / by_id["clipP1"]["path"]
        p2_file = ws / by_id["clipP2"]["path"]

        # 1. Pick clipP1 into shots.json -> undo_take must refuse with 409 in_use and touch nothing.
        shots_path = ws / "ai-analysis/shots/shots.json"
        write_json_atomic(shots_path, {
            "run_status": "complete",
            "shots": [{"id": "s1", "source_relative_path": by_id["clipP1"]["path"], "status": "selected"}],
        })
        with self.assertRaises(ta.TakeAssetsError) as ctx_use:
            ta.undo_take(self.app, res["receiptId"])
        self.assertEqual((ctx_use.exception.status, ctx_use.exception.code), (409, "in_use"))
        self.assertIn(p1_file.name, ctx_use.exception.message)
        _assert_safe_chinese_message(self, ctx_use.exception.message)
        self.assertTrue(p1_file.is_file())
        self.assertTrue(p2_file.is_file())

        # Remove shots.json, test EDL reference also blocks undo.
        shots_path.unlink()
        edl_path = ws / "06_edit_decision_list.json"
        write_json_atomic(edl_path, {"clips": [{"path": by_id["clipP2"]["path"]}]})
        with self.assertRaises(ta.TakeAssetsError) as ctx_edl:
            ta.undo_take(self.app, res["receiptId"])
        self.assertEqual((ctx_edl.exception.status, ctx_edl.exception.code), (409, "in_use"))
        self.assertIn(p2_file.name, ctx_edl.exception.message)
        edl_path.unlink()

        # 2. Modify clipP1 on disk (user trimmed/edited it). Undo must delete clipP2 and keep clipP1 and the work.
        modified_bytes = p1_file.read_bytes() + b"-trimmed"
        write_bytes_atomic(p1_file, modified_bytes)
        undo_res = ta.undo_take(self.app, res["receiptId"])
        self.assertEqual([x["assetId"] for x in undo_res["removed"]], ["clipP2"])
        self.assertEqual([x["assetId"] for x in undo_res["kept"]], ["clipP1"])
        self.assertIsNone(undo_res["removedWork"])
        self.assertTrue(p1_file.is_file())
        self.assertEqual(p1_file.read_bytes(), modified_bytes)
        self.assertFalse(p2_file.exists())

    def test_offline_source_workspace_and_corrupt_usage_manifest(self) -> None:
        batch = self._archive_video_batch(
            tag="offline-src",
            place="雪山",
            date="2026-05-21",
            specs=[{"asset_id": "clipO1", "color": "purple"}],
            external=True,
            location_id="ext-1",
        )
        work = ta.new_work(self.app, "离线测试")
        ws = self.store.local_workspace_path(work["id"])

        # Remove local best-tier copy so only external disk holds the file.
        idx = ali.load_index(self.index_path)
        asset = ali.get_asset(idx, "clipO1")
        for loc in asset["versions"][-1]["locations"]:
            if loc.get("locationId") == "local":
                (self.media_root / loc["path"]).unlink(missing_ok=True)

        # Unplugged external disk -> 409 source_offline (says unplugged).
        self.disk_online = False
        with self.assertRaises(ta.TakeAssetsError) as ctx_unplugged:
            ta.take_assets(self.app, work["id"], [{"assetId": "clipO1", "ranges": []}], key="off-1")
        self.assertEqual((ctx_unplugged.exception.status, ctx_unplugged.exception.code), (409, "source_offline"))
        self.assertIn("没插", ctx_unplugged.exception.message)
        _assert_safe_chinese_message(self, ctx_unplugged.exception.message)

        # Plug back in, then delete file from external disk -> 409 source_offline (says missing).
        self.disk_online = True
        for f in (self.ext_disk / batch["publishedDir"]).glob("*.mp4"):
            f.unlink()
        with self.assertRaises(ta.TakeAssetsError) as ctx_missing:
            ta.take_assets(self.app, work["id"], [{"assetId": "clipO1", "ranges": []}], key="off-2")
        self.assertEqual((ctx_missing.exception.status, ctx_missing.exception.code), (409, "source_offline"))
        self.assertIn("找不到", ctx_missing.exception.message)
        _assert_safe_chinese_message(self, ctx_missing.exception.message)

        # Corrupt material-usage.json -> 503 usage_unreadable everywhere, never overwritten.
        usage_path = ws / project_usage.MATERIAL_USAGE_RELPATH
        usage_path.parent.mkdir(parents=True, exist_ok=True)
        write_bytes_atomic(usage_path, b"{broken-json")
        with self.assertRaises(project_usage.UsageUnreadable) as ctx_pu:
            project_usage.assets_in_use(self.app)
        self.assertEqual((ctx_pu.exception.status, ctx_pu.exception.code), (503, "usage_unreadable"))
        with self.assertRaises(project_usage.UsageUnreadable) as ctx_ta:
            ta.take_assets(self.app, work["id"], [{"assetId": "clipO1", "ranges": []}], key="off-bad-usage")
        self.assertEqual((ctx_ta.exception.status, ctx_ta.exception.code), (503, "usage_unreadable"))
        self.assertEqual(usage_path.read_bytes(), b"{broken-json")
        usage_path.unlink()

        # Workspace on unmounted /Volumes/... -> 409 workspace_offline, never creates a replacement folder.
        unmounted_app = SimpleNamespace(
            store=SimpleNamespace(
                state_dir=self.state_dir,
                get_project=lambda pid: {"id": pid, "title": "外接盘作品", "revision": 2},
                local_workspace_path=lambda pid: Path("/Volumes/DEFINITELY_UNMOUNTED_TEST_DISK/projects/work"),
                list_projects=lambda: [{"id": "ext-work", "title": "外接盘作品"}],
            ),
            media_root=self.media_root,
            asset_index_path=self.index_path,
        )
        before_projects = self._snapshot_tree(self.media_root / "projects")
        with self.assertRaises(ta.TakeAssetsError) as ctx_ws:
            ta.take_assets(unmounted_app, "ext-work", [{"assetId": "clipO1", "ranges": []}], key="off-ws")
        self.assertEqual((ctx_ws.exception.status, ctx_ws.exception.code), (409, "workspace_offline"))
        _assert_safe_chinese_message(self, ctx_ws.exception.message)
        self.assertEqual(self._snapshot_tree(self.media_root / "projects"), before_projects)

    def test_footage_bindings_register_and_dispatch_without_approval(self) -> None:
        self._archive_video_batch(
            tag="bind-batch",
            place="公园",
            date="2026-05-22",
            specs=[{"asset_id": "clipBind1", "color": "teal"}],
        )
        work = ta.new_work(self.app, "接口测试")
        registry = Registry()
        footage.register(registry)
        specs = {item["op"]: item for item in registry.catalog()["operations"]}
        self.assertIn("footage.take", specs)
        self.assertIn("footage.take.undo", specs)
        self.assertEqual(specs["footage.take"]["authorization"], "agent")
        self.assertIs(specs["footage.take"]["cost"], False)
        self.assertFalse(needs_approval("footage.take", {"projectId": work["id"], "items": [], "key": "k"}, specs["footage.take"]))
        self.assertEqual(specs["footage.take.undo"]["authorization"], "agent")
        self.assertIs(specs["footage.take.undo"]["cost"], False)
        self.assertFalse(needs_approval("footage.take.undo", {"receiptId": "r"}, specs["footage.take.undo"]))

        ctx = SimpleNamespace(app=self.app)
        st, body = registry.dispatch(ctx, "footage.take", {
            "projectId": work["id"],
            "items": [{"assetId": "clipBind1", "ranges": [{"startMs": 0, "endMs": 250}]}],
            "key": "reg-take-1",
        })
        self.assertEqual(st, 200, body)
        rcpt_id = body["data"]["receiptId"]
        self.assertEqual(len(body["data"]["copies"]), 1)

        ust, ubody = registry.dispatch(ctx, "footage.take.undo", {"receiptId": rcpt_id})
        self.assertEqual(ust, 200, ubody)
        self.assertEqual(ubody["data"]["removedWork"], work["id"])

    def test_reuse_key_after_undo_creates_new_receipt_and_copies_files(self) -> None:
        self._archive_video_batch(
            tag="reuse-key",
            place="河边",
            date="2026-05-23",
            specs=[{"asset_id": "clipRK1", "color": "blue"}],
        )
        work = self.store.create_project(title="同编号重放测试")
        r1 = ta.take_assets(self.app, work["id"], [{"assetId": "clipRK1"}], key="same-take-key")
        self.assertEqual(len(r1["copies"]), 1)
        ws = self.store.local_workspace_path(work["id"])
        self.assertEqual(len(list((ws / "unclassified").rglob("*.mp4"))), 1)

        u1 = ta.undo_take(self.app, r1["receiptId"])
        self.assertFalse(u1["alreadyUndone"])
        self.assertEqual(list((ws / "unclassified").rglob("*.mp4")), [])

        r2 = ta.take_assets(self.app, work["id"], [{"assetId": "clipRK1"}], key="same-take-key")
        self.assertNotEqual(r2["receiptId"], r1["receiptId"])
        self.assertEqual(len(r2["copies"]), 1)
        self.assertEqual(len(list((ws / "unclassified").rglob("*.mp4"))), 1)
        idx = ali.load_index(self.index_path)
        added = ali.get_asset(idx, "clipRK1")["versions"][-1]["usage"]["added"]
        self.assertEqual([a["receiptId"] for a in added], [r2["receiptId"]])

    def test_cancel_take_removes_verified_partial_copies_and_keeps_modified(self) -> None:
        self._archive_video_batch(
            tag="cancel-mid",
            place="海边",
            date="2026-05-24",
            specs=[
                {"asset_id": "clipCM1", "color": "red"},
                {"asset_id": "clipCM2", "color": "green"},
                {"asset_id": "clipCM3", "color": "blue"},
            ],
        )
        work = self.store.create_project(title="中断撤销测试")
        copied: list[str] = []

        def _fail_after_second(aid: str, dest: Path) -> None:
            copied.append(aid)
            if len(copied) == 2:
                raise RuntimeError("模拟放完第二件就断了")

        with self.assertRaises(RuntimeError):
            ta.take_assets(
                self.app,
                work["id"],
                [{"assetId": "clipCM1"}, {"assetId": "clipCM2"}, {"assetId": "clipCM3"}],
                key="cancel-key-1",
                _after_copy_hook=_fail_after_second,
            )

        ws = self.store.local_workspace_path(work["id"])
        files_before = sorted((ws / "unclassified").rglob("*.mp4"))
        self.assertEqual(len(files_before), 2)

        # Modify first file: cancel_take must keep it and only remove unmodified second file.
        write_bytes_atomic(files_before[0], b"user-edited-bytes", random_temp=True)
        res = ta.cancel_take(self.app, "cancel-key-1")
        self.assertTrue(res["cancelled"])
        self.assertEqual(len(res["removed"]), 1)
        self.assertEqual(len(res["kept"]), 1)
        self.assertEqual(res["kept"][0]["why"], "modified")
        self.assertEqual(len(list((ws / "unclassified").rglob("*.mp4"))), 1)

        # Idempotent second call.
        res2 = ta.cancel_take(self.app, "cancel-key-1")
        self.assertTrue(res2["alreadyCancelled"])
        self.assertEqual(res2["removed"], [])

        # Same key after cancel starts a new attempt cleanly.
        r_again = ta.take_assets(
            self.app,
            work["id"],
            [{"assetId": "clipCM2"}, {"assetId": "clipCM3"}],
            key="cancel-key-1",
        )
        self.assertEqual(len(r_again["copies"]), 2)

    def test_cancel_take_refuses_when_partial_copy_in_use(self) -> None:
        self._archive_video_batch(
            tag="cancel-inuse",
            place="广场",
            date="2026-05-25",
            specs=[
                {"asset_id": "clipCU1", "color": "orange"},
                {"asset_id": "clipCU2", "color": "purple"},
            ],
        )
        work = self.store.create_project(title="中断在用拦截")

        def _fail_after_first(aid: str, dest: Path) -> None:
            raise RuntimeError("模拟第一件后断开")

        with self.assertRaises(RuntimeError):
            ta.take_assets(
                self.app,
                work["id"],
                [{"assetId": "clipCU1"}, {"assetId": "clipCU2"}],
                key="cancel-inuse-1",
                _after_copy_hook=_fail_after_first,
            )

        ws = self.store.local_workspace_path(work["id"])
        placed = list((ws / "unclassified").rglob("*.mp4"))
        self.assertEqual(len(placed), 1)
        rel = placed[0].relative_to(ws).as_posix()
        write_json_atomic(ws / "06_edit_decision_list.json", {"clips": [rel]}, random_temp=True)

        with self.assertRaises(ta.TakeAssetsError) as ctx:
            ta.cancel_take(self.app, "cancel-inuse-1")
        self.assertEqual(ctx.exception.code, "in_use")
        self.assertTrue(placed[0].is_file())

    def test_take_assets_locates_split_part_via_original_parent_dir(self) -> None:
        batch = self._archive_video_batch(
            tag="split-part",
            place="山谷",
            date="2026-05-26",
            specs=[{"asset_id": "clipOrig1", "color": "teal"}],
        )
        published_dir = self.media_root / batch["publishedDir"]
        part_file = published_dir / "part01.mp4"
        src_file = next(published_dir.glob("*.mp4"))
        shutil.copy2(src_file, part_file)
        part_sha = ali.load_index(self.index_path)["assets"][0]["versions"][-1]["sha256"]
        part_size = part_file.stat().st_size

        with ali._locked(self.index_path):
            index = ali.load_index(self.index_path)
            orig = ali.get_asset(index, "clipOrig1")
            updated, _ = ali.upsert_asset(index, {
                "asset_id": "part01hex",
                "title": f"{orig['title']} (第1段)",
                "category": "video",
                "public_status": "internal",
                "card_path": "cards/part01hex.asset.md",
                "icloud_copy": None,
                "source_project": None,
                "source": orig["source"],
                "source_relative_path": "part01.mp4",
                "source_sha256": part_sha,
                "source_size": part_size,
                "notes": "来自 clipOrig1 第 1 段",
                "tags": [],
                "uses": [],
                "cuts": [],
                "originalAssetId": "clipOrig1",
                "part": {"no": 1, "startMs": 0, "endMs": 500},
            })
            ali._write(self.index_path, updated)

        work = self.store.create_project(title="分段放入测试")
        res = ta.take_assets(self.app, work["id"], [{"assetId": "part01hex"}], key="take-part-1")
        self.assertEqual(len(res["copies"]), 1)
        ws = self.store.local_workspace_path(work["id"])
        self.assertTrue((ws / res["copies"][0]["path"]).is_file())

    def test_preexisting_identical_file_untouched_on_undo_and_cancel(self) -> None:
        batch = self._archive_video_batch(
            tag="preexist",
            place="公园",
            date="2026-05-27",
            specs=[
                {"asset_id": "clipPE1", "color": "cyan"},
                {"asset_id": "clipPE2", "color": "magenta"},
            ],
        )
        ws_dir = self.media_root / "projects" / "preexist-work"
        ws_dir.mkdir(parents=True, exist_ok=True)
        work = self.store.create_project(title="已有同文件保护", local_workspace=str(ws_dir))
        ws = self.store.local_workspace_path(work["id"])
        # User manually places an identical copy of clipPE1 at the expected destination.
        idx = ali.load_index(self.index_path)
        a1 = ali.get_asset(idx, "clipPE1")
        rel_src = a1["source_relative_path"]
        src_file = self.media_root / rel_src
        dest_dir = ws / "unclassified" / Path(rel_src).parent.name
        dest_dir.mkdir(parents=True, exist_ok=True)
        user_file = dest_dir / Path(rel_src).name
        shutil.copy2(src_file, user_file)
        old_ns = user_file.stat().st_mtime_ns - 5_000_000_000
        os.utime(user_file, ns=(old_ns, old_ns))
        before_mtime_ns = user_file.stat().st_mtime_ns

        res = ta.take_assets(
            self.app,
            work["id"],
            [{"assetId": "clipPE1"}, {"assetId": "clipPE2"}],
            key="preexist-key-1",
        )
        self.assertEqual(len(res["copies"]), 2)
        pe_copy = next(c for c in res["copies"] if c["assetId"] == "clipPE1")
        self.assertTrue(pe_copy.get("preexisting"))
        self.assertEqual(user_file.stat().st_mtime_ns, before_mtime_ns)

        undone = ta.undo_take(self.app, res["receiptId"])
        self.assertTrue(user_file.is_file())
        self.assertEqual(user_file.stat().st_mtime_ns, before_mtime_ns)
        self.assertTrue(any(k["assetId"] == "clipPE1" and k["why"] == "preexisting" for k in undone["kept"]))
        self.assertTrue(any(r["assetId"] == "clipPE2" for r in undone["removed"]))
        self.assertEqual(len(list((ws / "unclassified").rglob("*.mp4"))), 1)

        # Also verify cancel_take preserves preexisting identical file AND removes unlogged copied file (Item 7).
        copied_seen: list[str] = []
        a2 = ali.get_asset(idx, "clipPE2")
        rel_src2 = a2["source_relative_path"]
        src_file2 = self.media_root / rel_src2
        unlogged_dest = dest_dir / Path(rel_src2).name

        def _simulate_crash_before_log(aid: str, dest: Path) -> None:
            copied_seen.append(aid)
            if aid == "clipPE1":
                shutil.copy2(src_file2, unlogged_dest)
                raise RuntimeError("模拟第二件复制完、日志没落盘就断了")

        with self.assertRaises(RuntimeError):
            ta.take_assets(
                self.app,
                work["id"],
                [{"assetId": "clipPE1"}, {"assetId": "clipPE2"}],
                key="preexist-cancel-key",
                _after_copy_hook=_simulate_crash_before_log,
            )
        self.assertTrue(unlogged_dest.is_file())
        cancelled = ta.cancel_take(self.app, "preexist-cancel-key")
        self.assertTrue(cancelled["cancelled"])
        self.assertTrue(user_file.is_file())
        self.assertEqual(user_file.stat().st_mtime_ns, before_mtime_ns)
        self.assertFalse(unlogged_dest.exists())
        self.assertTrue(any(r["assetId"] == "clipPE2" for r in cancelled["removed"]))

    def test_undo_and_cancel_after_project_deleted_clear_index_and_offline_still_blocks(self) -> None:
        self._archive_video_batch(
            tag="deleted-work",
            place="路口",
            date="2026-05-28",
            specs=[{"asset_id": "clipDW1", "color": "yellow"}],
        )
        work = self.store.create_project(title="会被删掉的作品")
        res = ta.take_assets(self.app, work["id"], [{"assetId": "clipDW1"}], key="dw-key-1")
        fresh = self.store.get_project(work["id"])
        self.store.delete_projects([work["id"]], expected_revisions={work["id"]: fresh["revision"]}, move_folders=False)

        ta._check_take_undo_allowed(self.app, receipt_id=res["receiptId"])
        undone = ta.undo_take(self.app, res["receiptId"])
        self.assertFalse(undone["alreadyUndone"])
        idx = ali.load_index(self.index_path)
        self.assertEqual(ali.get_asset(idx, "clipDW1")["versions"][-1]["usage"]["added"], [])

        # Unplugged external volume must still block undo (do NOT treat as deleted project).
        work_off = self.store.create_project(title="外置盘作品")
        res_off = ta.take_assets(self.app, work_off["id"], [{"assetId": "clipDW1"}], key="dw-off-key")
        orig_local_ws = self.store.local_workspace_path
        from studio.project_store import ProjectStoreError

        def _fake_unplugged(pid: str):
            if pid == work_off["id"]:
                return Path("/Volumes/DEFINITELY_NOT_MOUNTED_F40/work")
            return orig_local_ws(pid)

        self.store.local_workspace_path = _fake_unplugged
        try:
            with self.assertRaises(ta.TakeAssetsError) as ctx:
                ta.undo_take(self.app, res_off["receiptId"])
            self.assertEqual(ctx.exception.code, "workspace_offline")
        finally:
            self.store.local_workspace_path = orig_local_ws

    def test_created_work_cleanup_resumes_after_crash_between_delete_and_rmtree(self) -> None:
        self._archive_video_batch(
            tag="cw-resume",
            place="湖畔",
            date="2026-05-29",
            specs=[{"asset_id": "clipCW1", "color": "olive"}],
        )
        created = ta.new_work(self.app, "中断清理的新作品")
        pid = created["id"]
        ws = self.store.local_workspace_path(pid)
        res = ta.take_assets(self.app, pid, [{"assetId": "clipCW1"}], key="cw-resume-key")

        orig_delete = self.store.delete_projects

        def _crash_after_delete(*args, **kwargs):
            out = orig_delete(*args, **kwargs)
            raise RuntimeError("模拟删完作品、还没删目录就断了")

        self.store.delete_projects = _crash_after_delete
        try:
            with self.assertRaises(RuntimeError):
                ta.undo_take(self.app, res["receiptId"])
        finally:
            self.store.delete_projects = orig_delete

        # Project is now in deleted_projects(), folder still exists, marker still exists.
        self.assertTrue(ws.exists())
        self.assertIn(pid, {d["id"] for d in self.store.deleted_projects()})
        self.assertTrue(ta._created_work_path(self.app, pid).is_file())

        # Retry undo_take -> finishes rmtree, dismiss_deleted_project, and marker removal!
        undone = ta.undo_take(self.app, res["receiptId"])
        self.assertEqual(undone["removedWork"], pid)
        self.assertFalse(ws.exists())
        self.assertNotIn(pid, {d["id"] for d in self.store.deleted_projects()})
        self.assertFalse(ta._created_work_path(self.app, pid).is_file())

    def test_added_ranges_persisted_to_journal_before_usage_write(self) -> None:
        self._archive_video_batch(
            tag="ranges-order",
            place="山道",
            date="2026-05-30",
            specs=[{"asset_id": "clipRO1", "color": "navy"}],
        )
        work = self.store.create_project(title="先记片段范围")
        r1 = ta.take_assets(
            self.app,
            work["id"],
            [{"assetId": "clipRO1", "ranges": [{"startMs": 0, "endMs": 1000}]}],
            key="ro-key-1",
        )
        self.assertEqual(len(r1["copies"]), 1)
        journal_file = ta._journal_path(self.app, "ro-key-2")
        saw_ranges_before_usage = []
        orig_save = ta._save_json

        def _intercept_usage(path: Path, data: dict, *, mode=None) -> None:
            if path.name == "material-usage.json":
                j_doc = json.loads(journal_file.read_text(encoding="utf-8"))
                saw_ranges_before_usage.append(j_doc.get("added_ranges_by_asset"))
                raise RuntimeError("模拟写 material-usage.json 时断了")
            return orig_save(path, data, mode=mode)

        import unittest.mock as mock
        with mock.patch.object(ta, "_save_json", side_effect=_intercept_usage):
            with self.assertRaises(RuntimeError):
                ta.take_assets(
                    self.app,
                    work["id"],
                    [{"assetId": "clipRO1", "ranges": [{"startMs": 2000, "endMs": 3000}]}],
                    key="ro-key-2",
                )
        self.assertEqual(
            saw_ranges_before_usage,
            [{"clipRO1": [{"startMs": 2000, "endMs": 3000}]}],
        )
        # Cancel ro-key-2 -> original range stays, new range is gone.
        ta.cancel_take(self.app, "ro-key-2")
        ws = self.store.local_workspace_path(work["id"])
        usage = json.loads((ws / "ai-analysis" / "material-usage.json").read_text(encoding="utf-8"))
        item = next(i for i in usage["items"] if i["assetId"] == "clipRO1")
        self.assertEqual(item["ranges"], [{"startMs": 0, "endMs": 1000}])


if __name__ == "__main__":
    unittest.main()

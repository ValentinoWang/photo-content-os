"""Tests for missing and corrupt asset index across all 5 footage backends (L33b item 10)."""
from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from atomic_write import write_bytes_atomic, write_json_atomic, write_text_atomic
from intake import archive_batch, asset_library_index
from media import stable_json_hash
from media_ops import archive_rename
from studio.desk import jobs
from studio.desk.registry import Registry
from studio.project_store import ProjectStore
from studio.routes import footage
from studio.settings.archive_location_config import ArchiveLocationConfigStore


def _make_jpeg_bytes(color: tuple[int, int, int] = (80, 120, 160), size: tuple[int, int] = (32, 32)) -> bytes:
    import io

    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _wait_desk_job(app: SimpleNamespace, job_id: str, timeout: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        view = jobs.show_job(app, job_id)
        if view.get("state") in ("done", "failed", "stopped", "interrupted"):
            return view
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} did not finish within {timeout}s")


class MissingAssetIndexTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.state_dir = self.base / "state"
        self.settings_dir = self.base / "settings"
        self.media_root = self.base / "media"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.settings_dir.mkdir(parents=True, exist_ok=True)
        self.media_root.mkdir(parents=True, exist_ok=True)
        # Intentionally DO NOT create asset index file!
        self.index_path = self.state_dir / "asset-library" / asset_library_index.INDEX_NAME
        self.assertFalse(self.index_path.exists())

        self.store = ProjectStore(self.state_dir)
        self.loc_store = ArchiveLocationConfigStore(self.settings_dir)
        self.plans: dict[str, dict] = {}
        self.scans: dict[str, dict] = {}
        self.app = SimpleNamespace(
            store=self.store,
            settings_dir=self.settings_dir,
            asset_index_path=self.index_path,
            media_root=self.media_root,
            archive_location_store=self.loc_store,
            plan_loader=lambda pid: self.plans.get(pid),
            scan_loader=lambda sid: self.scans.get(sid),
        )
        self.registry = Registry()
        footage.register(self.registry)
        self.ctx = SimpleNamespace(app=self.app, headers={}, approval_session=lambda: None)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _dispatch(self, op: str, params: dict) -> tuple[int, dict]:
        return self.registry.dispatch(self.ctx, op, params)

    def test_work_copies_missing_index_returns_empty(self) -> None:
        ws = self.base / "work-wc"
        ws.mkdir(parents=True, exist_ok=True)
        proj = self.store.create_project(title="无索引作品", local_workspace=str(ws))
        self.assertFalse(self.index_path.exists())
        status, body = self._dispatch("footage.copies.show", {"projectId": proj["id"]})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["data"]["items"], [])

    def test_archive_replica_missing_index_returns_ok(self) -> None:
        self.assertFalse(self.index_path.exists())
        status, body = self._dispatch("footage.replica.show", {})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["ok"])

    def test_processing_history_missing_index_returns_empty(self) -> None:
        self.assertFalse(self.index_path.exists())
        status, body = self._dispatch("footage.mend.show", {})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["data"]["pairs"], [])
        self.assertEqual(body["data"]["todo"], [])

    def test_archive_batch_missing_index_archives_and_creates_index(self) -> None:
        inbox = self.media_root / "inbox"
        inbox.mkdir(parents=True, exist_ok=True)
        src = inbox / "IMG_1001.jpg"
        payload = _make_jpeg_bytes()
        write_bytes_atomic(src, payload)
        from media import file_sha256

        sha = file_sha256(src)
        scan_id = "1" * 64
        plan_id = stable_json_hash([scan_id, 1, ["a_miss_1"]])
        self.scans[scan_id] = {
            "manifest_version": 1,
            "items": [{
                "assetId": "a_miss_1",
                "media_id": "a_miss_1",
                "filename": "IMG_1001.jpg",
                "relative_path": "IMG_1001.jpg",
                "absolute_path": str(src),
                "media_type": "image",
                "sha256": sha,
                "size": len(payload),
                "captured_local": "2026-12-20T10:00:00",
            }],
        }
        self.plans[plan_id] = {
            "planId": plan_id,
            "scanId": scan_id,
            "revision": 1,
            "members": ["a_miss_1"],
            "place": "山边",
            "scene": "01 开场",
            "note": "无索引归档测试",
            "names": [{
                "assetId": "a_miss_1",
                "original": "IMG_1001.jpg",
                "name": "20261220_山边_开场_01.jpg",
                "directory": "2026/20261220_山边",
                "directoryOnly": False,
                "date": "2026-12-20",
                "place": "山边",
                "scene": "01 开场",
                "sha256": sha,
                "tier": "可能有用",
                "tierReason": "画面清楚",
                "tags": ["山边"],
                "note": "",
            }],
            "facts": {"a_miss_1": "山边测试"},
            "story": {"a_miss_1": "开场"},
            "fit": {"a_miss_1": "片头"},
        }
        self.assertFalse(self.index_path.exists())
        status, body = self._dispatch("footage.archive", {
            "planId": plan_id,
            "batchRevision": 1,
            "members": ["a_miss_1"],
            "rename": False,
            "key": "k-arch-miss-idx",
        })
        self.assertEqual(status, 200, body)
        self.assertTrue(self.index_path.is_file())
        loaded = asset_library_index.load_index(self.index_path)
        self.assertEqual(len(loaded["assets"]), 1)
        self.assertEqual(loaded["assets"][0]["asset_id"], "a_miss_1")

    def test_archive_rename_missing_index_contract(self) -> None:
        self.assertFalse(self.index_path.exists())

        # 1. found -> returns empty result, no error
        st_found, body_found = self._dispatch("footage.rename.found", {})
        self.assertEqual(st_found, 200, body_found)
        job = _wait_desk_job(self.app, body_found["data"]["jobId"])
        self.assertEqual(job["state"], "done", job)
        self.assertEqual(job["receipt"], {"found": [], "unsure": [], "missing": []})

        # 2. plan (names & found) -> 404 asset_not_found
        st_plan, body_plan = self._dispatch("footage.rename.plan", {
            "mode": "names",
            "items": [{"assetId": "a1", "what": "新名"}],
        })
        self.assertEqual(st_plan, 404, body_plan)
        self.assertEqual(body_plan["error"]["code"], "asset_not_found")
        self.assertEqual(body_plan["error"]["message"], "素材库里还没有入库的素材")

        st_pfound, body_pfound = self._dispatch("footage.rename.plan", {
            "mode": "found",
            "items": [{"assetId": "a1", "to": "IMG_NEW.jpg"}],
        })
        self.assertEqual(st_pfound, 404, body_pfound)
        self.assertEqual(body_pfound["error"]["code"], "asset_not_found")
        self.assertEqual(body_pfound["error"]["message"], "素材库里还没有入库的素材")

        # 3. apply -> 404 asset_not_found (with a real plan file on disk)
        plan_id = "rnp-missing-idx"
        write_json_atomic(archive_rename._plan_path(self.app, plan_id), {
            "planId": plan_id,
            "revision": 1,
            "mode": "names",
            "entries": [],
            "count": 0,
        })
        st_apply, body_apply = self._dispatch("footage.rename.apply", {
            "planId": plan_id,
            "key": "k-apply-miss",
        })
        self.assertEqual(st_apply, 404, body_apply)
        self.assertEqual(body_apply["error"]["code"], "asset_not_found")
        self.assertEqual(body_apply["error"]["message"], "素材库里还没有入库的素材")

        # 4. undo with a rename record but missing index -> still fails with 503 and touches no file
        arch_dir = self.media_root / archive_batch.ARCHIVE_ROOT_DIRNAME / "2026" / "20261220_山边"
        arch_dir.mkdir(parents=True, exist_ok=True)
        existing_file = arch_dir / "NEW.jpg"
        raw_bytes = _make_jpeg_bytes()
        write_bytes_atomic(existing_file, raw_bytes)
        rename_id = "rn-missing-idx"
        write_json_atomic(archive_rename._journal_path(self.app, rename_id), {
            "renameId": rename_id,
            "direction": "apply",
            "phase": "done",
            "mode": "names",
            "entries": [{
                "assetId": "a1",
                "groupKey": "g1",
                "fromRel": f"{archive_batch.ARCHIVE_ROOT_DIRNAME}/2026/20261220_山边/OLD.jpg",
                "toRel": f"{archive_batch.ARCHIVE_ROOT_DIRNAME}/2026/20261220_山边/NEW.jpg",
                "state": "done",
            }],
        })
        st_undo, body_undo = self._dispatch("footage.rename.undo", {"renameId": rename_id})
        self.assertEqual(st_undo, 200, body_undo)
        undo_job = _wait_desk_job(self.app, body_undo["data"]["jobId"])
        self.assertEqual(undo_job["state"], "failed", undo_job)
        self.assertEqual(undo_job["receipt"]["code"], "index_unreadable")
        self.assertTrue(existing_file.is_file())
        self.assertEqual(existing_file.read_bytes(), raw_bytes)
        self.assertFalse((arch_dir / "OLD.jpg").exists())

    def test_archive_rename_corrupt_index_still_returns_503(self) -> None:
        self.index_path.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(self.index_path, "{corrupt-index-json")

        for op, params in (
            ("footage.rename.found", {}),
            ("footage.rename.plan", {"mode": "names", "items": [{"assetId": "a1", "what": "新名"}]}),
            ("footage.rename.plan", {"mode": "found", "items": [{"assetId": "a1", "to": "IMG_NEW.jpg"}]}),
        ):
            status, body = self._dispatch(op, params)
            self.assertEqual(status, 503, (op, status, body))
            self.assertEqual(body["error"]["code"], "index_unreadable", (op, body))

        plan_id = "rnp-corrupt-idx"
        write_json_atomic(archive_rename._plan_path(self.app, plan_id), {
            "planId": plan_id,
            "revision": 1,
            "mode": "names",
            "entries": [],
            "count": 0,
        })
        st_apply, body_apply = self._dispatch("footage.rename.apply", {
            "planId": plan_id,
            "key": "k-apply-corrupt",
        })
        self.assertEqual(st_apply, 503, body_apply)
        self.assertEqual(body_apply["error"]["code"], "index_unreadable")


if __name__ == "__main__":
    unittest.main()

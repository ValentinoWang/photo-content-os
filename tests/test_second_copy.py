"""Tests for studio.settings.second_copy: real counts, read-only verify, mismatch detection, resume."""
from __future__ import annotations

import hashlib
import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from scripts.atomic_write import write_json_atomic
from scripts.intake import asset_library_index
from studio.settings import second_copy as sc_mod
from studio.settings.archive_location_config import (
    ArchiveLocationConfigStore,
    ReadbackState,
    register_location,
)
from studio.settings.second_copy import (
    SecondCopyError,
    _chunked_file_sha256,
    count_second_copy,
    get_verify_status,
    stop_verify,
    verify_second_copy,
    where_for_asset,
)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _make_fixture(root: Path) -> tuple[SimpleNamespace, Path, Path, str, dict[str, str]]:
    state_dir = root / "state"
    settings_dir = state_dir / "settings"
    local_root = root / "local-media"
    ext_root = root / "ext-disk"
    for d in (settings_dir, local_root, ext_root, ext_root / "archive"):
        d.mkdir(parents=True, exist_ok=True)

    store = ArchiveLocationConfigStore(settings_dir)
    volumes = {
        local_root.resolve(): {"volumeId": "vol-local", "availableBytes": 188 * 1024**3},
        ext_root.resolve(): {"volumeId": "vol-ext-1", "availableBytes": 510 * 1024**3},
    }
    probe = lambda p: volumes.get(p.resolve())

    reg = register_location(
        store,
        folder_ref="ext-ref",
        volume_id="vol-ext-1",
        label="素材一号",
        is_browser=True,
        volume_probe=probe,
        folder_resolver=lambda _a, _r: ext_root,
        local_root=local_root,
    )
    ext_loc_id = reg["location"]["id"]

    # Create 3 synthetic assets: 2 on both local + ext, 1 on local only.
    idx = asset_library_index.empty_index()
    shas: dict[str, str] = {}
    for name, content, on_ext in (
        ("clip_a.mov", b"video-bytes-alpha", True),
        ("clip_b.mov", b"video-bytes-beta", True),
        ("clip_c.mov", b"video-bytes-gamma", False),
    ):
        digest = _sha256_bytes(content)
        rel = f"archive/{name}"
        shas[name] = digest
        local_file = local_root / rel
        local_file.parent.mkdir(parents=True, exist_ok=True)
        local_file.write_bytes(content)
        locs = [{"path": rel, "locationId": "local", "verified": True, "sha256": digest, "kind": "original"}]
        if on_ext:
            ext_file = ext_root / rel
            ext_file.parent.mkdir(parents=True, exist_ok=True)
            ext_file.write_bytes(content)
            locs.append({"path": rel, "locationId": ext_loc_id, "verified": True, "sha256": digest, "kind": "original"})
        aid = f"asset_{name.split('.')[0]}"
        idx, _ = asset_library_index.upsert_asset(idx, {
            "asset_id": aid,
            "title": name,
            "category": "video",
            "public_status": "internal",
            "card_path": f"cards/{aid}.asset.md",
            "icloud_copy": None,
            "source_project": None,
            "source": "batch:test",
            "source_relative_path": rel,
            "source_sha256": digest,
            "source_size": len(content),
            "notes": "",
            "tags": [],
            "uses": [],
            "cuts": [],
            "locations": locs,
        })

    index_path = state_dir / "asset-library" / "index.json"
    asset_library_index.save_index(index_path, idx)

    app = SimpleNamespace(
        store=SimpleNamespace(state_dir=state_dir),
        settings_dir=settings_dir,
        asset_index_path=index_path,
        media_root=local_root,
        archive_location_store=store,
        archive_roots={ext_loc_id: ext_root},
        archive_volume_probe=probe,
    )
    return app, local_root, ext_root, ext_loc_id, shas


class SecondCopyTests(unittest.TestCase):
    def test_count_matches_disk_and_offline_not_lost(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            app, local_root, ext_root, ext_loc_id, _ = _make_fixture(root)

            summary = count_second_copy(app)
            self.assertTrue(summary["counted"])
            self.assertEqual(summary["totalCount"], 3)
            self.assertEqual(summary["localCount"], 3)
            self.assertEqual(summary["hasSecondCopyCount"], 2)
            self.assertEqual(summary["missingSecondCopyCount"], 1)
            self.assertEqual(summary["primaryExternal"]["label"], "素材一号")
            self.assertEqual(summary["primaryExternal"]["storedCount"], 2)
            self.assertTrue(summary["primaryExternal"]["online"])
            self.assertIsInstance(summary["autoCopy"], dict)
            self.assertEqual(summary["autoCopy"]["label"], "素材一号")
            self.assertEqual(summary["autoCopy"]["done"], 2)
            self.assertEqual(summary["autoCopy"]["total"], 3)
            self.assertIn("shortBytes", summary["autoCopy"])

            # Unplug external disk: still counted as having a second copy, NOT lost.
            app.archive_volume_probe = lambda p: {"volumeId": "vol-local", "availableBytes": 100} if p.resolve() == local_root.resolve() else None
            offline_summary = count_second_copy(app)
            self.assertEqual(offline_summary["hasSecondCopyCount"], 2)
            self.assertEqual(offline_summary["missingSecondCopyCount"], 1)
            self.assertFalse(offline_summary["primaryExternal"]["online"])

            # Per-asset placement checks.
            w_both = where_for_asset(app, "asset_clip_a")
            self.assertEqual(w_both["status"], "both_offline")
            self.assertTrue(w_both["pc"]["present"])
            self.assertTrue(w_both["disk"]["present"])
            self.assertFalse(w_both["disk"]["online"])
            self.assertNotIn(str(root), str(w_both))

            w_pc = where_for_asset(app, "asset_clip_c")
            self.assertEqual(w_pc["status"], "pc_only")
            self.assertFalse(w_pc["disk"]["present"])
            self.assertEqual(w_pc["autoCopy"]["label"], "素材一号")
            self.assertEqual(w_pc["autoCopy"]["done"], 2)
            self.assertEqual(w_pc["autoCopy"]["total"], 3)

            # Swapped same-name disk marks volume_changed and refuses to count as verified.
            app.archive_volume_probe = lambda p: (
                {"volumeId": "vol-local", "availableBytes": 100}
                if p.resolve() == local_root.resolve()
                else {"volumeId": "vol-other", "availableBytes": 999}
            )
            swapped = count_second_copy(app)
            self.assertTrue(swapped["primaryExternal"]["volumeChanged"])
            self.assertEqual(swapped["hasSecondCopyCount"], 0)
            self.assertEqual(where_for_asset(app, "asset_clip_a")["status"], "volume_changed")

    def test_unreadable_index_never_reports_zero(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            app, _, _, _, _ = _make_fixture(root)
            app.asset_index_path.write_text("{corrupt", encoding="utf-8")

            summary = count_second_copy(app)
            self.assertFalse(summary["counted"])
            self.assertEqual(summary["state"], "unreadable")
            self.assertIsNone(summary["hasSecondCopyCount"])
            self.assertIsNone(summary["missingSecondCopyCount"])
            self.assertIsNone(summary["totalCount"])
            self.assertIsNone(summary["autoCopy"])

            with self.assertRaises(SecondCopyError) as err:
                count_second_copy(app, raise_on_error=True)
            self.assertEqual(err.exception.status, 503)

    def test_verify_detects_corrupted_file_and_resumes_after_stop(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            app, _local_root, ext_root, ext_loc_id, _shas = _make_fixture(root)

            # Corrupt clip_b.mov on the external disk.
            target_b = ext_root / "archive" / "clip_b.mov"
            target_b.write_bytes(b"CORRUPTED-BYTES!!")
            before_a = (ext_root / "archive" / "clip_a.mov").read_bytes()

            # Stop right after the first file.
            seen_first: list[str] = []

            def stop_after_one(idx: int, target):
                seen_first.append(target["title"])
                if idx == 0:
                    stop_verify(app)

            first_run = verify_second_copy(
                app,
                location_id=ext_loc_id,
                resume=False,
                background=False,
                per_item_hook=stop_after_one,
            )
            self.assertEqual(first_run["job"]["state"], "stopped")
            self.assertEqual(first_run["job"]["checkedCount"], 1)
            self.assertEqual(first_run["job"]["totalCount"], 2)

            # Resume from checkpoint: must NOT re-check clip_a.mov!
            seen_resumed: list[str] = []

            def track_resumed(_idx: int, target):
                seen_resumed.append(target["title"])

            resumed = verify_second_copy(
                app,
                location_id=ext_loc_id,
                resume=True,
                background=False,
                per_item_hook=track_resumed,
            )
            self.assertTrue(resumed["resumed"])
            self.assertEqual(seen_resumed, ["clip_b.mov"])
            job = resumed["job"]
            self.assertEqual(job["state"], "done")
            self.assertEqual(job["result"], "issues")
            self.assertEqual(job["checkedCount"], 2)
            self.assertEqual(job["verifiedCount"], 1)
            self.assertEqual(len(job["mismatches"]), 1)
            self.assertEqual(job["mismatches"][0]["title"], "clip_b.mov")
            # Read-only guarantee: untouched files remain byte-for-byte identical and corrupted file is not overwritten.
            self.assertEqual((ext_root / "archive" / "clip_a.mov").read_bytes(), before_a)
            self.assertEqual(target_b.read_bytes(), b"CORRUPTED-BYTES!!")
            # Readback persisted as FAILED on ArchiveLocationConfig.
            cfg = app.archive_location_store.load()
            self.assertEqual(cfg.location(ext_loc_id).readback_state, ReadbackState.FAILED)

    def test_verify_all_clean_marks_location_verified(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            app, _local_root, _ext_root, ext_loc_id, _ = _make_fixture(root)
            res = verify_second_copy(app, location_id=ext_loc_id, resume=False, background=False)
            self.assertEqual(res["job"]["state"], "done")
            self.assertEqual(res["job"]["result"], "verified")
            self.assertEqual(res["job"]["verifiedCount"], 2)
            self.assertEqual(res["job"]["mismatches"], [])
            cfg = app.archive_location_store.load()
            self.assertEqual(cfg.location(ext_loc_id).readback_state, ReadbackState.VERIFIED)

    def test_unplug_mid_verify_stops_immediately_without_faking_verified(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            app, local_root, ext_root, ext_loc_id, _ = _make_fixture(root)
            plugged = {"online": True}

            def dynamic_probe(p: Path):
                rp = p.resolve()
                if rp == local_root.resolve():
                    return {"volumeId": "vol-local", "availableBytes": 1000}
                if not plugged["online"]:
                    return None
                return {"volumeId": "vol-ext-1", "availableBytes": 2000}

            app.archive_volume_probe = dynamic_probe

            def unplug_after_first(idx: int, _target):
                if idx == 0:
                    plugged["online"] = False

            run1 = verify_second_copy(
                app,
                location_id=ext_loc_id,
                resume=False,
                background=False,
                per_item_hook=unplug_after_first,
            )
            job1 = run1["job"]
            self.assertEqual(job1["state"], "stopped")
            self.assertEqual(job1["stopReason"], "disk_unplugged")
            self.assertIsNone(job1["result"])
            self.assertEqual(job1["checkedCount"], 1)
            self.assertEqual(job1["totalCount"], 2)
            # Must NOT mark the location verified when disk was unplugged mid-run!
            self.assertNotEqual(
                app.archive_location_store.load().location(ext_loc_id).readback_state,
                ReadbackState.VERIFIED,
            )

            # Trying to resume while still unplugged is refused without starting an empty job.
            with self.assertRaises(SecondCopyError) as off_err:
                verify_second_copy(app, location_id=ext_loc_id, resume=True, background=False)
            self.assertEqual(off_err.exception.status, 409)
            self.assertEqual(off_err.exception.code, "disk_offline")
            self.assertIn("先插上「素材一号」，再点再核对", off_err.exception.message)

            # Plug back in and resume from item #2.
            plugged["online"] = True
            seen: list[str] = []
            run2 = verify_second_copy(
                app,
                location_id=ext_loc_id,
                resume=True,
                background=False,
                per_item_hook=lambda _i, t: seen.append(t["title"]),
            )
            self.assertTrue(run2["resumed"])
            self.assertEqual(seen, ["clip_b.mov"])
            self.assertEqual(run2["job"]["state"], "done")
            self.assertEqual(run2["job"]["result"], "verified")
            self.assertEqual(app.archive_location_store.load().location(ext_loc_id).readback_state, ReadbackState.VERIFIED)

    def test_stale_running_job_after_restart_is_treated_as_stopped(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            app, _local_root, _ext_root, ext_loc_id, _ = _make_fixture(root)
            job_path = sc_mod._verify_job_path(app)
            job_path.parent.mkdir(parents=True, exist_ok=True)
            write_json_atomic(job_path, {
                "schema_version": 1,
                "jobId": "vfy-stale",
                "state": "running",
                "stopReason": None,
                "result": None,
                "locationId": ext_loc_id,
                "targetDigest": "deadbeef",
                "totalCount": 2,
                "checkedCount": 1,
                "verifiedCount": 1,
                "checkedKeys": [],
                "currentTitle": "clip_b.mov",
                "mismatches": [],
                "missing": [],
                "unreadable": [],
                "offlineVolumes": [],
                "volumeChangedVolumes": [],
                "startedAt": "2026-12-25T01:00:00Z",
                "updatedAt": "2026-12-25T01:00:01Z",
                "finishedAt": None,
            })

            status = get_verify_status(app)
            self.assertEqual(status["job"]["state"], "stopped")
            self.assertEqual(status["job"]["stopReason"], "interrupted")
            self.assertIsNone(status["job"]["currentTitle"])

    def test_chunked_hash_stops_mid_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            big = Path(directory) / "big.mov"
            big.write_bytes(b"A" * (64 * 1024))
            stop = threading.Event()
            calls = {"n": 0}

            def should_stop() -> bool:
                calls["n"] += 1
                if calls["n"] >= 3:
                    stop.set()
                return stop.is_set()

            digest = _chunked_file_sha256(big, should_stop, chunk_size=4096)
            self.assertIsNone(digest)
            self.assertLess(calls["n"], 10)

    def test_verify_throttles_job_json_writes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            app, local_root, ext_root, ext_loc_id, _ = _make_fixture(root)
            idx = asset_library_index.load_index(app.asset_index_path)
            orig_rev = idx["revision"]
            for i in range(40):
                content = f"item-{i}".encode("utf-8")
                digest = _sha256_bytes(content)
                rel = f"archive/batch_{i:02d}.mov"
                (ext_root / rel).write_bytes(content)
                (local_root / rel).write_bytes(content)
                aid = f"asset_b_{i:02d}"
                idx, _ = asset_library_index.upsert_asset(idx, {
                    "asset_id": aid,
                    "title": f"batch_{i:02d}.mov",
                    "category": "video",
                    "public_status": "internal",
                    "card_path": f"cards/{aid}.asset.md",
                    "icloud_copy": None,
                    "source_project": None,
                    "source": "batch:test",
                    "source_relative_path": rel,
                    "source_sha256": digest,
                    "source_size": len(content),
                    "notes": "",
                    "tags": [],
                    "uses": [],
                    "cuts": [],
                    "locations": [
                        {"path": rel, "locationId": "local", "verified": True, "sha256": digest, "kind": "original"},
                        {"path": rel, "locationId": ext_loc_id, "verified": True, "sha256": digest, "kind": "original"},
                    ],
                })
            idx["revision"] = orig_rev + 1
            asset_library_index.save_index(app.asset_index_path, idx, expectedRevision=orig_rev)

            orig_save = sc_mod._save_verify_job
            write_calls = {"n": 0}

            def counting_save(a, j):
                write_calls["n"] += 1
                return orig_save(a, j)

            with mock.patch.object(sc_mod, "_save_verify_job", side_effect=counting_save):
                res = verify_second_copy(app, location_id=ext_loc_id, resume=False, background=False)
            self.assertEqual(res["job"]["verifiedCount"], 42)
            # Initial save + final done save (maybe 1 mid flush) — far fewer than 42 writes!
            self.assertLessEqual(write_calls["n"], 5)

    def test_count_second_copy_denied_returns_folder_denied(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            app, _local, _ext, _loc_id, _shas = _make_fixture(Path(directory))
            with mock.patch.object(sc_mod, "_load_index_state", return_value=(None, "denied")):
                with self.assertRaises(SecondCopyError) as ctx:
                    count_second_copy(app, raise_on_error=True)
                self.assertEqual((ctx.exception.status, ctx.exception.code), (403, "folder_denied"))
                soft = count_second_copy(app, raise_on_error=False)
                self.assertEqual(soft["state"], "denied")

    def test_where_for_asset_denied_returns_folder_denied(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            app, _local, _ext, _loc_id, _shas = _make_fixture(Path(directory))
            with mock.patch.object(sc_mod, "_load_index_state", return_value=(None, "denied")):
                with self.assertRaises(SecondCopyError) as ctx:
                    where_for_asset(app, "asset_clip_a")
                self.assertEqual((ctx.exception.status, ctx.exception.code), (403, "folder_denied"))

    def test_get_verify_status_denied_returns_folder_denied(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            app, _local, _ext, _loc_id, _shas = _make_fixture(Path(directory))
            job_path = sc_mod._verify_job_path(app)
            write_json_atomic(job_path, {})
            orig_read_text = Path.read_text

            def _deny_job(self_path: Path, *args, **kwargs):
                if self_path == job_path:
                    raise PermissionError("job denied")
                return orig_read_text(self_path, *args, **kwargs)

            with mock.patch.object(Path, "read_text", _deny_job):
                with self.assertRaises(SecondCopyError) as ctx:
                    get_verify_status(app)
                self.assertEqual((ctx.exception.status, ctx.exception.code), (403, "folder_denied"))


if __name__ == "__main__":
    unittest.main()

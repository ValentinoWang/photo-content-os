"""F07 tests for post-archive rename, swap, conflict, crash recovery, offline disk, find_moved, and 200-item job."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

from scripts.atomic_write import write_bytes_atomic, write_json_atomic
from scripts.intake import archive_batch, archive_replica, asset_library_index
from scripts.media import file_sha256
from scripts.media_ops import archive_rename
from studio.desk import cli
from studio.desk.registry import Registry
from studio.routes import footage
from studio.server import serve
from studio.settings.archive_location_config import (
    ArchiveLocationConfigStore,
    register_location,
)

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE_DIR_REL = f"{archive_batch.ARCHIVE_ROOT_DIRNAME}/2026/20260515_山路"


def _make_app(tmp_root: Path, *, with_ext_disk: bool = False) -> tuple[SimpleNamespace, Path, Path | None, str | None]:
    state_dir = tmp_root / "state"
    settings_dir = tmp_root / "settings"
    local_root = tmp_root / "media"
    state_dir.mkdir(parents=True, exist_ok=True)
    settings_dir.mkdir(parents=True, exist_ok=True)
    local_root.mkdir(parents=True, exist_ok=True)
    (local_root / ARCHIVE_DIR_REL).mkdir(parents=True, exist_ok=True)
    index_path = state_dir / "asset-library" / asset_library_index.INDEX_NAME
    index_path.parent.mkdir(parents=True, exist_ok=True)
    asset_library_index._write(index_path, asset_library_index.empty_index())

    ext_root: Path | None = None
    ext_loc_id: str | None = None
    store = ArchiveLocationConfigStore(settings_dir)
    if with_ext_disk:
        ext_root = tmp_root / "ext-disk"
        ext_root.mkdir(parents=True, exist_ok=True)
        (ext_root / ARCHIVE_DIR_REL).mkdir(parents=True, exist_ok=True)

        def probe_online(path: Path):
            p = path.resolve(strict=False)
            if p == ext_root.resolve(strict=False) or p.is_relative_to(ext_root.resolve(strict=False)):
                return {"volumeId": "vol-ext-1", "availableBytes": 50 * 1024**3}
            return {"volumeId": "vol-local", "availableBytes": 50 * 1024**3}

        reg = register_location(
            store,
            folder_ref="ext-ref",
            volume_id="vol-ext-1",
            label="素材一号",
            is_browser=True,
            volume_probe=probe_online,
            folder_resolver=lambda _a, _r: ext_root,
            local_root=local_root,
        )
        ext_loc_id = reg["location"]["id"]
        app = SimpleNamespace(
            store=SimpleNamespace(state_dir=state_dir),
            settings_dir=settings_dir,
            asset_index_path=index_path,
            media_root=local_root,
            archive_location_store=store,
            archive_roots={ext_loc_id: ext_root},
            archive_volume_probe=probe_online,
        )
    else:
        app = SimpleNamespace(
            store=SimpleNamespace(state_dir=state_dir),
            settings_dir=settings_dir,
            asset_index_path=index_path,
            media_root=local_root,
            archive_location_store=store,
        )
    return app, local_root, ext_root, ext_loc_id


def _seed_asset(
    app: SimpleNamespace,
    local_root: Path,
    *,
    asset_id: str,
    file_name: str,
    content: bytes,
    original_filename: str,
    title: str | None = None,
    place: str = "山路",
    facts: str = "林间弯道",
    segments: list[dict] | None = None,
    speech: list[dict] | None = None,
    usage: dict | None = None,
    tags: list[dict] | None = None,
    live_photo_id: str | None = None,
    original_asset_id: str | None = None,
    ext_root: Path | None = None,
    ext_loc_id: str | None = None,
    write_local_file: bool = True,
) -> tuple[str, str]:
    rel_path = f"{ARCHIVE_DIR_REL}/{file_name}"
    local_file = local_root / rel_path
    local_file.parent.mkdir(parents=True, exist_ok=True)
    if write_local_file:
        write_bytes_atomic(local_file, content, random_temp=True, fsync=True, cleanup="error")
        sha = file_sha256(local_file)
    else:
        import hashlib
        sha = hashlib.sha256(content).hexdigest()

    locations = [{
        "path": rel_path,
        "locationId": "local",
        "kind": "original",
        "verified": True,
        "sha256": sha,
        "verifiedAt": "2026-05-15T10:00:00Z",
        "renamed": True,
    }]
    if ext_root is not None and ext_loc_id:
        ext_file = ext_root / rel_path
        ext_file.parent.mkdir(parents=True, exist_ok=True)
        write_bytes_atomic(ext_file, content, random_temp=True, fsync=True, cleanup="error")
        locations.append({
            "path": rel_path,
            "locationId": ext_loc_id,
            "kind": "original",
            "verified": True,
            "sha256": sha,
            "verifiedAt": "2026-05-15T10:00:00Z",
            "renamed": True,
        })

    idx_path = app.asset_index_path
    with asset_library_index._locked(idx_path):
        index = asset_library_index.load_index(idx_path)
        payload = {
            "asset_id": asset_id,
            "title": title or Path(file_name).stem,
            "category": "风景",
            "public_status": "internal",
            "card_path": f"cards/{asset_id}.asset.md",
            "icloud_copy": None,
            "source_project": None,
            "source": "archive",
            "source_relative_path": rel_path,
            "source_sha256": sha,
            "source_size": len(content),
            "originalFilename": original_filename,
            "place": place,
            "capturedAt": "2026-05-15T10:00:00",
            "notes": "",
            "tags": tags or [{"category": "拍的什么", "value": "树林", "source": "human"}],
            "uses": [],
            "cuts": [],
            "facts": facts,
            "segments": segments or [{"startMs": 0, "endMs": 2000, "visual": "进山"}],
            "speech": speech or [{"startMs": 100, "endMs": 900, "text": "出发了"}],
            "usage": usage or {"favorites": [{"at": "2026-05-15T11:00:00Z", "startMs": None, "endMs": None}], "added": [], "used": []},
            "locations": locations,
            "livePhotoId": live_photo_id,
            "originalAssetId": original_asset_id,
        }
        updated, _ = asset_library_index.upsert_asset(index, payload)
        asset_library_index._write(idx_path, updated)
    return rel_path, sha


def _write_manifest(folder: Path, rows: list[dict]) -> Path:
    mpath = folder / archive_batch.ARCHIVE_MANIFEST_FILENAME
    write_json_atomic(mpath, {
        "schema_version": 1,
        "tool": "archive_batch",
        "batch_id": "batch-test",
        "batch_revision": 1,
        "plan_id": "plan-test",
        "plan_revision": 1,
        "renamed": True,
        "generated_at": "2026-05-15T10:00:00Z",
        "missing_copies": [],
        "files": rows,
    }, random_temp=True, fsync=True, cleanup="error")
    return mpath


def _manifest_entry(asset_id: str, file_name: str, original: str, content: bytes, sha: str) -> dict:
    return {
        "path": file_name,
        "size": len(content),
        "sha256": sha,
        "asset_id": asset_id,
        "original": original,
        "renamed": True,
        "tier": "特别好",
        "source_kind": "image",
    }


def _snapshot_preserved(asset: dict) -> dict:
    latest = asset["versions"][-1]
    return {
        "originalFilename": asset.get("originalFilename"),
        "facts": latest.get("facts"),
        "segments": latest.get("segments"),
        "speech": latest.get("speech"),
        "usage": latest.get("usage"),
        "tags": latest.get("tags"),
    }


class ArchiveRenameTests(unittest.TestCase):
    def test_name_entry_preserves_new_place_event_and_legacy_place(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app, local_root, _, _ = _make_app(Path(td))
            cases = (
                ("new", "20260515_山路_第8届青禾赛_选手热身_01.jpg", "第8届青禾赛",
                 "20260515_山路_第8届青禾赛_A12冲线_01.jpg"),
                ("legacy", "20260515_山路_选手热身_01.jpg", None, "20260515_山路_A12冲线_01.jpg"),
            )
            for aid, filename, event, expected in cases:
                with self.subTest(asset=aid):
                    _seed_asset(app, local_root, asset_id=aid, file_name=filename,
                                content=aid.encode(), original_filename=f"{aid}.jpg")
                    if event is not None:
                        index = asset_library_index.load_index(app.asset_index_path)
                        asset = asset_library_index.get_asset(index, aid)
                        index, _ = asset_library_index.upsert_asset(index, dict(asset, event=event))
                        asset_library_index.save_index(app.asset_index_path, index)
                    plan = archive_rename.plan_names(app, [{"assetId": aid, "what": "A12冲线"}], mode="names")
                    self.assertEqual(plan["groups"][0]["members"][0]["to"], expected)

        self.assertEqual(
            archive_rename._extract_name_context(
                {}, "素材归档/2026/20260515_山路_第8届青禾赛/20260515_山路_第8届青禾赛_选手热身_01.jpg",
            ),
            ("20260515", "山路_第8届青禾赛"),
        )

    def test_live_pair_and_raw_pair_rename_together_and_preserve_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app, local_root, _, _ = _make_app(Path(td))
            folder = local_root / ARCHIVE_DIR_REL
            files = [
                ("live-heic", "20260515_山路_林间路_01.heic", b"heic-bytes-01", "IMG_0001.HEIC", "lp-1"),
                ("live-mov", "20260515_山路_林间路_01.mov", b"mov-bytes-01", "IMG_0001.MOV", "lp-1"),
                ("raw-dng", "20260515_山路_松树_02.dng", b"dng-bytes-02", "IMG_0002.DNG", None),
                ("raw-jpg", "20260515_山路_松树_02.jpg", b"jpg-bytes-02", "IMG_0002.JPG", None),
            ]
            manifest_rows = []
            before_meta = {}
            for aid, fname, content, orig, lp_id in files:
                _, sha = _seed_asset(
                    app, local_root,
                    asset_id=aid, file_name=fname, content=content,
                    original_filename=orig, live_photo_id=lp_id,
                    facts=f"事实-{aid}",
                    segments=[{"startMs": 0, "endMs": 1500, "visual": f"画面-{aid}"}],
                    speech=[{"startMs": 100, "endMs": 800, "text": f"语音-{aid}"}],
                    tags=[{"category": "拍的什么", "value": "松林", "source": "human"}],
                )
                manifest_rows.append(_manifest_entry(aid, fname, orig, content, sha))
            _write_manifest(folder, manifest_rows)
            idx_before = asset_library_index.load_index(app.asset_index_path)
            for aid, *_ in files:
                before_meta[aid] = _snapshot_preserved(asset_library_index.get_asset(idx_before, aid))

            # Request both pairs by giving only one member of each pair.
            plan = archive_rename.plan_names(app, [
                {"assetId": "live-heic", "what": "晨雾"},
                {"assetId": "raw-dng", "what": "晨雾"},
            ], mode="names")
            self.assertEqual(plan["count"], 4)
            self.assertEqual(len(plan["groups"]), 2)
            self.assertIsNone(plan["groups"][0]["conflict"])
            self.assertIsNone(plan["groups"][1]["conflict"])
            live_stems = {Path(m["to"]).stem for m in plan["groups"][0]["members"]}
            raw_stems = {Path(m["to"]).stem for m in plan["groups"][1]["members"]}
            self.assertEqual(len(live_stems), 1)
            self.assertEqual(len(raw_stems), 1)
            self.assertNotEqual(live_stems, raw_stems)

            res = archive_rename.apply_names(app, plan["planId"], key="k-pairs")
            self.assertEqual(res["renamed"], 4)
            self.assertEqual(res["waitingFiles"], 0)
            self.assertEqual(res["waitingDisk"], 0)
            self.assertEqual(res["skipped"], [])

            # Verify disk, index, and archive_manifest.json agree and metadata untouched.
            idx_after = asset_library_index.load_index(app.asset_index_path)
            manifest_after = json.loads((folder / archive_batch.ARCHIVE_MANIFEST_FILENAME).read_text(encoding="utf-8"))
            manifest_by_id = {row["asset_id"]: row["path"] for row in manifest_after["files"]}
            for aid, old_name, content, orig, _ in files:
                asset = asset_library_index.get_asset(idx_after, aid)
                new_rel = asset["source_relative_path"]
                new_name = Path(new_rel).name
                self.assertFalse((folder / old_name).exists())
                self.assertTrue((local_root / new_rel).is_file())
                self.assertEqual((local_root / new_rel).read_bytes(), content)
                self.assertEqual(manifest_by_id[aid], new_name)
                self.assertEqual(asset["title"], Path(new_name).stem)
                self.assertEqual(asset["versions"][-1]["locations"][0]["path"], new_rel)
                self.assertEqual(_snapshot_preserved(asset), before_meta[aid])
            self.assertEqual(len(list(folder.glob(".rns-*"))), 0)

    def test_swap_a_and_b_and_undo_single_and_batch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app, local_root, _, _ = _make_app(Path(td))
            folder = local_root / ARCHIVE_DIR_REL
            content_a = b"CONTENT-AAA-1111"
            content_b = b"CONTENT-BBB-2222222"
            # originalFilename intentionally swapped so mode="original" swaps A <-> B.
            _, sha_a = _seed_asset(app, local_root, asset_id="a1", file_name="alpha.jpg", content=content_a, original_filename="beta.jpg")
            _, sha_b = _seed_asset(app, local_root, asset_id="b1", file_name="beta.jpg", content=content_b, original_filename="alpha.jpg")
            _write_manifest(folder, [
                _manifest_entry("a1", "alpha.jpg", "beta.jpg", content_a, sha_a),
                _manifest_entry("b1", "beta.jpg", "alpha.jpg", content_b, sha_b),
            ])

            plan = archive_rename.plan_names(app, [{"assetId": "a1"}, {"assetId": "b1"}], mode="original")
            self.assertEqual(plan["count"], 2)
            self.assertTrue(all(g["conflict"] is None for g in plan["groups"]))
            applied = archive_rename.apply_names(app, plan["planId"], key="k-swap")
            self.assertEqual(applied["renamed"], 2)
            self.assertEqual((folder / "beta.jpg").read_bytes(), content_a)
            self.assertEqual((folder / "alpha.jpg").read_bytes(), content_b)
            self.assertEqual(file_sha256(folder / "beta.jpg"), sha_a)
            self.assertEqual(file_sha256(folder / "alpha.jpg"), sha_b)

            # Undo whole swapped batch -> back to original names and hashes.
            undone = archive_rename.undo_names(app, applied["renameId"])
            self.assertEqual(undone["undone"], 2)
            self.assertEqual((folder / "alpha.jpg").read_bytes(), content_a)
            self.assertEqual((folder / "beta.jpg").read_bytes(), content_b)

            # Single-item undo inside a multi-group rename batch.
            _, _ = _seed_asset(app, local_root, asset_id="c1", file_name="20260515_山路_丙_01.jpg", content=b"ccc", original_filename="IMG_C.JPG")
            _, _ = _seed_asset(app, local_root, asset_id="d1", file_name="20260515_山路_丁_01.jpg", content=b"ddd", original_filename="IMG_D.JPG")
            p2 = archive_rename.plan_names(app, [
                {"assetId": "c1", "what": "新丙"},
                {"assetId": "d1", "what": "新丁"},
            ], mode="names")
            r2 = archive_rename.apply_names(app, p2["planId"], key="k-single-undo")
            c_new = Path(p2["groups"][0]["members"][0]["to"]).name
            d_new = Path(p2["groups"][1]["members"][0]["to"]).name
            self.assertTrue((folder / c_new).is_file())
            self.assertTrue((folder / d_new).is_file())
            u_one = archive_rename.undo_names(app, r2["renameId"], asset_ids=["c1"])
            self.assertEqual(u_one["undone"], 1)
            self.assertTrue((folder / "20260515_山路_丙_01.jpg").is_file())
            self.assertTrue((folder / d_new).is_file())
            # Undo remaining group
            u_rest = archive_rename.undo_names(app, r2["renameId"])
            self.assertEqual(u_rest["undone"], 1)
            self.assertTrue((folder / "20260515_山路_丁_01.jpg").is_file())

    def test_target_conflict_unindexed_and_case_insensitive_blocks_whole_group(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app, local_root, _, _ = _make_app(Path(td))
            folder = local_root / ARCHIVE_DIR_REL
            # Unindexed file on disk with uppercase extension to test case-insensitive collision on Linux too.
            write_bytes_atomic(folder / "OCCUPIED.JPG", b"foreign-file", random_temp=True, cleanup="error")
            _seed_asset(app, local_root, asset_id="g-heic", file_name="20260515_山路_原片_01.heic", content=b"heic", original_filename="occupied.heic", live_photo_id="lp-9")
            _seed_asset(app, local_root, asset_id="g-jpg", file_name="20260515_山路_原片_01.jpg", content=b"jpg", original_filename="occupied.jpg", live_photo_id="lp-9")

            plan = archive_rename.plan_names(app, [{"assetId": "g-heic"}], mode="original")
            self.assertEqual(plan["count"], 0)
            self.assertEqual(len(plan["groups"]), 1)
            self.assertIsNotNone(plan["groups"][0]["conflict"])
            self.assertEqual(plan["groups"][0]["conflict"]["code"], "target_exists")
            self.assertIn("这个名字已经有了，这一组先不改", plan["groups"][0]["conflict"]["message"])

            applied = archive_rename.apply_names(app, plan["planId"], key="k-conflict")
            self.assertEqual(applied["renamed"], 0)
            # Neither member of the group moved, and OCCUPIED.JPG untouched.
            self.assertTrue((folder / "20260515_山路_原片_01.heic").is_file())
            self.assertTrue((folder / "20260515_山路_原片_01.jpg").is_file())
            self.assertEqual((folder / "OCCUPIED.JPG").read_bytes(), b"foreign-file")

    def test_crash_at_temp_final_and_indexed_recovers_and_undoes(self) -> None:
        for crash_phase in ("temp", "final", "indexed"):
            with self.subTest(crash_phase=crash_phase), tempfile.TemporaryDirectory() as td:
                td_path = Path(td)
                app, local_root, _, _ = _make_app(td_path)
                folder = local_root / ARCHIVE_DIR_REL
                content_a = f"crash-a-{crash_phase}".encode()
                content_b = f"crash-b-{crash_phase}".encode()
                _, sha_a = _seed_asset(app, local_root, asset_id="ca", file_name="20260515_山路_甲_01.jpg", content=content_a, original_filename="A.JPG")
                _, sha_b = _seed_asset(app, local_root, asset_id="cb", file_name="20260515_山路_乙_01.jpg", content=content_b, original_filename="B.JPG")
                _write_manifest(folder, [
                    _manifest_entry("ca", "20260515_山路_甲_01.jpg", "A.JPG", content_a, sha_a),
                    _manifest_entry("cb", "20260515_山路_乙_01.jpg", "B.JPG", content_b, sha_b),
                ])
                plan = archive_rename.plan_names(app, [
                    {"assetId": "ca", "what": "新甲"},
                    {"assetId": "cb", "what": "新乙"},
                ], mode="names")
                plan_id = plan["planId"]
                new_a = plan["groups"][0]["members"][0]["to"]
                new_b = plan["groups"][1]["members"][0]["to"]

                # Real subprocess crash with os._exit(9).
                crash_code = f"""
import os, sys
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, {str(ROOT)!r})
sys.path.insert(0, {str(ROOT / 'scripts')!r})
from scripts.media_ops import archive_rename
app = SimpleNamespace(
    store=SimpleNamespace(state_dir=Path({str(app.store.state_dir)!r})),
    settings_dir=Path({str(app.settings_dir)!r}),
    asset_index_path=Path({str(app.asset_index_path)!r}),
    media_root=Path({str(local_root)!r}),
)
def _crash(phase):
    if phase == {crash_phase!r}:
        os._exit(9)
archive_rename.apply_names(app, {plan_id!r}, key="k-crash", _after_phase=_crash)
"""
                proc = subprocess.run([sys.executable, "-c", crash_code], capture_output=True, text=True, timeout=30)
                self.assertEqual(proc.returncode, 9, proc.stderr)

                # Restart via footage_boot (wait briefly for daemon recovery thread) and verify consistency.
                archive_rename.footage_boot(app)
                deadline = time.monotonic() + 10.0
                rename_id = None
                while time.monotonic() < deadline:
                    journals = [
                        p for p in (app.store.state_dir / "archive-renames").glob("rn-*.json")
                    ]
                    if journals:
                        data = json.loads(journals[0].read_text(encoding="utf-8"))
                        rename_id = data["renameId"]
                        if data.get("state") == "done":
                            break
                    time.sleep(0.05)
                self.assertIsNotNone(rename_id)
                self.assertEqual(len(list(folder.glob(".rns-*"))), 0)
                self.assertTrue((folder / new_a).is_file())
                self.assertTrue((folder / new_b).is_file())
                self.assertFalse((folder / "20260515_山路_甲_01.jpg").exists())
                self.assertFalse((folder / "20260515_山路_乙_01.jpg").exists())
                self.assertEqual((folder / new_a).read_bytes(), content_a)
                self.assertEqual((folder / new_b).read_bytes(), content_b)

                # Undo AFTER crash recovery must succeed and restore original names + hashes.
                undone = archive_rename.undo_names(app, rename_id)
                self.assertEqual(undone["undone"], 2)
                self.assertTrue((folder / "20260515_山路_甲_01.jpg").is_file())
                self.assertTrue((folder / "20260515_山路_乙_01.jpg").is_file())
                self.assertEqual(file_sha256(folder / "20260515_山路_甲_01.jpg"), sha_a)
                self.assertEqual(file_sha256(folder / "20260515_山路_乙_01.jpg"), sha_b)

    def test_offline_external_disk_sets_pending_path_and_work_copy_untouched(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app, local_root, ext_root, ext_loc_id = _make_app(Path(td), with_ext_disk=True)
            assert ext_root is not None and ext_loc_id is not None
            folder = local_root / ARCHIVE_DIR_REL
            content = b"offline-disk-media-bytes"
            old_name = "20260515_山路_旧名_01.jpg"
            _, sha = _seed_asset(
                app, local_root,
                asset_id="ext-a", file_name=old_name, content=content,
                original_filename="IMG_EXT.JPG",
                ext_root=ext_root, ext_loc_id=ext_loc_id,
            )
            # Create a work copy inside a project folder; it must remain untouched.
            work_copy = local_root / "作品" / "我的短片" / "01_素材" / "work_copy.jpg"
            write_bytes_atomic(work_copy, content, random_temp=True, cleanup="error")

            # Unplug external disk.
            app.archive_volume_probe = lambda p: {"volumeId": "vol-local", "availableBytes": 50 * 1024**3} if p.resolve(strict=False) == local_root.resolve(strict=False) else None

            plan = archive_rename.plan_names(app, [{"assetId": "ext-a", "what": "新名"}], mode="names")
            new_name = plan["groups"][0]["members"][0]["to"]
            new_rel = f"{ARCHIVE_DIR_REL}/{new_name}"
            res = archive_rename.apply_names(app, plan["planId"], key="k-offline")
            self.assertEqual(res["renamed"], 1)
            self.assertEqual(res["waitingFiles"], 0)
            self.assertEqual(res["waitingDisk"], 1)

            # Local renamed, work copy untouched, external disk untouched with pendingPath recorded.
            self.assertTrue((folder / new_name).is_file())
            self.assertTrue(work_copy.is_file())
            self.assertEqual(work_copy.read_bytes(), content)
            self.assertTrue((ext_root / ARCHIVE_DIR_REL / old_name).is_file())
            self.assertFalse((ext_root / new_rel).exists())

            idx = asset_library_index.load_index(app.asset_index_path)
            locs = asset_library_index.get_asset(idx, "ext-a")["versions"][-1]["locations"]
            ext_loc = next(l for l in locs if l["locationId"] == ext_loc_id)
            self.assertEqual(ext_loc["path"], f"{ARCHIVE_DIR_REL}/{old_name}")
            self.assertEqual(ext_loc["pendingPath"], new_rel)

            # Plug disk back in and let archive_replica reconcile pendingPath!
            app.archive_volume_probe = lambda p: (
                {"volumeId": "vol-ext-1", "availableBytes": 50 * 1024**3}
                if p.resolve(strict=False) == ext_root.resolve(strict=False)
                else {"volumeId": "vol-local", "availableBytes": 50 * 1024**3}
            )
            sync = archive_replica.sync_replicas(app, location_id=ext_loc_id)
            self.assertEqual(sync["failed"], [])
            self.assertTrue((ext_root / new_rel).is_file())
            self.assertFalse((ext_root / ARCHIVE_DIR_REL / old_name).exists())
            idx2 = asset_library_index.load_index(app.asset_index_path)
            ext_loc2 = next(l for l in asset_library_index.get_asset(idx2, "ext-a")["versions"][-1]["locations"] if l["locationId"] == ext_loc_id)
            self.assertEqual(ext_loc2["path"], new_rel)
            self.assertNotIn("pendingPath", ext_loc2)
            self.assertEqual(file_sha256(ext_root / new_rel), sha)

    def test_find_moved_unique_duplicate_and_missing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app, local_root, _, _ = _make_app(Path(td))
            folder = local_root / ARCHIVE_DIR_REL
            uniq_content = b"unique-moved-bytes-999"
            dup_content = b"duplicate-same-bytes-777"
            _seed_asset(app, local_root, asset_id="m-uniq", file_name="old_uniq.jpg", content=uniq_content, original_filename="U.JPG", write_local_file=False)
            _seed_asset(app, local_root, asset_id="m-dup", file_name="old_dup.jpg", content=dup_content, original_filename="D.JPG", write_local_file=False)
            _seed_asset(app, local_root, asset_id="m-miss", file_name="old_miss.jpg", content=b"gone-forever", original_filename="M.JPG", write_local_file=False)

            write_bytes_atomic(folder / "finder_uniq.jpg", uniq_content, random_temp=True, cleanup="error")
            write_bytes_atomic(folder / "copy_one.jpg", dup_content, random_temp=True, cleanup="error")
            write_bytes_atomic(folder / "copy_two.jpg", dup_content, random_temp=True, cleanup="error")

            res = archive_rename.find_moved(app, folder=ARCHIVE_DIR_REL)
            self.assertEqual(res["found"], [{"assetId": "m-uniq", "from": "old_uniq.jpg", "to": "finder_uniq.jpg"}])
            self.assertEqual(len(res["unsure"]), 1)
            self.assertEqual(res["unsure"][0]["assetId"], "m-dup")
            self.assertEqual([c["name"] for c in res["unsure"][0]["candidates"]], ["copy_one.jpg", "copy_two.jpg"])
            self.assertEqual(len(res["missing"]), 1)
            self.assertEqual(res["missing"][0]["assetId"], "m-miss")

            # Adopt the uniquely found file via mode="found".
            plan = archive_rename.plan_names(app, [{"assetId": "m-uniq", "to": "finder_uniq.jpg"}], mode="found")
            self.assertEqual(plan["count"], 1)
            applied = archive_rename.apply_names(app, plan["planId"], key="k-found")
            self.assertEqual(applied["renamed"], 1)
            idx = asset_library_index.load_index(app.asset_index_path)
            self.assertEqual(asset_library_index.get_asset(idx, "m-uniq")["source_relative_path"], f"{ARCHIVE_DIR_REL}/finder_uniq.jpg")

    def test_200_items_via_live_server_background_job_no_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            state_dir = td_path / "state"
            media_root = td_path / "media"
            state_dir.mkdir(parents=True, exist_ok=True)
            (media_root / ARCHIVE_DIR_REL).mkdir(parents=True, exist_ok=True)
            old_env = os.environ.get("LOCAL_MEDIA_ROOT")
            os.environ["LOCAL_MEDIA_ROOT"] = str(media_root)
            try:
                server = serve(state_dir=state_dir, port=0)
                worker = Thread(target=server.serve_forever, args=(0.02,))
                worker.start()
                port = server.server_port
                app = next(
                    cell.cell_contents
                    for cell in server.RequestHandlerClass._write_request.__closure__
                    if hasattr(cell.cell_contents, "direct_video")
                )
                app.media_root = media_root
                idx_path = app.asset_index_path
                idx_path.parent.mkdir(parents=True, exist_ok=True)
                asset_library_index._write(idx_path, asset_library_index.empty_index())

                # Batch-seed 200 archived files directly into index + disk.
                index = asset_library_index.empty_index()
                rows = []
                plan_items = []
                for i in range(200):
                    aid = f"bulk-{i:03d}"
                    fname = f"20260515_山路_素材_{i:03d}.jpg"
                    content = f"bulk-payload-{i:03d}".encode()
                    rel = f"{ARCHIVE_DIR_REL}/{fname}"
                    p = media_root / rel
                    write_bytes_atomic(p, content, random_temp=True, cleanup="error")
                    sha = file_sha256(p)
                    cand = asset_library_index._canonical_asset({
                        "asset_id": aid,
                        "title": Path(fname).stem,
                        "category": "风景",
                        "public_status": "internal",
                        "card_path": f"cards/{aid}.asset.md",
                        "icloud_copy": None,
                        "source_project": None,
                        "source": "archive",
                        "source_relative_path": rel,
                        "source_sha256": sha,
                        "source_size": len(content),
                        "originalFilename": f"IMG_{i:04d}.JPG",
                        "place": "山路",
                        "notes": "",
                        "tags": [],
                        "uses": [],
                        "cuts": [],
                        "locations": [{"path": rel, "locationId": "local", "kind": "original", "verified": True, "sha256": sha}],
                    })
                    rows.append(cand)
                    plan_items.append({"assetId": aid, "what": "批量夜景"})
                new_index = asset_library_index._build_index(index, 1, rows)
                asset_library_index._write(idx_path, new_index)

                session = server.desk_sessions
                cookie = session.exchange(session.link.split("#")[1]).split(";")[0]
                csrf = cli._request(port, "/api/bootstrap")[1]["csrfToken"]
                headers = {"Cookie": cookie, "Origin": session.origin, "X-Content-OS-CSRF": csrf}

                import urllib.request
                def post_op(op: str, body: dict) -> tuple[int, dict]:
                    req = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/desk/run/{op}",
                        data=json.dumps(body).encode("utf-8"),
                        headers={"Content-Type": "application/json", **headers},
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=15) as resp:
                        return resp.status, json.loads(resp.read().decode("utf-8"))

                s1, p_resp = post_op("footage.rename.plan", {"mode": "names", "items": plan_items})
                self.assertEqual(s1, 200)
                plan_id = p_resp["data"]["planId"]
                self.assertEqual(p_resp["data"]["count"], 200)

                t0 = time.monotonic()
                s2, a_resp = post_op("footage.rename.apply", {"planId": plan_id, "key": "k-bulk-200"})
                elapsed = time.monotonic() - t0
                self.assertEqual(s2, 200)
                self.assertLess(elapsed, 5.0)
                job_id = a_resp["data"]["jobId"]

                deadline = time.monotonic() + 30.0
                job = None
                while time.monotonic() < deadline:
                    _, j_resp = post_op("jobs.show", {"jobId": job_id})
                    job = j_resp["data"].get("job") or j_resp["data"]
                    if job.get("state") in ("done", "failed", "stopped"):
                        break
                    time.sleep(0.05)
                self.assertIsNotNone(job)
                self.assertEqual(job["state"], "done")
                result_payload = job.get("receipt") or job.get("result") or {}
                self.assertEqual(result_payload["renamed"], 200)
                self.assertEqual(len(list((media_root / ARCHIVE_DIR_REL).glob("20260515_山路_批量夜景_*.jpg"))), 200)

                server.shutdown()
                worker.join()
                server.server_close()
            finally:
                if old_env is None:
                    os.environ.pop("LOCAL_MEDIA_ROOT", None)
                else:
                    os.environ["LOCAL_MEDIA_ROOT"] = old_env


    def test_footage_registry_includes_all_rename_ops(self) -> None:
        reg = Registry()
        footage.register(reg)
        ops = {item["op"] for item in reg.catalog()["operations"]}
        for op in ("footage.rename.plan", "footage.rename.apply", "footage.rename.undo", "footage.rename.found"):
            self.assertIn(op, ops)

    def test_crash_between_link_and_unlink_local_and_external_recovers_and_swaps(self) -> None:
        # Local disk: both normal rename and A<->B swap interrupted between os.link and os.unlink.
        for mode_label in ("local-normal", "local-swap", "external-shm"):
            with self.subTest(mode=mode_label), tempfile.TemporaryDirectory() as td:
                td_path = Path(td)
                if mode_label == "external-shm":
                    shm = Path("/dev/shm")
                    if not (shm.is_dir() and os.path.ismount(shm) and os.stat(shm).st_dev != os.stat(td_path).st_dev):
                        self.skipTest("/dev/shm is not a separate mounted volume")
                    ext_base = Path(tempfile.mkdtemp(prefix="f07-ext-crash-", dir=str(shm)))
                else:
                    ext_base = None
                try:
                    app, local_root, ext_root, ext_loc_id = _make_app(td_path, with_ext_disk=False)
                    if ext_base is not None:
                        ext_root = ext_base / "ext-disk"
                        ext_root.mkdir(parents=True, exist_ok=True)
                        (ext_root / ARCHIVE_DIR_REL).mkdir(parents=True, exist_ok=True)
                        store = app.archive_location_store

                        def probe_online(path: Path, er=ext_root):
                            p = path.resolve(strict=False)
                            if p == er.resolve(strict=False) or p.is_relative_to(er.resolve(strict=False)):
                                return {"volumeId": "vol-shm-crash", "availableBytes": 50 * 1024**3}
                            return {"volumeId": "vol-local", "availableBytes": 50 * 1024**3}

                        reg = register_location(
                            store,
                            folder_ref="ext-shm",
                            volume_id="vol-shm-crash",
                            label="外接盘",
                            is_browser=True,
                            volume_probe=probe_online,
                            folder_resolver=lambda _a, _r, er=ext_root: er,
                            local_root=local_root,
                        )
                        ext_loc_id = reg["location"]["id"]
                        app.archive_roots = {ext_loc_id: ext_root}
                        app.archive_volume_probe = probe_online

                    folder = local_root / ARCHIVE_DIR_REL
                    if mode_label == "local-swap":
                        _, sha_a = _seed_asset(app, local_root, asset_id="sa", file_name="alpha.jpg", content=b"SWAP-A", original_filename="beta.jpg")
                        _, sha_b = _seed_asset(app, local_root, asset_id="sb", file_name="beta.jpg", content=b"SWAP-B", original_filename="alpha.jpg")
                        _write_manifest(folder, [
                            _manifest_entry("sa", "alpha.jpg", "beta.jpg", b"SWAP-A", sha_a),
                            _manifest_entry("sb", "beta.jpg", "alpha.jpg", b"SWAP-B", sha_b),
                        ])
                        plan = archive_rename.plan_names(app, [{"assetId": "sa"}, {"assetId": "sb"}], mode="original")
                        expected = {"beta.jpg": b"SWAP-A", "alpha.jpg": b"SWAP-B"}
                        orig_expected = {"alpha.jpg": b"SWAP-A", "beta.jpg": b"SWAP-B"}
                        target_prefix = str(folder)
                    else:
                        _, sha_a = _seed_asset(
                            app, local_root, asset_id="la", file_name="20260515_山路_旧_01.jpg",
                            content=b"LINK-CRASH-DATA", original_filename="ORIG_L.JPG",
                            ext_root=ext_root, ext_loc_id=ext_loc_id,
                        )
                        _write_manifest(folder, [
                            _manifest_entry("la", "20260515_山路_旧_01.jpg", "ORIG_L.JPG", b"LINK-CRASH-DATA", sha_a),
                        ])
                        if ext_root is not None:
                            _write_manifest(ext_root / ARCHIVE_DIR_REL, [
                                _manifest_entry("la", "20260515_山路_旧_01.jpg", "ORIG_L.JPG", b"LINK-CRASH-DATA", sha_a),
                            ])
                        plan = archive_rename.plan_names(app, [{"assetId": "la", "what": "新名"}], mode="names")
                        new_name = plan["groups"][0]["members"][0]["to"]
                        expected = {new_name: b"LINK-CRASH-DATA"}
                        orig_expected = {"20260515_山路_旧_01.jpg": b"LINK-CRASH-DATA"}
                        target_prefix = str(ext_root / ARCHIVE_DIR_REL) if ext_root is not None else str(folder)

                    ext_setup = ""
                    if ext_root is not None:
                        ext_setup = f"""
er = Path({str(ext_root)!r})
def probe(p):
    rp = p.resolve(strict=False)
    if rp == er.resolve(strict=False) or rp.is_relative_to(er.resolve(strict=False)):
        return {{"volumeId": "vol-shm-crash", "availableBytes": 50 * 1024**3}}
    return {{"volumeId": "vol-local", "availableBytes": 50 * 1024**3}}
app.archive_roots = {{{ext_loc_id!r}: er}}
app.archive_volume_probe = probe
"""
                    crash_code = f"""
import os, sys
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, {str(ROOT)!r})
sys.path.insert(0, {str(ROOT / 'scripts')!r})
from scripts.media_ops import archive_rename
from studio.settings.archive_location_config import ArchiveLocationConfigStore
app = SimpleNamespace(
    store=SimpleNamespace(state_dir=Path({str(app.store.state_dir)!r})),
    settings_dir=Path({str(app.settings_dir)!r}),
    asset_index_path=Path({str(app.asset_index_path)!r}),
    media_root=Path({str(local_root)!r}),
    archive_location_store=ArchiveLocationConfigStore(Path({str(app.settings_dir)!r})),
)
{ext_setup}
real_unlink = os.unlink
prefix = {target_prefix!r}
def crash_unlink(path):
    s = str(path)
    if s.startswith(prefix):
        os._exit(9)
    return real_unlink(path)
archive_rename.os.unlink = crash_unlink
archive_rename.apply_names(app, {plan['planId']!r}, key="k-link-crash")
"""
                    proc = subprocess.run([sys.executable, "-c", crash_code], capture_output=True, text=True, timeout=30)
                    self.assertEqual(proc.returncode, 9, proc.stderr)

                    # Verify two names pointing to the same inode really existed at the crash point.
                    check_dir = Path(target_prefix)
                    inodes = {}
                    for entry in check_dir.iterdir():
                        if entry.name == archive_batch.ARCHIVE_MANIFEST_FILENAME:
                            continue
                        inodes.setdefault(entry.lstat().st_ino, []).append(entry.name)
                    self.assertTrue(any(len(names) >= 2 for names in inodes.values()), inodes)

                    # Recover via footage_boot and wait for completion.
                    archive_rename.footage_boot(app)
                    deadline = time.monotonic() + 10.0
                    rename_id = None
                    while time.monotonic() < deadline:
                        journals = list((app.store.state_dir / "archive-renames").glob("rn-*.json"))
                        if journals:
                            jdata = json.loads(journals[0].read_text(encoding="utf-8"))
                            rename_id = jdata["renameId"]
                            if jdata.get("state") == "done":
                                break
                        time.sleep(0.05)
                    self.assertIsNotNone(rename_id)
                    self.assertEqual(len(list(folder.glob(".rns-*"))), 0)
                    for fname, content in expected.items():
                        self.assertTrue((folder / fname).is_file())
                        self.assertEqual((folder / fname).read_bytes(), content)
                    for fname in orig_expected:
                        if fname not in expected:
                            self.assertFalse((folder / fname).exists())
                    if ext_root is not None:
                        ext_folder = ext_root / ARCHIVE_DIR_REL
                        self.assertEqual(len(list(ext_folder.glob(".rns-*"))), 0)
                        for fname, content in expected.items():
                            self.assertTrue((ext_folder / fname).is_file())
                            self.assertEqual((ext_folder / fname).read_bytes(), content)
                        for fname in orig_expected:
                            if fname not in expected:
                                self.assertFalse((ext_folder / fname).exists())

                    # Manifest & index agree with disk.
                    idx = asset_library_index.load_index(app.asset_index_path)
                    manifest = json.loads((folder / archive_batch.ARCHIVE_MANIFEST_FILENAME).read_text(encoding="utf-8"))
                    m_paths = {row["asset_id"]: row["path"] for row in manifest["files"]}
                    for asset in idx["assets"]:
                        aid = asset["assetId"]
                        rel = asset["source_relative_path"]
                        self.assertTrue((local_root / rel).is_file())
                        self.assertEqual(m_paths[aid], Path(rel).name)

                    # Undo must succeed cleanly.
                    undone = archive_rename.undo_names(app, rename_id)
                    self.assertEqual(undone["undone"], len(expected))
                    for fname, content in orig_expected.items():
                        self.assertTrue((folder / fname).is_file())
                        self.assertEqual((folder / fname).read_bytes(), content)
                finally:
                    if ext_base is not None:
                        import shutil
                        shutil.rmtree(ext_base, ignore_errors=True)

    def test_foreign_file_during_temp_phase_rolls_back_group_and_three_failures_stop(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app, local_root, _, _ = _make_app(Path(td))
            folder = local_root / ARCHIVE_DIR_REL
            # Group 0 (pair) will be blocked mid-flight by a foreign file; Group 1 must succeed.
            _seed_asset(app, local_root, asset_id="p-heic", file_name="20260515_山路_甲_01.heic", content=b"heic-1", original_filename="P1.HEIC", live_photo_id="lp-t")
            _seed_asset(app, local_root, asset_id="p-mov", file_name="20260515_山路_甲_01.mov", content=b"mov-1", original_filename="P1.MOV", live_photo_id="lp-t")
            _seed_asset(app, local_root, asset_id="ok-1", file_name="20260515_山路_乙_01.jpg", content=b"ok-1", original_filename="OK1.JPG")
            plan = archive_rename.plan_names(app, [
                {"assetId": "p-heic", "what": "撞名"},
                {"assetId": "ok-1", "what": "正常"},
            ], mode="names")
            blocked_target = plan["groups"][0]["members"][0]["to"]
            ok_target = plan["groups"][1]["members"][0]["to"]

            def plant_foreign(phase: str) -> None:
                if phase == "temp":
                    write_bytes_atomic(folder / blocked_target, b"FOREIGN", random_temp=True, cleanup="error")

            res = archive_rename.apply_names(app, plan["planId"], key="k-mid-collision", _after_phase=plant_foreign)
            self.assertEqual(res["renamed"], 1)
            self.assertEqual({s["assetId"] for s in res["skipped"]}, {"p-heic", "p-mov"})
            self.assertTrue((folder / "20260515_山路_甲_01.heic").is_file())
            self.assertTrue((folder / "20260515_山路_甲_01.mov").is_file())
            self.assertEqual((folder / blocked_target).read_bytes(), b"FOREIGN")
            self.assertTrue((folder / ok_target).is_file())
            self.assertEqual(len(list(folder.glob(".rns-*"))), 0)

        # 3 consecutive failures stop remaining groups without leaving .rns- files.
        with tempfile.TemporaryDirectory() as td:
            app, local_root, _, _ = _make_app(Path(td))
            folder = local_root / ARCHIVE_DIR_REL
            for i in range(5):
                _seed_asset(app, local_root, asset_id=f"cf-{i}", file_name=f"20260515_山路_序_{i:02d}.jpg", content=f"c-{i}".encode(), original_filename=f"C{i}.JPG")
            plan2 = archive_rename.plan_names(app, [{"assetId": f"cf-{i}", "what": f"目标{i}"} for i in range(5)], mode="names")
            targets = [plan2["groups"][i]["members"][0]["to"] for i in range(5)]

            def plant_three(phase: str) -> None:
                if phase == "temp":
                    for i in (1, 2, 3):
                        write_bytes_atomic(folder / targets[i], f"FOREIGN-{i}".encode(), random_temp=True, cleanup="error")

            res2 = archive_rename.apply_names(app, plan2["planId"], key="k-3fail", _after_phase=plant_three)
            self.assertEqual(res2["renamed"], 1)
            self.assertTrue(res2.get("stopped"))
            self.assertTrue((folder / targets[0]).is_file())
            for i in (1, 2, 3, 4):
                self.assertTrue((folder / f"20260515_山路_序_{i:02d}.jpg").is_file())
            self.assertEqual(len(list(folder.glob(".rns-*"))), 0)

    def test_missing_raw_blocks_jpg_in_apply_and_undo_and_vacated_excludes_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app, local_root, _, _ = _make_app(Path(td))
            folder = local_root / ARCHIVE_DIR_REL
            _seed_asset(app, local_root, asset_id="raw-1", file_name="20260515_山路_山峰_01.dng", content=b"dng", original_filename="R1.DNG")
            _seed_asset(app, local_root, asset_id="jpg-1", file_name="20260515_山路_山峰_01.jpg", content=b"jpg", original_filename="R1.JPG")
            # Another asset trying to move into jpg-1's name must NOT succeed when raw+jpg group is skipped!
            _seed_asset(app, local_root, asset_id="other-1", file_name="other.jpg", content=b"other", original_filename="20260515_山路_山峰_01.jpg")
            plan = archive_rename.plan_names(app, [
                {"assetId": "raw-1"},
                {"assetId": "other-1"},
            ], mode="original")
            # Delete RAW right before apply.
            (folder / "20260515_山路_山峰_01.dng").unlink()
            res = archive_rename.apply_names(app, plan["planId"], key="k-missing-raw")
            self.assertEqual(res["renamed"], 0)
            self.assertTrue((folder / "20260515_山路_山峰_01.jpg").is_file())
            self.assertTrue((folder / "other.jpg").is_file())

        # Undo side: missing RAW after forward rename prevents JPG from undoing alone.
        with tempfile.TemporaryDirectory() as td:
            app, local_root, _, _ = _make_app(Path(td))
            folder = local_root / ARCHIVE_DIR_REL
            _seed_asset(app, local_root, asset_id="raw-2", file_name="20260515_山路_云海_01.dng", content=b"dng2", original_filename="R2.DNG")
            _seed_asset(app, local_root, asset_id="jpg-2", file_name="20260515_山路_云海_01.jpg", content=b"jpg2", original_filename="R2.JPG")
            plan = archive_rename.plan_names(app, [{"assetId": "raw-2", "what": "新云"}], mode="names")
            applied = archive_rename.apply_names(app, plan["planId"], key="k-pair-undo")
            self.assertEqual(applied["renamed"], 2)
            new_dng = next(m["to"] for m in plan["groups"][0]["members"] if m["assetId"] == "raw-2")
            new_jpg = next(m["to"] for m in plan["groups"][0]["members"] if m["assetId"] == "jpg-2")
            (folder / new_dng).unlink()
            undone = archive_rename.undo_names(app, applied["renameId"])
            self.assertEqual(undone["undone"], 0)
            self.assertEqual({s["assetId"] for s in undone["skipped"]}, {"raw-2", "jpg-2"})
            self.assertTrue((folder / new_jpg).is_file())

    def test_should_stop_genuinely_stops_between_groups(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app, local_root, _, _ = _make_app(Path(td))
            folder = local_root / ARCHIVE_DIR_REL
            for i in range(3):
                _seed_asset(app, local_root, asset_id=f"st-{i}", file_name=f"20260515_山路_停_{i:02d}.jpg", content=f"s-{i}".encode(), original_filename=f"S{i}.JPG")
            plan = archive_rename.plan_names(app, [{"assetId": f"st-{i}", "what": f"改{i}"} for i in range(3)], mode="names")
            checks = {"n": 0}

            def stop_after_first() -> bool:
                checks["n"] += 1
                return checks["n"] >= 2

            res = archive_rename.apply_names(app, plan["planId"], key="k-stop", _should_stop=stop_after_first)
            self.assertEqual(res["renamed"], 1)
            self.assertTrue(res.get("stopped"))
            self.assertTrue((folder / plan["groups"][0]["members"][0]["to"]).is_file())
            self.assertTrue((folder / "20260515_山路_停_01.jpg").is_file())
            self.assertTrue((folder / "20260515_山路_停_02.jpg").is_file())
            self.assertEqual(len(list(folder.glob(".rns-*"))), 0)

    def test_undo_crash_before_recording_original_recovers_on_boot(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app, local_root, _, _ = _make_app(Path(td))
            folder = local_root / ARCHIVE_DIR_REL
            _seed_asset(app, local_root, asset_id="u1", file_name="20260515_山路_撤_01.jpg", content=b"undo-crash", original_filename="U1.JPG")
            plan = archive_rename.plan_names(app, [{"assetId": "u1", "what": "新撤"}], mode="names")
            applied = archive_rename.apply_names(app, plan["planId"], key="k-uc")
            rename_id = applied["renameId"]

            crash_code = f"""
import os, sys
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, {str(ROOT)!r})
sys.path.insert(0, {str(ROOT / 'scripts')!r})
from scripts.media_ops import archive_rename
app = SimpleNamespace(
    store=SimpleNamespace(state_dir=Path({str(app.store.state_dir)!r})),
    settings_dir=Path({str(app.settings_dir)!r}),
    asset_index_path=Path({str(app.asset_index_path)!r}),
    media_root=Path({str(local_root)!r}),
)
archive_rename.undo_names(app, {rename_id!r}, _after_phase=lambda p: os._exit(9) if p == "undone" else None)
"""
            proc = subprocess.run([sys.executable, "-c", crash_code], capture_output=True, text=True, timeout=30)
            self.assertEqual(proc.returncode, 9, proc.stderr)
            orig_path = app.store.state_dir / "archive-renames" / f"{rename_id}.json"
            self.assertEqual(json.loads(orig_path.read_text(encoding="utf-8"))["state"], "done")

            archive_rename.footage_boot(app)
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                if json.loads(orig_path.read_text(encoding="utf-8"))["state"] == "undone":
                    break
                time.sleep(0.05)
            self.assertEqual(json.loads(orig_path.read_text(encoding="utf-8"))["state"], "undone")
            again = archive_rename.undo_names(app, rename_id)
            self.assertEqual(again, {"undone": 0, "skipped": []})
            self.assertTrue((folder / "20260515_山路_撤_01.jpg").is_file())

    def test_unrelated_index_change_allows_apply_and_changed_item_skips_only_its_group(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app, local_root, _, _ = _make_app(Path(td))
            folder = local_root / ARCHIVE_DIR_REL
            _seed_asset(app, local_root, asset_id="ia", file_name="20260515_山路_好_01.jpg", content=b"good-a", original_filename="IA.JPG")
            _seed_asset(app, local_root, asset_id="ib", file_name="20260515_山路_变_01.jpg", content=b"changed-b", original_filename="IB.JPG")
            _seed_asset(app, local_root, asset_id="ic", file_name="20260515_山路_旁_01.jpg", content=b"other-c", original_filename="IC.JPG")
            plan = archive_rename.plan_names(app, [
                {"assetId": "ia", "what": "新好"},
                {"assetId": "ib", "what": "新变"},
            ], mode="names")
            # Bump index revision via unrelated asset C AND mutate B's recorded sha256.
            idx = asset_library_index.load_index(app.asset_index_path)
            c_asset = asset_library_index.get_asset(idx, "ic")
            idx, _ = asset_library_index.upsert_asset(idx, {**c_asset, "notes": "后台补过"})
            b_asset = asset_library_index.get_asset(idx, "ib")
            idx, _ = asset_library_index.upsert_asset(idx, {**b_asset, "source_sha256": "f" * 64})
            # Explicitly patch version sha256 too to simulate real hash drift.
            for row in idx["assets"]:
                if row["assetId"] == "ib":
                    row["versions"][-1]["sha256"] = "f" * 64
            asset_library_index._write(app.asset_index_path, idx)

            res = archive_rename.apply_names(app, plan["planId"], key="k-partial-stale")
            self.assertEqual(res["renamed"], 1)
            self.assertEqual([s["assetId"] for s in res["skipped"]], ["ib"])
            self.assertTrue((folder / plan["groups"][0]["members"][0]["to"]).is_file())
            self.assertTrue((folder / "20260515_山路_变_01.jpg").is_file())

    def test_corrupt_manifest_and_corrupt_disk_bindings_reported(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app, local_root, ext_root, ext_loc_id = _make_app(Path(td), with_ext_disk=True)
            folder = local_root / ARCHIVE_DIR_REL
            _seed_asset(app, local_root, asset_id="mf-1", file_name="20260515_山路_单_01.jpg", content=b"mf-data", original_filename="M1.JPG", ext_root=ext_root, ext_loc_id=ext_loc_id)
            (folder / archive_batch.ARCHIVE_MANIFEST_FILENAME).write_text("{broken json", encoding="utf-8")
            plan = archive_rename.plan_names(app, [{"assetId": "mf-1", "what": "坏单"}], mode="names")
            res = archive_rename.apply_names(app, plan["planId"], key="k-bad-mf")
            self.assertEqual(res["renamed"], 1)
            self.assertTrue(res.get("manifestUnreadable"))
            self.assertTrue((folder / plan["groups"][0]["members"][0]["to"]).is_file())

            # Now corrupt archive_volume_bindings.json and ensure it is NOT misreported as offline.
            bindings_file = app.settings_dir / "archive_volume_bindings.json"
            bindings_file.write_text("{corrupt", encoding="utf-8")
            _path, status = archive_rename._external_root_status(app, ext_loc_id)
            self.assertEqual(status, "unreadable")
            plan2 = archive_rename.plan_names(app, [{"assetId": "mf-1", "what": "再改"}], mode="names")
            self.assertEqual(plan2["groups"][0]["conflict"]["code"], "disk_unreadable")

    def test_external_shm_sparse_20gb_rename_and_undo_under_one_second(self) -> None:
        shm = Path("/dev/shm")
        if not (shm.is_dir() and os.path.ismount(shm)):
            self.skipTest("/dev/shm is not a separate mounted volume")
        ext_base = Path(tempfile.mkdtemp(prefix="f07-sparse-", dir=str(shm)))
        try:
            with tempfile.TemporaryDirectory() as td:
                td_path = Path(td)
                if os.stat(shm).st_dev == os.stat(td_path).st_dev:
                    self.skipTest("/dev/shm shares device with temp dir")
                app, local_root, _, _ = _make_app(td_path, with_ext_disk=False)
                ext_root = ext_base / "disk"
                ext_root.mkdir(parents=True, exist_ok=True)
                (ext_root / ARCHIVE_DIR_REL).mkdir(parents=True, exist_ok=True)
                store = app.archive_location_store

                def probe_online(path: Path):
                    p = path.resolve(strict=False)
                    if p == ext_root.resolve(strict=False) or p.is_relative_to(ext_root.resolve(strict=False)):
                        return {"volumeId": "vol-sparse", "availableBytes": 100 * 1024**3}
                    return {"volumeId": "vol-local", "availableBytes": 100 * 1024**3}

                reg = register_location(
                    store, folder_ref="ext-sparse", volume_id="vol-sparse", label="快盘",
                    is_browser=True, volume_probe=probe_online,
                    folder_resolver=lambda _a, _r: ext_root, local_root=local_root,
                )
                ext_loc_id = reg["location"]["id"]
                app.archive_roots = {ext_loc_id: ext_root}
                app.archive_volume_probe = probe_online

                sparse_size = 20 * 1024**3
                fname = "20260515_山路_大文件_01.mov"
                rel = f"{ARCHIVE_DIR_REL}/{fname}"
                for base in (local_root, ext_root):
                    p = base / rel
                    p.parent.mkdir(parents=True, exist_ok=True)
                    with open(p, "wb") as f:
                        f.truncate(sparse_size)
                fake_sha = "a" * 64
                idx = asset_library_index.load_index(app.asset_index_path)
                idx, _ = asset_library_index.upsert_asset(idx, {
                    "asset_id": "big-1", "title": Path(fname).stem, "category": "风景",
                    "public_status": "internal", "card_path": "cards/big-1.asset.md",
                    "icloud_copy": None, "source_project": None, "source": "archive",
                    "source_relative_path": rel, "source_sha256": fake_sha, "source_size": sparse_size,
                    "originalFilename": "BIG_0001.MOV", "place": "山路", "notes": "", "tags": [],
                    "uses": [], "cuts": [],
                    "locations": [
                        {"path": rel, "locationId": "local", "kind": "original", "verified": True, "sha256": fake_sha},
                        {"path": rel, "locationId": ext_loc_id, "kind": "original", "verified": True, "sha256": fake_sha},
                    ],
                })
                asset_library_index._write(app.asset_index_path, idx)

                plan = archive_rename.plan_names(app, [{"assetId": "big-1", "what": "极速"}], mode="names")
                t0 = time.monotonic()
                applied = archive_rename.apply_names(app, plan["planId"], key="k-sparse")
                apply_sec = time.monotonic() - t0
                self.assertEqual(applied["renamed"], 1)
                self.assertEqual(applied["waitingDisk"], 0)
                self.assertLess(apply_sec, 1.0, f"apply took {apply_sec:.3f}s")

                t1 = time.monotonic()
                undone = archive_rename.undo_names(app, applied["renameId"])
                undo_sec = time.monotonic() - t1
                self.assertEqual(undone["undone"], 1)
                self.assertLess(undo_sec, 1.0, f"undo took {undo_sec:.3f}s")
        finally:
            import shutil
            shutil.rmtree(ext_base, ignore_errors=True)

    def test_same_size_foreign_files_on_old_and_new_keep_local_temp_and_recover_on_boot(self) -> None:
        import threading

        with tempfile.TemporaryDirectory() as td:
            app, local_root, _, _ = _make_app(Path(td))
            folder = local_root / ARCHIVE_DIR_REL
            old_name = "20260515_山路_保_01.jpg"
            user_bytes = b"USER-DATA-123456"
            fake_old = b"FAKE-OLD--123456"
            fake_new = b"FAKE-NEW--123456"
            self.assertEqual(len(user_bytes), len(fake_old))
            self.assertEqual(len(user_bytes), len(fake_new))
            _, orig_sha = _seed_asset(
                app, local_root, asset_id="keep-1", file_name=old_name,
                content=user_bytes, original_filename="KEEP1.JPG",
            )
            plan = archive_rename.plan_names(app, [{"assetId": "keep-1", "what": "防丢"}], mode="names")
            new_name = plan["groups"][0]["members"][0]["to"]

            def plant_same_size(phase: str) -> None:
                if phase == "temp":
                    write_bytes_atomic(folder / old_name, fake_old, random_temp=True, cleanup="error")
                    write_bytes_atomic(folder / new_name, fake_new, random_temp=True, cleanup="error")

            res = archive_rename.apply_names(app, plan["planId"], key="k-left-local", _after_phase=plant_same_size)
            self.assertEqual(res["renamed"], 0)
            temps = list(folder.glob(".rns-*"))
            self.assertEqual(len(temps), 1, f"expected temp file preserved, found {temps}")
            tmp_path = temps[0]
            self.assertTrue((folder / old_name).is_file())
            self.assertTrue((folder / new_name).is_file())
            self.assertEqual(file_sha256(tmp_path), orig_sha)
            self.assertEqual((folder / old_name).read_bytes(), fake_old)
            self.assertEqual((folder / new_name).read_bytes(), fake_new)

            expected_msg = f"「{old_name}」改不回去，那个名字被别的文件占了，它现在叫「{tmp_path.name}」"
            left_skips = [s for s in res["skipped"] if s.get("code") == "left_on_temp"]
            self.assertEqual(len(left_skips), 1, res["skipped"])
            self.assertEqual(left_skips[0]["assetId"], "keep-1")
            self.assertEqual(left_skips[0]["message"], expected_msg)

            jpath = app.store.state_dir / "archive-renames" / f"{res['renameId']}.json"
            jdata = json.loads(jpath.read_text(encoding="utf-8"))
            self.assertEqual(len(jdata.get("leftOnTemp") or []), 1, jdata)

            # While original name is still occupied, boot recovery must keep all 3 files.
            archive_rename.footage_boot(app)
            for t in threading.enumerate():
                if t.name == "archive-rename-boot":
                    t.join(timeout=10.0)
            self.assertTrue(tmp_path.is_file())
            self.assertEqual(file_sha256(tmp_path), orig_sha)
            self.assertEqual((folder / old_name).read_bytes(), fake_old)
            self.assertEqual((folder / new_name).read_bytes(), fake_new)
            self.assertEqual(len(json.loads(jpath.read_text(encoding="utf-8")).get("leftOnTemp") or []), 1)

            # Free original name and run boot recovery again: user's file returns home cleanly.
            (folder / old_name).unlink()
            archive_rename.footage_boot(app)
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                if not json.loads(jpath.read_text(encoding="utf-8")).get("leftOnTemp"):
                    break
                time.sleep(0.05)
            for t in threading.enumerate():
                if t.name == "archive-rename-boot":
                    t.join(timeout=10.0)
            self.assertEqual(len(list(folder.glob(".rns-*"))), 0)
            self.assertTrue((folder / old_name).is_file())
            self.assertEqual(file_sha256(folder / old_name), orig_sha)
            self.assertEqual((folder / new_name).read_bytes(), fake_new)
            self.assertEqual(json.loads(jpath.read_text(encoding="utf-8")).get("leftOnTemp"), [])

    def test_same_size_foreign_files_on_old_and_new_keep_external_shm_temp_and_recover_on_boot(self) -> None:
        import shutil
        import threading

        shm = Path("/dev/shm")
        if not (shm.is_dir() and os.path.ismount(shm)):
            self.skipTest("/dev/shm is not a separate mounted volume")
        ext_base = Path(tempfile.mkdtemp(prefix="f07c-ext-", dir=str(shm)))
        try:
            with tempfile.TemporaryDirectory() as td:
                td_path = Path(td)
                if os.stat(shm).st_dev == os.stat(td_path).st_dev:
                    self.skipTest("/dev/shm shares device with temp dir")
                app, local_root, _, _ = _make_app(td_path, with_ext_disk=False)
                ext_root = ext_base / "ext-disk"
                ext_folder = ext_root / ARCHIVE_DIR_REL
                ext_folder.mkdir(parents=True, exist_ok=True)
                store = app.archive_location_store

                def probe_online(path: Path):
                    p = path.resolve(strict=False)
                    if p == ext_root.resolve(strict=False) or p.is_relative_to(ext_root.resolve(strict=False)):
                        return {"volumeId": "vol-shm-f07c", "availableBytes": 50 * 1024**3}
                    return {"volumeId": "vol-local", "availableBytes": 50 * 1024**3}

                reg = register_location(
                    store,
                    folder_ref="ext-shm-f07c",
                    volume_id="vol-shm-f07c",
                    label="外接盘",
                    is_browser=True,
                    volume_probe=probe_online,
                    folder_resolver=lambda _a, _r: ext_root,
                    local_root=local_root,
                )
                ext_loc_id = reg["location"]["id"]
                app.archive_roots = {ext_loc_id: ext_root}
                app.archive_volume_probe = probe_online

                old_name = "20260515_山路_盘_01.jpg"
                user_bytes = b"EXT-USER--654321"
                fake_old = b"EXT-FAKEO-654321"
                fake_new = b"EXT-FAKEN-654321"
                self.assertEqual(len(user_bytes), len(fake_old))
                self.assertEqual(len(user_bytes), len(fake_new))
                _, orig_sha = _seed_asset(
                    app, local_root, asset_id="ext-keep-1", file_name=old_name,
                    content=user_bytes, original_filename="EXTK1.JPG",
                    ext_root=ext_root, ext_loc_id=ext_loc_id,
                )
                plan = archive_rename.plan_names(app, [{"assetId": "ext-keep-1", "what": "盘防丢"}], mode="names")
                new_name = plan["groups"][0]["members"][0]["to"]

                real_rename = archive_rename._rename_no_overwrite
                injected = {"done": False}

                def wrap_rename(src: Path, dst: Path, *, cache=None) -> None:
                    real_rename(src, dst, cache=cache)
                    if (
                        not injected["done"]
                        and src == ext_folder / old_name
                        and dst.parent == ext_folder
                        and dst.name.startswith(".rns-")
                    ):
                        injected["done"] = True
                        write_bytes_atomic(ext_folder / old_name, fake_old, random_temp=True, cleanup="error")
                        write_bytes_atomic(ext_folder / new_name, fake_new, random_temp=True, cleanup="error")

                archive_rename._rename_no_overwrite = wrap_rename
                try:
                    res = archive_rename.apply_names(app, plan["planId"], key="k-left-ext")
                finally:
                    archive_rename._rename_no_overwrite = real_rename

                self.assertTrue(injected["done"])
                temps = list(ext_folder.glob(".rns-*"))
                self.assertEqual(len(temps), 1, f"expected external temp file preserved, found {temps}")
                tmp_path = temps[0]
                self.assertTrue((ext_folder / old_name).is_file())
                self.assertTrue((ext_folder / new_name).is_file())
                self.assertEqual(file_sha256(tmp_path), orig_sha)
                self.assertEqual((ext_folder / old_name).read_bytes(), fake_old)
                self.assertEqual((ext_folder / new_name).read_bytes(), fake_new)

                expected_msg = f"「{old_name}」改不回去，那个名字被别的文件占了，它现在叫「{tmp_path.name}」"
                left_skips = [s for s in res["skipped"] if s.get("code") == "left_on_temp"]
                self.assertEqual(len(left_skips), 1, res["skipped"])
                self.assertEqual(left_skips[0]["assetId"], "ext-keep-1")
                self.assertEqual(left_skips[0]["message"], expected_msg)

                jpath = app.store.state_dir / "archive-renames" / f"{res['renameId']}.json"
                jdata = json.loads(jpath.read_text(encoding="utf-8"))
                self.assertEqual(len(jdata.get("leftOnTemp") or []), 1, jdata)
                self.assertEqual(jdata["leftOnTemp"][0].get("scope"), "external")

                # While original name is still occupied, boot recovery must keep all 3 files.
                archive_rename.footage_boot(app)
                for t in threading.enumerate():
                    if t.name == "archive-rename-boot":
                        t.join(timeout=10.0)
                self.assertTrue(tmp_path.is_file())
                self.assertEqual(file_sha256(tmp_path), orig_sha)
                self.assertEqual((ext_folder / old_name).read_bytes(), fake_old)
                self.assertEqual((ext_folder / new_name).read_bytes(), fake_new)
                self.assertEqual(len(json.loads(jpath.read_text(encoding="utf-8")).get("leftOnTemp") or []), 1)

                # Free original name on external disk and run boot recovery again.
                (ext_folder / old_name).unlink()
                archive_rename.footage_boot(app)
                deadline = time.monotonic() + 10.0
                while time.monotonic() < deadline:
                    if not json.loads(jpath.read_text(encoding="utf-8")).get("leftOnTemp"):
                        break
                    time.sleep(0.05)
                for t in threading.enumerate():
                    if t.name == "archive-rename-boot":
                        t.join(timeout=10.0)
                self.assertEqual(len(list(ext_folder.glob(".rns-*"))), 0)
                self.assertTrue((ext_folder / old_name).is_file())
                self.assertEqual(file_sha256(ext_folder / old_name), orig_sha)
                self.assertEqual((ext_folder / new_name).read_bytes(), fake_new)
                self.assertEqual(json.loads(jpath.read_text(encoding="utf-8")).get("leftOnTemp"), [])
        finally:
            shutil.rmtree(ext_base, ignore_errors=True)

    def test_http_undo_found_and_plan_found_return_jobs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            state_dir = td_path / "state"
            media_root = td_path / "media"
            state_dir.mkdir(parents=True, exist_ok=True)
            (media_root / ARCHIVE_DIR_REL).mkdir(parents=True, exist_ok=True)
            old_env = os.environ.get("LOCAL_MEDIA_ROOT")
            os.environ["LOCAL_MEDIA_ROOT"] = str(media_root)
            server = serve(state_dir=state_dir, port=0)
            worker = Thread(target=server.serve_forever, args=(0.02,))
            worker.start()
            try:
                port = server.server_port
                app = next(
                    cell.cell_contents
                    for cell in server.RequestHandlerClass._write_request.__closure__
                    if hasattr(cell.cell_contents, "direct_video")
                )
                app.media_root = media_root
                idx_path = app.asset_index_path
                idx_path.parent.mkdir(parents=True, exist_ok=True)
                asset_library_index._write(idx_path, asset_library_index.empty_index())

                _seed_asset(app, media_root, asset_id="j1", file_name="20260515_山路_原_01.jpg", content=b"job-data-1", original_filename="J1.JPG")
                _seed_asset(app, media_root, asset_id="j2", file_name="20260515_山路_挪_01.jpg", content=b"job-data-2", original_filename="J2.JPG", write_local_file=False)
                write_bytes_atomic(media_root / ARCHIVE_DIR_REL / "moved_j2.jpg", b"job-data-2", random_temp=True, cleanup="error")

                session = server.desk_sessions
                cookie = session.exchange(session.link.split("#")[1]).split(";")[0]
                csrf = cli._request(port, "/api/bootstrap")[1]["csrfToken"]
                headers = {"Cookie": cookie, "Origin": session.origin, "X-Content-OS-CSRF": csrf}

                import urllib.request
                def post_op(op: str, body: dict) -> dict:
                    req = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/desk/run/{op}",
                        data=json.dumps(body).encode("utf-8"),
                        headers={"Content-Type": "application/json", **headers},
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=15) as resp:
                        return json.loads(resp.read().decode("utf-8"))

                def wait_job(job_id: str) -> dict:
                    deadline = time.monotonic() + 15.0
                    while time.monotonic() < deadline:
                        jr = post_op("jobs.show", {"jobId": job_id})
                        job = jr["data"].get("job") or jr["data"]
                        if job.get("state") in ("done", "failed", "stopped"):
                            return job
                        time.sleep(0.05)
                    raise AssertionError(f"job {job_id} timed out")

                p_res = post_op("footage.rename.plan", {"mode": "names", "items": [{"assetId": "j1", "what": "新"}]})
                a_res = post_op("footage.rename.apply", {"planId": p_res["data"]["planId"], "key": "k-j1"})
                applied = wait_job(a_res["data"]["jobId"])
                self.assertEqual(applied["state"], "done")
                rename_id = (applied.get("receipt") or applied.get("result"))["renameId"]

                u_res = post_op("footage.rename.undo", {"renameId": rename_id})
                self.assertIn("jobId", u_res["data"])
                undone = wait_job(u_res["data"]["jobId"])
                self.assertEqual(undone["state"], "done")
                self.assertEqual((undone.get("receipt") or undone.get("result"))["undone"], 1)

                f_res = post_op("footage.rename.found", {})
                self.assertIn("jobId", f_res["data"])
                found_job = wait_job(f_res["data"]["jobId"])
                self.assertEqual(found_job["state"], "done")
                found_data = found_job.get("receipt") or found_job.get("result")
                self.assertEqual(found_data["found"], [{"assetId": "j2", "from": "20260515_山路_挪_01.jpg", "to": "moved_j2.jpg"}])

                pf_res = post_op("footage.rename.plan", {"mode": "found", "items": [{"assetId": "j2", "to": "moved_j2.jpg"}]})
                self.assertIn("jobId", pf_res["data"])
                pf_job = wait_job(pf_res["data"]["jobId"])
                self.assertEqual(pf_job["state"], "done")
                pf_data = pf_job.get("receipt") or pf_job.get("result")
                self.assertEqual(pf_data["count"], 1)
            finally:
                server.shutdown()
                worker.join()
                server.server_close()
                if old_env is None:
                    os.environ.pop("LOCAL_MEDIA_ROOT", None)
                else:
                    os.environ["LOCAL_MEDIA_ROOT"] = old_env

    def test_restore_original_restores_title_and_legacy_journal_without_title(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app, local_root, _, _ = _make_app(Path(td))
            old_name = "20260515_山路_农舍日落_01.jpg"
            _seed_asset(
                app, local_root, asset_id="t-1", file_name=old_name,
                content=b"TITLE-KEEP-123", title="农舍日落 01", original_filename=old_name,
            )
            plan = archive_rename.plan_names(app, [{"assetId": "t-1", "what": "晨雾农舍"}], mode="names")
            res = archive_rename.apply_names(app, plan["planId"], key="k-title-1")
            self.assertEqual(res["renamed"], 1)
            idx_after = asset_library_index.load_index(app.asset_index_path)
            self.assertNotEqual(asset_library_index.get_asset(idx_after, "t-1")["title"], "农舍日落 01")

            # Restore via mode="original" (改回原名) must bring back the recorded old title.
            orig_plan = archive_rename.plan_names(app, [{"assetId": "t-1"}], mode="original")
            orig_res = archive_rename.apply_names(app, orig_plan["planId"], key="k-title-orig")
            self.assertEqual(orig_res["renamed"], 1)
            idx_orig = asset_library_index.load_index(app.asset_index_path)
            self.assertEqual(asset_library_index.get_asset(idx_orig, "t-1")["title"], "农舍日落 01")
            self.assertEqual(Path(asset_library_index.get_asset(idx_orig, "t-1")["source_relative_path"]).name, old_name)

            # Rename again, strip oldTitle/newTitle from journal to simulate a legacy journal, then undo cleanly.
            plan2 = archive_rename.plan_names(app, [{"assetId": "t-1", "what": "暮色农舍"}], mode="names")
            res2 = archive_rename.apply_names(app, plan2["planId"], key="k-title-2")
            jpath = app.store.state_dir / "archive-renames" / f"{res2['renameId']}.json"
            jdata = json.loads(jpath.read_text(encoding="utf-8"))
            for e in jdata["entries"]:
                e.pop("oldTitle", None)
                e.pop("newTitle", None)
            write_json_atomic(jpath, jdata, random_temp=True, fsync=True, cleanup="error", allow_nan=False)

            undo_res = archive_rename.undo_names(app, res2["renameId"])
            self.assertEqual(undo_res["undone"], 1)
            idx_legacy = asset_library_index.load_index(app.asset_index_path)
            self.assertEqual(Path(asset_library_index.get_asset(idx_legacy, "t-1")["source_relative_path"]).name, old_name)

    def test_external_unplug_after_temp_and_after_final_recovers_on_replug_boot(self) -> None:
        import threading

        shm = Path("/dev/shm")
        if not (shm.is_dir() and os.path.ismount(shm)):
            self.skipTest("/dev/shm is not a separate mounted volume")

        def _join_boot() -> None:
            for t in threading.enumerate():
                if t.name == "archive-rename-boot":
                    t.join(timeout=10.0)

        def _run_scenario(unplug_at: str) -> None:
            ext_base = Path(tempfile.mkdtemp(prefix=f"f20b-{unplug_at}-", dir=str(shm)))
            try:
                with tempfile.TemporaryDirectory() as td:
                    td_path = Path(td)
                    if os.stat(shm).st_dev == os.stat(td_path).st_dev:
                        self.skipTest("/dev/shm shares device with temp dir")
                    app, local_root, _, _ = _make_app(td_path, with_ext_disk=False)
                    ext_root = ext_base / "ext-disk"
                    unplugged_root = ext_base / "ext-disk-unplugged"
                    ext_folder = ext_root / ARCHIVE_DIR_REL
                    ext_folder.mkdir(parents=True, exist_ok=True)
                    store = app.archive_location_store

                    def probe_online(path: Path):
                        p = path.resolve(strict=False)
                        if (p == ext_root.resolve(strict=False) or p.is_relative_to(ext_root.resolve(strict=False))) and ext_root.is_dir():
                            return {"volumeId": f"vol-f20b-{unplug_at}", "availableBytes": 50 * 1024**3}
                        if p == local_root.resolve(strict=False) or p.is_relative_to(local_root.resolve(strict=False)):
                            return {"volumeId": "vol-local", "availableBytes": 50 * 1024**3}
                        return None

                    reg = register_location(
                        store,
                        folder_ref=f"ext-f20b-{unplug_at}",
                        volume_id=f"vol-f20b-{unplug_at}",
                        label="外接盘",
                        is_browser=True,
                        volume_probe=probe_online,
                        folder_resolver=lambda _a, _r: ext_root,
                        local_root=local_root,
                    )
                    ext_loc_id = reg["location"]["id"]
                    app.archive_roots = {ext_loc_id: ext_root}
                    app.archive_volume_probe = probe_online

                    old_name = "20260515_山路_拔盘_01.jpg"
                    content = f"UNPLUG-REAL-DATA-{unplug_at}-123456".encode("utf-8")
                    _, orig_sha = _seed_asset(
                        app, local_root, asset_id="u-ext-1", file_name=old_name,
                        content=content, title="拔盘测试 01", original_filename=old_name,
                        ext_root=ext_root, ext_loc_id=ext_loc_id,
                        write_local_file=False,
                    )
                    # Keep only the external disk location to model a local-evicted archive asset.
                    with asset_library_index._locked(app.asset_index_path):
                        idx_init = asset_library_index.load_index(app.asset_index_path)
                        a_init = asset_library_index.get_asset(idx_init, "u-ext-1")
                        assert a_init is not None
                        ext_only = [l for l in a_init["versions"][-1]["locations"] if l.get("locationId") == ext_loc_id]
                        updated_init, _ = asset_library_index.upsert_asset(idx_init, {**a_init, "locations": ext_only})
                        asset_library_index._write(app.asset_index_path, updated_init)
                    app.resolve_archive_location = lambda loc_id: ext_root if loc_id == ext_loc_id and ext_root.is_dir() else None
                    manifest_path = ext_folder / "archive_manifest.json"
                    write_json_atomic(
                        manifest_path,
                        {"version": 1, "files": [{"assetId": "u-ext-1", "path": f"{ARCHIVE_DIR_REL}/{old_name}", "sha256": orig_sha}]},
                        random_temp=True, fsync=True, cleanup="error", allow_nan=False,
                    )

                    plan = archive_rename.plan_names(app, [{"assetId": "u-ext-1", "what": "插回"}], mode="names")
                    new_name = plan["groups"][0]["members"][0]["to"]

                    def unplug_hook(phase: str) -> None:
                        if phase == unplug_at:
                            os.rename(ext_root, unplugged_root)

                    # Do NOT monkeypatch any rename helper; real folder move simulates unplugging.
                    res = archive_rename.apply_names(app, plan["planId"], key=f"k-unplug-{unplug_at}", _after_phase=unplug_hook)
                    jpath = app.store.state_dir / "archive-renames" / f"{res['renameId']}.json"
                    jdata = json.loads(jpath.read_text(encoding="utf-8"))
                    self.assertFalse(ext_root.exists())
                    self.assertTrue(unplugged_root.is_dir())
                    self.assertEqual(jdata["phase"], unplug_at, f"journal wrongly advanced past {unplug_at}: {jdata}")
                    self.assertNotEqual(jdata["state"], "done")

                    unplugged_folder = unplugged_root / ARCHIVE_DIR_REL
                    if unplug_at == "temp":
                        self.assertEqual(len(jdata.get("leftOnTemp") or []), 1, jdata)
                        left = jdata["leftOnTemp"][0]
                        self.assertEqual(left["locationId"], ext_loc_id)
                        self.assertEqual(left["fromName"], old_name)
                        self.assertTrue(left["tempName"].startswith(".rns-"))
                        self.assertTrue((unplugged_folder / left["tempName"]).is_file())
                        self.assertEqual(file_sha256(unplugged_folder / left["tempName"]), orig_sha)
                    else:
                        self.assertTrue(jdata.get("manifestUnreadable"), jdata)
                        self.assertTrue(res.get("manifestUnreadable"), res)
                        self.assertEqual(len(jdata.get("pendingManifests") or []), 1, jdata)
                        self.assertTrue((unplugged_folder / new_name).is_file())
                        self.assertEqual(file_sha256(unplugged_folder / new_name), orig_sha)

                    # Boot #1 while disk is still unplugged: journal must stay unfinished.
                    archive_rename.footage_boot(app)
                    _join_boot()
                    jdata_still = json.loads(jpath.read_text(encoding="utf-8"))
                    self.assertEqual(jdata_still["phase"], unplug_at, f"boot while unplugged advanced journal: {jdata_still}")
                    self.assertNotEqual(jdata_still["state"], "done")
                    if unplug_at == "temp":
                        self.assertEqual(len(jdata_still.get("leftOnTemp") or []), 1, jdata_still)
                    else:
                        self.assertTrue(jdata_still.get("manifestUnreadable"), jdata_still)
                        self.assertEqual(len(jdata_still.get("pendingManifests") or []), 1, jdata_still)

                    # Replug disk and boot #2: everything finishes cleanly.
                    os.rename(unplugged_root, ext_root)
                    archive_rename.footage_boot(app)
                    _join_boot()
                    jdata_done = json.loads(jpath.read_text(encoding="utf-8"))
                    self.assertEqual(jdata_done["phase"], "done", jdata_done)
                    self.assertEqual(jdata_done["state"], "done", jdata_done)
                    self.assertEqual(jdata_done.get("leftOnTemp") or [], [], jdata_done)
                    self.assertEqual(jdata_done.get("pendingManifests") or [], [], jdata_done)
                    self.assertFalse(jdata_done.get("manifestUnreadable"), jdata_done)

                    self.assertEqual(list(ext_folder.glob(".rns-*")), [])
                    self.assertFalse((ext_folder / old_name).exists())
                    self.assertTrue((ext_folder / new_name).is_file())
                    self.assertEqual(file_sha256(ext_folder / new_name), orig_sha)

                    manifest_after = json.loads(manifest_path.read_text(encoding="utf-8"))
                    self.assertEqual(manifest_after["files"][0]["path"], f"{ARCHIVE_DIR_REL}/{new_name}")
                    idx_after = asset_library_index.load_index(app.asset_index_path)
                    asset_after = asset_library_index.get_asset(idx_after, "u-ext-1")
                    self.assertEqual(Path(asset_after["source_relative_path"]).name, new_name)
                    ext_locs = [l for l in asset_after["versions"][-1]["locations"] if l.get("locationId") == ext_loc_id]
                    self.assertEqual(Path(ext_locs[0]["path"]).name, new_name)
            finally:
                import shutil

                shutil.rmtree(ext_base, ignore_errors=True)

        _run_scenario("temp")
        _run_scenario("final")

    def test_mixed_local_and_external_unplug_finishes_local_and_recovers_via_watcher(self) -> None:
        """F20c #1 & #2: unplugging external disk does not block local groups; watcher resumes on replug."""
        import shutil
        import threading

        shm = Path("/dev/shm")
        if not (shm.is_dir() and os.path.ismount(shm)):
            self.skipTest("/dev/shm is not a separate mounted volume")

        def _join_threads() -> None:
            for t in threading.enumerate():
                if t.name == "archive-rename-boot" or t.name.startswith("archive-replica-"):
                    t.join(timeout=5.0)

        def _make_mixed_env(tag: str, ext_base: Path, td_path: Path):
            app, local_root, _, _ = _make_app(td_path, with_ext_disk=False)
            app.replica_poll_interval = 0.05
            ext_root = ext_base / "ext-disk"
            unplugged_root = ext_base / "ext-disk-unplugged"
            ext_folder = ext_root / ARCHIVE_DIR_REL
            ext_folder.mkdir(parents=True, exist_ok=True)
            local_folder = local_root / ARCHIVE_DIR_REL
            local_folder.mkdir(parents=True, exist_ok=True)
            store = app.archive_location_store

            def probe_online(path: Path):
                p = path.resolve(strict=False)
                if (p == ext_root.resolve(strict=False) or p.is_relative_to(ext_root.resolve(strict=False))) and ext_root.is_dir():
                    return {"volumeId": f"vol-f20c-{tag}", "availableBytes": 50 * 1024**3}
                if p == local_root.resolve(strict=False) or p.is_relative_to(local_root.resolve(strict=False)):
                    return {"volumeId": "vol-local", "availableBytes": 50 * 1024**3}
                return None

            reg = register_location(
                store,
                folder_ref=f"ext-f20c-{tag}",
                volume_id=f"vol-f20c-{tag}",
                label="外接盘",
                is_browser=True,
                volume_probe=probe_online,
                folder_resolver=lambda _a, _r: ext_root,
                local_root=local_root,
            )
            ext_loc_id = reg["location"]["id"]
            app.archive_roots = {ext_loc_id: ext_root}
            app.archive_volume_probe = probe_online
            app.resolve_archive_location = lambda loc_id: ext_root if loc_id == ext_loc_id and ext_root.is_dir() else None

            def _seed_ext_only(aid: str, fname: str, data: bytes, *, live_photo_id: str | None = None):
                _, sha = _seed_asset(
                    app, local_root, asset_id=aid, file_name=fname,
                    content=data, title=aid, original_filename=fname,
                    live_photo_id=live_photo_id,
                    ext_root=ext_root, ext_loc_id=ext_loc_id,
                    write_local_file=False,
                )
                with asset_library_index._locked(app.asset_index_path):
                    idx_init = asset_library_index.load_index(app.asset_index_path)
                    a_init = asset_library_index.get_asset(idx_init, aid)
                    assert a_init is not None
                    ext_only = [l for l in a_init["versions"][-1]["locations"] if l.get("locationId") == ext_loc_id]
                    updated_init, _ = asset_library_index.upsert_asset(idx_init, {**a_init, "locations": ext_only})
                    asset_library_index._write(app.asset_index_path, updated_init)
                return sha

            # Order: local-1, ext-1 (pair), ext-2, local-2.
            local_specs = [
                ("l-1", "20260515_山路_甲_01.jpg", b"LOCAL-1-DATA-" + tag.encode()),
                ("l-2", "20260515_山路_丁_01.jpg", b"LOCAL-2-DATA-" + tag.encode()),
            ]
            ext_specs = [
                ("e-1a", "20260515_山路_乙_01.heic", b"EXT-1A-DATA-" + tag.encode(), "live-e1"),
                ("e-1b", "20260515_山路_乙_01.mov", b"EXT-1B-DATA-" + tag.encode(), "live-e1"),
                ("e-2", "20260515_山路_丙_01.jpg", b"EXT-2-DATA-" + tag.encode(), None),
            ]
            shas: dict[str, str] = {}
            old_names: dict[str, str] = {}
            local_manifest_files = []
            for aid, fname, data in local_specs:
                _, sha = _seed_asset(
                    app, local_root, asset_id=aid, file_name=fname,
                    content=data, title=aid, original_filename=fname,
                )
                shas[aid] = sha
                old_names[aid] = fname
                local_manifest_files.append({"assetId": aid, "path": f"{ARCHIVE_DIR_REL}/{fname}", "sha256": sha})
            ext_manifest_files = []
            for aid, fname, data, live_id in ext_specs:
                sha = _seed_ext_only(aid, fname, data, live_photo_id=live_id)
                shas[aid] = sha
                old_names[aid] = fname
                ext_manifest_files.append({"assetId": aid, "path": f"{ARCHIVE_DIR_REL}/{fname}", "sha256": sha})

            local_manifest = local_folder / "archive_manifest.json"
            ext_manifest = ext_folder / "archive_manifest.json"
            write_json_atomic(local_manifest, {"version": 1, "files": local_manifest_files}, random_temp=True, fsync=True, cleanup="error")
            write_json_atomic(ext_manifest, {"version": 1, "files": ext_manifest_files}, random_temp=True, fsync=True, cleanup="error")
            return app, local_root, local_folder, ext_root, unplugged_root, ext_folder, ext_loc_id, local_manifest, ext_manifest, shas, old_names

        for unplug_at in ("temp", "final", "mid_ext_group"):
            ext_base = Path(tempfile.mkdtemp(prefix=f"f20c-{unplug_at}-", dir=str(shm)))
            try:
                with tempfile.TemporaryDirectory() as td:
                    td_path = Path(td)
                    if os.stat(shm).st_dev == os.stat(td_path).st_dev:
                        self.skipTest("/dev/shm shares device with temp dir")
                    (
                        app, local_root, local_folder, ext_root, unplugged_root,
                        ext_folder, ext_loc_id, local_manifest, ext_manifest, shas, old_names,
                    ) = _make_mixed_env(unplug_at, ext_base, td_path)

                    plan = archive_rename.plan_names(
                        app,
                        [
                            {"assetId": "l-1", "what": "晨光"},
                            {"assetId": "e-1a", "what": "树影"},
                            {"assetId": "e-2", "what": "石阶"},
                            {"assetId": "l-2", "what": "晚风"},
                        ],
                        mode="names",
                    )
                    new_names: dict[str, str] = {}
                    for g in plan["groups"]:
                        for m in g["members"]:
                            new_names[m["assetId"]] = m["to"]

                    # Record original inode of e-1a when mid_ext_group already moved it once.
                    mid_e1a_inode: dict[str, int | None] = {"value": None}

                    def unplug_hook(phase: str) -> None:
                        if phase == "temp" and unplug_at == "mid_ext_group" and ext_root.is_dir():
                            # Real half-renamed external group: move e-1a from its .rns- temp file to final name,
                            # leave e-1b and e-2 on .rns-, then unplug the external disk.
                            e1a_new = new_names["e-1a"]
                            e1a_tmps = list(ext_folder.glob(".rns-*.heic"))
                            self.assertEqual(len(e1a_tmps), 1, list(ext_folder.iterdir()))
                            os.rename(e1a_tmps[0], ext_folder / e1a_new)
                            mid_e1a_inode["value"] = os.lstat(ext_folder / e1a_new).st_ino
                            os.rename(ext_root, unplugged_root)
                        elif phase == unplug_at and ext_root.is_dir():
                            os.rename(ext_root, unplugged_root)

                    res = archive_rename.apply_names(
                        app, plan["planId"], key=f"k-f20c-{unplug_at}", _after_phase=unplug_hook,
                    )
                    self.assertFalse(ext_root.exists(), f"{unplug_at}: ext_root should be unplugged")
                    self.assertTrue(unplugged_root.is_dir())
                    self.assertEqual(res["renamed"], 2, f"{unplug_at}: local 2 must finish: {res}")
                    self.assertGreaterEqual(res["waitingFiles"], 3, f"{unplug_at}: ext 3 files must wait: {res}")
                    self.assertEqual(res["waitingDisk"], 0, f"{unplug_at}: no backup-only copies waiting: {res}")

                    # Local 2 groups must be completely finished right now (names, manifest, index, no .rns-).
                    self.assertEqual(list(local_folder.glob(".rns-*")), [])
                    local_manifest_mid = json.loads(local_manifest.read_text(encoding="utf-8"))
                    local_paths_mid = {row["assetId"]: row["path"] for row in local_manifest_mid["files"]}
                    idx_mid = asset_library_index.load_index(app.asset_index_path)
                    for lid in ("l-1", "l-2"):
                        self.assertFalse((local_folder / old_names[lid]).exists(), f"{unplug_at}/{lid}")
                        self.assertTrue((local_folder / new_names[lid]).is_file(), f"{unplug_at}/{lid}")
                        self.assertEqual(file_sha256(local_folder / new_names[lid]), shas[lid])
                        self.assertEqual(local_paths_mid[lid], f"{ARCHIVE_DIR_REL}/{new_names[lid]}")
                        a = asset_library_index.get_asset(idx_mid, lid)
                        self.assertEqual(a["source_relative_path"], f"{ARCHIVE_DIR_REL}/{new_names[lid]}")
                        self.assertTrue((local_root / a["source_relative_path"]).is_file())
                        self.assertEqual(file_sha256(local_root / a["source_relative_path"]), shas[lid])

                    # Boot while still unplugged: must stay clean and not duplicate continuation journals.
                    rdir = app.store.state_dir / "archive-renames"
                    cont_before = sorted(p.name for p in rdir.glob("rn-w-*.json"))
                    self.assertEqual(len(cont_before), 1, f"{unplug_at}: expected 1 continuation journal, got {cont_before}")
                    archive_rename.footage_boot(app)
                    _join_threads()
                    self.assertEqual(sorted(p.name for p in rdir.glob("rn-w-*.json")), cont_before)

                    # Now start replica watcher in the SAME process and replug WITHOUT calling footage_boot again.
                    if unplug_at == "mid_ext_group":
                        app.resolve_archive_location = lambda loc_id: ext_root if loc_id == ext_loc_id and ext_root.is_dir() else None
                    archive_replica.footage_boot(app)
                    time.sleep(0.12)
                    os.rename(unplugged_root, ext_root)

                    deadline = time.monotonic() + 8.0
                    ext_done = False
                    while time.monotonic() < deadline:
                        idx_now = asset_library_index.load_index(app.asset_index_path)
                        if all(
                            Path(asset_library_index.get_asset(idx_now, eid)["source_relative_path"]).name == new_names[eid]
                            for eid in ("e-1a", "e-1b", "e-2")
                        ) and not list(ext_folder.glob(".rns-*")):
                            ext_done = True
                            break
                        time.sleep(0.05)

                    # Stop watcher cleanly before inspecting and tearing down temp state_dir.
                    archive_replica.stop_replicas(app)
                    self.assertTrue(ext_done, f"{unplug_at}: watcher did not finish ext rename after replug")
                    self.assertEqual(list(local_folder.glob(".rns-*")), [])
                    self.assertEqual(list(ext_folder.glob(".rns-*")), [])
                    self.assertEqual(sorted(p.name for p in rdir.glob("rn-w-*.json")), cont_before)
                    if unplug_at == "mid_ext_group" and mid_e1a_inode["value"] is not None:
                        self.assertEqual(os.lstat(ext_folder / new_names["e-1a"]).st_ino, mid_e1a_inode["value"])

                    ext_manifest_after = json.loads(ext_manifest.read_text(encoding="utf-8"))
                    ext_paths_after = {row["assetId"]: row["path"] for row in ext_manifest_after["files"]}
                    idx_after = asset_library_index.load_index(app.asset_index_path)
                    for eid in ("e-1a", "e-1b", "e-2"):
                        self.assertFalse((ext_folder / old_names[eid]).exists(), f"{unplug_at}/{eid}")
                        self.assertTrue((ext_folder / new_names[eid]).is_file(), f"{unplug_at}/{eid}")
                        self.assertEqual(file_sha256(ext_folder / new_names[eid]), shas[eid])
                        self.assertEqual(ext_paths_after[eid], f"{ARCHIVE_DIR_REL}/{new_names[eid]}")
                        a = asset_library_index.get_asset(idx_after, eid)
                        self.assertEqual(Path(a["source_relative_path"]).name, new_names[eid])
                        ext_locs = [l for l in a["versions"][-1]["locations"] if l.get("locationId") == ext_loc_id]
                        self.assertEqual(Path(ext_locs[0]["path"]).name, new_names[eid])

                    cont_data = json.loads((rdir / cont_before[0]).read_text(encoding="utf-8"))
                    self.assertEqual(cont_data["phase"], "done")
                    self.assertEqual(cont_data["state"], "done")
                    # Wait briefly for any in-flight sync_replicas call to release the replica lock before rm temp dir.
                    lock_wait = time.monotonic() + 3.0
                    while time.monotonic() < lock_wait:
                        fd_check = archive_replica._try_acquire_flock(archive_replica._sync_lock_path(app))
                        if fd_check is not None:
                            archive_replica._release_flock(fd_check)
                            break
                        time.sleep(0.02)
                _join_threads()
            finally:
                shutil.rmtree(ext_base, ignore_errors=True)

    def test_mixed_crash_between_continuation_write_and_parent_done_no_duplicate(self) -> None:
        """F20c #1: crash after continuation journal write before parent done does not duplicate."""
        import shutil
        import threading

        shm = Path("/dev/shm")
        if not (shm.is_dir() and os.path.ismount(shm)):
            self.skipTest("/dev/shm is not a separate mounted volume")

        def _join_boot() -> None:
            for t in threading.enumerate():
                if t.name == "archive-rename-boot":
                    t.join(timeout=5.0)

        ext_base = Path(tempfile.mkdtemp(prefix="f20c-crash-cont-", dir=str(shm)))
        try:
            with tempfile.TemporaryDirectory() as td:
                td_path = Path(td)
                if os.stat(shm).st_dev == os.stat(td_path).st_dev:
                    self.skipTest("/dev/shm shares device with temp dir")
                app, local_root, _, _ = _make_app(td_path, with_ext_disk=False)
                ext_root = ext_base / "ext-disk"
                unplugged_root = ext_base / "ext-disk-unplugged"
                (ext_root / ARCHIVE_DIR_REL).mkdir(parents=True, exist_ok=True)
                store = app.archive_location_store

                def probe_online(path: Path):
                    p = path.resolve(strict=False)
                    if (p == ext_root.resolve(strict=False) or p.is_relative_to(ext_root.resolve(strict=False))) and ext_root.is_dir():
                        return {"volumeId": "vol-f20c-crash", "availableBytes": 50 * 1024**3}
                    if p == local_root.resolve(strict=False) or p.is_relative_to(local_root.resolve(strict=False)):
                        return {"volumeId": "vol-local", "availableBytes": 50 * 1024**3}
                    return None

                reg = register_location(
                    store, folder_ref="ext-f20c-crash", volume_id="vol-f20c-crash", label="外接盘",
                    is_browser=True, volume_probe=probe_online,
                    folder_resolver=lambda _a, _r: ext_root, local_root=local_root,
                )
                ext_loc_id = reg["location"]["id"]
                app.archive_roots = {ext_loc_id: ext_root}
                app.archive_volume_probe = probe_online
                app.resolve_archive_location = lambda loc_id: ext_root if loc_id == ext_loc_id and ext_root.is_dir() else None

                _, l_sha = _seed_asset(app, local_root, asset_id="lc-1", file_name="20260515_山路_甲_01.jpg", content=b"LC1", title="甲", original_filename="LC1.JPG")
                _, e_sha = _seed_asset(app, local_root, asset_id="ec-1", file_name="20260515_山路_乙_01.jpg", content=b"EC1", title="乙", original_filename="EC1.JPG", ext_root=ext_root, ext_loc_id=ext_loc_id, write_local_file=False)
                with asset_library_index._locked(app.asset_index_path):
                    idx_init = asset_library_index.load_index(app.asset_index_path)
                    a_init = asset_library_index.get_asset(idx_init, "ec-1")
                    ext_only = [l for l in a_init["versions"][-1]["locations"] if l.get("locationId") == ext_loc_id]
                    updated_init, _ = asset_library_index.upsert_asset(idx_init, {**a_init, "locations": ext_only})
                    asset_library_index._write(app.asset_index_path, updated_init)

                plan = archive_rename.plan_names(app, [{"assetId": "lc-1", "what": "新甲"}, {"assetId": "ec-1", "what": "新乙"}], mode="names")
                res = archive_rename.apply_names(
                    app, plan["planId"], key="k-f20c-crash",
                    _after_phase=lambda ph: os.rename(ext_root, unplugged_root) if ph == "temp" else None,
                )
                rdir = app.store.state_dir / "archive-renames"
                conts = sorted(rdir.glob("rn-w-*.json"))
                self.assertEqual(len(conts), 1)
                # Simulate crash between writing continuation journal and marking parent done.
                parent_path = rdir / f"{res['renameId']}.json"
                parent = json.loads(parent_path.read_text(encoding="utf-8"))
                parent["phase"] = "final"
                parent["state"] = "final"
                parent.pop("continuationRenameId", None)
                write_json_atomic(parent_path, parent, random_temp=True, fsync=True, cleanup="error")

                # Boot while unplugged -> still only 1 continuation journal, parent marked done.
                archive_rename.footage_boot(app)
                _join_boot()
                self.assertEqual(len(list(rdir.glob("rn-w-*.json"))), 1)
                parent_after = json.loads(parent_path.read_text(encoding="utf-8"))
                self.assertEqual(parent_after["state"], "done")

                # Replug & boot -> both files valid with original SHA-256.
                os.rename(unplugged_root, ext_root)
                archive_rename.footage_boot(app)
                _join_boot()
                self.assertEqual(len(list(rdir.glob("rn-w-*.json"))), 1)
                idx_after = asset_library_index.load_index(app.asset_index_path)
                self.assertEqual(file_sha256(local_root / asset_library_index.get_asset(idx_after, "lc-1")["source_relative_path"]), l_sha)
                self.assertEqual(file_sha256(ext_root / asset_library_index.get_asset(idx_after, "ec-1")["source_relative_path"]), e_sha)
        finally:
            shutil.rmtree(ext_base, ignore_errors=True)

    def test_undo_with_waiting_external_undoes_local_and_replug_keeps_local_index_old(self) -> None:
        """F20c #3: undo skips waiting external assets with explicit text; replug resume never re-applies undone local index."""
        import shutil
        import threading

        shm = Path("/dev/shm")
        if not (shm.is_dir() and os.path.ismount(shm)):
            self.skipTest("/dev/shm is not a separate mounted volume")

        def _join_boot() -> None:
            for t in threading.enumerate():
                if t.name == "archive-rename-boot":
                    t.join(timeout=5.0)

        ext_base = Path(tempfile.mkdtemp(prefix="f20c-undo-", dir=str(shm)))
        try:
            with tempfile.TemporaryDirectory() as td:
                td_path = Path(td)
                if os.stat(shm).st_dev == os.stat(td_path).st_dev:
                    self.skipTest("/dev/shm shares device with temp dir")
                app, local_root, _, _ = _make_app(td_path, with_ext_disk=False)
                ext_root = ext_base / "ext-disk"
                unplugged_root = ext_base / "ext-disk-unplugged"
                local_folder = local_root / ARCHIVE_DIR_REL
                ext_folder = ext_root / ARCHIVE_DIR_REL
                local_folder.mkdir(parents=True, exist_ok=True)
                ext_folder.mkdir(parents=True, exist_ok=True)
                store = app.archive_location_store

                def probe_online(path: Path):
                    p = path.resolve(strict=False)
                    if (p == ext_root.resolve(strict=False) or p.is_relative_to(ext_root.resolve(strict=False))) and ext_root.is_dir():
                        return {"volumeId": "vol-f20c-undo", "availableBytes": 50 * 1024**3}
                    if p == local_root.resolve(strict=False) or p.is_relative_to(local_root.resolve(strict=False)):
                        return {"volumeId": "vol-local", "availableBytes": 50 * 1024**3}
                    return None

                reg = register_location(
                    store, folder_ref="ext-f20c-undo", volume_id="vol-f20c-undo", label="外接盘",
                    is_browser=True, volume_probe=probe_online,
                    folder_resolver=lambda _a, _r: ext_root, local_root=local_root,
                )
                ext_loc_id = reg["location"]["id"]
                app.archive_roots = {ext_loc_id: ext_root}
                app.archive_volume_probe = probe_online
                app.resolve_archive_location = lambda loc_id: ext_root if loc_id == ext_loc_id and ext_root.is_dir() else None

                l_old = "20260515_山路_甲_01.jpg"
                e_old = "20260515_山路_乙_01.jpg"
                _, l_sha = _seed_asset(app, local_root, asset_id="lu-1", file_name=l_old, content=b"LU1", title="甲", original_filename=l_old)
                _, e_sha = _seed_asset(app, local_root, asset_id="eu-1", file_name=e_old, content=b"EU1", title="乙", original_filename=e_old, ext_root=ext_root, ext_loc_id=ext_loc_id, write_local_file=False)
                with asset_library_index._locked(app.asset_index_path):
                    idx_init = asset_library_index.load_index(app.asset_index_path)
                    a_init = asset_library_index.get_asset(idx_init, "eu-1")
                    ext_only = [l for l in a_init["versions"][-1]["locations"] if l.get("locationId") == ext_loc_id]
                    updated_init, _ = asset_library_index.upsert_asset(idx_init, {**a_init, "locations": ext_only})
                    asset_library_index._write(app.asset_index_path, updated_init)

                plan = archive_rename.plan_names(app, [{"assetId": "lu-1", "what": "新甲"}, {"assetId": "eu-1", "what": "新乙"}], mode="names")
                names = {m["assetId"]: m["to"] for g in plan["groups"] for m in g["members"]}

                res = archive_rename.apply_names(
                    app, plan["planId"], key="k-f20c-undo",
                    _after_phase=lambda ph: os.rename(ext_root, unplugged_root) if ph == "temp" else None,
                )
                self.assertEqual(res["renamed"], 1)
                self.assertEqual(res["waitingFiles"], 1)
                self.assertEqual(res["waitingDisk"], 0)

                # Undo while external disk is unplugged.
                u_res = archive_rename.undo_names(app, res["renameId"])
                self.assertEqual(u_res["undone"], 1, u_res)
                self.assertEqual(len(u_res["skipped"]), 1, u_res)
                self.assertEqual(u_res["skipped"][0]["assetId"], "eu-1")
                self.assertEqual(u_res["skipped"][0]["message"], "外接盘没插上。插回来会先改完，那时再点一次撤回")
                self.assertTrue((local_folder / l_old).is_file())
                self.assertEqual(file_sha256(local_folder / l_old), l_sha)
                idx_after_undo = asset_library_index.load_index(app.asset_index_path)
                self.assertEqual(Path(asset_library_index.get_asset(idx_after_undo, "lu-1")["source_relative_path"]).name, l_old)

                # Simulate parent journal still needing indexed resume while lu-1 is already undone.
                parent_path = app.store.state_dir / "archive-renames" / f"{res['renameId']}.json"
                parent = json.loads(parent_path.read_text(encoding="utf-8"))
                parent["phase"] = "final"
                parent["state"] = "final"
                write_json_atomic(parent_path, parent, random_temp=True, fsync=True, cleanup="error")

                # Replug & resume -> eu-1 finishes to NEW name, lu-1 MUST stay at OLD name in index and disk!
                os.rename(unplugged_root, ext_root)
                archive_rename.footage_boot(app)
                _join_boot()

                idx_final = asset_library_index.load_index(app.asset_index_path)
                self.assertEqual(Path(asset_library_index.get_asset(idx_final, "lu-1")["source_relative_path"]).name, l_old)
                self.assertTrue((local_folder / l_old).is_file())
                self.assertFalse((local_folder / names["lu-1"]).exists())
                self.assertEqual(Path(asset_library_index.get_asset(idx_final, "eu-1")["source_relative_path"]).name, names["eu-1"])
                self.assertTrue((ext_folder / names["eu-1"]).is_file())
                self.assertEqual(file_sha256(ext_folder / names["eu-1"]), e_sha)
        finally:
            shutil.rmtree(ext_base, ignore_errors=True)

    def test_background_job_step_reports_waiting_disk(self) -> None:
        """F20c #4: background job step must report waiting disk count instead of '已完成'."""
        from studio.desk import jobs

        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            app, local_root, _, _ = _make_app(td_path, with_ext_disk=False)
            job_id = archive_rename._launch_background_job(
                app,
                input_revision=1,
                total=2,
                step_label="准备改名",
                worker=lambda _r: {
                    "renameId": "rn-wait-job",
                    "renamed": 0,
                    "waitingFiles": 2,
                    "waitingDisk": 0,
                    "diskOffline": True,
                    "skipped": [],
                },
            )
            deadline = time.monotonic() + 5.0
            job = None
            while time.monotonic() < deadline:
                snap = jobs.show_job(app, job_id)
                if snap.get("state") in ("done", "failed", "stopped"):
                    job = snap
                    break
                time.sleep(0.02)
            self.assertIsNotNone(job)
            self.assertEqual(job["step"], "外接盘拔掉了，还有 2 个没改完")
            self.assertNotEqual(job["step"], "已完成")

            # Backup-only waitingDisk > 0 with waitingFiles == 0 MUST report "已完成".
            job_id_bak = archive_rename._launch_background_job(
                app,
                input_revision=2,
                total=3,
                step_label="准备改名",
                worker=lambda _r: {
                    "renameId": "rn-bak-job",
                    "renamed": 3,
                    "waitingFiles": 0,
                    "waitingDisk": 3,
                    "skipped": [],
                },
            )
            deadline2 = time.monotonic() + 5.0
            job_bak = None
            while time.monotonic() < deadline2:
                snap = jobs.show_job(app, job_id_bak)
                if snap.get("state") in ("done", "failed", "stopped"):
                    job_bak = snap
                    break
                time.sleep(0.02)
            self.assertIsNotNone(job_bak)
            self.assertEqual(job_bak["step"], "已完成")

    def test_f20d_offline_backup_disk_real_server_3_photos_and_replug_sync(self) -> None:
        """F20d #1: real server with registered offline backup disk renames 3 local photos,
        returns renamed=3/waitingFiles=0/waitingDisk=3, job step='已完成', then replug renames all 3 backup copies.
        """
        import urllib.request

        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            state_dir = td_path / "state"
            media_root = td_path / "media"
            ext_root = td_path / "ext-disk"
            unplugged_root = td_path / "ext-disk-unplugged"
            state_dir.mkdir(parents=True, exist_ok=True)
            (media_root / ARCHIVE_DIR_REL).mkdir(parents=True, exist_ok=True)
            (ext_root / ARCHIVE_DIR_REL).mkdir(parents=True, exist_ok=True)
            old_env = os.environ.get("LOCAL_MEDIA_ROOT")
            os.environ["LOCAL_MEDIA_ROOT"] = str(media_root)
            server = serve(state_dir=state_dir, port=0)
            worker = Thread(target=server.serve_forever, args=(0.02,))
            worker.start()
            try:
                port = server.server_port
                app = next(
                    cell.cell_contents
                    for cell in server.RequestHandlerClass._write_request.__closure__
                    if hasattr(cell.cell_contents, "direct_video")
                )
                app.media_root = media_root
                idx_path = app.asset_index_path
                idx_path.parent.mkdir(parents=True, exist_ok=True)
                asset_library_index._write(idx_path, asset_library_index.empty_index())

                store = getattr(app, "archive_location_store", None) or ArchiveLocationConfigStore(state_dir / "settings")
                app.archive_location_store = store

                def probe(path: Path):
                    p = path.resolve(strict=False)
                    if (p == ext_root.resolve(strict=False) or p.is_relative_to(ext_root.resolve(strict=False))) and ext_root.is_dir():
                        return {"volumeId": "vol-f20d-bak", "availableBytes": 50 * 1024**3}
                    if p == media_root.resolve(strict=False) or p.is_relative_to(media_root.resolve(strict=False)):
                        return {"volumeId": "vol-local", "availableBytes": 50 * 1024**3}
                    return None

                reg = register_location(
                    store,
                    folder_ref="ext-f20d-bak",
                    volume_id="vol-f20d-bak",
                    label="外接备份盘",
                    is_browser=True,
                    volume_probe=probe,
                    folder_resolver=lambda _a, _r: ext_root,
                    local_root=media_root,
                )
                ext_loc_id = reg["location"]["id"]
                app.archive_roots = {ext_loc_id: ext_root}
                app.archive_volume_probe = probe
                app.resolve_archive_location = lambda loc_id: ext_root if loc_id == ext_loc_id and ext_root.is_dir() else None

                shas: dict[str, str] = {}
                old_names: dict[str, str] = {}
                for i in (1, 2, 3):
                    aid = f"bak-{i}"
                    fname = f"20260515_山路_原片_{i:02d}.jpg"
                    old_names[aid] = fname
                    _, sha = _seed_asset(
                        app,
                        media_root,
                        asset_id=aid,
                        file_name=fname,
                        content=f"f20d-bak-bytes-{i}".encode("utf-8"),
                        title=f"原片{i}",
                        original_filename=f"IMG_{i:04d}.JPG",
                        ext_root=ext_root,
                        ext_loc_id=ext_loc_id,
                    )
                    shas[aid] = sha

                # Unplug the backup disk before renaming.
                os.rename(ext_root, unplugged_root)

                session = server.desk_sessions
                cookie = session.exchange(session.link.split("#")[1]).split(";")[0]
                csrf = cli._request(port, "/api/bootstrap")[1]["csrfToken"]
                headers = {"Cookie": cookie, "Origin": session.origin, "X-Content-OS-CSRF": csrf}

                def post_op(op: str, body: dict) -> dict:
                    req = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/desk/run/{op}",
                        data=json.dumps(body).encode("utf-8"),
                        headers={"Content-Type": "application/json", **headers},
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=15) as resp:
                        return json.loads(resp.read().decode("utf-8"))

                p_res = post_op("footage.rename.plan", {
                    "mode": "names",
                    "items": [{"assetId": f"bak-{i}", "what": f"晨雾{i}"} for i in (1, 2, 3)],
                })
                plan_data = p_res["data"]
                new_names = {m["assetId"]: m["to"] for g in plan_data["groups"] for m in g["members"]}

                a_res = post_op("footage.rename.apply", {"planId": plan_data["planId"], "key": "k-f20d-bak3"})
                job_id = a_res["data"]["jobId"]
                deadline = time.monotonic() + 15.0
                job = None
                while time.monotonic() < deadline:
                    jr = post_op("jobs.show", {"jobId": job_id})
                    job = jr["data"].get("job") or jr["data"]
                    if job.get("state") in ("done", "failed", "stopped"):
                        break
                    time.sleep(0.04)

                self.assertIsNotNone(job)
                self.assertEqual(job["state"], "done")
                self.assertEqual(job["step"], "已完成")
                result_payload = job.get("receipt") or job.get("result") or {}
                self.assertEqual(result_payload["renamed"], 3)
                self.assertEqual(result_payload["waitingFiles"], 0)
                self.assertEqual(result_payload["waitingDisk"], 3)

                # Local 3 renamed; unplugged backup disk still has old names and pendingPath in index.
                idx_mid = asset_library_index.load_index(app.asset_index_path)
                for aid in ("bak-1", "bak-2", "bak-3"):
                    self.assertTrue((media_root / ARCHIVE_DIR_REL / new_names[aid]).is_file())
                    self.assertFalse((media_root / ARCHIVE_DIR_REL / old_names[aid]).exists())
                    self.assertEqual(file_sha256(media_root / ARCHIVE_DIR_REL / new_names[aid]), shas[aid])
                    ext_loc = next(
                        l for l in asset_library_index.get_asset(idx_mid, aid)["versions"][-1]["locations"]
                        if l.get("locationId") == ext_loc_id
                    )
                    self.assertEqual(ext_loc["pendingPath"], f"{ARCHIVE_DIR_REL}/{new_names[aid]}")

                # Replug external disk -> sync_replicas reconciles all 3 backup copies.
                os.rename(unplugged_root, ext_root)
                sync = archive_replica.sync_replicas(app, location_id=ext_loc_id)
                self.assertEqual(sync["failed"], [])
                idx_after = asset_library_index.load_index(app.asset_index_path)
                for aid in ("bak-1", "bak-2", "bak-3"):
                    self.assertTrue((ext_root / ARCHIVE_DIR_REL / new_names[aid]).is_file())
                    self.assertFalse((ext_root / ARCHIVE_DIR_REL / old_names[aid]).exists())
                    self.assertEqual(file_sha256(ext_root / ARCHIVE_DIR_REL / new_names[aid]), shas[aid])
                    ext_loc2 = next(
                        l for l in asset_library_index.get_asset(idx_after, aid)["versions"][-1]["locations"]
                        if l.get("locationId") == ext_loc_id
                    )
                    self.assertEqual(ext_loc2["path"], f"{ARCHIVE_DIR_REL}/{new_names[aid]}")
                    self.assertNotIn("pendingPath", ext_loc2)
            finally:
                server.shutdown()
                worker.join()
                server.server_close()
                if old_env is None:
                    os.environ.pop("LOCAL_MEDIA_ROOT", None)
                else:
                    os.environ["LOCAL_MEDIA_ROOT"] = old_env

    def test_f20d_undo_mid_unplug_only_records_local_and_second_undo_waits(self) -> None:
        """F20d #2: unplugging after temp during mixed undo records only local asset in undoneAssetIds;
        second undo while still unplugged reports waiting without creating a duplicate undo journal;
        replugging finishes external undo and records all undoneAssetIds.
        """
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            app, local_root, _, _ = _make_app(td_path, with_ext_disk=False)
            ext_root = td_path / "ext-undo-mid"
            unplugged_root = td_path / "ext-undo-mid-unplugged"
            local_folder = local_root / ARCHIVE_DIR_REL
            ext_folder = ext_root / ARCHIVE_DIR_REL
            local_folder.mkdir(parents=True, exist_ok=True)
            ext_folder.mkdir(parents=True, exist_ok=True)

            def probe(path: Path):
                p = path.resolve(strict=False)
                if (p == ext_root.resolve(strict=False) or p.is_relative_to(ext_root.resolve(strict=False))) and ext_root.is_dir():
                    return {"volumeId": "vol-f20d-u2", "availableBytes": 50 * 1024**3}
                if p == local_root.resolve(strict=False) or p.is_relative_to(local_root.resolve(strict=False)):
                    return {"volumeId": "vol-local", "availableBytes": 50 * 1024**3}
                return None

            reg = register_location(
                app.archive_location_store,
                folder_ref="ext-f20d-u2",
                volume_id="vol-f20d-u2",
                label="外接盘",
                is_browser=True,
                volume_probe=probe,
                folder_resolver=lambda _a, _r: ext_root,
                local_root=local_root,
            )
            ext_loc_id = reg["location"]["id"]
            app.archive_roots = {ext_loc_id: ext_root}
            app.archive_volume_probe = probe
            app.resolve_archive_location = lambda loc_id: ext_root if loc_id == ext_loc_id and ext_root.is_dir() else None

            l_old = "20260515_山路_甲_01.jpg"
            e_old = "20260515_山路_乙_01.jpg"
            _, l_sha = _seed_asset(app, local_root, asset_id="lu-1", file_name=l_old, content=b"F20D-LU1", title="甲", original_filename=l_old)
            _, e_sha = _seed_asset(
                app, local_root, asset_id="eu-1", file_name=e_old, content=b"F20D-EU1",
                title="乙", original_filename=e_old, ext_root=ext_root, ext_loc_id=ext_loc_id, write_local_file=False,
            )
            with asset_library_index._locked(app.asset_index_path):
                idx0 = asset_library_index.load_index(app.asset_index_path)
                a0 = asset_library_index.get_asset(idx0, "eu-1")
                ext_only = [l for l in a0["versions"][-1]["locations"] if l.get("locationId") == ext_loc_id]
                idx0, _ = asset_library_index.upsert_asset(idx0, {**a0, "locations": ext_only})
                asset_library_index._write(app.asset_index_path, idx0)

            write_json_atomic(
                local_folder / archive_batch.ARCHIVE_MANIFEST_FILENAME,
                {"files": [{"asset_id": "lu-1", "path": l_old, "renamed": False}]},
                random_temp=True, cleanup="error",
            )
            write_json_atomic(
                ext_folder / archive_batch.ARCHIVE_MANIFEST_FILENAME,
                {"files": [{"asset_id": "eu-1", "path": e_old, "renamed": False}]},
                random_temp=True, cleanup="error",
            )

            plan = archive_rename.plan_names(app, [{"assetId": "lu-1", "what": "新甲"}, {"assetId": "eu-1", "what": "新乙"}], mode="names")
            applied = archive_rename.apply_names(app, plan["planId"], key="k-f20d-u2-apply")
            self.assertEqual(applied["renamed"], 2)
            self.assertEqual(applied["waitingFiles"], 0)
            orig_id = applied["renameId"]

            # Undo mixed batch, unplugging right after temp phase (eu-1 is on .rns- temp name).
            u1 = archive_rename.undo_names(
                app, orig_id,
                _after_phase=lambda ph: os.rename(ext_root, unplugged_root) if ph == "temp" else None,
            )
            self.assertEqual(u1["undone"], 1, u1)
            self.assertEqual(u1["waitingFiles"], 1, u1)
            self.assertTrue(str(u1.get("continuationRenameId") or "").startswith("ru-w-"), u1)

            rdir = app.store.state_dir / "archive-renames"
            orig_mid = json.loads((rdir / f"{orig_id}.json").read_text(encoding="utf-8"))
            self.assertEqual(orig_mid.get("undoneAssetIds"), ["lu-1"])
            self.assertNotEqual(orig_mid.get("state"), "undone")

            # Click undo a second time while still unplugged: must report waiting on disk and NOT create another ru-*.json.
            ru_before = sorted(p.name for p in rdir.glob("ru-*.json"))
            u2 = archive_rename.undo_names(app, orig_id)
            ru_after = sorted(p.name for p in rdir.glob("ru-*.json"))
            self.assertEqual(ru_after, ru_before, f"second undo must not create another journal: {ru_before} -> {ru_after}")
            self.assertEqual(u2["undone"], 0, u2)
            self.assertEqual(len(u2["skipped"]), 1, u2)
            self.assertEqual(u2["skipped"][0]["assetId"], "eu-1")
            self.assertEqual(u2["skipped"][0]["code"], "waiting_disk")
            self.assertIn("等盘", u2["skipped"][0]["message"])

            # Replug disk and let automatic resume finish the continuation undo journal.
            os.rename(unplugged_root, ext_root)
            archive_rename.resume_unfinished_journals(app)

            self.assertTrue((local_folder / l_old).is_file())
            self.assertEqual(file_sha256(local_folder / l_old), l_sha)
            self.assertTrue((ext_folder / e_old).is_file())
            self.assertEqual(file_sha256(ext_folder / e_old), e_sha)
            self.assertEqual(list(ext_folder.glob(".rns-*")), [])
            orig_done = json.loads((rdir / f"{orig_id}.json").read_text(encoding="utf-8"))
            self.assertEqual(sorted(orig_done.get("undoneAssetIds") or []), ["eu-1", "lu-1"])
            self.assertEqual(orig_done.get("state"), "undone")
            idx_done = asset_library_index.load_index(app.asset_index_path)
            self.assertEqual(Path(asset_library_index.get_asset(idx_done, "eu-1")["source_relative_path"]).name, e_old)
            ext_mf = json.loads((ext_folder / archive_batch.ARCHIVE_MANIFEST_FILENAME).read_text(encoding="utf-8"))
            self.assertEqual(ext_mf["files"][0]["path"], e_old)

    def test_f20d_continuation_two_disks_appends_missing_and_spawns_next_when_done(self) -> None:
        """F20d #3: two external disks unplugged in sequence — active continuation appends missing entries;
        finished continuation spawns a deterministic next continuation for newly missing entries.
        """
        for cont_already_done in (False, True):
            with self.subTest(cont_already_done=cont_already_done), tempfile.TemporaryDirectory() as td:
                td_path = Path(td)
                app, local_root, _, _ = _make_app(td_path, with_ext_disk=False)
                ext_a = td_path / "ext-disk-a"
                ext_a_off = td_path / "ext-disk-a-off"
                ext_b = td_path / "ext-disk-b"
                ext_b_off = td_path / "ext-disk-b-off"
                for d in (local_root / ARCHIVE_DIR_REL, ext_a / ARCHIVE_DIR_REL, ext_b / ARCHIVE_DIR_REL):
                    d.mkdir(parents=True, exist_ok=True)

                def probe(path: Path):
                    p = path.resolve(strict=False)
                    if (p == ext_a.resolve(strict=False) or p.is_relative_to(ext_a.resolve(strict=False))) and ext_a.is_dir():
                        return {"volumeId": "vol-f20d-a", "availableBytes": 50 * 1024**3}
                    if (p == ext_b.resolve(strict=False) or p.is_relative_to(ext_b.resolve(strict=False))) and ext_b.is_dir():
                        return {"volumeId": "vol-f20d-b", "availableBytes": 50 * 1024**3}
                    if p == local_root.resolve(strict=False) or p.is_relative_to(local_root.resolve(strict=False)):
                        return {"volumeId": "vol-local", "availableBytes": 50 * 1024**3}
                    return None

                reg_a = register_location(
                    app.archive_location_store,
                    folder_ref="ext-a", volume_id="vol-f20d-a", label="外接盘A",
                    is_browser=True, volume_probe=probe, folder_resolver=lambda _a, _r: ext_a, local_root=local_root,
                )
                reg_b = register_location(
                    app.archive_location_store,
                    folder_ref="ext-b", volume_id="vol-f20d-b", label="外接盘B",
                    is_browser=True, volume_probe=probe, folder_resolver=lambda _a, _r: ext_b, local_root=local_root,
                )
                loc_a = reg_a["location"]["id"]
                loc_b = reg_b["location"]["id"]
                app.archive_roots = {loc_a: ext_a, loc_b: ext_b}
                app.archive_volume_probe = probe
                app.resolve_archive_location = lambda lid: (
                    ext_a if lid == loc_a and ext_a.is_dir()
                    else (ext_b if lid == loc_b and ext_b.is_dir() else None)
                )

                l_old = "20260515_山路_本_01.jpg"
                a_old = "20260515_山路_甲_01.jpg"
                b_old = "20260515_山路_乙_01.jpg"
                _, l_sha = _seed_asset(app, local_root, asset_id="l-1", file_name=l_old, content=b"L1-DATA", title="本", original_filename=l_old)
                _, a_sha = _seed_asset(app, local_root, asset_id="a-1", file_name=a_old, content=b"A1-DATA", title="甲", original_filename=a_old, ext_root=ext_a, ext_loc_id=loc_a, write_local_file=False)
                _, b_sha = _seed_asset(app, local_root, asset_id="b-1", file_name=b_old, content=b"B1-DATA", title="乙", original_filename=b_old, ext_root=ext_b, ext_loc_id=loc_b, write_local_file=False)
                with asset_library_index._locked(app.asset_index_path):
                    idx0 = asset_library_index.load_index(app.asset_index_path)
                    for aid, lid in (("a-1", loc_a), ("b-1", loc_b)):
                        a0 = asset_library_index.get_asset(idx0, aid)
                        ext_only = [l for l in a0["versions"][-1]["locations"] if l.get("locationId") == lid]
                        idx0, _ = asset_library_index.upsert_asset(idx0, {**a0, "locations": ext_only})
                    asset_library_index._write(app.asset_index_path, idx0)

                write_json_atomic(local_root / ARCHIVE_DIR_REL / archive_batch.ARCHIVE_MANIFEST_FILENAME, {"files": [{"asset_id": "l-1", "path": l_old, "renamed": False}]}, random_temp=True, cleanup="error")
                write_json_atomic(ext_a / ARCHIVE_DIR_REL / archive_batch.ARCHIVE_MANIFEST_FILENAME, {"files": [{"asset_id": "a-1", "path": a_old, "renamed": False}]}, random_temp=True, cleanup="error")
                write_json_atomic(ext_b / ARCHIVE_DIR_REL / archive_batch.ARCHIVE_MANIFEST_FILENAME, {"files": [{"asset_id": "b-1", "path": b_old, "renamed": False}]}, random_temp=True, cleanup="error")

                plan = archive_rename.plan_names(
                    app,
                    [{"assetId": "l-1", "what": "新本"}, {"assetId": "a-1", "what": "新甲"}, {"assetId": "b-1", "what": "新乙"}],
                    mode="names",
                )
                names = {m["assetId"]: m["to"] for g in plan["groups"] for m in g["members"]}

                # First run: unplug Disk A right after temp -> a-1 waits in cont0, l-1 and b-1 finish final rename.
                res = archive_rename.apply_names(
                    app, plan["planId"], key=f"k-f20d-2disk-{cont_already_done}",
                    _after_phase=lambda ph: os.rename(ext_a, ext_a_off) if ph == "temp" else None,
                )
                orig_id = res["renameId"]
                rdir = app.store.state_dir / "archive-renames"
                cont0_id = archive_rename._continuation_rename_id(orig_id)
                cont0_path = rdir / f"{cont0_id}.json"
                self.assertTrue(cont0_path.is_file())
                cont0_data = json.loads(cont0_path.read_text(encoding="utf-8"))
                self.assertEqual([e["assetId"] for e in cont0_data["entries"]], ["a-1"])

                if cont_already_done:
                    # Replug Disk A and finish cont0 BEFORE parent retries.
                    os.rename(ext_a_off, ext_a)
                    archive_rename.resume_unfinished_journals(app)
                    self.assertEqual(json.loads(cont0_path.read_text(encoding="utf-8"))["phase"], "done")

                # Simulate crash before parent marked indexed AND before b-1's manifest/index committed
                # (file on Disk B is already renamed to names["b-1"], index/manifest still have old name).
                with asset_library_index._locked(app.asset_index_path):
                    idx_c = asset_library_index.load_index(app.asset_index_path)
                    ab = asset_library_index.get_asset(idx_c, "b-1")
                    old_b_rel = f"{ARCHIVE_DIR_REL}/{b_old}"
                    old_b_locs = [{**l, "path": old_b_rel} for l in ab["versions"][-1]["locations"]]
                    idx_c, _ = asset_library_index.upsert_asset(
                        idx_c, {**ab, "title": Path(b_old).stem, "source_relative_path": old_b_rel, "locations": old_b_locs},
                    )
                    asset_library_index._write(app.asset_index_path, idx_c)
                write_json_atomic(ext_b / ARCHIVE_DIR_REL / archive_batch.ARCHIVE_MANIFEST_FILENAME, {"files": [{"asset_id": "b-1", "path": b_old, "renamed": False}]}, random_temp=True, cleanup="error")

                parent_path = rdir / f"{orig_id}.json"
                parent = json.loads(parent_path.read_text(encoding="utf-8"))
                parent["phase"] = "final"
                parent["state"] = "final"
                parent.pop("continuationRenameId", None)
                write_json_atomic(parent_path, parent, random_temp=True, fsync=True, cleanup="error")

                # Now Disk B also unplugs before parent resumes!
                os.rename(ext_b, ext_b_off)
                archive_rename.resume_unfinished_journals(app)

                if not cont_already_done:
                    # Must merge b-1 into existing cont0 without creating a second continuation.
                    self.assertEqual(sorted(p.name for p in rdir.glob("rn-w-*.json")), [f"{cont0_id}.json"])
                    cont0_merged = json.loads(cont0_path.read_text(encoding="utf-8"))
                    self.assertEqual(sorted(e["assetId"] for e in cont0_merged["entries"]), ["a-1", "b-1"])
                    # Replug both disks and resume -> both a-1 and b-1 finish cleanly.
                    os.rename(ext_a_off, ext_a)
                    os.rename(ext_b_off, ext_b)
                    archive_rename.resume_unfinished_journals(app)
                else:
                    # cont0 is already done -> must leave cont0 untouched and create deterministic cont1 for b-1 only.
                    cont1_id = archive_rename._continuation_rename_id(orig_id, 1)
                    cont1_path = rdir / f"{cont1_id}.json"
                    self.assertEqual(sorted(p.name for p in rdir.glob("rn-w-*.json")), sorted([f"{cont0_id}.json", f"{cont1_id}.json"]))
                    self.assertEqual([e["assetId"] for e in json.loads(cont0_path.read_text(encoding="utf-8"))["entries"]], ["a-1"])
                    self.assertEqual([e["assetId"] for e in json.loads(cont1_path.read_text(encoding="utf-8"))["entries"]], ["b-1"])
                    # Replug Disk B and resume -> cont1 finishes b-1 cleanly.
                    os.rename(ext_b_off, ext_b)
                    archive_rename.resume_unfinished_journals(app)
                    self.assertEqual(json.loads(cont1_path.read_text(encoding="utf-8"))["phase"], "done")

                # Verify all 3 files, manifests, and index entries match new names and SHA-256.
                idx_final = asset_library_index.load_index(app.asset_index_path)
                for aid, root_d, sha in (("l-1", local_root, l_sha), ("a-1", ext_a, a_sha), ("b-1", ext_b, b_sha)):
                    self.assertTrue((root_d / ARCHIVE_DIR_REL / names[aid]).is_file(), f"{cont_already_done}/{aid}")
                    self.assertEqual(file_sha256(root_d / ARCHIVE_DIR_REL / names[aid]), sha)
                    self.assertEqual(Path(asset_library_index.get_asset(idx_final, aid)["source_relative_path"]).name, names[aid])
                    mf = json.loads((root_d / ARCHIVE_DIR_REL / archive_batch.ARCHIVE_MANIFEST_FILENAME).read_text(encoding="utf-8"))
                    self.assertEqual(mf["files"][0]["path"], names[aid])

                # Full undo across multi-continuation chain must undo all 3 cleanly.
                u_all = archive_rename.undo_names(app, orig_id)
                self.assertEqual(u_all["undone"], 3, u_all)
                self.assertEqual(u_all["skipped"], [], u_all)


if __name__ == "__main__":
    unittest.main()

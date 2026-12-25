import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from PIL import Image

from _support import load_script


SCRIPT_PATH = Path(__file__).parents[1] / "scripts" / "intake/archive_project.py"
sys.path.insert(0, str(SCRIPT_PATH.parent))
sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
archive_project = load_script("intake/archive_project.py", "archive_project")

from atomic_write import write_bytes_atomic, write_json_atomic
from intake import archive_batch as ab
from intake import asset_library_index as ali
from intake import batch_note as bn
from intake import text_search
from media import file_sha256, stable_json_hash
from studio.desk.policy import needs_approval
from studio.desk.registry import Registry
from studio.routes import footage


class ArchiveProjectTests(unittest.TestCase):
    def make_project(self, ready=True):
        root = Path(tempfile.mkdtemp()) / "20260829_demo"
        for name in ("draft-project", "output/final", "sync-ready", "additions"):
            (root / name).mkdir(parents=True)
        (root / "output/final/final.mp4").write_bytes(b"final")
        checklist = "# check\n" if ready else "- [ ] remote mirror\n"
        (root / "sync-ready/sync-checklist.md").write_text(checklist, encoding="utf-8")
        return root

    def test_manifest_excludes_work_cache_and_hashes_files(self):
        project = self.make_project()
        (project / "work-cache").mkdir()
        (project / "work-cache/tmp.txt").write_text("x", encoding="utf-8")
        gate = archive_project.readiness(project)
        manifest = archive_project.build_manifest(project, gate)
        paths = {item["path"] for item in manifest["files"]}
        self.assertIn("output/final/final.mp4", paths)
        self.assertNotIn("work-cache/tmp.txt", paths)
        self.assertEqual(len(manifest["files"][-1]["sha256"]), 64)

    def test_write_creates_index_and_manifest_without_deleting_media(self):
        project = self.make_project()
        gate = archive_project.readiness(project)
        manifest = archive_project.build_manifest(project, gate)
        archive_dir = project / "archive" / "YYYY_Completed_Projects" / project.name
        archive_dir.mkdir(parents=True)
        (archive_dir / "archive_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        index = project / "library" / "project-archive-index"
        index.mkdir(parents=True)
        (index / f"{project.name}.archive.md").write_text(archive_project.index_card(project, gate, manifest), encoding="utf-8")
        self.assertTrue((project / "output/final/final.mp4").exists())
        self.assertTrue((archive_dir / "archive_manifest.json").exists())
        self.assertTrue((index / f"{project.name}.archive.md").exists())

    def test_unchecked_sync_blocks_readiness(self):
        project = self.make_project(ready=False)
        self.assertFalse(archive_project.readiness(project)["ready"])

    def test_verify_target_detects_hash_drift(self):
        project = self.make_project()
        gate = archive_project.readiness(project)
        manifest = archive_project.build_manifest(project, gate)
        manifest_path = project / "archive_manifest.json"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        target = Path(tempfile.mkdtemp())
        (target / "output/final").mkdir(parents=True)
        (target / "output/final/final.mp4").write_bytes(b"changed")
        result = archive_project.verify_target(manifest_path, target)
        self.assertEqual(result["status"], "blocked")
        self.assertTrue(any("mismatch" in item for item in result["failures"]))

    def test_restore_copies_and_verifies_to_new_directory(self):
        project = self.make_project()
        gate = archive_project.readiness(project)
        manifest = archive_project.build_manifest(project, gate)
        manifest_path = project / "archive_manifest.json"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        destination = Path(tempfile.mkdtemp()) / "restore"
        result = archive_project.restore_from_manifest(manifest_path, project, destination)
        self.assertEqual(result["status"], "passed")
        self.assertTrue((destination / "output/final/final.mp4").exists())

    def test_prune_plan_is_blocked_without_replica_receipts(self):
        project = self.make_project()
        result = archive_project.prune_plan(project, project / "missing.json", project / "missing.md", [])
        self.assertEqual(result["status"], "blocked")
        self.assertFalse(result["safe"])

    def test_verify_target_rejects_missing_files_empty_extra_and_disconnected(self):
        root = Path(tempfile.mkdtemp())
        target = root / "target"
        target.mkdir()

        # Missing `files` key
        no_files = root / "no_files.json"
        write_json_atomic(no_files, {"schema_version": 1})
        res = archive_project.verify_target(no_files, target)
        self.assertEqual(res["status"], "blocked")
        self.assertEqual(res["error_code"], "manifest_invalid")

        # Empty `files` list
        empty_files = root / "empty.json"
        write_json_atomic(empty_files, {"schema_version": 1, "files": []})
        res = archive_project.verify_target(empty_files, target)
        self.assertEqual(res["status"], "blocked")
        self.assertEqual(res["error_code"], "empty_batch")

        # Valid single file + extra unexpected file
        data = b"hello"
        write_bytes_atomic(target / "a.jpg", data)
        write_bytes_atomic(target / "extra.jpg", b"oops")
        manifest = root / "m.json"
        write_json_atomic(manifest, {
            "files": [{"path": "a.jpg", "size": len(data), "sha256": file_sha256(target / "a.jpg")}]
        })
        res = archive_project.verify_target(manifest, target)
        self.assertEqual(res["status"], "blocked")
        self.assertTrue(any("unexpected file" in f for f in res["failures"]))

        # Remove extra, check expected_members mismatch
        (target / "extra.jpg").unlink()
        res = archive_project.verify_target(manifest, target, expected_members=["a.jpg", "b.jpg"])
        self.assertEqual(res["status"], "blocked")
        self.assertTrue(any("missing expected member: b.jpg" in f for f in res["failures"]))

        # Disconnected target directory
        res = archive_project.verify_target(manifest, root / "unplugged")
        self.assertEqual(res["status"], "blocked")
        self.assertEqual(res["error_code"], "disk_disconnected")

        # Symlink rejected
        (target / "a.jpg").unlink()
        outside = root / "outside.jpg"
        write_bytes_atomic(outside, data)
        os.symlink(outside, target / "a.jpg")
        res = archive_project.verify_target(manifest, target)
        self.assertEqual(res["status"], "blocked")
        self.assertTrue(any("symlink" in f for f in res["failures"]))


class _FakeStore:
    def __init__(self, state_dir: Path, projects: list[dict] | None = None, workspaces: dict[str, Path] | None = None):
        self.state_dir = state_dir
        self._projects = projects or []
        self._workspaces = workspaces or {}

    def list_projects(self):
        return list(self._projects)

    def local_workspace_path(self, project_id: str):
        return self._workspaces.get(project_id)


def _make_jpeg_bytes(color: tuple[int, int, int], size: tuple[int, int] = (48, 48)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "JPEG", quality=85)
    return buf.getvalue()


class ArchiveBatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.media_root = self.tmp / "media-root"
        self.media_root.mkdir()
        self.external_src = self.tmp / "external-sd"
        self.external_src.mkdir()
        self.ext_volume = self.tmp / "external-disk"
        self.ext_volume.mkdir()
        self.state_dir = self.tmp / "state"
        self.state_dir.mkdir()
        self.index_path = self.state_dir / "asset-library" / ali.INDEX_NAME
        self.plans: dict[str, dict] = {}
        self.scans: dict[str, dict] = {}
        self.store = _FakeStore(self.state_dir)
        self.app = SimpleNamespace(
            store=self.store,
            asset_index_path=self.index_path,
            plan_loader=self.plans.get,
            scan_loader=self.scans.get,
            resolve_archive_location=lambda loc_id: self.ext_volume if loc_id == "ext-1" else None,
        )
        self._old_media_env = os.environ.get("LOCAL_MEDIA_ROOT")
        os.environ["LOCAL_MEDIA_ROOT"] = str(self.media_root)

    def tearDown(self):
        if self._old_media_env is None:
            os.environ.pop("LOCAL_MEDIA_ROOT", None)
        else:
            os.environ["LOCAL_MEDIA_ROOT"] = self._old_media_env

    def _seed_batch(
        self,
        entries: list[dict],
        *,
        place: str = "湖边",
        scene: str = "01 开场",
        note: str = "第一批测试素材",
        revision: int = 2,
    ) -> tuple[str, list[str], dict[str, Path]]:
        scan_id = "1" * 64
        plan_id = stable_json_hash([scan_id, revision, [e["asset_id"] for e in entries]])
        scan_items = []
        plan_names = []
        facts = {}
        story = {}
        fit = {}
        src_paths: dict[str, Path] = {}
        for idx, spec in enumerate(entries, start=1):
            asset_id = spec["asset_id"]
            src_root = self.external_src if spec.get("external") else self.media_root / "inbox"
            src_root.mkdir(parents=True, exist_ok=True)
            filename = spec.get("original", f"IMG_{9000 + idx}.jpg")
            src_file = src_root / filename
            payload = spec.get("bytes") or _make_jpeg_bytes((idx * 40 % 255, 80, 140), spec.get("size", (48, 48)))
            write_bytes_atomic(src_file, payload)
            sha = file_sha256(src_file)
            src_paths[asset_id] = src_file
            captured = spec.get("date", "2026-05-15")
            planned = spec.get("planned", f"20260515_{place}_{spec.get('picture', '风景')}_{idx:02d}.jpg")
            scan_items.append({
                "assetId": asset_id,
                "media_id": asset_id,
                "filename": filename,
                "relative_path": filename,
                "absolute_path": str(src_file),
                "media_type": spec.get("media_type", "image"),
                "sha256": sha,
                "size": len(payload),
                "captured_local": f"{captured}T10:0{idx}:00",
            })
            plan_names.append({
                "assetId": asset_id,
                "original": filename,
                "name": planned,
                "directory": spec.get("directory", f"2026/20260515_{place}"),
                "directoryOnly": bool(spec.get("directoryOnly", False)),
                "date": captured,
                "place": place,
                "scene": scene,
                "sha256": sha,
                "tier": spec.get("tier", "可能有用"),
                "tierReason": spec.get("tierReason", "画面清楚"),
                "tags": spec.get("tags", ["湖边"]),
                "note": spec.get("note", ""),
            })
            facts[asset_id] = spec.get("facts", f"湖边第{idx}张")
            story[asset_id] = spec.get("story", "旅行开场")
            fit[asset_id] = spec.get("fit", "适合片头")

        self.scans[scan_id] = {"manifest_version": 1, "items": scan_items}
        self.plans[plan_id] = {
            "planId": plan_id,
            "scanId": scan_id,
            "revision": revision,
            "members": [e["asset_id"] for e in entries],
            "place": place,
            "scene": scene,
            "note": note,
            "names": plan_names,
            "facts": facts,
            "story": story,
            "fit": fit,
        }
        return plan_id, [e["asset_id"] for e in entries], src_paths

    def test_empty_member_mismatch_and_all_delete_rejected(self):
        plan_id, members, _ = self._seed_batch([{"asset_id": "a1"}, {"asset_id": "a2"}])

        # Empty members
        with self.assertRaises(ab.ArchiveBatchError) as ctx:
            ab.archive_batch(plan_id=plan_id, batch_revision=2, members=[], app=self.app, target_root=self.ext_volume)
        self.assertEqual((ctx.exception.status, ctx.exception.code), (422, "empty_batch"))

        # Missing member (subset of plan is now valid for album-by-album archiving)
        sub_res = ab.archive_batch(plan_id=plan_id, batch_revision=2, members=["a1"], app=self.app, target_root=self.ext_volume)
        self.assertEqual(len(sub_res["verified"]), 1)

        # Unknown member not in plan
        with self.assertRaises(ab.ArchiveBatchError) as ctx:
            ab.archive_batch(plan_id=plan_id, batch_revision=2, members=["a1", "not-in-plan"], app=self.app, target_root=self.ext_volume)
        self.assertEqual((ctx.exception.status, ctx.exception.code), (409, "member_mismatch"))

        # Undo subset so subsequent assertions see clean state
        ab.undo_archive_batch(sub_res["receiptId"], app=self.app, key="undo-subset-test")

        # Extra / duplicate member
        with self.assertRaises(ab.ArchiveBatchError) as ctx:
            ab.archive_batch(plan_id=plan_id, batch_revision=2, members=["a1", "a2", "a2"], app=self.app, target_root=self.ext_volume)
        self.assertEqual((ctx.exception.status, ctx.exception.code), (409, "member_mismatch"))

        # Wrong batch revision
        with self.assertRaises(ab.ArchiveBatchError) as ctx:
            ab.archive_batch(plan_id=plan_id, batch_revision=1, members=members, app=self.app, target_root=self.ext_volume)
        self.assertEqual((ctx.exception.status, ctx.exception.code), (409, "member_mismatch"))

        # All-delete batch
        del_plan, del_members, _ = self._seed_batch([{"asset_id": "d1", "tier": "建议删"}], revision=3)
        with self.assertRaises(ab.ArchiveBatchError) as ctx:
            ab.archive_batch(plan_id=del_plan, batch_revision=3, members=del_members, app=self.app, target_root=self.ext_volume)
        self.assertEqual((ctx.exception.status, ctx.exception.code), (422, "empty_batch"))

        arch_root = self.ext_volume / ab.ARCHIVE_ROOT_DIRNAME
        remaining_files = [p for p in arch_root.rglob("*") if p.is_file()] if arch_root.exists() else []
        self.assertEqual(remaining_files, [])
        if self.index_path.exists():
            self.assertEqual(json.loads(self.index_path.read_text(encoding="utf-8"))["assets"], [])

    def test_corrupted_readback_and_no_space_leave_no_half_files(self):
        plan_id, members, _ = self._seed_batch([{"asset_id": "c1"}, {"asset_id": "c2"}])

        # Corrupt staged temp file before read-back SHA-256
        def corrupt_second(asset_id: str, part_path: Path) -> None:
            if asset_id == "c2":
                write_bytes_atomic(part_path, b"corrupted")

        with self.assertRaises(ab.ArchiveBatchError) as ctx:
            ab.archive_batch(
                plan_id=plan_id,
                batch_revision=2,
                members=members,
                app=self.app,
                target_root=self.ext_volume,
                _copy_hook=corrupt_second,
            )
        self.assertEqual((ctx.exception.status, ctx.exception.code), (503, "file_corrupted"))
        # No .part leftover anywhere in target volume
        self.assertEqual(list(self.ext_volume.rglob("*.part")), [])
        # Published directory must not exist
        published = self.ext_volume / ab.ARCHIVE_ROOT_DIRNAME / "2026" / "20260515_湖边"
        self.assertFalse(published.exists())
        self.assertFalse(self.index_path.exists())

        # Insufficient disk space (507 no_space)
        no_space_plan, ns_members, _ = self._seed_batch([{"asset_id": "s1"}], revision=4)
        with self.assertRaises(ab.ArchiveBatchError) as ctx:
            ab.archive_batch(
                plan_id=no_space_plan,
                batch_revision=4,
                members=ns_members,
                app=self.app,
                target_root=self.ext_volume,
                _disk_usage=lambda _p: SimpleNamespace(free=1),
            )
        self.assertEqual((ctx.exception.status, ctx.exception.code), (507, "no_space"))
        self.assertFalse(self.index_path.exists())

    def test_disconnect_resume_without_rewrite_and_crash_before_switch(self):
        plan_id, members, _ = self._seed_batch([{"asset_id": "r1"}, {"asset_id": "r2"}])
        batch_id = ab._make_batch_id(plan_id, 2, members, True)

        # Simulate disk unplugging right before copying r2
        def unplug_on_second(asset_id: str, part_path: Path) -> None:
            if asset_id == "r2":
                raise OSError(os.errno.ENODEV if hasattr(os, "errno") else 19, "device detached")

        with self.assertRaises(ab.ArchiveBatchError) as ctx:
            ab.archive_batch(
                plan_id=plan_id,
                batch_revision=2,
                members=members,
                app=self.app,
                target_root=self.ext_volume,
                _copy_hook=unplug_on_second,
            )
        self.assertEqual((ctx.exception.status, ctx.exception.code), (503, "disk_disconnected"))
        self.assertFalse(self.index_path.exists())

        # Fail publish switch before switching staging -> published
        def fail_switch(_staging: Path, _published: Path) -> None:
            raise OSError(19, "power lost")

        with self.assertRaises(ab.ArchiveBatchError) as ctx:
            ab.resume_archive(batch_id, app=self.app, target_root=self.ext_volume, _publish_hook=fail_switch)
        self.assertEqual(ctx.exception.code, "disk_disconnected")
        self.assertFalse((self.ext_volume / ab.ARCHIVE_ROOT_DIRNAME / "2026" / "20260515_湖边").exists())
        self.assertFalse(self.index_path.exists())

        # Resume cleanly: r1 must NOT be rewritten
        resumed = ab.resume_archive(batch_id, app=self.app, target_root=self.ext_volume)
        self.assertEqual(resumed["state"], "published")
        self.assertTrue(resumed["resumed"])
        self.assertIn("r1", resumed["skippedExisting"])
        self.assertIn("r2", resumed["skippedExisting"])
        self.assertEqual(sorted(resumed["verified"]), ["r1", "r2"])
        self.assertEqual(len(resumed["thumbRefs"]), 2)

        # Calling resume again is idempotent
        again = ab.resume_archive(batch_id, app=self.app, target_root=self.ext_volume)
        self.assertEqual(again["receiptId"], resumed["receiptId"])

        # Offline thumbnail readable through studio.routes.footage._thumbnail
        idx = ali.load_index(self.index_path)
        asset = ali.get_asset(idx, "r1")
        thumb_view = footage._thumbnail(self.index_path.parent.resolve(), asset["versions"][-1])
        self.assertEqual(thumb_view["state"], "ready")
        self.assertTrue(thumb_view["src"].startswith("data:image/jpeg;base64,"))

    def test_external_copy_no_disk_best_cap_and_skip_delete(self):
        small_bytes = _make_jpeg_bytes((10, 10, 200), (40, 40))
        big_bytes = _make_jpeg_bytes((200, 10, 10), (120, 120))
        plan_id, members, src_paths = self._seed_batch([
            {"asset_id": "b_new", "external": True, "tier": "特别好", "date": "2026-05-16", "bytes": small_bytes},
            {"asset_id": "b_old", "external": True, "tier": "特别好", "date": "2026-05-10", "bytes": big_bytes},
            {"asset_id": "u1", "external": True, "tier": "可能有用", "date": "2026-05-15"},
            {"asset_id": "del1", "external": True, "tier": "建议删", "date": "2026-05-15"},
        ])
        orig_hashes = {aid: file_sha256(p) for aid, p in src_paths.items()}

        res = ab.archive_batch(
            plan_id=plan_id,
            batch_revision=2,
            members=members,
            app=self.app,
            location_id="ext-1",
            key="ext-key-1",
            best_cap_bytes=len(small_bytes),
        )
        self.assertEqual(sorted(res["verified"]), ["b_new", "b_old", "u1"])
        self.assertEqual(res["missingCopies"], [])
        self.assertEqual([s["asset_id"] for s in res["skipped"]], ["del1"])

        # Original external files completely untouched
        for aid, p in src_paths.items():
            self.assertTrue(p.exists())
            self.assertEqual(file_sha256(p), orig_hashes[aid])

        # Newest 特别好 kept as local original; older 特别好 kept as proxy sample
        idx = ali.load_index(self.index_path)
        new_locs = ali.get_asset(idx, "b_new")["versions"][-1]["locations"]
        old_locs = ali.get_asset(idx, "b_old")["versions"][-1]["locations"]
        self.assertTrue(any(loc["locationId"] == "local" and loc["kind"] == "original" for loc in new_locs))
        self.assertTrue(any(loc["locationId"] == "local" and loc["kind"] == "proxy" for loc in old_locs))

        # No external disk registered -> local archive with missingCopies=["external_disk"]
        local_plan, local_members, _ = self._seed_batch([{"asset_id": "loc1"}], revision=5)
        local_res = ab.archive_batch(
            plan_id=local_plan,
            batch_revision=5,
            members=local_members,
            app=self.app,
            location_id=None,
            key="local-key-1",
        )
        self.assertEqual(local_res["missingCopies"], ["external_disk"])
        self.assertTrue((self.media_root / local_res["publishedDir"]).is_dir())

    def test_keep_original_name_mode_searchable_and_collision_rejected(self):
        plan_id, members, src_paths = self._seed_batch([
            {"asset_id": "k1", "external": True, "original": "DSC_0421.JPG", "planned": "20260515_湖边_日出_01.jpg", "facts": "日出水面"},
        ], note="原名入库测试批注")
        orig_sha = file_sha256(src_paths["k1"])

        res = ab.archive_batch(
            plan_id=plan_id,
            batch_revision=2,
            members=members,
            app=self.app,
            target_root=self.ext_volume,
            key="keep-name-1",
            rename=False,
        )
        self.assertFalse(res["renamed"])
        published_dir = self.ext_volume / res["publishedDir"]
        self.assertTrue((published_dir / "DSC_0421.JPG").is_file())
        self.assertFalse((published_dir / "20260515_湖边_日出_01.jpg").exists())
        self.assertEqual(file_sha256(src_paths["k1"]), orig_sha)

        note = bn.read_batch_note(published_dir / bn.BATCH_NOTE_FILENAME)
        self.assertFalse(note["renamed"])
        self.assertEqual(note["mappings"][0]["archived"], "DSC_0421.JPG")
        md_text = (published_dir / bn.BATCH_NOTE_MARKDOWN).read_text(encoding="utf-8")
        self.assertIn("保留原名（待补名）", md_text)
        self.assertNotIn(str(self.external_src), md_text)

        idx = ali.load_index(self.index_path)
        entry = ali.get_asset(idx, "k1")
        self.assertFalse(entry["renamed"])
        hits = text_search.find_assets(idx, query="DSC_0421")
        self.assertEqual([h["assetId"] for h in hits["hits"]], ["k1"])

        # Same original name collision rejected under rename=False
        col_plan, col_members, _ = self._seed_batch([
            {"asset_id": "x1", "original": "SAME.JPG", "planned": "a_01.jpg"},
            {"asset_id": "x2", "original": "SAME.JPG", "planned": "a_02.jpg"},
        ], revision=6)
        with self.assertRaises(ab.ArchiveBatchError) as ctx:
            ab.archive_batch(plan_id=col_plan, batch_revision=6, members=col_members, app=self.app, target_root=self.ext_volume, rename=False)
        self.assertEqual((ctx.exception.status, ctx.exception.code), (409, "name_collision"))

    def test_undo_archive_batch_restores_all_idempotent_and_blocks_in_use(self):
        plan_id, members, src_paths = self._seed_batch([
            {"asset_id": "u_ext_1", "external": True, "original": "RAW_1.JPG"},
            {"asset_id": "u_ext_2", "external": True, "original": "RAW_2.JPG"},
        ])
        orig_bytes = {aid: p.read_bytes() for aid, p in src_paths.items()}

        res = ab.archive_batch(
            plan_id=plan_id,
            batch_revision=2,
            members=members,
            app=self.app,
            target_root=self.ext_volume,
            key="undo-test-1",
            rename=False,
        )
        receipt_id = res["receiptId"]
        published_dir = self.ext_volume / res["publishedDir"]
        thumb_paths = [self.index_path.parent / ref for ref in res["thumbRefs"]]
        self.assertTrue(published_dir.is_dir())
        self.assertTrue(all(tp.is_file() for tp in thumb_paths))

        # Simulate interruption halfway through file deletion, then retry idempotently
        calls = {"count": 0}

        def fail_second(_p: Path) -> None:
            calls["count"] += 1
            if calls["count"] == 2:
                raise OSError(19, "disk detached mid-undo")

        with self.assertRaises(ab.ArchiveBatchError) as ctx:
            ab.undo_archive_batch(receipt_id, app=self.app, key="undo-op-1", _unlink_hook=fail_second)
        self.assertEqual(ctx.exception.code, "disk_disconnected")

        undone = ab.undo_archive_batch(receipt_id, app=self.app, key="undo-op-1")
        self.assertEqual(undone["state"], "undone")
        self.assertFalse(undone["alreadyUndone"])
        self.assertFalse(published_dir.exists())
        self.assertTrue(all(not tp.exists() for tp in thumb_paths))
        self.assertEqual(ali.load_index(self.index_path)["assets"], [])

        # External source originals completely untouched
        for aid, p in src_paths.items():
            self.assertTrue(p.exists())
            self.assertEqual(p.read_bytes(), orig_bytes[aid])

        # Third call is idempotent
        second_undo = ab.undo_archive_batch(receipt_id, app=self.app, key="undo-op-1")
        self.assertTrue(second_undo["alreadyUndone"])

        # Cannot resume an undone batch
        with self.assertRaises(ab.ArchiveBatchError) as ctx:
            ab.resume_archive(res["batchId"], app=self.app, target_root=self.ext_volume)
        self.assertEqual((ctx.exception.status, ctx.exception.code), (409, "batch_undone"))

        # In-use rejection (409 in_use) via asset index usage
        inuse_plan, inuse_members, _ = self._seed_batch([{"asset_id": "busy1", "external": True}], revision=7)
        inuse_res = ab.archive_batch(
            plan_id=inuse_plan,
            batch_revision=7,
            members=inuse_members,
            app=self.app,
            target_root=self.ext_volume,
            key="busy-1",
        )
        idx = ali.load_index(self.index_path)
        entry = ali.get_asset(idx, "busy1")
        entry["versions"][-1]["usage"]["used"].append({"projectId": "work_demo_01"})
        updated_idx, _ = ali.upsert_asset(idx, entry)
        ali.save_index(self.index_path, updated_idx)

        with self.assertRaises(ab.ArchiveBatchError) as ctx:
            ab.undo_archive_batch(inuse_res["receiptId"], app=self.app, key="undo-busy-1")
        self.assertEqual((ctx.exception.status, ctx.exception.code), (409, "in_use"))
        self.assertTrue((self.ext_volume / inuse_res["publishedDir"]).is_dir())

        # In-use rejection via project workspace EDL reference
        edl_plan, edl_members, _ = self._seed_batch([{"asset_id": "busy2", "external": True}], revision=8)
        edl_res = ab.archive_batch(
            plan_id=edl_plan,
            batch_revision=8,
            members=edl_members,
            app=self.app,
            target_root=self.ext_volume,
            key="busy-2",
        )
        work_dir = self.tmp / "work-edl"
        work_dir.mkdir()
        write_json_atomic(work_dir / "06_edit_decision_list.json", {"clips": [{"assetId": "busy2"}]})
        edl_app = SimpleNamespace(
            store=_FakeStore(self.state_dir, projects=[{"id": "proj-edl-1"}], workspaces={"proj-edl-1": work_dir}),
            asset_index_path=self.index_path,
        )
        with self.assertRaises(ab.ArchiveBatchError) as ctx:
            ab.undo_archive_batch(edl_res["receiptId"], app=edl_app, key="undo-busy-2")
        self.assertEqual((ctx.exception.status, ctx.exception.code), (409, "in_use"))

        # Tampered immutable receipt rejected
        rcpt_path = ab._receipt_path(self.app, edl_res["receiptId"])
        os.chmod(rcpt_path, 0o600)
        tampered = json.loads(rcpt_path.read_text(encoding="utf-8"))
        tampered["renamed"] = not tampered["renamed"]
        write_json_atomic(rcpt_path, tampered)
        with self.assertRaises(ab.ArchiveBatchError) as ctx:
            ab.undo_archive_batch(edl_res["receiptId"], app=self.app, key="undo-tampered")
        self.assertEqual((ctx.exception.status, ctx.exception.code), (503, "receipt_unreadable"))

    def test_footage_bindings_registered_and_require_approval(self):
        registry = Registry()
        footage.register(registry)
        ops = {item["op"]: item for item in registry.catalog()["operations"]}
        self.assertIn("footage.archive", ops)
        self.assertIn("footage.archive.undo", ops)
        self.assertTrue(needs_approval("footage.archive", {}, ops["footage.archive"]))
        self.assertTrue(needs_approval("footage.archive.undo", {}, ops["footage.archive.undo"]))

        plan_id, members, _ = self._seed_batch([{"asset_id": "reg1", "external": True}])
        ctx = SimpleNamespace(app=self.app, headers={}, approval_session=lambda: None)
        status, body = registry.dispatch(ctx, "footage.archive", {
            "planId": plan_id,
            "batchRevision": 2,
            "members": members,
            "locationId": "ext-1",
            "rename": False,
            "key": "reg-key-1",
        })
        self.assertEqual(status, 200, body)
        data = body["data"]
        self.assertFalse(data["renamed"])
        self.assertNotIn(str(self.ext_volume), json.dumps(data))

        undo_status, undo_body = registry.dispatch(ctx, "footage.archive.undo", {
            "receiptId": data["receiptId"],
            "key": "reg-undo-1",
        })
        self.assertEqual(undo_status, 200, undo_body)
        self.assertEqual(undo_body["data"]["state"], "undone")

    def test_undo_blocks_when_source_deleted_changed_offline_or_legacy_receipt(self):
        plan_id, members, src_paths = self._seed_batch([
            {"asset_id": "sg1", "external": True, "tier": "特别好", "original": "KEEP_1.JPG"},
            {"asset_id": "sg2", "external": True, "tier": "可能有用", "original": "KEEP_2.JPG"},
        ])
        res = ab.archive_batch(
            plan_id=plan_id,
            batch_revision=2,
            members=members,
            app=self.app,
            location_id="ext-1",
            key="sg-key-1",
        )
        receipt_id = res["receiptId"]
        published_dir = self.ext_volume / res["publishedDir"]
        rcpt_data = json.loads(ab._receipt_path(self.app, receipt_id).read_text(encoding="utf-8"))
        local_rel = rcpt_data["local_files"][0]["relative_path"]
        local_copy = self.media_root / local_rel
        self.assertTrue(local_copy.is_file())
        saved_local_bytes = local_copy.read_bytes()
        saved_archive_bytes = {
            item["relative_path"]: (self.ext_volume / item["relative_path"]).read_bytes()
            for item in rcpt_data["copied_files"]
        }
        saved_index_bytes = self.index_path.read_bytes()

        # 1. Source deleted -> 409 source_gone, nothing touched
        orig_sg2 = src_paths["sg2"].read_bytes()
        src_paths["sg2"].unlink()
        with self.assertRaises(ab.ArchiveBatchError) as ctx:
            ab.undo_archive_batch(receipt_id, app=self.app, key="undo-gone")
        self.assertEqual((ctx.exception.status, ctx.exception.code), (409, "source_gone"))
        self.assertIn("1 个原来的位置已经没有了", str(ctx.exception))
        self.assertNotIn(str(self.external_src), str(ctx.exception))
        self.assertEqual(self.index_path.read_bytes(), saved_index_bytes)
        self.assertEqual(local_copy.read_bytes(), saved_local_bytes)
        for rel, content in saved_archive_bytes.items():
            self.assertEqual((self.ext_volume / rel).read_bytes(), content)

        # 2. Source replaced with different content -> 409 source_gone
        write_bytes_atomic(src_paths["sg2"], b"different-content")
        with self.assertRaises(ab.ArchiveBatchError) as ctx:
            ab.undo_archive_batch(receipt_id, app=self.app, key="undo-changed")
        self.assertEqual((ctx.exception.status, ctx.exception.code), (409, "source_gone"))
        self.assertEqual(self.index_path.read_bytes(), saved_index_bytes)
        self.assertEqual(local_copy.read_bytes(), saved_local_bytes)

        # Restore original source bytes
        write_bytes_atomic(src_paths["sg2"], orig_sg2)

        # 3. Original card/disk unplugged -> 409 source_offline
        unplugged = self.tmp / "external-sd-unplugged"
        self.external_src.rename(unplugged)
        try:
            with self.assertRaises(ab.ArchiveBatchError) as ctx:
                ab.undo_archive_batch(receipt_id, app=self.app, key="undo-offline")
            self.assertEqual((ctx.exception.status, ctx.exception.code), (409, "source_offline"))
            self.assertIn("原来那张卡没插着", str(ctx.exception))
            self.assertEqual(self.index_path.read_bytes(), saved_index_bytes)
            self.assertEqual(local_copy.read_bytes(), saved_local_bytes)
        finally:
            unplugged.rename(self.external_src)

        # 4. Archived copy tampered -> 409 index_modified, do not delete
        first_rel = rcpt_data["copied_files"][0]["relative_path"]
        orig_arch = (self.ext_volume / first_rel).read_bytes()
        write_bytes_atomic(self.ext_volume / first_rel, b"tampered-archive")
        with self.assertRaises(ab.ArchiveBatchError) as ctx:
            ab.undo_archive_batch(receipt_id, app=self.app, key="undo-arch-mod")
        self.assertEqual((ctx.exception.status, ctx.exception.code), (409, "index_modified"))
        self.assertTrue((self.ext_volume / first_rel).exists())
        write_bytes_atomic(self.ext_volume / first_rel, orig_arch)

        # 5. Local best-tier copy tampered -> 409 index_modified, do not delete
        write_bytes_atomic(local_copy, b"tampered-local")
        with self.assertRaises(ab.ArchiveBatchError) as ctx:
            ab.undo_archive_batch(receipt_id, app=self.app, key="undo-local-mod")
        self.assertEqual((ctx.exception.status, ctx.exception.code), (409, "index_modified"))
        self.assertTrue(local_copy.exists())
        write_bytes_atomic(local_copy, saved_local_bytes)

        # 6. Legacy receipt without source_path -> 409 source_gone
        leg_plan, leg_members, _ = self._seed_batch([{"asset_id": "leg1", "external": True}], revision=9)
        leg_res = ab.archive_batch(plan_id=leg_plan, batch_revision=9, members=leg_members, app=self.app, target_root=self.ext_volume, key="leg-1")
        leg_path = ab._receipt_path(self.app, leg_res["receiptId"])
        os.chmod(leg_path, 0o600)
        leg_rcpt = json.loads(leg_path.read_text(encoding="utf-8"))
        for item in leg_rcpt["copied_files"]:
            item.pop("source_path", None)
            item.pop("source_anchor", None)
        leg_rcpt["digest"] = ab._receipt_digest(leg_rcpt)
        write_json_atomic(leg_path, leg_rcpt)
        with self.assertRaises(ab.ArchiveBatchError) as ctx:
            ab.undo_archive_batch(leg_res["receiptId"], app=self.app, key="undo-legacy")
        self.assertEqual((ctx.exception.status, ctx.exception.code), (409, "source_gone"))
        self.assertTrue((self.ext_volume / leg_res["publishedDir"]).is_dir())

        # 7. When all originals are intact and verified, undo removes archive + local copy cleanly
        undone = ab.undo_archive_batch(receipt_id, app=self.app, key="undo-ok")
        self.assertEqual(undone["state"], "undone")
        self.assertFalse(published_dir.exists())
        self.assertFalse(local_copy.exists())

    def test_undo_verification_resumes_without_rereading_verified_sources(self):
        plan_id, members, src_paths = self._seed_batch([
            {"asset_id": "v1", "external": True, "original": "V1.JPG"},
            {"asset_id": "v2", "external": True, "original": "V2.JPG"},
            {"asset_id": "v3", "external": True, "original": "V3.JPG"},
        ])
        res = ab.archive_batch(
            plan_id=plan_id,
            batch_revision=2,
            members=members,
            app=self.app,
            target_root=self.ext_volume,
            key="verify-resume-1",
        )
        receipt_id = res["receiptId"]

        read_counts: dict[str, int] = {}
        real_sha = ab.file_sha256

        def counting_sha(path: Path, *args, **kwargs) -> str:
            key = str(Path(path).resolve())
            read_counts[key] = read_counts.get(key, 0) + 1
            return real_sha(path, *args, **kwargs)

        def fail_on_second(kind: str, path: Path) -> None:
            if kind == "source" and path.name == "V2.JPG":
                raise OSError(19, "card detached mid-verify")

        old_sha = ab.file_sha256
        ab.file_sha256 = counting_sha
        try:
            with self.assertRaises(ab.ArchiveBatchError) as ctx:
                ab.undo_archive_batch(receipt_id, app=self.app, key="vr-1", _verify_hook=fail_on_second)
            self.assertEqual((ctx.exception.status, ctx.exception.code), (409, "source_offline"))
            v1_key = str(src_paths["v1"].resolve())
            self.assertEqual(read_counts.get(v1_key, 0), 1)

            undone = ab.undo_archive_batch(receipt_id, app=self.app, key="vr-1")
            self.assertEqual(undone["state"], "undone")
            # v1's source must NOT be re-read on resume
            self.assertEqual(read_counts.get(v1_key, 0), 1)
        finally:
            ab.file_sha256 = old_sha

    def test_clone_or_copy_same_volume_space_check_and_fallback(self):
        import errno
        import shutil
        from unittest import mock
        from intake import clone_copy

        big_payload = _make_jpeg_bytes((30, 120, 220), (160, 160)) + (b"\x00" * 16384)
        plan_id, members, src_paths = self._seed_batch([
            {"asset_id": "cl1", "external": False, "tier": "特别好", "bytes": big_payload},
        ])
        self.assertGreater(len(big_payload), 16384)

        clone_calls: list[tuple[Path, Path]] = []

        def fake_clone(src: Path, dst: Path) -> None:
            clone_calls.append((src, dst))
            shutil.copyfile(src, dst)

        # Space is 2048 B (> patched 1024 B clone headroom, < file size ~16 KB) -> clone succeeds!
        with mock.patch.object(clone_copy, "CLONE_MIN_FREE_BYTES", 1024), \
                mock.patch.object(clone_copy, "_try_clone", side_effect=fake_clone):
            res = ab.archive_batch(
                plan_id=plan_id,
                batch_revision=2,
                members=members,
                app=self.app,
                location_id=None,
                key="clone-ok-1",
                _disk_usage=lambda _p: SimpleNamespace(free=2048),
            )
        self.assertEqual(res["cloned"], 1)
        self.assertEqual(res["copied"], 0)
        self.assertEqual(len(clone_calls), 1)

        # When clone raises ENOTSUP -> falls back to streamed copy; free < file_size -> 507 no_space!
        fb_plan, fb_members, _ = self._seed_batch([
            {"asset_id": "cl2", "external": False, "tier": "可能有用", "bytes": big_payload},
        ], revision=10)

        def unsupported_clone(_src: Path, _dst: Path) -> None:
            raise OSError(errno.ENOTSUP, "clone unsupported")

        with mock.patch.object(clone_copy, "CLONE_MIN_FREE_BYTES", 1024), \
                mock.patch.object(clone_copy, "_try_clone", side_effect=unsupported_clone):
            with self.assertRaises(ab.ArchiveBatchError) as ctx:
                ab.archive_batch(
                    plan_id=fb_plan,
                    batch_revision=10,
                    members=fb_members,
                    app=self.app,
                    location_id=None,
                    key="clone-nospace-1",
                    _disk_usage=lambda _p: SimpleNamespace(free=2048),
                )
            self.assertEqual((ctx.exception.status, ctx.exception.code), (507, "no_space"))

        # With enough space, fallback copy succeeds and reports copied=1, cloned=0
        fb2_plan, fb2_members, _ = self._seed_batch([
            {"asset_id": "cl3", "external": False, "tier": "可能有用", "bytes": big_payload},
        ], revision=11)
        with mock.patch.object(clone_copy, "CLONE_MIN_FREE_BYTES", 1024), \
                mock.patch.object(clone_copy, "_try_clone", side_effect=unsupported_clone):
            res_copy = ab.archive_batch(
                plan_id=fb2_plan,
                batch_revision=11,
                members=fb2_members,
                app=self.app,
                location_id=None,
                key="clone-fallback-1",
                _disk_usage=lambda _p: SimpleNamespace(free=10 * 1024 * 1024),
            )
        self.assertEqual(res_copy["cloned"], 0)
        self.assertEqual(res_copy["copied"], 1)

    def test_undo_blocks_when_usage_sources_unreadable(self):
        plan_id, members, _ = self._seed_batch([
            {"asset_id": "uu1", "external": True, "tier": "特别好", "original": "UU1.JPG"},
            {"asset_id": "uu2", "external": True, "tier": "可能有用", "original": "UU2.JPG"},
        ])
        res = ab.archive_batch(
            plan_id=plan_id,
            batch_revision=2,
            members=members,
            app=self.app,
            location_id="ext-1",
            key="uu-key-1",
        )
        receipt_id = res["receiptId"]
        rcpt_data = json.loads(ab._receipt_path(self.app, receipt_id).read_text(encoding="utf-8"))
        local_copy = self.media_root / rcpt_data["local_files"][0]["relative_path"]
        saved_local = local_copy.read_bytes()
        saved_index = self.index_path.read_bytes()
        saved_arch = {
            item["relative_path"]: (self.ext_volume / item["relative_path"]).read_bytes()
            for item in rcpt_data["copied_files"]
        }

        def assert_untouched():
            self.assertEqual(self.index_path.read_bytes(), saved_index)
            self.assertEqual(local_copy.read_bytes(), saved_local)
            for rel, content in saved_arch.items():
                self.assertEqual((self.ext_volume / rel).read_bytes(), content)

        # 1. list_projects() unreadable -> 503 usage_unreadable
        class _BadListStore(_FakeStore):
            def list_projects(self):
                raise OSError("projects unreadable")

        bad_list_app = SimpleNamespace(store=_BadListStore(self.state_dir), asset_index_path=self.index_path)
        with self.assertRaises(ab.ArchiveBatchError) as ctx:
            ab.undo_archive_batch(receipt_id, app=bad_list_app, key="uu-1")
        self.assertEqual((ctx.exception.status, ctx.exception.code), (503, "usage_unreadable"))
        self.assertIn("没读到作品用了哪些素材，先没动", str(ctx.exception))
        assert_untouched()

        # 2. local_workspace_path() unreadable -> 503 usage_unreadable
        class _BadWorkspaceStore(_FakeStore):
            def local_workspace_path(self, project_id: str):
                raise RuntimeError("corrupt workspace pointer")

        bad_ws_app = SimpleNamespace(
            store=_BadWorkspaceStore(self.state_dir, projects=[{"id": "proj-bad", "title": "坏作品"}]),
            asset_index_path=self.index_path,
        )
        with self.assertRaises(ab.ArchiveBatchError) as ctx:
            ab.undo_archive_batch(receipt_id, app=bad_ws_app, key="uu-2")
        self.assertEqual((ctx.exception.status, ctx.exception.code), (503, "usage_unreadable"))
        self.assertIn("没读到作品用了哪些素材，先没动", str(ctx.exception))
        assert_untouched()

        # 3. Project document permission denied -> 503 usage_unreadable
        from unittest import mock

        ws_dir = self.tmp / "ws-denied"
        ws_dir.mkdir()
        edl_file = ws_dir / "06_edit_decision_list.json"
        write_json_atomic(edl_file, {"clips": []})
        perm_app = SimpleNamespace(
            store=_FakeStore(
                self.state_dir,
                projects=[{"id": "proj-perm", "title": "无权限作品"}],
                workspaces={"proj-perm": ws_dir},
            ),
            asset_index_path=self.index_path,
        )
        real_read_text = Path.read_text

        def deny_edl(self_path: Path, *args, **kwargs):
            if self_path == edl_file:
                raise PermissionError(13, "permission denied")
            return real_read_text(self_path, *args, **kwargs)

        with mock.patch.object(Path, "read_text", deny_edl):
            with self.assertRaises(ab.ArchiveBatchError) as ctx:
                ab.undo_archive_batch(receipt_id, app=perm_app, key="uu-3")
        self.assertEqual((ctx.exception.status, ctx.exception.code), (503, "usage_unreadable"))
        self.assertIn("没读到作品用了哪些素材，先没动", str(ctx.exception))
        assert_untouched()

    def test_assets_in_use_lists_multiple_projects_and_skips_unconnected(self):
        from unittest import mock
        from intake import project_usage
        from studio._project_paths import ProjectStoreError

        plan_id, members, _ = self._seed_batch([
            {"asset_id": "shared1", "external": True, "original": "SHARED.JPG"},
            {"asset_id": "byrel1", "external": True, "original": "REL.JPG"},
            {"asset_id": "free1", "external": True, "original": "FREE.JPG"},
        ])
        res = ab.archive_batch(
            plan_id=plan_id,
            batch_revision=2,
            members=members,
            app=self.app,
            target_root=self.ext_volume,
            key="usage-shared-1",
        )
        rcpt_data = json.loads(ab._receipt_path(self.app, res["receiptId"]).read_text(encoding="utf-8"))
        by_id = {item["asset_id"]: item for item in rcpt_data["copied_files"]}

        ws_a = self.tmp / "ws-a"
        ws_b = self.tmp / "ws-b"
        ws_a.mkdir()
        ws_b.mkdir()
        edl_a = ws_a / "06_edit_decision_list.json"
        man_b = ws_b / "project-manifest.json"
        write_json_atomic(edl_a, {"clips": [{"assetId": "shared1"}]})
        write_json_atomic(man_b, {"sources": [by_id["shared1"]["sha256"], by_id["byrel1"]["relative_path"]]})

        class _MixedStore(_FakeStore):
            def local_workspace_path(self, project_id: str):
                if project_id == "proj-unconnected":
                    raise ProjectStoreError("workspace_not_connected", "尚未连接本地素材目录")
                if project_id == "proj-missing-dir":
                    return self.state_dir / "does-not-exist"
                return super().local_workspace_path(project_id)

        mixed_app = SimpleNamespace(
            store=_MixedStore(
                self.state_dir,
                projects=[
                    {"id": "proj-a", "title": "作品甲"},
                    {"id": "proj-b", "title": "作品乙"},
                    {"id": "proj-unconnected", "title": "未连接作品"},
                    {"id": "proj-missing-dir", "title": "缺目录作品"},
                ],
                workspaces={"proj-a": ws_a, "proj-b": ws_b},
            ),
            asset_index_path=self.index_path,
        )

        doc_reads: dict[Path, int] = {}
        real_read_text = Path.read_text

        def count_doc_reads(self_path: Path, *args, **kwargs):
            if self_path in (edl_a, man_b):
                doc_reads[self_path] = doc_reads.get(self_path, 0) + 1
            return real_read_text(self_path, *args, **kwargs)

        with mock.patch.object(Path, "read_text", count_doc_reads):
            usage = project_usage.assets_in_use(mixed_app)

        self.assertEqual(usage["shared1"], ["作品甲", "作品乙"])
        self.assertEqual(usage["byrel1"], ["作品乙"])
        self.assertNotIn("free1", usage)
        self.assertEqual(doc_reads, {edl_a: 1, man_b: 1})


if __name__ == "__main__":
    unittest.main()

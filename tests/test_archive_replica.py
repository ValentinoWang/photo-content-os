"""Tests for scripts.intake.archive_replica (F05a)."""
from __future__ import annotations

import errno
import hashlib
import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from scripts.atomic_write import write_bytes_atomic, write_json_atomic
from scripts.intake import archive_batch, archive_replica, asset_library_index
from studio.desk.registry import Registry
from studio.settings.archive_location_config import (
    ArchiveLocationConfigStore,
    register_location,
)
from studio.settings.second_copy import count_second_copy


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _external_parent(fallback: Path) -> Path:
    shm = Path("/dev/shm")
    if shm.is_dir() and os.access(shm, os.W_OK | os.X_OK):
        d = Path(tempfile.mkdtemp(prefix="pdesk-ext-", dir=str(shm)))
        return d
    d = fallback / "ext-mount"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _build_env(
    root: Path,
    *,
    file_count: int = 6,
    local_free: int = 100 * 1024**3,
    ext_free: int = 100 * 1024**3,
    with_disk: bool = True,
    with_manifest: bool = True,
):
    state_dir = root / "state"
    settings_dir = state_dir / "settings"
    local_root = root / "local-media"
    ext_holder = _external_parent(root)
    ext_root = ext_holder / "disk"
    ext_moved = ext_holder / "disk-unplugged"
    for d in (settings_dir, local_root):
        d.mkdir(parents=True, exist_ok=True)
    if with_disk:
        ext_root.mkdir(parents=True, exist_ok=True)

    store = ArchiveLocationConfigStore(settings_dir)
    state = {
        "plugged": True,
        "ext_vol": "vol-ext-1",
        "local_free": local_free,
        "ext_free": ext_free,
    }

    def probe(p: Path):
        rp = p.resolve(strict=False)
        if rp == local_root.resolve(strict=False):
            return {"volumeId": "vol-local-1", "availableBytes": state["local_free"]}
        if rp == ext_root.resolve(strict=False):
            if not state["plugged"] or not ext_root.exists():
                return None
            return {"volumeId": state["ext_vol"], "availableBytes": state["ext_free"]}
        return None

    ext_loc_id = None
    if with_disk:
        reg = register_location(
            store,
            folder_ref="ext-ref",
            volume_id="vol-ext-1",
            label="素材二号盘",
            is_browser=True,
            volume_probe=probe,
            folder_resolver=lambda _a, _r: ext_root,
            local_root=local_root,
        )
        ext_loc_id = reg["location"]["id"]

    batch_rel = "素材归档/2026/20260515_海边"
    (local_root / batch_rel).mkdir(parents=True, exist_ok=True)
    manifest_bytes = json.dumps({"batch": "b1", "count": file_count}, ensure_ascii=False).encode("utf-8")
    if with_manifest:
        write_bytes_atomic(local_root / batch_rel / archive_batch.ARCHIVE_MANIFEST_FILENAME, manifest_bytes)

    idx = asset_library_index.empty_index()
    files: dict[str, dict] = {}
    for i in range(file_count):
        name = f"clip_{i + 1:02d}.mp4"
        content = (f"synthetic-media-payload-{i + 1:02d}-" * 64).encode("utf-8")
        digest = _sha256(content)
        rel = f"{batch_rel}/{name}"
        write_bytes_atomic(local_root / rel, content)
        aid = f"asset_clip_{i + 1:02d}"
        files[aid] = {"name": name, "rel": rel, "sha256": digest, "bytes": content, "size": len(content)}
        idx, _ = asset_library_index.upsert_asset(idx, {
            "asset_id": aid,
            "title": name,
            "category": "video",
            "public_status": "internal",
            "card_path": f"cards/{aid}.asset.md",
            "icloud_copy": None,
            "source_project": None,
            "source": "batch:b1",
            "batchId": "b1",
            "source_relative_path": rel,
            "source_sha256": digest,
            "source_size": len(content),
            "notes": "",
            "tags": [],
            "uses": [],
            "cuts": [],
            "locations": [{
                "path": rel,
                "locationId": "local",
                "kind": "original",
                "verified": True,
                "sha256": digest,
                "renamed": False,
            }],
        })

    index_path = state_dir / "asset-library" / asset_library_index.INDEX_NAME
    asset_library_index.save_index(index_path, idx)

    app = SimpleNamespace(
        store=SimpleNamespace(state_dir=state_dir),
        settings_dir=settings_dir,
        asset_index_path=index_path,
        media_root=local_root,
        archive_location_store=store,
        archive_roots={ext_loc_id: ext_root} if ext_loc_id else {},
        archive_volume_probe=probe,
        replica_poll_interval=0.4,
    )
    return {
        "app": app,
        "state_dir": state_dir,
        "settings_dir": settings_dir,
        "local_root": local_root,
        "ext_holder": ext_holder,
        "ext_root": ext_root,
        "ext_moved": ext_moved,
        "ext_loc_id": ext_loc_id,
        "probe_state": state,
        "files": files,
        "batch_rel": batch_rel,
        "manifest_bytes": manifest_bytes,
        "index_path": index_path,
    }


def _cleanup_ext(env: dict) -> None:
    holder: Path = env["ext_holder"]
    if str(holder).startswith("/dev/shm/"):
        shutil.rmtree(holder, ignore_errors=True)


def _create_archive_plan_fixture(root: Path, state_dir: Path, count: int = 4) -> dict:
    """Create a minimal real scan + plan for archive_batch.archive_batch()."""
    source_dir = root / "sd-card"
    source_dir.mkdir(parents=True, exist_ok=True)
    local_root = root / "local-media"
    local_root.mkdir(parents=True, exist_ok=True)

    scan_id = _sha256(b"scan-crash-test")
    plan_id = _sha256(b"plan-crash-test")
    scan_items = []
    plan_names = []
    members = []
    facts = {}
    story = {}
    fit = {}
    files_info = []
    for i in range(count):
        name = f"IMG_{i + 1:04d}.jpg"
        planned = f"20260515_海边_{i + 1:02d}.jpg"
        content = (f"jpeg-payload-{i + 1}-" * 512).encode("utf-8")
        p = source_dir / name
        write_bytes_atomic(p, content)
        digest = _sha256(content)
        aid = f"img_{i + 1:04d}"
        members.append(aid)
        files_info.append({"asset_id": aid, "sha256": digest, "size": len(content), "name": planned})
        scan_items.append({
            "assetId": aid,
            "media_id": aid,
            "filename": name,
            "relative_path": name,
            "absolute_path": str(p),
            "media_type": "image",
            "sha256": digest,
            "size": len(content),
            "captured_local": f"2026-05-15T09:0{i}:00",
        })
        plan_names.append({
            "assetId": aid,
            "original": name,
            "name": planned,
            "directory": "2026/20260515_海边",
            "directoryOnly": False,
            "date": "2026-05-15",
            "place": "海边",
            "scene": "风景",
            "sha256": digest,
            "tier": "普通",
            "tierReason": "",
            "tags": ["海边"],
            "note": "",
        })
        facts[aid] = f"海边照片{i + 1}"
        story[aid] = ""
        fit[aid] = ""

    scan_doc = {"manifest_version": 1, "items": scan_items}
    plan_doc = {
        "planId": plan_id,
        "scanId": scan_id,
        "revision": 1,
        "members": members,
        "names": plan_names,
        "place": "海边",
        "scene": "风景",
        "note": "崩溃恢复测试",
        "facts": facts,
        "story": story,
        "fit": fit,
    }
    return {
        "plan_id": plan_id,
        "scan_id": scan_id,
        "scan_doc": scan_doc,
        "plan_doc": plan_doc,
        "members": members,
        "files": files_info,
        "local_root": local_root,
        "source_dir": source_dir,
    }


class ArchiveReplicaTests(unittest.TestCase):
    def test_auto_copy_within_10s_matches_second_copy_and_sha256(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env = _build_env(root, file_count=6)
            try:
                app = env["app"]
                # Start unplugged, boot watcher, then plug disk in.
                env["probe_state"]["plugged"] = False
                t0 = time.monotonic()
                archive_replica.footage_boot(app)
                self.assertLess(time.monotonic() - t0, 1.0)
                # Calling twice (including dual import name) must not raise or start duplicate watchers.
                alt_mod = importlib.import_module("intake.archive_replica")
                alt_mod.footage_boot(app)

                before = archive_replica.missing_replicas(app)
                sc_before = count_second_copy(app)
                self.assertEqual(len(before["items"]), 6)
                self.assertEqual(len(before["items"]), sc_before["missingSecondCopyCount"])

                # Plug disk in and wait up to 10 seconds for auto copy to complete.
                plug_at = time.monotonic()
                env["probe_state"]["plugged"] = True
                deadline = plug_at + 10.0
                while time.monotonic() < deadline:
                    if len(archive_replica.missing_replicas(app)["items"]) == 0:
                        break
                    time.sleep(0.1)

                after = archive_replica.missing_replicas(app)
                sc_after = count_second_copy(app)
                self.assertEqual(len(after["items"]), 0)
                self.assertEqual(sc_after["missingSecondCopyCount"], 0)
                self.assertEqual(sc_after["hasSecondCopyCount"], 6)
                self.assertEqual(archive_replica.replica_status(app)["state"], "done")

                # Verify every file on disk matches index SHA-256 and sidecar manifest exists.
                idx = asset_library_index.load_index(env["index_path"])
                for aid, info in env["files"].items():
                    ext_file = env["ext_root"] / info["rel"]
                    self.assertTrue(ext_file.is_file())
                    self.assertEqual(_sha256(ext_file.read_bytes()), info["sha256"])
                    asset = asset_library_index.get_asset(idx, aid)
                    ext_locs = [
                        loc for loc in asset["versions"][-1]["locations"]
                        if loc.get("locationId") == env["ext_loc_id"]
                    ]
                    self.assertEqual(len(ext_locs), 1)
                    self.assertTrue(ext_locs[0]["verified"])
                    self.assertEqual(ext_locs[0]["sha256"], info["sha256"])
                    self.assertTrue(ext_locs[0].get("verifiedAt"))

                manifest_dst = env["ext_root"] / env["batch_rel"] / archive_batch.ARCHIVE_MANIFEST_FILENAME
                self.assertEqual(manifest_dst.read_bytes(), env["manifest_bytes"])
            finally:
                _cleanup_ext(env)

    def test_unplug_at_third_file_keeps_part_and_resumes_remaining_four(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env = _build_env(root, file_count=6)
            try:
                app = env["app"]
                ordered = sorted(env["files"].items())

                def unplug_on_third(asset_id: str, part_path: Path) -> None:
                    # Simulate physical unplug right after writing file #3's .part.
                    if asset_id == ordered[2][0]:
                        assert part_path.exists()
                        env["ext_root"].rename(env["ext_moved"])
                        env["probe_state"]["plugged"] = False

                res1 = archive_replica.sync_replicas(app, _after_write_hook=unplug_on_third)
                self.assertEqual(res1["state"], "waiting")
                self.assertEqual(res1["copied"], 2)
                self.assertEqual(res1["remaining"], 4)

                # First 2 exist on moved disk; #3 has .part left behind and NO final file.
                mtimes_first_two: dict[str, int] = {}
                for aid, info in ordered[:2]:
                    p = env["ext_moved"] / info["rel"]
                    self.assertTrue(p.is_file())
                    mtimes_first_two[aid] = p.stat().st_mtime_ns
                third_info = ordered[2][1]
                self.assertFalse((env["ext_moved"] / third_info["rel"]).exists())
                third_parts = list((env["ext_moved"] / env["batch_rel"]).glob(f"{third_info['name']}.part-*"))
                self.assertEqual(len(third_parts), 1)

                # PC can still archive another file while external disk is unplugged.
                extra_content = b"new-pc-only-file"
                extra_sha = _sha256(extra_content)
                extra_rel = f"{env['batch_rel']}/clip_07_pc.mp4"
                write_bytes_atomic(env["local_root"] / extra_rel, extra_content)
                idx = asset_library_index.load_index(env["index_path"])
                idx, _ = asset_library_index.upsert_asset(idx, {
                    "asset_id": "asset_clip_07",
                    "title": "clip_07_pc.mp4",
                    "category": "video",
                    "public_status": "internal",
                    "card_path": "cards/asset_clip_07.asset.md",
                    "icloud_copy": None,
                    "source_project": None,
                    "source": "batch:b1",
                    "source_relative_path": extra_rel,
                    "source_sha256": extra_sha,
                    "source_size": len(extra_content),
                    "notes": "",
                    "tags": [],
                    "uses": [],
                    "cuts": [],
                    "locations": [{
                        "path": extra_rel,
                        "locationId": "local",
                        "kind": "original",
                        "verified": True,
                        "sha256": extra_sha,
                    }],
                })
                asset_library_index.save_index(env["index_path"], idx)
                self.assertEqual(len(archive_replica.missing_replicas(app)["items"]), 5)

                # Replug the disk and finish only the remaining files (4 original + 1 new PC file).
                env["ext_moved"].rename(env["ext_root"])
                env["probe_state"]["plugged"] = True
                res2 = archive_replica.sync_replicas(app)
                self.assertEqual(res2["state"], "done")
                self.assertEqual(res2["copied"], 5)
                self.assertEqual(res2["remaining"], 0)

                # First 2 files were NOT rewritten (mtime_ns unchanged).
                for aid, info in ordered[:2]:
                    p = env["ext_root"] / info["rel"]
                    self.assertEqual(p.stat().st_mtime_ns, mtimes_first_two[aid])
                # .part file for #3 is gone and final file matches SHA-256.
                self.assertEqual(
                    list((env["ext_root"] / env["batch_rel"]).glob(f"{third_info['name']}.part-*")),
                    [],
                )
                self.assertEqual(_sha256((env["ext_root"] / third_info["rel"]).read_bytes()), third_info["sha256"])
            finally:
                _cleanup_ext(env)

    def test_target_conflict_does_not_overwrite_and_same_content_adopts(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env = _build_env(root, file_count=3)
            try:
                app = env["app"]
                ordered = sorted(env["files"].items())
                conflict_aid, conflict_info = ordered[0]
                adopt_aid, adopt_info = ordered[1]

                # Put different content at file #1.
                conflict_path = env["ext_root"] / conflict_info["rel"]
                conflict_path.parent.mkdir(parents=True, exist_ok=True)
                conflict_bytes = b"USER-PRECIOUS-DIFFERENT-FILE"
                write_bytes_atomic(conflict_path, conflict_bytes)

                # Put identical content at file #2.
                adopt_path = env["ext_root"] / adopt_info["rel"]
                write_bytes_atomic(adopt_path, adopt_info["bytes"])
                adopt_mtime = adopt_path.stat().st_mtime_ns

                res = archive_replica.sync_replicas(app)
                self.assertEqual(res["state"], "failed")
                self.assertEqual(res["copied"], 2)  # adopted #2 + copied #3
                self.assertEqual(res["remaining"], 1)
                self.assertEqual(len(res["failed"]), 1)
                self.assertEqual(res["failed"][0]["assetId"], conflict_aid)
                self.assertEqual(res["failed"][0]["code"], "target_conflict")
                # Conflicting file MUST NOT be overwritten.
                self.assertEqual(conflict_path.read_bytes(), conflict_bytes)
                # Adopted file MUST NOT be rewritten.
                self.assertEqual(adopt_path.stat().st_mtime_ns, adopt_mtime)
            finally:
                _cleanup_ext(env)

    def test_swapped_volume_writes_zero_bytes_and_returns_409(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env = _build_env(root, file_count=3)
            try:
                app = env["app"]
                env["probe_state"]["ext_vol"] = "vol-different-disk"

                with self.assertRaises(archive_replica.ReplicaError) as ctx:
                    archive_replica.sync_replicas(app)
                self.assertEqual(ctx.exception.status, 409)
                self.assertEqual(ctx.exception.code, "volume_changed")
                # Not a single file or subdirectory created.
                self.assertEqual(list(env["ext_root"].rglob("*")), [])
                self.assertEqual(len(archive_replica.missing_replicas(app)["items"]), 3)

                # Handler also reports 409 volume_changed.
                reg = Registry()
                for spec, handler in archive_replica.footage_bindings():
                    st, _ = reg.register("footage", spec, handler)
                    self.assertEqual(st, 200)
                status, body = reg.dispatch(SimpleNamespace(app=app), "footage.replica.start", {})
                self.assertEqual(status, 409)
                self.assertEqual(body["error"]["code"], "volume_changed")
            finally:
                _cleanup_ext(env)

    def test_corrupt_byte_before_readback_not_counted(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env = _build_env(root, file_count=2)
            try:
                app = env["app"]
                ordered = sorted(env["files"].items())
                bad_aid, bad_info = ordered[0]

                def flip_one_byte(asset_id: str, part_path: Path) -> None:
                    if asset_id == bad_aid:
                        data = bytearray(part_path.read_bytes())
                        data[0] ^= 0xFF
                        write_bytes_atomic(part_path, bytes(data))

                res = archive_replica.sync_replicas(app, _after_write_hook=flip_one_byte)
                self.assertEqual(res["state"], "failed")
                self.assertEqual(res["copied"], 1)
                self.assertEqual(res["remaining"], 1)
                self.assertEqual(res["failed"][0]["assetId"], bad_aid)
                self.assertEqual(res["failed"][0]["code"], "checksum_mismatch")
                self.assertFalse((env["ext_root"] / bad_info["rel"]).exists())

                idx = asset_library_index.load_index(env["index_path"])
                bad_asset = asset_library_index.get_asset(idx, bad_aid)
                self.assertEqual(
                    [l for l in bad_asset["versions"][-1]["locations"] if l.get("locationId") == env["ext_loc_id"]],
                    [],
                )
            finally:
                _cleanup_ext(env)

    def test_crash_mid_archive_resumed_by_footage_boot(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state_dir = root / "state"
            fixture = _create_archive_plan_fixture(root, state_dir, count=4)
            # Also ensure LOCAL_MEDIA_ROOT fallback stays inside temp dir in both parent and child.
            old_env = os.environ.get("LOCAL_MEDIA_ROOT")
            os.environ["LOCAL_MEDIA_ROOT"] = str(fixture["local_root"])
            try:
                fixture_json = root / "fixture.json"
                write_json_atomic(fixture_json, {
                    "scan_doc": fixture["scan_doc"],
                    "plan_doc": fixture["plan_doc"],
                })

                child_code = f"""
import json, os, sys
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, {str(Path.cwd())!r})
from scripts.intake import archive_batch

state_dir = Path({str(state_dir)!r})
local_root = Path({str(fixture['local_root'])!r})
fx = json.loads(Path({str(fixture_json)!r}).read_text(encoding="utf-8"))
app = SimpleNamespace(
    store=SimpleNamespace(state_dir=state_dir),
    asset_index_path=state_dir / "asset-library" / "index.json",
    media_root=local_root,
    scan_loader=lambda sid: fx["scan_doc"] if sid == {fixture['scan_id']!r} else None,
    plan_loader=lambda pid: fx["plan_doc"] if pid == {fixture['plan_id']!r} else None,
)
seen = {{"n": 0}}
def crash_after_two(_aid, _part):
    seen["n"] += 1
    if seen["n"] == 2:
        os._exit(9)

archive_batch.archive_batch(
    plan_id={fixture['plan_id']!r},
    batch_revision=1,
    members={fixture['members']!r},
    app=app,
    key="crash-key-1",
    rename=True,
    local_root=local_root,
    _copy_hook=crash_after_two,
    _thumb_generator=lambda *a, **k: False,
)
"""
                proc = subprocess.run([sys.executable, "-c", child_code], capture_output=True, text=True)
                self.assertEqual(proc.returncode, 9, msg=proc.stderr)

                journals_dir = state_dir / "archive-batches" / "journals"
                journals = list(journals_dir.glob("*.json"))
                self.assertEqual(len(journals), 1)
                j_before = json.loads(journals[0].read_text(encoding="utf-8"))
                self.assertNotIn(j_before.get("state"), {"published", "undone", "done"})

                app = SimpleNamespace(
                    store=SimpleNamespace(state_dir=state_dir),
                    settings_dir=state_dir / "settings",
                    asset_index_path=state_dir / "asset-library" / "index.json",
                    media_root=fixture["local_root"],
                    archive_location_store=ArchiveLocationConfigStore(state_dir / "settings"),
                    scan_loader=lambda sid: fixture["scan_doc"] if sid == fixture["scan_id"] else None,
                    plan_loader=lambda pid: fixture["plan_doc"] if pid == fixture["plan_id"] else None,
                    replica_poll_interval=0.3,
                )
                t0 = time.monotonic()
                archive_replica.footage_boot(app)
                self.assertLess(time.monotonic() - t0, 1.0)

                deadline = time.monotonic() + 10.0
                j_after = j_before
                while time.monotonic() < deadline:
                    j_after = json.loads(journals[0].read_text(encoding="utf-8"))
                    if j_after.get("state") == "published":
                        break
                    time.sleep(0.1)

                self.assertEqual(j_after.get("state"), "published")
                published = fixture["local_root"] / j_after["published_rel"]
                media_files = sorted(
                    p for p in published.iterdir()
                    if p.is_file() and p.suffix.lower() == ".jpg"
                )
                self.assertEqual(len(media_files), 4)
                expected_shas = sorted(f["sha256"] for f in fixture["files"])
                actual_shas = sorted(_sha256(p.read_bytes()) for p in media_files)
                self.assertEqual(actual_shas, expected_shas)
            finally:
                if old_env is None:
                    os.environ.pop("LOCAL_MEDIA_ROOT", None)
                else:
                    os.environ["LOCAL_MEDIA_ROOT"] = old_env

    def test_two_processes_simultaneously_write_each_file_once(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env = _build_env(root, file_count=4)
            try:
                writes_log = root / "writes.log"
                barrier_dir = root / "barrier"
                barrier_dir.mkdir()
                worker_code = f"""
import fcntl, os, sys, time
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, {str(Path.cwd())!r})
from scripts.intake import archive_replica
from studio.settings.archive_location_config import ArchiveLocationConfigStore

state_dir = Path({str(env['state_dir'])!r})
settings_dir = Path({str(env['settings_dir'])!r})
local_root = Path({str(env['local_root'])!r})
ext_root = Path({str(env['ext_root'])!r})
ext_loc_id = {env['ext_loc_id']!r}
log_path = Path({str(writes_log)!r})
barrier = Path({str(barrier_dir)!r})
pid = os.getpid()

def probe(p):
    rp = p.resolve(strict=False)
    if rp == local_root.resolve(strict=False):
        return {{"volumeId": "vol-local-1", "availableBytes": 100 * 1024**3}}
    if rp == ext_root.resolve(strict=False):
        return {{"volumeId": "vol-ext-1", "availableBytes": 100 * 1024**3}}
    return None

app = SimpleNamespace(
    store=SimpleNamespace(state_dir=state_dir),
    settings_dir=settings_dir,
    asset_index_path=state_dir / "asset-library" / "index.json",
    media_root=local_root,
    archive_location_store=ArchiveLocationConfigStore(settings_dir),
    archive_roots={{ext_loc_id: ext_root}},
    archive_volume_probe=probe,
)

(barrier / str(pid)).write_text("ready", encoding="utf-8")
while len(list(barrier.iterdir())) < 2:
    time.sleep(0.01)

def record_write(aid, _part):
    with log_path.open("a", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        fh.write(f"{{pid}}:{{aid}}\\n")
        fh.flush()
    time.sleep(0.05)

res = archive_replica.sync_replicas(app, _after_write_hook=record_write)
assert res["state"] in {{"done", "copying"}}, res
"""
                p1 = subprocess.Popen([sys.executable, "-c", worker_code], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                p2 = subprocess.Popen([sys.executable, "-c", worker_code], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                out1, err1 = p1.communicate(timeout=30)
                out2, err2 = p2.communicate(timeout=30)
                self.assertEqual(p1.returncode, 0, msg=f"p1: {out1}\n{err1}")
                self.assertEqual(p2.returncode, 0, msg=f"p2: {out2}\n{err2}")

                lines = [l.strip() for l in writes_log.read_text(encoding="utf-8").splitlines() if l.strip()]
                counts: dict[str, int] = {}
                for line in lines:
                    _pid, aid = line.split(":", 1)
                    counts[aid] = counts.get(aid, 0) + 1
                self.assertEqual(counts, {aid: 1 for aid in env["files"]})
                self.assertEqual(len(archive_replica.missing_replicas(env["app"])["items"]), 0)
            finally:
                _cleanup_ext(env)

    def test_unreadable_state_and_index_never_report_done(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env = _build_env(root, file_count=2)
            try:
                app = env["app"]
                # Corrupt state.json
                state_path = env["state_dir"] / "archive-replicas" / "state.json"
                state_path.parent.mkdir(parents=True, exist_ok=True)
                state_path.write_text("{corrupt", encoding="utf-8")
                with self.assertRaises(archive_replica.ReplicaError) as ctx:
                    archive_replica.replica_status(app)
                self.assertEqual(ctx.exception.status, 503)
                self.assertEqual(ctx.exception.code, "replica_unreadable")

                state_path.unlink()
                # Corrupt ledger
                ledger_path = env["state_dir"] / "archive-replicas" / f"{env['ext_loc_id']}.json"
                ledger_path.write_text("{corrupt", encoding="utf-8")
                with self.assertRaises(archive_replica.ReplicaError) as ctx2:
                    archive_replica.sync_replicas(app)
                self.assertEqual(ctx2.exception.status, 503)
                self.assertEqual(ctx2.exception.code, "replica_unreadable")

                ledger_path.unlink()
                # Corrupt index.json
                env["index_path"].write_text("{bad-json", encoding="utf-8")
                with self.assertRaises(archive_replica.ReplicaError) as ctx3:
                    archive_replica.missing_replicas(app)
                self.assertEqual(ctx3.exception.status, 503)
                self.assertEqual(ctx3.exception.code, "replica_unreadable")
            finally:
                _cleanup_ext(env)

    def test_pick_archive_target_no_space_and_controls(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env = _build_env(root, file_count=2, local_free=100, ext_free=5000)
            try:
                app = env["app"]
                # Local fits
                self.assertEqual(archive_replica.pick_archive_target(app, 50)["locationId"], None)
                self.assertEqual(archive_replica.pick_archive_target(app, 50)["shortBytes"], 0)
                # Local full, external fits
                pick = archive_replica.pick_archive_target(app, 2000)
                self.assertEqual(pick["locationId"], env["ext_loc_id"])
                self.assertEqual(pick["shortBytes"], 0)
                # Both full -> minimum shortfall
                pick_short = archive_replica.pick_archive_target(app, 9000)
                self.assertIsNone(pick_short["locationId"])
                self.assertEqual(pick_short["shortBytes"], 4000)

                # sync_replicas reports no_space honestly
                env["probe_state"]["ext_free"] = 10
                res = archive_replica.sync_replicas(app)
                self.assertEqual(res["state"], "no_space")
                self.assertGreater(res["shortBytes"], 0)
                self.assertEqual(archive_replica.replica_status(app)["state"], "no_space")

                # footage.replica.start reports 507 no_space
                reg = Registry()
                for spec, handler in archive_replica.footage_bindings():
                    st, _ = reg.register("footage", spec, handler)
                    self.assertEqual(st, 200)
                self.assertTrue(reg.specification("footage.replica.show")["readOnly"])
                code, body = reg.dispatch(SimpleNamespace(app=app), "footage.replica.start", {})
                self.assertEqual(code, 507)
                self.assertEqual(body["error"]["code"], "no_space")

                # stop_replicas pauses cleanly
                stopped = archive_replica.stop_replicas(app)
                self.assertEqual(stopped["state"], "paused")
                env["probe_state"]["ext_free"] = 100 * 1024**3
                paused_res = archive_replica.sync_replicas(app)
                self.assertEqual(paused_res["state"], "paused")
                self.assertEqual(paused_res["copied"], 0)

                archive_replica.start_replicas(app, retry_failed=True)
                done_res = archive_replica.sync_replicas(app)
                self.assertEqual(done_res["state"], "done")
            finally:
                _cleanup_ext(env)

    def test_pending_rename_and_undone_batch_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env = _build_env(root, file_count=2)
            try:
                app = env["app"]
                self.assertEqual(archive_replica.sync_replicas(app)["state"], "done")
                ordered = sorted(env["files"].items())
                aid1, info1 = ordered[0]
                aid2, info2 = ordered[1]

                # Simulate F07 rename leaving pendingPath on external location #1.
                new_rel = f"{env['batch_rel']}/renamed_01.mp4"
                idx = asset_library_index.load_index(env["index_path"])
                a1 = asset_library_index.get_asset(idx, aid1)
                locs = []
                for loc in a1["versions"][-1]["locations"]:
                    item = dict(loc)
                    if item.get("locationId") == env["ext_loc_id"]:
                        item["pendingPath"] = new_rel
                    locs.append(item)
                idx, _ = asset_library_index.upsert_asset(idx, {**a1, "locations": locs})
                asset_library_index.save_index(env["index_path"], idx)

                archive_replica.sync_replicas(app)
                self.assertFalse((env["ext_root"] / info1["rel"]).exists())
                self.assertTrue((env["ext_root"] / new_rel).is_file())
                self.assertEqual(_sha256((env["ext_root"] / new_rel).read_bytes()), info1["sha256"])
                idx_after = asset_library_index.load_index(env["index_path"])
                ext_loc = [
                    l for l in asset_library_index.get_asset(idx_after, aid1)["versions"][-1]["locations"]
                    if l.get("locationId") == env["ext_loc_id"]
                ][0]
                self.assertEqual(ext_loc["path"], new_rel)
                self.assertNotIn("pendingPath", ext_loc)

                # Modify file #2 on external disk so undo cleanup MUST NOT delete it.
                write_bytes_atomic(env["ext_root"] / info2["rel"], b"modified-by-human")
                # Also drop an unrelated non-ledger file.
                stranger = env["ext_root"] / env["batch_rel"] / "stranger.mp4"
                write_bytes_atomic(stranger, b"do-not-touch")

                # Mark batch b1 as undone.
                undos_dir = env["state_dir"] / "archive-batches" / "undos"
                undos_dir.mkdir(parents=True, exist_ok=True)
                write_json_atomic(undos_dir / "rcpt-b1.json", {
                    "receipt_id": "rcpt-b1",
                    "batch_id": "b1",
                    "phase": "undone",
                })

                archive_replica.sync_replicas(app)
                # File #1 (in ledger, unchanged SHA-256) was deleted!
                self.assertFalse((env["ext_root"] / new_rel).exists())
                # File #2 (modified on disk) was kept!
                self.assertEqual((env["ext_root"] / info2["rel"]).read_bytes(), b"modified-by-human")
                # Non-ledger file was kept!
                self.assertEqual(stranger.read_bytes(), b"do-not-touch")
            finally:
                _cleanup_ext(env)

    def test_concurrent_ingest_and_watcher_do_not_collide(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state_dir = root / "state"
            fixture = _create_archive_plan_fixture(root, state_dir, count=6)
            store = ArchiveLocationConfigStore(state_dir / "settings")
            app = SimpleNamespace(
                store=SimpleNamespace(state_dir=state_dir),
                settings_dir=state_dir / "settings",
                asset_index_path=state_dir / "asset-library" / "index.json",
                media_root=fixture["local_root"],
                archive_location_store=store,
                scan_loader=lambda sid: fixture["scan_doc"] if sid == fixture["scan_id"] else None,
                plan_loader=lambda pid: fixture["plan_doc"] if pid == fixture["plan_id"] else None,
                replica_poll_interval=0.1,
            )
            old_env = os.environ.get("LOCAL_MEDIA_ROOT")
            os.environ["LOCAL_MEDIA_ROOT"] = str(fixture["local_root"])
            result_box: dict = {}
            in_copy = threading.Event()
            busy_errors: list[str] = []

            def slow_copy(_aid: str, _part: Path) -> None:
                in_copy.set()
                time.sleep(0.12)

            def run_ingest() -> None:
                try:
                    result_box["res"] = archive_batch.archive_batch(
                        plan_id=fixture["plan_id"],
                        batch_revision=1,
                        members=fixture["members"],
                        app=app,
                        key="concurrent-ingest-key",
                        rename=True,
                        local_root=fixture["local_root"],
                        _copy_hook=slow_copy,
                        _thumb_generator=lambda *a, **k: False,
                    )
                except BaseException as exc:
                    result_box["err"] = exc

            try:
                t = threading.Thread(target=run_ingest, daemon=True)
                t.start()
                self.assertTrue(in_copy.wait(timeout=5.0))
                # Start watcher while ingest is actively writing into staging_dir.
                archive_replica.footage_boot(app)

                # Direct resume_archive while ingest holds the batch lock must fail with 409 batch_busy.
                journals = list((state_dir / "archive-batches" / "journals").glob("*.json"))
                self.assertEqual(len(journals), 1)
                batch_id = journals[0].stem
                with self.assertRaises(archive_batch.ArchiveBatchError) as ctx:
                    archive_batch.resume_archive(batch_id, app=app, local_root=fixture["local_root"])
                self.assertEqual(ctx.exception.status, 409)
                self.assertEqual(ctx.exception.code, "batch_busy")
                self.assertIn("这一批正在入库", ctx.exception.message)
                busy_errors.append(ctx.exception.code)

                t.join(timeout=15.0)
                self.assertFalse(t.is_alive())
                self.assertNotIn("err", result_box, msg=repr(result_box.get("err")))
                res = result_box["res"]
                self.assertEqual(res["state"], "published")
                self.assertEqual(len(busy_errors), 1)

                published = fixture["local_root"] / res["publishedDir"]
                media_files = sorted(p for p in published.iterdir() if p.is_file() and p.suffix.lower() == ".jpg")
                self.assertEqual(len(media_files), 6)
                self.assertEqual(
                    sorted(_sha256(p.read_bytes()) for p in media_files),
                    sorted(f["sha256"] for f in fixture["files"]),
                )
                # No leftover .staging-* directory.
                staging_dirs = list((fixture["local_root"] / "素材归档").rglob(".staging-*"))
                self.assertEqual(staging_dirs, [])
                # Every asset in the index has exactly 1 local archive location.
                idx = asset_library_index.load_index(app.asset_index_path)
                self.assertEqual(len(idx["assets"]), 6)
                for asset in idx["assets"]:
                    locs = [l for l in asset["versions"][-1]["locations"] if l.get("locationId") == "local"]
                    self.assertEqual(len(locs), 1)
            finally:
                if old_env is None:
                    os.environ.pop("LOCAL_MEDIA_ROOT", None)
                else:
                    os.environ["LOCAL_MEDIA_ROOT"] = old_env

    def test_concurrent_undo_and_watcher_do_not_collide(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state_dir = root / "state"
            fixture = _create_archive_plan_fixture(root, state_dir, count=4)
            store = ArchiveLocationConfigStore(state_dir / "settings")
            app = SimpleNamespace(
                store=SimpleNamespace(state_dir=state_dir),
                settings_dir=state_dir / "settings",
                asset_index_path=state_dir / "asset-library" / "index.json",
                media_root=fixture["local_root"],
                archive_location_store=store,
                scan_loader=lambda sid: fixture["scan_doc"] if sid == fixture["scan_id"] else None,
                plan_loader=lambda pid: fixture["plan_doc"] if pid == fixture["plan_id"] else None,
                replica_poll_interval=0.1,
            )
            old_env = os.environ.get("LOCAL_MEDIA_ROOT")
            os.environ["LOCAL_MEDIA_ROOT"] = str(fixture["local_root"])
            try:
                arch = archive_batch.archive_batch(
                    plan_id=fixture["plan_id"],
                    batch_revision=1,
                    members=fixture["members"],
                    app=app,
                    key="undo-race-arch",
                    rename=True,
                    local_root=fixture["local_root"],
                    _thumb_generator=lambda *a, **k: False,
                )
                self.assertEqual(arch["state"], "published")
                in_undo = threading.Event()
                undo_box: dict = {}

                def slow_verify(_kind: str, _path: Path) -> None:
                    in_undo.set()
                    time.sleep(0.1)

                def run_undo() -> None:
                    try:
                        undo_box["res"] = archive_batch.undo_archive_batch(
                            arch["receiptId"],
                            app=app,
                            key="undo-race-key",
                            _verify_hook=slow_verify,
                        )
                    except BaseException as exc:
                        undo_box["err"] = exc

                t = threading.Thread(target=run_undo, daemon=True)
                t.start()
                self.assertTrue(in_undo.wait(timeout=5.0))
                archive_replica.footage_boot(app)

                with self.assertRaises(archive_batch.ArchiveBatchError) as ctx:
                    archive_batch.resume_archive(arch["batchId"], app=app, local_root=fixture["local_root"])
                self.assertEqual(ctx.exception.status, 409)
                self.assertEqual(ctx.exception.code, "batch_busy")

                t.join(timeout=15.0)
                self.assertFalse(t.is_alive())
                self.assertNotIn("err", undo_box, msg=repr(undo_box.get("err")))
                self.assertEqual(undo_box["res"]["state"], "undone")
                self.assertFalse((fixture["local_root"] / arch["publishedDir"]).exists())
                idx = asset_library_index.load_index(app.asset_index_path)
                self.assertEqual(idx["assets"], [])
            finally:
                if old_env is None:
                    os.environ.pop("LOCAL_MEDIA_ROOT", None)
                else:
                    os.environ["LOCAL_MEDIA_ROOT"] = old_env

    def test_failed_resume_is_not_retried_until_journal_or_disk_changes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state_dir = root / "state"
            journals_dir = state_dir / "archive-batches" / "journals"
            journals_dir.mkdir(parents=True, exist_ok=True)
            j_path = journals_dir / "batch-stuck01.json"
            write_json_atomic(j_path, {"batch_id": "batch-stuck01", "state": "interrupted"})
            app = SimpleNamespace(store=SimpleNamespace(state_dir=state_dir), media_root=root / "media")
            failed_resumes: dict = {}
            sig_a = (True, "v-local", (("ext1", False, False, "v-ext"),))
            sig_b = (True, "v-local", (("ext1", True, False, "v-ext"),))

            with mock.patch.object(
                archive_batch,
                "resume_archive",
                side_effect=archive_batch.ArchiveBatchError(503, "target_unreadable", "失败"),
            ) as mocked:
                archive_replica._resume_unfinished_batches(app, failed_resumes=failed_resumes, disk_sig=sig_a)
                archive_replica._resume_unfinished_batches(app, failed_resumes=failed_resumes, disk_sig=sig_a)
                archive_replica._resume_unfinished_batches(app, failed_resumes=failed_resumes, disk_sig=sig_a)
                self.assertEqual(mocked.call_count, 1)

                # Changing journal mtime triggers exactly one retry.
                st = j_path.stat()
                os.utime(j_path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
                archive_replica._resume_unfinished_batches(app, failed_resumes=failed_resumes, disk_sig=sig_a)
                archive_replica._resume_unfinished_batches(app, failed_resumes=failed_resumes, disk_sig=sig_a)
                self.assertEqual(mocked.call_count, 2)

                # Changing disk signature triggers exactly one retry.
                archive_replica._resume_unfinished_batches(app, failed_resumes=failed_resumes, disk_sig=sig_b)
                archive_replica._resume_unfinished_batches(app, failed_resumes=failed_resumes, disk_sig=sig_b)
                self.assertEqual(mocked.call_count, 3)

    def test_idle_watcher_20_rounds_no_writes_and_at_most_one_index_read(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env = _build_env(root, file_count=2)
            try:
                app = env["app"]
                app.replica_poll_interval = 0.01
                self.assertEqual(archive_replica.sync_replicas(app)["state"], "done")

                # Drop one already-undone record for an unrelated batch and reconcile it once.
                undos_dir = env["state_dir"] / "archive-batches" / "undos"
                undos_dir.mkdir(parents=True, exist_ok=True)
                write_json_atomic(undos_dir / "rcpt-done.json", {
                    "receipt_id": "rcpt-done",
                    "batch_id": "batch-already-gone",
                    "phase": "undone",
                })
                archive_replica.sync_replicas(app)

                state_path = env["state_dir"] / "archive-replicas" / "state.json"
                ledger_path = env["state_dir"] / "archive-replicas" / f"{env['ext_loc_id']}.json"
                state_mtime = state_path.stat().st_mtime_ns
                ledger_mtime = ledger_path.stat().st_mtime_ns
                # Confirm undo record was persisted in processedUndos.
                ledger_data = json.loads(ledger_path.read_text(encoding="utf-8"))
                self.assertIn("rcpt-done.json", ledger_data.get("processedUndos", {}))

                ticks = {"n": 0}
                orig_load_locations = archive_replica._load_locations
                orig_load_index = archive_replica._load_index
                index_reads = {"n": 0}

                def counting_locations(a):
                    ticks["n"] += 1
                    return orig_load_locations(a)

                def counting_index(a):
                    index_reads["n"] += 1
                    return orig_load_index(a)

                # Run 20 rounds cleanly by returning a fake state_dir whose exists() turns False after 20 ticks.
                class _CountdownPath:
                    def __init__(self, real: Path):
                        self._real = real

                    def exists(self) -> bool:
                        return ticks["n"] < 20 and self._real.exists()

                    @property
                    def name(self) -> str:
                        return self._real.name

                with (
                    mock.patch.object(archive_replica, "_load_locations", side_effect=counting_locations),
                    mock.patch.object(archive_replica, "_load_index", side_effect=counting_index),
                ):
                    fake_fd = archive_replica._try_acquire_flock(env["state_dir"] / "archive-replicas" / ".watcher.lock")
                    assert fake_fd is not None
                    archive_replica._watcher_loop(app, fake_fd, _CountdownPath(env["state_dir"]))

                self.assertEqual(ticks["n"], 20)
                self.assertLessEqual(index_reads["n"], 1)
                self.assertEqual(state_path.stat().st_mtime_ns, state_mtime)
                self.assertEqual(ledger_path.stat().st_mtime_ns, ledger_mtime)
            finally:
                _cleanup_ext(env)

    def test_disable_file_cache_helper_is_called_and_degrades_gracefully(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env = _build_env(root, file_count=1)
            try:
                calls: list[bool] = []
                orig_helper = archive_replica._disable_file_cache

                def spy(fd: int, *, flush_write: bool = False) -> None:
                    calls.append(flush_write)
                    orig_helper(fd, flush_write=flush_write)

                with mock.patch.object(archive_replica, "_disable_file_cache", side_effect=spy):
                    res = archive_replica.sync_replicas(env["app"])
                self.assertEqual(res["state"], "done")
                # Must be called for write (flush_write=False & True) and readback (flush_write=False).
                self.assertIn(True, calls)
                self.assertGreaterEqual(calls.count(False), 2)

                # Degrades gracefully when OS/FS rejects cache-bypass ioctl/fadvise.
                target = root / "probe.bin"
                write_bytes_atomic(target, b"abc")
                with target.open("rb") as fh:
                    with (
                        mock.patch.object(archive_replica.fcntl, "fcntl", side_effect=OSError(errno.EINVAL, "unsupported")),
                        mock.patch.object(archive_replica.os, "posix_fadvise", side_effect=OSError(errno.EINVAL, "unsupported"), create=True),
                    ):
                        archive_replica._disable_file_cache(fh.fileno(), flush_write=True)
            finally:
                _cleanup_ext(env)


    def test_pick_archive_target_corrupt_locations_fallback(self) -> None:
        """F44 #7: corrupt external-disk registry falls back to local free space instead of blocking."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env = _build_env(root, file_count=1, local_free=1000, ext_free=5000)
            try:
                app = env["app"]
                with (
                    mock.patch.object(
                        archive_replica,
                        "_load_locations",
                        side_effect=archive_replica.ReplicaError(503, "replica_unreadable", "外接盘位置读不到，第二份先没动。"),
                    ),
                    self.assertLogs("scripts.intake.archive_replica", level="WARNING") as logs,
                ):
                    pick = archive_replica.pick_archive_target(app, 200)
                self.assertEqual(pick, {"locationId": None, "label": "这台电脑", "shortBytes": 0})
                self.assertTrue(any("外接盘位置读不到" in msg for msg in logs.output))

                # When local cannot fit either, fail 503 with the combined message.
                app.disk_usage = lambda _p: (1000, 950, 50)
                with mock.patch.object(
                    archive_replica,
                    "_load_locations",
                    side_effect=archive_replica.ReplicaError(503, "replica_unreadable", "外接盘位置读不到，第二份先没动。"),
                ):
                    with self.assertRaises(archive_replica.ReplicaError) as ctx:
                        archive_replica.pick_archive_target(app, 200)
                self.assertEqual(ctx.exception.status, 503)
                self.assertEqual(ctx.exception.code, "replica_unreadable")
                self.assertEqual(ctx.exception.message, "外接盘的位置读不到，这台电脑也放不下了")
            finally:
                _cleanup_ext(env)

    def test_watcher_tick_sig_includes_renames_skips_locked_and_hides_paths(self) -> None:
        """F20c #2: _tick_signature tracks archive-renames; locked rename does not block backup; failure logs omit paths."""
        import fcntl
        from scripts.media_ops import archive_rename

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env = _build_env(root, file_count=1)
            try:
                app = env["app"]
                app.replica_poll_interval = 0.05
                sig_before = archive_replica._tick_signature(app, archive_replica._load_locations(app))
                rdir = env["state_dir"] / "archive-renames"
                rdir.mkdir(parents=True, exist_ok=True)
                jpath = rdir / "rn-tick01.json"
                write_json_atomic(jpath, {"renameId": "rn-tick01", "phase": "planned", "state": "planned", "entries": []})
                sig_after = archive_replica._tick_signature(app, archive_replica._load_locations(app))
                self.assertNotEqual(sig_before, sig_after)

                # When rename lock is held, resume_unfinished_journals returns True immediately and does not block.
                lock_path = rdir / archive_rename._OP_LOCK_NAME
                fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX)
                    t0 = time.monotonic()
                    busy = archive_rename.resume_unfinished_journals(app)
                    elapsed = time.monotonic() - t0
                    self.assertTrue(busy)
                    self.assertLess(elapsed, 0.5)
                finally:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                    os.close(fd)

                # Failure log must not leak local filesystem paths.
                secret_path = f"{root}/secret-local-folder/file.jpg"
                with (
                    mock.patch.object(
                        archive_rename,
                        "_resume_journal",
                        side_effect=OSError(errno.EIO, f"failed reading {secret_path}"),
                    ),
                    self.assertLogs("scripts.media_ops.archive_rename", level="WARNING") as logs,
                ):
                    archive_rename.resume_unfinished_journals(app)
                joined = "\n".join(logs.output)
                self.assertNotIn(str(root), joined)
                self.assertNotIn("secret-local-folder", joined)
            finally:
                _cleanup_ext(env)

    def test_f20d_manifest_merge_uses_real_disk_files_and_skips_when_unreadable(self) -> None:
        """F20d #4: rename on computer -> sync replica -> remove local copy -> rename again on disk
        -> sync another photo in same folder must keep disk's newer name in ext archive_manifest.json;
        both-exist or neither-exist prefers computer; unreadable disk leaves manifest untouched.
        """
        from scripts.media_ops import archive_rename

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env = _build_env(root, file_count=1, with_manifest=False)
            try:
                app = env["app"]
                local_root: Path = env["local_root"]
                ext_root: Path = env["ext_root"]
                ext_loc_id: str = env["ext_loc_id"]
                batch_rel: str = env["batch_rel"]
                local_dir = local_root / batch_rel
                ext_dir = ext_root / batch_rel
                local_mf_path = local_dir / archive_batch.ARCHIVE_MANIFEST_FILENAME
                ext_mf_path = ext_dir / archive_batch.ARCHIVE_MANIFEST_FILENAME

                app.resolve_archive_location = lambda lid: ext_root if lid == ext_loc_id and ext_root.is_dir() else None
                aid1 = next(iter(env["files"].keys()))
                old_name1 = env["files"][aid1]["name"]
                sha1 = env["files"][aid1]["sha256"]
                write_json_atomic(
                    local_mf_path,
                    {"schema_version": 1, "files": [{"asset_id": aid1, "path": old_name1, "renamed": False}]},
                    random_temp=True, cleanup="error",
                )

                # Step 1: Real rename #1 on computer.
                plan1 = archive_rename.plan_names(app, [{"assetId": aid1, "what": "初名"}], mode="names")
                name2 = plan1["groups"][0]["members"][0]["to"]
                res1 = archive_rename.apply_names(app, plan1["planId"], key="k-f20d-mf-1")
                self.assertEqual(res1["renamed"], 1)
                self.assertTrue((local_dir / name2).is_file())
                local_mf_1 = json.loads(local_mf_path.read_text(encoding="utf-8"))
                self.assertEqual(local_mf_1["files"][0]["path"], name2)
                self.assertTrue(local_mf_1["files"][0]["renamed"])

                # Step 2: Sync second copy to external disk.
                sync1 = archive_replica.sync_replicas(app, location_id=ext_loc_id)
                self.assertEqual(sync1["failed"], [])
                self.assertTrue((ext_dir / name2).is_file())
                ext_mf_1 = json.loads(ext_mf_path.read_text(encoding="utf-8"))
                self.assertEqual(ext_mf_1["files"][0]["path"], name2)
                self.assertTrue(ext_mf_1["files"][0]["renamed"])

                # Step 3: Remove computer copy of aid1 (local manifest still remembers name2 with renamed=True).
                (local_dir / name2).unlink()
                with asset_library_index._locked(app.asset_index_path):
                    idx = asset_library_index.load_index(app.asset_index_path)
                    a1 = asset_library_index.get_asset(idx, aid1)
                    ext_only_locs = [l for l in a1["versions"][-1]["locations"] if l.get("locationId") == ext_loc_id]
                    idx, _ = asset_library_index.upsert_asset(idx, {**a1, "locations": ext_only_locs})
                    asset_library_index._write(app.asset_index_path, idx)

                # Step 4: Real rename #2 on external disk (name2 -> name3).
                plan2 = archive_rename.plan_names(app, [{"assetId": aid1, "what": "终名"}], mode="names")
                name3 = plan2["groups"][0]["members"][0]["to"]
                self.assertNotEqual(name3, name2)
                res2 = archive_rename.apply_names(app, plan2["planId"], key="k-f20d-mf-2")
                self.assertEqual(res2["renamed"], 1)
                self.assertTrue((ext_dir / name3).is_file())
                self.assertFalse((ext_dir / name2).exists())
                self.assertEqual(_sha256((ext_dir / name3).read_bytes()), sha1)
                ext_mf_2 = json.loads(ext_mf_path.read_text(encoding="utf-8"))
                self.assertEqual(ext_mf_2["files"][0]["path"], name3)
                self.assertTrue(ext_mf_2["files"][0]["renamed"])

                # Step 5: Add a second photo in the SAME folder on computer and sync replica.
                name_p2 = "clip_02.mp4"
                p2_bytes = b"f20d-second-photo-in-same-folder" * 32
                p2_sha = _sha256(p2_bytes)
                p2_rel = f"{batch_rel}/{name_p2}"
                write_bytes_atomic(local_root / p2_rel, p2_bytes)
                with asset_library_index._locked(app.asset_index_path):
                    idx = asset_library_index.load_index(app.asset_index_path)
                    idx, _ = asset_library_index.upsert_asset(idx, {
                        "asset_id": "asset_clip_02",
                        "title": name_p2,
                        "category": "video",
                        "public_status": "internal",
                        "card_path": "cards/asset_clip_02.asset.md",
                        "icloud_copy": None,
                        "source_project": None,
                        "source": "batch:b1",
                        "batchId": "b1",
                        "source_relative_path": p2_rel,
                        "source_sha256": p2_sha,
                        "source_size": len(p2_bytes),
                        "notes": "",
                        "tags": [],
                        "uses": [],
                        "cuts": [],
                        "locations": [{
                            "path": p2_rel,
                            "locationId": "local",
                            "kind": "original",
                            "verified": True,
                            "sha256": p2_sha,
                            "renamed": False,
                        }],
                    })
                    asset_library_index._write(app.asset_index_path, idx)
                local_mf_doc = json.loads(local_mf_path.read_text(encoding="utf-8"))
                local_mf_doc["files"].append({"asset_id": "asset_clip_02", "path": name_p2, "renamed": False})
                write_json_atomic(local_mf_path, local_mf_doc, random_temp=True, cleanup="error")

                sync2 = archive_replica.sync_replicas(app, location_id=ext_loc_id)
                self.assertEqual(sync2["failed"], [])
                self.assertTrue((ext_dir / name_p2).is_file())
                ext_mf_3 = json.loads(ext_mf_path.read_text(encoding="utf-8"))
                by_id = {row["asset_id"]: row["path"] for row in ext_mf_3["files"]}
                self.assertEqual(by_id[aid1], name3, f"disk manifest regressed to stale name: {by_id}")
                self.assertEqual(by_id["asset_clip_02"], name_p2)

                # Step 6: Both files exist on disk -> computer side wins.
                write_bytes_atomic(ext_dir / name2, b"both-exist-src-copy")
                archive_replica._copy_manifest_sidecar(local_root, ext_root, p2_rel, app=app)
                by_id_both = {row["asset_id"]: row["path"] for row in json.loads(ext_mf_path.read_text(encoding="utf-8"))["files"]}
                self.assertEqual(by_id_both[aid1], name2)
                (ext_dir / name2).unlink()

                # Step 7: Neither file exists on disk (disk readable) -> computer side wins.
                write_json_atomic(
                    ext_mf_path,
                    {"schema_version": 1, "files": [{"asset_id": aid1, "path": "missing_disk_side.mp4", "renamed": True}]},
                    random_temp=True, cleanup="error",
                )
                (ext_dir / name3).unlink()
                archive_replica._copy_manifest_sidecar(local_root, ext_root, p2_rel, app=app)
                by_id_neither = {row["asset_id"]: row["path"] for row in json.loads(ext_mf_path.read_text(encoding="utf-8"))["files"]}
                self.assertEqual(by_id_neither[aid1], name2)

                # Step 8: Unreadable / offline disk -> manifest untouched; once readable again, merges cleanly.
                write_bytes_atomic(ext_dir / name3, b"restored-disk-file")
                before_offline_doc = {"schema_version": 1, "files": [{"asset_id": aid1, "path": name3, "renamed": True}]}
                write_json_atomic(ext_mf_path, before_offline_doc, random_temp=True, cleanup="error")
                before_offline_bytes = ext_mf_path.read_bytes()

                env["probe_state"]["plugged"] = False
                archive_replica._copy_manifest_sidecar(local_root, ext_root, p2_rel, app=app)
                self.assertEqual(ext_mf_path.read_bytes(), before_offline_bytes)

                # Also verify unplugged directory (without app) leaves manifest untouched on retry later.
                env["probe_state"]["plugged"] = True
                os.rename(ext_root, env["ext_moved"])
                archive_replica._copy_manifest_sidecar(local_root, ext_root, p2_rel)
                self.assertFalse(ext_root.exists())
                self.assertEqual((env["ext_moved"] / batch_rel / archive_batch.ARCHIVE_MANIFEST_FILENAME).read_bytes(), before_offline_bytes)

                # Replug -> next sidecar copy merges cleanly (keeps name3 since name3 exists on disk, adds clip_02).
                os.rename(env["ext_moved"], ext_root)
                archive_replica._copy_manifest_sidecar(local_root, ext_root, p2_rel, app=app)
                by_id_replug = {row["asset_id"]: row["path"] for row in json.loads(ext_mf_path.read_text(encoding="utf-8"))["files"]}
                self.assertEqual(by_id_replug[aid1], name3)
                self.assertEqual(by_id_replug["asset_clip_02"], name_p2)
            finally:
                _cleanup_ext(env)


class DamagedManifestTests(unittest.TestCase):
    """A manifest that cannot be read is neither spread to the disk nor silently replaced there."""

    def _folders(self, base: Path) -> tuple[Path, Path, Path, Path]:
        local, disk = base / "computer", base / "disk"
        for folder in (local / "batch", disk / "batch"):
            folder.mkdir(parents=True)
        name = archive_batch.ARCHIVE_MANIFEST_FILENAME
        return local, disk, local / "batch" / name, disk / "batch" / name

    def test_damaged_computer_manifest_never_reaches_the_disk(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            local, disk, src, dst = self._folders(Path(directory))
            write_bytes_atomic(src, b'{"files": [')
            write_json_atomic(dst, {"files": [{"asset_id": "a1", "path": "clip.mp4"}]}, random_temp=True, cleanup="error")
            before = dst.read_bytes()
            archive_replica._copy_manifest_sidecar(local, disk, "batch/clip.mp4")
            self.assertEqual(dst.read_bytes(), before)
            os.unlink(dst)
            archive_replica._copy_manifest_sidecar(local, disk, "batch/clip.mp4")
            self.assertFalse(dst.exists())

    def test_damaged_disk_manifest_is_kept_aside_once(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            local, disk, src, dst = self._folders(Path(directory))
            write_json_atomic(src, {"files": [{"asset_id": "a1", "path": "clip.mp4"}]}, random_temp=True, cleanup="error")
            damaged = b'{"files": [{"asset_id": "only-on-disk", "path": "old.mp4"'
            for _ in range(2):
                write_bytes_atomic(dst, damaged)
                archive_replica._copy_manifest_sidecar(local, disk, "batch/clip.mp4")
                self.assertEqual(json.loads(dst.read_text(encoding="utf-8"))["files"][0]["asset_id"], "a1")
            kept = [p for p in dst.parent.iterdir() if ".broken-" in p.name]
            self.assertEqual([p.read_bytes() for p in kept], [damaged])

    def test_damaged_disk_manifest_stays_when_it_cannot_be_kept(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            local, disk, src, dst = self._folders(Path(directory))
            write_json_atomic(src, {"files": []}, random_temp=True, cleanup="error")
            write_bytes_atomic(dst, b"not json")
            with mock.patch.object(archive_replica, "write_bytes_atomic", side_effect=OSError(errno.ENOSPC, "full")):
                archive_replica._copy_manifest_sidecar(local, disk, "batch/clip.mp4")
            self.assertEqual(dst.read_bytes(), b"not json")


if __name__ == "__main__":
    unittest.main()

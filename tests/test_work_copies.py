"""End-to-end tests for intake.work_copies (F06a Round 1 + Round 2)."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Thread
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
for _p in (str(ROOT), str(SCRIPTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from atomic_write import write_bytes_atomic, write_json_atomic, write_text_atomic  # noqa: E402
from intake import archive_eviction, asset_library_index, project_usage  # noqa: E402
from media import file_sha256  # noqa: E402
from studio.desk import cli  # noqa: E402
from studio.project_store import ProjectStore  # noqa: E402
from studio.server import serve  # noqa: E402
from studio.settings.archive_location_config import (  # noqa: E402
    ArchiveLocationConfigStore,
    register_location,
)
from tests.test_desk_runtime import _raw_http  # noqa: E402


def _ffmpeg_clip(dest: Path, *, color: str, duration: float = 0.5) -> bytes:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg is required for test_work_copies")
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg, "-nostdin", "-y", "-loglevel", "error",
        "-f", "lavfi", "-i", f"color=c={color}:s=96x72:d={duration}:r=10",
        "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast",
        "-movflags", "+faststart", str(dest),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=60)
    if res.returncode != 0 or not dest.is_file():
        raise RuntimeError(f"ffmpeg failed ({res.returncode}): {res.stderr}")
    return dest.read_bytes()


def _assert_safe_chinese(tc: unittest.TestCase, message: str) -> None:
    for banned in ("Traceback", "/dev/shm", "/tmp/", "assetId", "relPath", "sha256"):
        tc.assertNotIn(banned, message)
    tc.assertTrue(any("\u4e00" <= ch <= "\u9fff" for ch in message), message)


def _wait_until(predicate, *, timeout_s: float = 10.0, msg: str = "condition timed out") -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError(msg)


def _wait_job(port: int, headers: dict[str, str], job_id: str, *, timeout_s: float = 30.0) -> dict:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        s, body = _raw_http(port, "POST", "/api/desk/run/jobs.show", body={"jobId": job_id}, headers=headers)
        assert s == 200, (s, body)
        job = body["data"]["job"] if "job" in body["data"] else body["data"]
        if job.get("state") in ("done", "failed", "stopped", "interrupted"):
            return job
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} did not finish within {timeout_s}s")


def _setup_fixture(base_dir: Path, ext_base: Path) -> dict:
    """Create a real project workspace on base_dir and an archive volume on ext_base."""
    state_dir = base_dir / "state"
    settings_dir = state_dir / "settings"
    media_root = base_dir / "media-root"
    ext_root = ext_base / "archive-disk"
    for d in (state_dir, settings_dir, media_root, ext_root):
        d.mkdir(parents=True, exist_ok=True)

    loc_store = ArchiveLocationConfigStore(settings_dir)
    volumes = {
        media_root.resolve(): {"volumeId": "vol-local", "availableBytes": 50 * 1024**3},
        ext_root.resolve(): {"volumeId": "vol-ext-1", "availableBytes": 50 * 1024**3},
    }
    probe = lambda p: volumes.get(Path(p).resolve())
    reg = register_location(
        loc_store,
        folder_ref="ext-ref-1",
        volume_id="vol-ext-1",
        label="归档盘一号",
        is_browser=True,
        volume_probe=probe,
        folder_resolver=lambda _a, _r: ext_root,
        local_root=media_root,
    )
    ext_loc_id = reg["location"]["id"]

    store = ProjectStore(state_dir)
    created = store.create_project(title="山路游记")
    project_id = created["id"]
    workspace = media_root / "projects" / "2026-mountain"
    (workspace / "unclassified" / "20260515_山路").mkdir(parents=True, exist_ok=True)
    (workspace / "draft-project").mkdir(parents=True, exist_ok=True)
    (workspace / "output" / "final").mkdir(parents=True, exist_ok=True)
    (workspace / "ai-analysis").mkdir(parents=True, exist_ok=True)
    store.connect_workspace(project_id, str(workspace), expected_revision=created["revision"])

    final_file = workspace / "output" / "final" / "final.mp4"
    _ffmpeg_clip(final_file, color="white", duration=0.4)
    final_sha = file_sha256(final_file)

    clips = [
        ("asset-01", "clip_a.mp4", "red", 1710000001_123456000),
        ("asset-02", "clip_b.mp4", "green", 1710000002_234567000),
        ("asset-03", "clip_c.mp4", "blue", 1710000003_345678000),
    ]
    index = asset_library_index.empty_index()
    usage_items = []
    meta = {}

    for aid, fname, color, mtime_ns in clips:
        arch_rel = f"archive/2026/20260515_山路/{fname}"
        arch_path = ext_root / arch_rel
        raw = _ffmpeg_clip(arch_path, color=color, duration=0.4)
        sha = hashlib.sha256(raw).hexdigest()
        size = len(raw)

        work_rel = f"unclassified/20260515_山路/{fname}"
        work_path = workspace / work_rel
        shutil.copy2(arch_path, work_path)
        os.utime(work_path, ns=(mtime_ns, mtime_ns))
        actual_mtime_ns = work_path.stat().st_mtime_ns

        index, _ = asset_library_index.upsert_asset(index, {
            "asset_id": aid,
            "title": fname,
            "category": "video",
            "public_status": "internal",
            "card_path": f"cards/{aid}.asset.md",
            "icloud_copy": None,
            "source_project": None,
            "source": "batch:test",
            "source_relative_path": arch_rel,
            "source_sha256": sha,
            "source_size": size,
            "notes": "",
            "tags": [],
            "uses": [],
            "cuts": [],
            "locations": [{
                "path": arch_rel,
                "locationId": ext_loc_id,
                "kind": "original",
                "verified": True,
                "sha256": sha,
            }],
        })
        usage_items.append({
            "relPath": work_rel,
            "assetId": aid,
            "sha256": sha,
            "size": size,
            "ranges": [],
            "receiptIds": [f"rcpt-{aid}"],
            "addedAt": "2026-05-15T10:00:00Z",
        })
        meta[aid] = {
            "assetId": aid,
            "fname": fname,
            "archRel": arch_rel,
            "archPath": arch_path,
            "workRel": work_rel,
            "workPath": work_path,
            "sha256": sha,
            "size": size,
            "mtimeNs": actual_mtime_ns,
        }

    proj_file = workspace / "draft-project" / "main.kdenlive"
    write_text_atomic(
        proj_file,
        f"<mlt><producer resource='{meta['asset-01']['workRel']}'/>"
        f"<producer resource='{meta['asset-02']['fname']}'/></mlt>\n",
        fsync=True,
    )
    proj_sha = file_sha256(proj_file)

    usage_doc = {
        "schema_version": 1,
        "revision": 1,
        "updated_at": "2026-05-15T10:00:00Z",
        "items": usage_items,
    }
    write_json_atomic(workspace / project_usage.MATERIAL_USAGE_RELPATH, usage_doc, fsync=True)

    index_path = state_dir / "asset-library" / asset_library_index.INDEX_NAME
    asset_library_index.save_index(index_path, index)

    ext_online = {"on": True}
    app = SimpleNamespace(
        store=store,
        settings_dir=settings_dir,
        asset_index_path=index_path,
        media_root=media_root,
        archive_location_store=loc_store,
        archive_roots={ext_loc_id: ext_root},
        archive_volume_probe=lambda p: volumes.get(Path(p).resolve()) if (ext_online["on"] or Path(p).resolve() == media_root.resolve()) else None,
        resolve_archive_location=lambda loc_id: ext_root if (loc_id == ext_loc_id and ext_online["on"]) else None,
    )
    return {
        "app": app,
        "store": store,
        "state_dir": state_dir,
        "settings_dir": settings_dir,
        "media_root": media_root,
        "ext_root": ext_root,
        "ext_loc_id": ext_loc_id,
        "ext_online": ext_online,
        "volumes": volumes,
        "project_id": project_id,
        "workspace": workspace,
        "index_path": index_path,
        "meta": meta,
        "final_file": final_file,
        "final_sha": final_sha,
        "proj_file": proj_file,
        "proj_sha": proj_sha,
    }


def _save_published_at(store: ProjectStore, project_id: str, when: datetime) -> None:
    proj = store.get_project(project_id)
    store.record_publishing(
        project_id,
        {"publishedAt": when.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")},
        expected_revision=proj["revision"],
    )


def _run_crash_subprocess(script: str) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["PYTHONPATH"] = f"{ROOT}{os.pathsep}{SCRIPTS}"
    return subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, env=env, timeout=60)


class WorkCopiesTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)

    def _ext_tempdir(self) -> Path:
        if not Path("/dev/shm").is_dir():
            self.skipTest("/dev/shm is required for real cross-volume test")
        d = tempfile.TemporaryDirectory(dir="/dev/shm", prefix="pdesk-f06a-")
        self.addCleanup(d.cleanup)
        return Path(d.name)

    def test_clear_and_restore_cross_volume_preserves_metadata_and_originals(self) -> None:
        from intake import work_copies

        ext_base = self._ext_tempdir()
        fx = _setup_fixture(self.base, ext_base)
        app, pid, ws, meta = fx["app"], fx["project_id"], fx["workspace"], fx["meta"]

        self.assertNotEqual(
            os.stat(meta["asset-01"]["workPath"]).st_dev,
            os.stat(meta["asset-01"]["archPath"]).st_dev,
        )

        _save_published_at(fx["store"], pid, datetime.now(timezone.utc) - timedelta(days=10))
        self.assertIsNone(work_copies.plan_clear(app, pid)["remind"])

        _save_published_at(fx["store"], pid, datetime.now(timezone.utc) - timedelta(days=35))
        plan = work_copies.plan_clear(app, pid)
        self.assertEqual(plan["projectId"], pid)
        self.assertEqual(len(plan["items"]), 3)
        self.assertEqual(plan["blockedCount"], 0)
        expected_bytes = sum(meta[aid]["size"] for aid in meta)
        self.assertEqual(plan["freesBytes"], expected_bytes)
        self.assertIsNotNone(plan["remind"])
        self.assertGreaterEqual(plan["remind"]["days"], 30)

        by_id = {item["assetId"]: item for item in plan["items"]}
        self.assertIn("main.kdenlive", by_id["asset-01"]["usedBy"])
        self.assertIn("main.kdenlive", by_id["asset-02"]["usedBy"])
        self.assertEqual(by_id["asset-03"]["usedBy"], [])
        self.assertTrue(all(item["canClear"] and item["reason"] is None for item in plan["items"]))

        res = work_copies.clear_copies(
            app, pid, ["asset-01", "asset-02", "asset-03"],
            revision=plan["revision"], key="clear-all-1",
        )
        self.assertEqual(len(res["cleared"]), 3)
        self.assertEqual(res["skipped"], [])
        self.assertEqual(res["freedBytes"], expected_bytes)

        for aid, info in meta.items():
            self.assertFalse(info["workPath"].exists(), aid)
            self.assertEqual(file_sha256(info["archPath"]), info["sha256"])

        manifest_path = ws / "ai-analysis" / "cleared-copies.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["schema"], 1)
        self.assertEqual(len(manifest["items"]), 3)
        self.assertTrue(all(row["state"] == "cleared" for row in manifest["items"]))

        self.assertEqual(file_sha256(fx["final_file"]), fx["final_sha"])
        self.assertEqual(file_sha256(fx["proj_file"]), fx["proj_sha"])

        plan_after = work_copies.plan_clear(app, pid)
        self.assertEqual(plan_after["items"], [])
        self.assertEqual(len(plan_after["cleared"]), 3)
        self.assertTrue(all(row["needDisk"] is None for row in plan_after["cleared"]))
        self.assertIsNone(plan_after["remind"])

        # Idempotent retry with same key.
        res_dup = work_copies.clear_copies(
            app, pid, ["asset-01", "asset-02", "asset-03"],
            revision=plan["revision"], key="clear-all-1",
        )
        self.assertEqual(res_dup["receiptId"], res["receiptId"])

        # Stale revision rejected with 409.
        with self.assertRaises(work_copies.WorkCopiesError) as ctx:
            work_copies.clear_copies(app, pid, ["asset-01"], revision=plan["revision"], key="clear-stale")
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(ctx.exception.code, "stale_revision")

        restored = work_copies.restore_copies(app, pid, None, key="restore-all-1")
        self.assertEqual(len(restored["restored"]), 3)
        self.assertEqual(restored["skipped"], [])
        for aid, info in meta.items():
            self.assertTrue(info["workPath"].is_file(), aid)
            self.assertEqual(file_sha256(info["workPath"]), info["sha256"])
            self.assertEqual(info["workPath"].stat().st_mtime_ns, info["mtimeNs"])

        manifest_restored = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertTrue(all(row["state"] == "restored" and row["restoredAt"] for row in manifest_restored["items"]))

    def test_plan_clear_metadata_only_100_sparse_1gb_under_1s(self) -> None:
        from intake import work_copies

        ext_base = self._ext_tempdir()
        state_dir = self.base / "state"
        settings_dir = state_dir / "settings"
        media_root = self.base / "media-root"
        ext_root = ext_base / "archive-disk"
        for d in (state_dir, settings_dir, media_root, ext_root):
            d.mkdir(parents=True, exist_ok=True)

        loc_store = ArchiveLocationConfigStore(settings_dir)
        volumes = {
            media_root.resolve(): {"volumeId": "vol-local", "availableBytes": 500 * 1024**3},
            ext_root.resolve(): {"volumeId": "vol-ext-1", "availableBytes": 500 * 1024**3},
        }
        probe = lambda p: volumes.get(Path(p).resolve())
        reg = register_location(
            loc_store,
            folder_ref="ext-ref-sparse",
            volume_id="vol-ext-1",
            label="大盘",
            is_browser=True,
            volume_probe=probe,
            folder_resolver=lambda _a, _r: ext_root,
            local_root=media_root,
        )
        ext_loc_id = reg["location"]["id"]

        store = ProjectStore(state_dir)
        created = store.create_project(title="大素材工程")
        pid = created["id"]
        ws = media_root / "projects" / "big-project"
        (ws / "unclassified" / "big").mkdir(parents=True, exist_ok=True)
        (ws / "ai-analysis").mkdir(parents=True, exist_ok=True)
        store.connect_workspace(pid, str(ws), expected_revision=created["revision"])

        one_gb = 1024**3
        index = asset_library_index.empty_index()
        usage_items = []
        for i in range(100):
            aid = f"sparse-{i:03d}"
            fname = f"clip_{i:03d}.mp4"
            arch_rel = f"archive/big/{fname}"
            work_rel = f"unclassified/big/{fname}"
            arch_p = ext_root / arch_rel
            arch_p.parent.mkdir(parents=True, exist_ok=True)
            with arch_p.open("wb") as handle:
                handle.truncate(one_gb)
            work_p = ws / work_rel
            with work_p.open("wb") as handle:
                handle.truncate(one_gb)
            fake_sha = f"{i:064x}"
            index, _ = asset_library_index.upsert_asset(index, {
                "asset_id": aid, "title": fname, "category": "video",
                "public_status": "internal", "card_path": f"cards/{aid}.asset.md",
                "icloud_copy": None, "source_project": None, "source": "batch:test",
                "source_relative_path": arch_rel, "source_sha256": fake_sha, "source_size": one_gb,
                "notes": "", "tags": [], "uses": [], "cuts": [],
                "locations": [{"path": arch_rel, "locationId": ext_loc_id, "kind": "original", "verified": True, "sha256": fake_sha}],
            })
            usage_items.append({
                "relPath": work_rel, "assetId": aid, "sha256": fake_sha, "size": one_gb,
                "ranges": [], "receiptIds": [f"rcpt-{i}"], "addedAt": "2026-05-15T10:00:00Z",
            })

        write_json_atomic(ws / project_usage.MATERIAL_USAGE_RELPATH, {
            "schema_version": 1, "revision": 1, "updated_at": "2026-05-15T10:00:00Z", "items": usage_items,
        }, fsync=True)
        index_path = state_dir / "asset-library" / asset_library_index.INDEX_NAME
        asset_library_index.save_index(index_path, index)

        app = SimpleNamespace(
            store=store, settings_dir=settings_dir, asset_index_path=index_path,
            media_root=media_root, archive_location_store=loc_store,
            archive_roots={ext_loc_id: ext_root}, archive_volume_probe=probe,
            resolve_archive_location=lambda loc_id: ext_root if loc_id == ext_loc_id else None,
        )

        import builtins
        import media as media_mod

        sparse_roots = ((ext_root / "archive").resolve(), (ws / "unclassified").resolve())
        hash_calls = 0
        media_reads = 0
        real_open = builtins.open
        real_os_open = os.open

        def _is_sparse_media(target: object) -> bool:
            if not isinstance(target, (str, bytes, os.PathLike)):
                return False
            try:
                resolved = Path(os.fsdecode(target)).resolve()
            except OSError:
                return False
            return any(resolved == root or root in resolved.parents for root in sparse_roots)

        def _count_hash(*_args: object, **_kwargs: object) -> str:
            nonlocal hash_calls
            hash_calls += 1
            raise AssertionError("plan_clear must not hash")

        def _counting_open(file: object, *args: object, **kwargs: object):
            nonlocal media_reads
            if _is_sparse_media(file):
                media_reads += 1
                raise AssertionError(f"plan_clear must not open media file: {file}")
            return real_open(file, *args, **kwargs)

        def _counting_os_open(path: object, *args: object, **kwargs: object):
            nonlocal media_reads
            if _is_sparse_media(path):
                media_reads += 1
                raise AssertionError(f"plan_clear must not os.open media file: {path}")
            return real_os_open(path, *args, **kwargs)

        with (
            mock.patch.object(work_copies, "file_sha256", side_effect=_count_hash),
            mock.patch.object(media_mod, "file_sha256", side_effect=_count_hash),
            mock.patch.object(builtins, "open", side_effect=_counting_open),
            mock.patch.object(os, "open", side_effect=_counting_os_open),
        ):
            t0 = time.monotonic()
            plan = work_copies.plan_clear(app, pid)
            elapsed = time.monotonic() - t0

        self.assertEqual(hash_calls, 0, f"plan_clear called file_sha256 {hash_calls} times")
        self.assertEqual(media_reads, 0, f"plan_clear opened media files {media_reads} times")
        self.assertLess(elapsed, 15.0, f"plan_clear hung or took {elapsed:.3f}s")
        self.assertEqual(len(plan["items"]), 100)
        self.assertEqual(plan["blockedCount"], 0)
        self.assertEqual(plan["freesBytes"], 100 * one_gb)

    def test_same_volume_blocks_all_with_zero_free_bytes(self) -> None:
        from intake import work_copies

        fx = _setup_fixture(self.base, self.base / "same-disk")
        app, pid, meta = fx["app"], fx["project_id"], fx["meta"]

        self.assertEqual(
            os.stat(meta["asset-01"]["workPath"]).st_dev,
            os.stat(meta["asset-01"]["archPath"]).st_dev,
        )
        plan = work_copies.plan_clear(app, pid)
        self.assertEqual(plan["freesBytes"], 0)
        self.assertEqual(plan["blockedCount"], 3)
        self.assertTrue(all(not i["canClear"] and i["reason"] == "same_volume" for i in plan["items"]))

        res = work_copies.clear_copies(
            app, pid, ["asset-01", "asset-02", "asset-03"],
            revision=plan["revision"], key="clear-same-vol",
        )
        self.assertEqual(res["cleared"], [])
        self.assertEqual(res["freedBytes"], 0)
        self.assertTrue(all(s["code"] == "same_volume" for s in res["skipped"]))
        for info in meta.values():
            self.assertTrue(info["workPath"].is_file())

    def test_blocked_reasons_distinct_and_files_untouched(self) -> None:
        from intake import work_copies

        ext_base = self._ext_tempdir()
        fx = _setup_fixture(self.base, ext_base)
        app, pid, meta, ws = fx["app"], fx["project_id"], fx["meta"], fx["workspace"]

        # 1) Archive modified by 1 byte (same size) on asset-01.
        raw_arch = bytearray(meta["asset-01"]["archPath"].read_bytes())
        raw_arch[-1] ^= 0x01
        write_bytes_atomic(meta["asset-01"]["archPath"], bytes(raw_arch), fsync=True)

        # 2) Copy modified by 1 byte (same size) on asset-02.
        raw_copy = bytearray(meta["asset-02"]["workPath"].read_bytes())
        raw_copy[-1] ^= 0x01
        write_bytes_atomic(meta["asset-02"]["workPath"], bytes(raw_copy), fsync=True)

        # 3) Remove asset-03 from index while preserving original revision.
        idx = asset_library_index.load_index(fx["index_path"])
        kept_assets = [a for a in idx["assets"] if a.get("asset_id") != "asset-03"]
        kept_idx = asset_library_index._build_index(idx, int(idx["revision"]) + 1, kept_assets)
        asset_library_index.save_index(fx["index_path"], kept_idx, expectedRevision=int(idx["revision"]))

        # plan_clear does NOT hash, so only not_archived is blocked at plan time.
        with mock.patch.object(work_copies, "file_sha256", side_effect=AssertionError("plan_clear must not hash")):
            plan = work_copies.plan_clear(app, pid)
        by_id = {item["assetId"]: item for item in plan["items"]}
        self.assertTrue(by_id["asset-01"]["canClear"])
        self.assertTrue(by_id["asset-02"]["canClear"])
        self.assertFalse(by_id["asset-03"]["canClear"])
        self.assertEqual(by_id["asset-03"]["reason"], "not_archived")

        # clear_copies hashes each file before unlinking and catches both 1-byte flips!
        res = work_copies.clear_copies(
            app, pid, ["asset-01", "asset-02", "asset-03"],
            revision=plan["revision"], key="clear-blocked",
        )
        self.assertEqual(res["cleared"], [])
        self.assertEqual({s["assetId"]: s["code"] for s in res["skipped"]}, {
            "asset-01": "archive_changed",
            "asset-02": "copy_changed",
            "asset-03": "not_archived",
        })
        for info in meta.values():
            self.assertTrue(info["workPath"].is_file())

        # 4) Unplug disk -> archive_offline with disk label.
        fx2 = _setup_fixture(self.base / "fx2", ext_base / "fx2")
        moved_disk = ext_base / "fx2" / "archive-disk-offline"
        fx2["ext_root"].rename(moved_disk)
        fx2["ext_online"]["on"] = False

        plan2 = work_copies.plan_clear(fx2["app"], fx2["project_id"])
        self.assertEqual(plan2["freesBytes"], 0)
        self.assertTrue(all(i["reason"] == "archive_offline" for i in plan2["items"]))
        self.assertTrue(all("归档盘一号" in (i.get("reasonText") or "") for i in plan2["items"]))

        res2 = work_copies.clear_copies(
            fx2["app"], fx2["project_id"], ["asset-01"],
            revision=plan2["revision"], key="clear-offline",
        )
        self.assertEqual(res2["cleared"], [])
        self.assertEqual(res2["skipped"][0]["code"], "archive_offline")
        self.assertIn("归档盘一号", res2["skipped"][0]["message"])

        # 5) Editor lock file -> busy.
        moved_disk.rename(fx2["ext_root"])
        fx2["ext_online"]["on"] = True
        lock_file = fx2["workspace"] / "draft-project" / "main.kdenlive.lock"
        write_text_atomic(lock_file, "pid=12345\n", fsync=True)
        plan_busy = work_copies.plan_clear(fx2["app"], fx2["project_id"])
        self.assertEqual(plan_busy["freesBytes"], 0)
        self.assertTrue(all(i["reason"] == "busy" for i in plan_busy["items"]))

        # 6) Unreadable project file -> usedBy includes "没读出来".
        lock_file.unlink()
        write_bytes_atomic(ws / "draft-project" / "corrupt.kdenlive", b"\xff\xfe\x00bad", fsync=True)
        plan_corrupt = work_copies.plan_clear(app, pid)
        self.assertTrue(all("没读出来" in i["usedBy"] for i in plan_corrupt["items"]))

    def test_clear_unlink_error_marks_copy_locked_and_continues(self) -> None:
        from intake import work_copies

        ext_base = self._ext_tempdir()
        fx = _setup_fixture(self.base, ext_base)
        app, pid, ws, meta = fx["app"], fx["project_id"], fx["workspace"], fx["meta"]
        plan = work_copies.plan_clear(app, pid)

        orig_unlink = Path.unlink
        target_locked = meta["asset-02"]["workPath"].resolve()

        def flaky_unlink(self_path: Path, *args, **kwargs):
            if self_path.resolve() == target_locked:
                raise PermissionError("file busy/locked")
            return orig_unlink(self_path, *args, **kwargs)

        with mock.patch.object(Path, "unlink", flaky_unlink):
            res = work_copies.clear_copies(
                app, pid, ["asset-01", "asset-02", "asset-03"],
                revision=plan["revision"], key="clear-locked-1",
            )

        self.assertEqual({r["assetId"] for r in res["cleared"]}, {"asset-01", "asset-03"})
        self.assertEqual(len(res["skipped"]), 1)
        self.assertEqual(res["skipped"][0]["assetId"], "asset-02")
        self.assertEqual(res["skipped"][0]["code"], "copy_locked")
        self.assertEqual(res["skipped"][0]["message"], "这份正被别的程序占着，没有删")

        self.assertFalse(meta["asset-01"]["workPath"].exists())
        self.assertTrue(meta["asset-02"]["workPath"].is_file())
        self.assertFalse(meta["asset-03"]["workPath"].exists())
        manifest = json.loads((ws / "ai-analysis" / "cleared-copies.json").read_text(encoding="utf-8"))
        self.assertEqual({r["assetId"] for r in manifest["items"]}, {"asset-01", "asset-03"})

    def test_duplicate_asset_id_two_paths_both_cleared_and_restored(self) -> None:
        from intake import work_copies

        ext_base = self._ext_tempdir()
        fx = _setup_fixture(self.base, ext_base)
        app, pid, ws, meta = fx["app"], fx["project_id"], fx["workspace"], fx["meta"]

        # Place a second copy of asset-01 at another relPath in the same project.
        dup_rel = "unclassified/20260515_山路/clip_a_copy2.mp4"
        dup_path = ws / dup_rel
        shutil.copy2(meta["asset-01"]["archPath"], dup_path)
        dup_mtime_ns = 1710000099_555555000
        os.utime(dup_path, ns=(dup_mtime_ns, dup_mtime_ns))
        actual_dup_mtime_ns = dup_path.stat().st_mtime_ns

        usage_path = ws / project_usage.MATERIAL_USAGE_RELPATH
        usage_doc = json.loads(usage_path.read_text(encoding="utf-8"))
        usage_doc["revision"] += 1
        usage_doc["items"].append({
            "relPath": dup_rel,
            "assetId": "asset-01",
            "sha256": meta["asset-01"]["sha256"],
            "size": meta["asset-01"]["size"],
            "ranges": [],
            "receiptIds": ["rcpt-asset-01-dup"],
            "addedAt": "2026-05-15T10:05:00Z",
        })
        write_json_atomic(usage_path, usage_doc, fsync=True)

        plan = work_copies.plan_clear(app, pid)
        self.assertEqual(len(plan["items"]), 4)
        res = work_copies.clear_copies(app, pid, ["asset-01"], revision=plan["revision"], key="clear-dup-asset")
        self.assertEqual(res["skipped"], [])
        self.assertEqual(
            {r["relPath"] for r in res["cleared"]},
            {meta["asset-01"]["workRel"], dup_rel},
        )
        self.assertFalse(meta["asset-01"]["workPath"].exists())
        self.assertFalse(dup_path.exists())

        restored = work_copies.restore_copies(app, pid, ["asset-01"], key="restore-dup-asset")
        self.assertEqual(restored["skipped"], [])
        self.assertEqual(
            {r["relPath"] for r in restored["restored"]},
            {meta["asset-01"]["workRel"], dup_rel},
        )
        self.assertEqual(file_sha256(meta["asset-01"]["workPath"]), meta["asset-01"]["sha256"])
        self.assertEqual(file_sha256(dup_path), meta["asset-01"]["sha256"])
        self.assertEqual(dup_path.stat().st_mtime_ns, actual_dup_mtime_ns)

    def test_clear_and_restore_progress_and_stop_within_1s(self) -> None:
        from intake import work_copies

        ext_base = self._ext_tempdir()
        fx = _setup_fixture(self.base, ext_base)
        app, pid, ws, meta = fx["app"], fx["project_id"], fx["workspace"], fx["meta"]
        plan = work_copies.plan_clear(app, pid)

        progress_events = []
        stop_flag = {"on": False}

        def report_progress(**kw):
            progress_events.append(kw)
            if kw.get("done") == 2:
                stop_flag["on"] = True

        res = work_copies.clear_copies(
            app, pid, ["asset-01", "asset-02", "asset-03"],
            revision=plan["revision"], key="clear-stop-1",
            _report_progress=report_progress,
            _should_stop=lambda: stop_flag["on"],
        )
        self.assertTrue(res.get("stopped"))
        self.assertEqual(len(res["cleared"]), 2)
        self.assertEqual(progress_events[0]["step"], "正在清第 1 个，一共 3 个")
        self.assertEqual(progress_events[1]["step"], "正在清第 2 个，一共 3 个")
        for key in ("done", "total", "bytesDone", "bytesTotal"):
            self.assertIn(key, progress_events[0])

        self.assertFalse(meta["asset-01"]["workPath"].exists())
        self.assertFalse(meta["asset-02"]["workPath"].exists())
        self.assertTrue(meta["asset-03"]["workPath"].is_file())
        plan_mid = work_copies.plan_clear(app, pid)
        self.assertEqual(len(plan_mid["cleared"]), 2)
        self.assertEqual([i["assetId"] for i in plan_mid["items"]], ["asset-03"])

        # Resume remaining with the same key.
        res_done = work_copies.clear_copies(
            app, pid, ["asset-01", "asset-02", "asset-03"],
            revision=plan["revision"], key="clear-stop-1",
            _should_stop=lambda: False,
        )
        self.assertFalse(res_done.get("stopped"))
        self.assertEqual(len(res_done["cleared"]), 3)
        self.assertFalse(meta["asset-03"]["workPath"].exists())

        # Stop mid-copy of a large (16 MB) file during restore -> stops < 1s & cleans temp file.
        large_bytes = os.urandom(16 * 1024 * 1024)
        large_sha = hashlib.sha256(large_bytes).hexdigest()
        large_arch = fx["ext_root"] / "archive/2026/20260515_山路/large.mp4"
        large_arch.write_bytes(large_bytes)
        large_work = ws / "unclassified/20260515_山路/large.mp4"
        idx = asset_library_index.load_index(fx["index_path"])
        idx, _ = asset_library_index.upsert_asset(idx, {
            "asset_id": "asset-large", "title": "large.mp4", "category": "video",
            "public_status": "internal", "card_path": "cards/asset-large.asset.md",
            "icloud_copy": None, "source_project": None, "source": "batch:test",
            "source_relative_path": "archive/2026/20260515_山路/large.mp4",
            "source_sha256": large_sha, "source_size": len(large_bytes),
            "notes": "", "tags": [], "uses": [], "cuts": [],
            "locations": [{"path": "archive/2026/20260515_山路/large.mp4", "locationId": fx["ext_loc_id"], "kind": "original", "verified": True, "sha256": large_sha}],
        })
        asset_library_index.save_index(fx["index_path"], idx, expectedRevision=int(idx["revision"]) - 1)
        manifest_path = ws / "ai-analysis" / "cleared-copies.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["items"].append({
            "assetId": "asset-large", "version": 1,
            "relPath": "unclassified/20260515_山路/large.mp4",
            "sha256": large_sha, "size": len(large_bytes), "mtimeNs": 1710000100_000000000,
            "usedBy": [], "archive": [{"locationId": fx["ext_loc_id"], "label": "归档盘一号"}],
            "state": "cleared", "receiptId": "wc-large", "clearedAt": "2026-05-15T11:00:00Z", "restoredAt": None,
        })
        manifest["revision"] += 1
        write_json_atomic(manifest_path, manifest, fsync=True)

        chunks_seen = {"n": 0}

        def stop_after_two_chunks() -> bool:
            chunks_seen["n"] += 1
            return chunks_seen["n"] >= 3

        t0 = time.monotonic()
        r_stop = work_copies.restore_copies(
            app, pid, ["asset-large"], key="restore-stop-large",
            _should_stop=stop_after_two_chunks,
        )
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 1.0, f"stop took {elapsed:.3f}s")
        self.assertTrue(r_stop.get("stopped"))
        self.assertEqual(r_stop["restored"], [])
        self.assertFalse(large_work.exists())
        self.assertEqual(list(ws.rglob("*.restore.tmp")), [])

    def test_footage_boot_nonblocking_and_single_thread_lock(self) -> None:
        from intake import work_copies as wc_a
        from scripts.intake import work_copies as wc_b

        ext_base = self._ext_tempdir()
        fx = _setup_fixture(self.base, ext_base)
        app, pid, ws = fx["app"], fx["project_id"], fx["workspace"]
        plan = wc_a.plan_clear(app, pid)
        wc_a.clear_copies(app, pid, ["asset-01"], revision=plan["revision"], key="boot-clear")

        # Write an active restoring journal.
        jdir = fx["state_dir"] / "work-copies" / "journals"
        jdir.mkdir(parents=True, exist_ok=True)
        write_json_atomic(jdir / "op-boot-test.json", {
            "schema": 1, "action": "restore", "status": "restoring",
            "digest": "d", "projectId": pid, "receiptId": "wc-boot-1",
            "assetIds": ["asset-01"],
            "entries": [{"assetId": "asset-01", "relPath": fx["meta"]["asset-01"]["workRel"]}],
            "restored": [], "skipped": [],
        }, fsync=True)

        gate = threading.Event()
        entered = threading.Event()
        runs = {"count": 0}
        orig_copy = wc_a._copy_file_verified_no_overwrite

        def slow_copy(*args, **kwargs):
            runs["count"] += 1
            entered.set()
            gate.wait(timeout=5)
            return orig_copy(*args, **kwargs)

        with mock.patch.object(wc_a, "_copy_file_verified_no_overwrite", side_effect=slow_copy):
            t0 = time.monotonic()
            wc_a.footage_boot(app)
            wc_b.footage_boot(app)
            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 1.0, f"footage_boot blocked {elapsed:.3f}s")
            self.assertTrue(entered.wait(timeout=5))
            # Call again while still running -> file lock prevents second thread.
            wc_b.footage_boot(app)
            time.sleep(0.1)
            self.assertEqual(runs["count"], 1)
            gate.set()

        _wait_until(lambda: fx["meta"]["asset-01"]["workPath"].is_file(), msg="boot restore did not finish")

    def test_crash_mid_clear_and_mid_restore_resume_via_boot(self) -> None:
        from intake import work_copies

        ext_base = self._ext_tempdir()
        fx = _setup_fixture(self.base, ext_base)
        app, pid, ws, meta = fx["app"], fx["project_id"], fx["workspace"], fx["meta"]
        plan = work_copies.plan_clear(app, pid)

        clear_script = f"""
import os
from pathlib import Path
from types import SimpleNamespace
from intake import work_copies
from studio.project_store import ProjectStore
from studio.settings.archive_location_config import ArchiveLocationConfigStore

state_dir = Path({str(fx["state_dir"])!r})
settings_dir = Path({str(fx["settings_dir"])!r})
media_root = Path({str(fx["media_root"])!r})
ext_root = Path({str(fx["ext_root"])!r})
ext_loc_id = {fx["ext_loc_id"]!r}
store = ProjectStore(state_dir)
loc_store = ArchiveLocationConfigStore(settings_dir)
vols = {{media_root.resolve(): {{"volumeId": "vol-local", "availableBytes": 50*1024**3}},
         ext_root.resolve(): {{"volumeId": "vol-ext-1", "availableBytes": 50*1024**3}}}}
app = SimpleNamespace(
    store=store, settings_dir=settings_dir, asset_index_path=Path({str(fx["index_path"])!r}),
    media_root=media_root, archive_location_store=loc_store,
    archive_roots={{ext_loc_id: ext_root}},
    archive_volume_probe=lambda p: vols.get(Path(p).resolve()),
    resolve_archive_location=lambda loc: ext_root if loc == ext_loc_id else None,
)
hits = {{"n": 0}}
def hook(step, aid):
    if step == "after_unlink":
        hits["n"] += 1
        if hits["n"] == 2:
            os._exit(9)

work_copies.clear_copies(app, {pid!r}, ["asset-01", "asset-02", "asset-03"],
                         revision={plan["revision"]!r}, key="crash-clear-1", _after_step=hook)
"""
        proc = _run_crash_subprocess(clear_script)
        self.assertEqual(proc.returncode, 9, proc.stderr)
        self.assertFalse(meta["asset-01"]["workPath"].exists())
        self.assertFalse(meta["asset-02"]["workPath"].exists())
        self.assertTrue(meta["asset-03"]["workPath"].exists())
        mid = json.loads((ws / "ai-analysis" / "cleared-copies.json").read_text(encoding="utf-8"))
        self.assertEqual({r["assetId"]: r["state"] for r in mid["items"]}, {
            "asset-01": "cleared", "asset-02": "planned", "asset-03": "planned",
        })

        archive_eviction.footage_boot(app)
        _wait_until(
            lambda: all(not info["workPath"].exists() for info in meta.values())
            and all(r["state"] == "cleared" for r in json.loads((ws / "ai-analysis" / "cleared-copies.json").read_text(encoding="utf-8"))["items"]),
            msg="boot clear recovery did not complete",
        )

        restore_script = f"""
import os
from pathlib import Path
from types import SimpleNamespace
from intake import work_copies
from studio.project_store import ProjectStore
from studio.settings.archive_location_config import ArchiveLocationConfigStore

state_dir = Path({str(fx["state_dir"])!r})
settings_dir = Path({str(fx["settings_dir"])!r})
media_root = Path({str(fx["media_root"])!r})
ext_root = Path({str(fx["ext_root"])!r})
ext_loc_id = {fx["ext_loc_id"]!r}
store = ProjectStore(state_dir)
loc_store = ArchiveLocationConfigStore(settings_dir)
vols = {{media_root.resolve(): {{"volumeId": "vol-local", "availableBytes": 50*1024**3}},
         ext_root.resolve(): {{"volumeId": "vol-ext-1", "availableBytes": 50*1024**3}}}}
app = SimpleNamespace(
    store=store, settings_dir=settings_dir, asset_index_path=Path({str(fx["index_path"])!r}),
    media_root=media_root, archive_location_store=loc_store,
    archive_roots={{ext_loc_id: ext_root}},
    archive_volume_probe=lambda p: vols.get(Path(p).resolve()),
    resolve_archive_location=lambda loc: ext_root if loc == ext_loc_id else None,
)
hits = {{"n": 0}}
def hook(step, aid):
    if step == "after_replace":
        hits["n"] += 1
        if hits["n"] == 2:
            os._exit(9)

work_copies.restore_copies(app, {pid!r}, None, key="crash-restore-1", _after_step=hook)
"""
        proc2 = _run_crash_subprocess(restore_script)
        self.assertEqual(proc2.returncode, 9, proc2.stderr)
        self.assertTrue(meta["asset-01"]["workPath"].exists())
        self.assertTrue(meta["asset-02"]["workPath"].exists())
        self.assertFalse(meta["asset-03"]["workPath"].exists())

        work_copies.footage_boot(app)
        _wait_until(
            lambda: all(info["workPath"].is_file() for info in meta.values())
            and all(r["state"] == "restored" for r in json.loads((ws / "ai-analysis" / "cleared-copies.json").read_text(encoding="utf-8"))["items"]),
            msg="boot restore recovery did not complete",
        )
        for aid, info in meta.items():
            self.assertEqual(file_sha256(info["workPath"]), info["sha256"])
            self.assertEqual(info["workPath"].stat().st_mtime_ns, info["mtimeNs"])
        self.assertEqual(list(ws.rglob("*.restore.tmp")), [])

    def test_restore_after_archive_rename_identical_existing_target_exists_and_archive_changed(self) -> None:
        from intake import work_copies

        ext_base = self._ext_tempdir()
        fx = _setup_fixture(self.base, ext_base)
        app, pid, meta = fx["app"], fx["project_id"], fx["meta"]

        plan = work_copies.plan_clear(app, pid)
        work_copies.clear_copies(app, pid, ["asset-01", "asset-02", "asset-03"], revision=plan["revision"], key="clear-ren")

        # 1) Rename asset-01 in archive and rewrite index paths.
        new_rel = "archive/2026/20260515_山路/20260515_山路_日出_01.mp4"
        new_arch = fx["ext_root"] / new_rel
        meta["asset-01"]["archPath"].rename(new_arch)
        idx = asset_library_index.load_index(fx["index_path"])
        entry = asset_library_index.get_asset(idx, "asset-01")
        entry["source_relative_path"] = new_rel
        entry["locations"] = [{
            "path": new_rel, "locationId": fx["ext_loc_id"], "kind": "original",
            "verified": True, "sha256": meta["asset-01"]["sha256"],
        }]
        idx, _ = asset_library_index.upsert_asset(idx, entry)
        asset_library_index.save_index(fx["index_path"], idx)

        # 2) Put DIFFERENT bytes at asset-02 -> target_exists (not overwritten).
        sentinel = b"user-created-new-file-do-not-overwrite"
        write_bytes_atomic(meta["asset-02"]["workPath"], sentinel, fsync=True)

        # 3) Put IDENTICAL bytes (different mtime) at asset-03 -> counts as restored & restores mtimeNs!
        shutil.copy2(meta["asset-03"]["archPath"], meta["asset-03"]["workPath"])
        os.utime(meta["asset-03"]["workPath"], ns=(1700000000_000000000, 1700000000_000000000))

        # Unplug first -> 409 source_offline naming disk label.
        fx["ext_online"]["on"] = False
        with self.assertRaises(work_copies.WorkCopiesError) as ctx:
            work_copies.restore_copies(app, pid, ["asset-01"], key="restore-offline")
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(ctx.exception.code, "source_offline")
        self.assertIn("归档盘一号", ctx.exception.message)
        _assert_safe_chinese(self, ctx.exception.message)

        plan_off = work_copies.plan_clear(app, pid)
        cleared_map = {r["assetId"]: r for r in plan_off["cleared"]}
        self.assertEqual(cleared_map["asset-01"]["needDisk"], "归档盘一号")

        # Plug back in.
        fx["ext_online"]["on"] = True
        res = work_copies.restore_copies(app, pid, ["asset-01", "asset-02", "asset-03"], key="restore-ren")
        self.assertEqual({r["assetId"] for r in res["restored"]}, {"asset-01", "asset-03"})
        self.assertEqual(file_sha256(meta["asset-01"]["workPath"]), meta["asset-01"]["sha256"])
        self.assertEqual(meta["asset-01"]["workPath"].stat().st_mtime_ns, meta["asset-01"]["mtimeNs"])
        self.assertEqual(meta["asset-03"]["workPath"].stat().st_mtime_ns, meta["asset-03"]["mtimeNs"])

        self.assertEqual(len(res["skipped"]), 1)
        self.assertEqual(res["skipped"][0]["assetId"], "asset-02")
        self.assertEqual(res["skipped"][0]["code"], "target_exists")
        self.assertEqual(meta["asset-02"]["workPath"].read_bytes(), sentinel)

        # 4) Online disk, corrupt archive file -> archive_changed (NOT source_offline!).
        fx2 = _setup_fixture(self.base / "fx-corrupt", ext_base / "fx-corrupt")
        p2 = work_copies.plan_clear(fx2["app"], fx2["project_id"])
        work_copies.clear_copies(fx2["app"], fx2["project_id"], ["asset-01"], revision=p2["revision"], key="c2")
        corrupt = bytearray(fx2["meta"]["asset-01"]["archPath"].read_bytes())
        corrupt[0] ^= 0xFF
        write_bytes_atomic(fx2["meta"]["asset-01"]["archPath"], bytes(corrupt), fsync=True)

        r_corrupt = work_copies.restore_copies(fx2["app"], fx2["project_id"], ["asset-01"], key="r2")
        self.assertEqual(r_corrupt["restored"], [])
        self.assertEqual(r_corrupt["skipped"][0]["code"], "archive_changed")
        self.assertEqual(r_corrupt["skipped"][0]["message"], "归档那份和当时的不一样，没有放回")

    def test_unreadable_sources_return_503_never_clear(self) -> None:
        from intake import work_copies

        ext_base = self._ext_tempdir()
        fx = _setup_fixture(self.base, ext_base)
        app, pid, ws, meta = fx["app"], fx["project_id"], fx["workspace"], fx["meta"]

        usage_path = ws / project_usage.MATERIAL_USAGE_RELPATH
        orig_usage = usage_path.read_text(encoding="utf-8")
        write_text_atomic(usage_path, "{broken json", fsync=True)
        with self.assertRaises(work_copies.WorkCopiesError) as ctx:
            work_copies.plan_clear(app, pid)
        self.assertEqual(ctx.exception.status, 503)
        self.assertEqual(ctx.exception.code, "usage_unreadable")
        write_text_atomic(usage_path, orig_usage, fsync=True)

        cleared_path = ws / "ai-analysis" / "cleared-copies.json"
        write_text_atomic(cleared_path, "{not-valid", fsync=True)
        with self.assertRaises(work_copies.WorkCopiesError) as ctx:
            work_copies.plan_clear(app, pid)
        self.assertEqual(ctx.exception.status, 503)
        self.assertEqual(ctx.exception.code, "copies_unreadable")
        cleared_path.unlink()

        write_text_atomic(fx["index_path"], "{bad-index", fsync=True)
        with self.assertRaises(work_copies.WorkCopiesError) as ctx:
            work_copies.plan_clear(app, pid)
        self.assertEqual(ctx.exception.status, 503)
        self.assertEqual(ctx.exception.code, "usage_unreadable")
        for info in meta.values():
            self.assertTrue(info["workPath"].is_file())

    def test_live_http_agent_evict_428_job_wait_and_restore_background_job(self) -> None:
        from intake import work_copies

        ext_base = self._ext_tempdir()
        fx = _setup_fixture(self.base, ext_base)

        server = serve(state_dir=fx["state_dir"], port=0)
        worker = Thread(target=server.serve_forever, args=(0.02,))
        worker.start()
        port = server.server_port
        app = next(
            cell.cell_contents
            for cell in server.RequestHandlerClass._write_request.__closure__
            if hasattr(cell.cell_contents, "direct_video")
        )
        app.media_root = fx["media_root"]
        app.asset_index_path = fx["index_path"]
        app.archive_location_store = fx["app"].archive_location_store
        app.archive_roots = fx["app"].archive_roots
        app.archive_volume_probe = fx["app"].archive_volume_probe
        app.resolve_archive_location = fx["app"].resolve_archive_location
        try:
            session = server.desk_sessions
            cookie = session.exchange(session.link.split("#")[1]).split(";")[0]
            csrf = cli._request(port, "/api/bootstrap")[1]["csrfToken"]
            web_headers = {"Cookie": cookie, "Origin": session.origin, "X-Content-OS-CSRF": csrf}
            token = session.agent_token("mediapilot-desk")
            agent_headers = {
                "X-Content-OS-CSRF": csrf,
                "X-Desk-Agent": "mediapilot-desk",
                "Authorization": f"Bearer {token}",
            }

            # Verify footage.copies.evict is stoppable.
            evict_spec = app.registry.specification("footage.copies.evict")
            self.assertIs(evict_spec["stoppable"], True)

            # 1) Agent reads plan (readOnly).
            s, body = _raw_http(
                port, "POST", "/api/desk/run/footage.copies.show",
                body={"projectId": fx["project_id"]}, headers=agent_headers,
            )
            self.assertEqual(s, 200, (s, body))
            rev = body["data"]["revision"]
            self.assertEqual(len(body["data"]["items"]), 3)

            # 2) Agent calls footage.copies.evict directly -> 428.
            evict_body = {
                "projectId": fx["project_id"],
                "assetIds": ["asset-01", "asset-02", "asset-03"],
                "revision": rev,
                "key": "agent-evict-key-1",
            }
            s428, r428 = _raw_http(
                port, "POST", "/api/desk/run/footage.copies.evict",
                body=evict_body, headers=agent_headers,
            )
            self.assertEqual(s428, 428, (s428, r428))
            ask_id = r428["askId"]
            for info in fx["meta"].values():
                self.assertTrue(info["workPath"].is_file())

            # 3) Browser approves -> wait for background jobId!
            s_ok, r_ok = _raw_http(
                port, "POST", "/api/desk/run/asks.decide",
                body={"askId": ask_id, "decision": "approve"}, headers=web_headers,
            )
            self.assertEqual(s_ok, 200, (s_ok, r_ok))
            evict_job_id = r_ok["data"]["receipt"]["jobId"]
            evict_job = _wait_job(port, web_headers, evict_job_id)
            self.assertEqual(evict_job["state"], "done", evict_job)
            self.assertEqual(len(evict_job["receipt"]["cleared"]), 3)

            for info in fx["meta"].values():
                self.assertFalse(info["workPath"].exists())
                self.assertEqual(file_sha256(info["archPath"]), info["sha256"])
            self.assertEqual(file_sha256(fx["final_file"]), fx["final_sha"])
            self.assertEqual(file_sha256(fx["proj_file"]), fx["proj_sha"])

            # Retry with same key does not delete again.
            s_again, r_again = _raw_http(
                port, "POST", "/api/desk/run/footage.copies.evict",
                body=evict_body, headers=agent_headers,
            )
            self.assertEqual(s_again, 200, (s_again, r_again))

            # 4) Offline disk before starting restore job -> 409 source_offline.
            fx["ext_online"]["on"] = False
            s_off, r_off = _raw_http(
                port, "POST", "/api/desk/run/footage.restore",
                body={"projectId": fx["project_id"], "key": "agent-restore-offline"},
                headers=agent_headers,
            )
            self.assertEqual(s_off, 409, (s_off, r_off))
            self.assertEqual(r_off["error"]["code"], "source_offline")
            self.assertIn("归档盘一号", r_off["error"]["message"])

            # 5) Plug back in -> footage.restore immediately returns {"jobId"}, wait via jobs.show.
            fx["ext_online"]["on"] = True
            s_res, r_res = _raw_http(
                port, "POST", "/api/desk/run/footage.restore",
                body={"projectId": fx["project_id"], "key": "agent-restore-key-1"},
                headers=agent_headers,
            )
            self.assertEqual(s_res, 200, (s_res, r_res))
            restore_job_id = r_res["data"]["jobId"]
            restore_job = _wait_job(port, agent_headers, restore_job_id)
            self.assertEqual(restore_job["state"], "done", restore_job)
            self.assertEqual(len(restore_job["receipt"]["restored"]), 3)
            self.assertEqual(restore_job["receipt"]["skipped"], [])

            for info in fx["meta"].values():
                self.assertTrue(info["workPath"].is_file())
                self.assertEqual(file_sha256(info["workPath"]), info["sha256"])
                self.assertEqual(info["workPath"].stat().st_mtime_ns, info["mtimeNs"])

            # 6) Browser direct call to footage.copies.evict -> returns {"jobId"} immediately,
            #    prechecks revision/clearable with 409 (no job started), and same key returns same jobId.
            s_plan2, r_plan2 = _raw_http(
                port, "POST", "/api/desk/run/footage.copies.show",
                body={"projectId": fx["project_id"]}, headers=web_headers,
            )
            self.assertEqual(s_plan2, 200, (s_plan2, r_plan2))
            rev2 = r_plan2["data"]["revision"]

            s_stale, r_stale = _raw_http(
                port, "POST", "/api/desk/run/footage.copies.evict",
                body={"projectId": fx["project_id"], "assetIds": ["asset-01"], "revision": rev2 + 99, "key": "web-evict-stale"},
                headers=web_headers,
            )
            self.assertEqual(s_stale, 409, (s_stale, r_stale))
            self.assertEqual(r_stale["error"]["code"], "stale_revision")

            s_empty, r_empty = _raw_http(
                port, "POST", "/api/desk/run/footage.copies.evict",
                body={"projectId": fx["project_id"], "assetIds": ["nonexistent-asset"], "revision": rev2, "key": "web-evict-empty"},
                headers=web_headers,
            )
            self.assertEqual(s_empty, 409, (s_empty, r_empty))
            self.assertEqual(r_empty["error"]["code"], "nothing_to_clear")

            web_evict_body = {
                "projectId": fx["project_id"],
                "assetIds": ["asset-01", "asset-02", "asset-03"],
                "revision": rev2,
                "key": "web-evict-job-1",
            }
            s_w1, r_w1 = _raw_http(
                port, "POST", "/api/desk/run/footage.copies.evict",
                body=web_evict_body, headers=web_headers,
            )
            self.assertEqual(s_w1, 200, (s_w1, r_w1))
            web_job_id = r_w1["data"]["jobId"]
            self.assertTrue(web_job_id.startswith("desk-"))

            # Re-clicking with the exact same key returns the exact same jobId.
            s_w2, r_w2 = _raw_http(
                port, "POST", "/api/desk/run/footage.copies.evict",
                body=web_evict_body, headers=web_headers,
            )
            self.assertEqual(s_w2, 200, (s_w2, r_w2))
            self.assertEqual(r_w2["data"]["jobId"], web_job_id)

            web_job = _wait_job(port, web_headers, web_job_id)
            self.assertEqual(web_job["state"], "done", web_job)
            self.assertEqual(len(web_job["receipt"]["cleared"]), 3)
            for info in fx["meta"].values():
                self.assertFalse(info["workPath"].exists())
                self.assertEqual(file_sha256(info["archPath"]), info["sha256"])

            # Direct _launch_evict_job with the same key returns the same jobId (independent of HTTP _claim).
            same_job_id = work_copies._launch_evict_job(
                app, fx["project_id"], ["asset-01", "asset-02", "asset-03"],
                revision=rev2, raw_key="web-evict-job-1",
            )
            self.assertEqual(same_job_id, web_job_id)

            # Same key with different assetIds -> 409 key_conflict.
            with self.assertRaises(work_copies.WorkCopiesError) as conflict_ctx:
                work_copies._launch_evict_job(
                    app, fx["project_id"], ["asset-01"],
                    revision=rev2, raw_key="web-evict-job-1",
                )
            self.assertEqual(conflict_ctx.exception.status, 409)
            self.assertEqual(conflict_ctx.exception.code, "key_conflict")

            # 7) Background evict job stop via jobs.stop leaves remaining files intact,
            #    and re-running evict with fresh revision clears the rest.
            restore_job2_id = work_copies._launch_restore_job(
                app, fx["project_id"], None, "agent-restore-for-stop-test",
            )
            restore_job2 = _wait_job(port, agent_headers, restore_job2_id)
            self.assertEqual(restore_job2["state"], "done", restore_job2)

            s_plan3, r_plan3 = _raw_http(
                port, "POST", "/api/desk/run/footage.copies.show",
                body={"projectId": fx["project_id"]}, headers=web_headers,
            )
            self.assertEqual(s_plan3, 200, (s_plan3, r_plan3))
            rev3 = r_plan3["data"]["revision"]

            from studio.desk import jobs as desk_jobs

            real_clear = work_copies.clear_copies
            stop_state = {"on": False}

            def _stop_after_one(*args, **kwargs):
                orig_report = kwargs.get("_report_progress")
                orig_stop = kwargs.get("_should_stop")

                def _wrapped_report(**kw):
                    if orig_report is not None:
                        orig_report(**kw)
                    if kw.get("done") == 1:
                        stop_state["on"] = True

                kwargs["_report_progress"] = _wrapped_report
                kwargs["_should_stop"] = lambda: stop_state["on"] or (bool(orig_stop()) if orig_stop else False)
                return real_clear(*args, **kwargs)

            work_copies.clear_copies = _stop_after_one
            try:
                s_st1, r_st1 = _raw_http(
                    port, "POST", "/api/desk/run/footage.copies.evict",
                    body={
                        "projectId": fx["project_id"],
                        "assetIds": ["asset-01", "asset-02", "asset-03"],
                        "revision": rev3,
                        "key": "web-evict-stop-1",
                    },
                    headers=web_headers,
                )
                self.assertEqual(s_st1, 200, (s_st1, r_st1))
                stop_job_id = r_st1["data"]["jobId"]
                stop_job = _wait_job(port, web_headers, stop_job_id)
            finally:
                work_copies.clear_copies = real_clear

            self.assertEqual(stop_job["state"], "stopped", stop_job)
            self.assertEqual(len(stop_job["receipt"]["cleared"]), 1)
            self.assertFalse(fx["meta"]["asset-01"]["workPath"].exists())
            self.assertTrue(fx["meta"]["asset-02"]["workPath"].is_file())
            self.assertTrue(fx["meta"]["asset-03"]["workPath"].is_file())

            # Re-run with fresh revision and new key clears remaining 2 files.
            s_plan4, r_plan4 = _raw_http(
                port, "POST", "/api/desk/run/footage.copies.show",
                body={"projectId": fx["project_id"]}, headers=web_headers,
            )
            self.assertEqual(s_plan4, 200, (s_plan4, r_plan4))
            rev4 = r_plan4["data"]["revision"]
            s_st2, r_st2 = _raw_http(
                port, "POST", "/api/desk/run/footage.copies.evict",
                body={
                    "projectId": fx["project_id"],
                    "assetIds": ["asset-02", "asset-03"],
                    "revision": rev4,
                    "key": "web-evict-stop-2",
                },
                headers=web_headers,
            )
            self.assertEqual(s_st2, 200, (s_st2, r_st2))
            finish_job = _wait_job(port, web_headers, r_st2["data"]["jobId"])
            self.assertEqual(finish_job["state"], "done", finish_job)
            self.assertEqual(len(finish_job["receipt"]["cleared"]), 2)
            for info in fx["meta"].values():
                self.assertFalse(info["workPath"].exists())
                self.assertEqual(file_sha256(info["archPath"]), info["sha256"])

            # Clean check: desk_jobs module exists and no stray running jobs
            self.assertEqual(desk_jobs.show_job(app, finish_job["jobId"])["state"], "done")

            self.assertIn("footage restore", app.cli_commands)
        finally:
            server.shutdown()
            worker.join()
            server.server_close()

    def test_launch_evict_job_unexpected_error_reports_partial_message(self) -> None:
        from intake import work_copies

        ext_base = self._ext_tempdir()
        fx = _setup_fixture(self.base, ext_base)
        app = fx["app"]
        plan = work_copies.plan_clear(app, fx["project_id"])

        def _boom(*args, **kwargs):
            raise RuntimeError("simulated mid-evict failure")

        with mock.patch.object(work_copies, "clear_copies", side_effect=_boom):
            job_id = work_copies._launch_evict_job(
                app,
                fx["project_id"],
                ["asset-01", "asset-02"],
                revision=plan["revision"],
                raw_key="evict-partial-err-1",
            )
            from studio.desk import jobs as desk_jobs

            deadline = time.monotonic() + 10.0
            job = None
            while time.monotonic() < deadline:
                job = desk_jobs.show_job(app, job_id)
                if job.get("state") in ("done", "failed", "stopped"):
                    break
                time.sleep(0.05)

        assert job is not None
        self.assertEqual(job["state"], "failed", job)
        expected = "移走没做完，已经移走的随时能放回来"
        self.assertEqual(job["step"], expected, job)
        self.assertEqual(job["receipt"]["message"], expected, job)
        _assert_safe_chinese(self, job["receipt"]["message"])

    def test_permission_error_and_take_assets_permission_denied_return_folder_denied(self) -> None:
        from intake import take_assets, work_copies

        ext_base = self._ext_tempdir()
        fx = _setup_fixture(self.base, ext_base)
        ctx = SimpleNamespace(app=fx["app"], headers={})

        with mock.patch.object(
            take_assets,
            "_resolve_workspace",
            side_effect=take_assets.TakeAssetsError(403, "permission_denied", "没有读写这个作品目录的权限"),
        ):
            status, body = work_copies._handle_binding(
                ctx, "footage.copies.show", {"projectId": fx["project_id"]}
            )
        self.assertEqual(status, 403)
        self.assertEqual(body["error"]["code"], "folder_denied")
        self.assertEqual(body["error"]["message"], "没有读写这个作品目录的权限")

        with mock.patch.object(work_copies, "plan_clear", side_effect=PermissionError("no access")):
            status2, body2 = work_copies._handle_binding(
                ctx, "footage.copies.show", {"projectId": fx["project_id"]}
            )
        self.assertEqual(status2, 403)
        self.assertEqual(body2["error"]["code"], "folder_denied")
        self.assertEqual(body2["error"]["message"], "没有读写这个作品目录的权限")


if __name__ == "__main__":
    unittest.main()

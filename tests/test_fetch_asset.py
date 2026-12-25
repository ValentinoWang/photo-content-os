"""Tests for F19 fetch_asset (footage.open): verified lookup, frame-exact cut, cache, and CLI."""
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
from fractions import Fraction
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

SYSTEM = Path(__file__).resolve().parents[1]
SCRIPTS = SYSTEM / "scripts"
if str(SYSTEM) not in sys.path:
    sys.path.insert(0, str(SYSTEM))
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from PIL import Image

from scripts.atomic_write import write_bytes_atomic, write_json_atomic
from scripts.intake import asset_library_index, fetch_asset, split_long_video
from scripts.media_ops import archive_rename
from studio.desk import cli
from studio.desk.sessions import agent_token, issue_session
from studio.project_store import ProjectStore
from studio.server import StudioApplication
from studio.settings.archive_location_config import (
    ArchiveLocationConfigStore,
    register_location,
)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _has_ffmpeg() -> bool:
    return shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def _make_video(
    path: Path,
    *,
    rate: str,
    duration: float,
    gop: int,
    size: str = "320x240",
    codec: str = "libx264",
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-nostdin", "-v", "error",
        "-f", "lavfi", "-i", f"testsrc2=size={size}:rate={rate}:duration={duration}",
        "-c:v", codec, "-pix_fmt", "yuv420p",
        "-preset", "ultrafast", "-crf", "23",
        "-g", str(gop), "-keyint_min", str(gop), "-sc_threshold", "0",
        "-bf", "0",
        "-movflags", "+faststart",
        "-an", "-y", str(path),
    ]
    subprocess.run(cmd, check=True)


def _make_photo(path: Path, color: tuple[int, int, int] = (40, 120, 200)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (64, 48), color)
    import io
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    write_bytes_atomic(path, buf.getvalue(), random_temp=True, cleanup="always")


def _decode_all_frame_md5s(path: Path) -> list[str]:
    return split_long_video._decode_window_md5s(path)


def _video_codec_and_packets(path: Path) -> tuple[str, list[str]]:
    probe = subprocess.run(
        [
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=codec_name",
            "-of", "default=nw=1:nk=1", str(path),
        ],
        capture_output=True, text=True, check=True,
    )
    codec = probe.stdout.strip()
    _, pkts = split_long_video._packet_md5s(path)
    return codec, [p.md5 for p in pkts]


def _count_decoded_frames(path: Path) -> int:
    proc = subprocess.run(
        [
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-count_frames", "-show_entries", "stream=nb_read_frames",
            "-of", "default=nw=1:nk=1", str(path),
        ],
        capture_output=True, text=True, check=True,
    )
    return int(proc.stdout.strip())


def _external_parent(fallback: Path) -> Path:
    shm = Path("/dev/shm")
    if shm.is_dir() and os.access(shm, os.W_OK):
        return shm
    return fallback


class FetchAssetTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="fetch-asset-")
        self.root = Path(self._tmp.name).resolve()
        self.home_dir = self.root / "home"
        self.state_dir = self.root / "state"
        self.media_root = self.root / "media"
        self.cache_dir = self.root / "fetch-cache"
        ext_parent = _external_parent(self.root)
        self._ext_tmp = tempfile.TemporaryDirectory(prefix="fetch-ext-", dir=ext_parent)
        self.ext_root = Path(self._ext_tmp.name).resolve() / "T7-Archive"
        for d in (self.home_dir, self.state_dir, self.media_root, self.cache_dir, self.ext_root):
            d.mkdir(parents=True, exist_ok=True)

        self._env = mock.patch.dict(
            os.environ,
            {
                "HOME": str(self.home_dir),
                "USERPROFILE": str(self.home_dir),
                "LOCAL_MEDIA_ROOT": str(self.media_root),
            },
        )
        self._env.start()

        self.store = ProjectStore(self.state_dir)
        self.app = StudioApplication(self.store)
        self.app.media_root = self.media_root
        self.app.fetch_cache_dir = self.cache_dir
        self.ext_online = True
        self.ext_label = "T7素材盘"

        def probe(path: Path):
            resolved = Path(path).resolve()
            if resolved == self.media_root.resolve():
                return {"volumeId": "vol-local", "availableBytes": 50 * 1024 ** 3}
            if resolved == self.ext_root.resolve() and self.ext_online:
                return {"volumeId": "vol-ext-t7", "availableBytes": 50 * 1024 ** 3}
            return None

        self.app.archive_volume_probe = probe
        self.app.archive_roots = {}
        reg = register_location(
            self.app,
            folder_ref="t7-ref",
            volume_id="vol-ext-t7",
            revision=0,
            label=self.ext_label,
            is_browser=True,
            folder_resolver=lambda _app, _ref: self.ext_root,
            volume_probe=probe,
            local_root=self.media_root,
        )
        self.ext_loc_id = reg["location"]["id"]
        self.app.archive_roots[self.ext_loc_id] = self.ext_root

        # Save an empty initial index.
        asset_library_index.save_index(self.app.asset_index_path, asset_library_index.empty_index())

    def tearDown(self) -> None:
        try:
            self.app.review_jobs.close()
            self.app.video_workflow.close()
        finally:
            self._env.stop()
            self._ext_tmp.cleanup()
            self._tmp.cleanup()

    def _add_asset(
        self,
        asset_id: str,
        *,
        rel: str,
        sha: str,
        size: int,
        category: str = "video",
        title: str | None = None,
        locations: list[dict[str, object]],
        source_project: str | None = None,
        usage: dict[str, object] | None = None,
        extra: dict[str, object] | None = None,
    ) -> dict[str, object]:
        idx = asset_library_index.load_index(self.app.asset_index_path)
        payload: dict[str, object] = {
            "asset_id": asset_id,
            "title": title or Path(rel).name,
            "category": category,
            "public_status": "internal",
            "card_path": f"cards/{asset_id}.asset.md",
            "icloud_copy": None,
            "source_project": source_project,
            "source": "batch:test",
            "source_relative_path": rel,
            "source_sha256": sha,
            "source_size": size,
            "notes": "",
            "tags": [],
            "uses": [],
            "cuts": [],
            "locations": locations,
        }
        if usage is not None:
            payload["usage"] = usage
        if extra:
            payload.update(extra)
        idx, asset = asset_library_index.upsert_asset(idx, payload)
        asset_library_index.save_index(self.app.asset_index_path, idx)
        return asset

    def _start_live_server(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), self.app.handler())
        port = server.server_address[1]
        base = f"http://127.0.0.1:{port}"
        self.app.video_workflow.origin = base
        self.app.server = server
        server.desk_sessions = issue_session(self.state_dir, base + "/")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        return server, port, thread

    def _stop_live_server(self, server, thread) -> None:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    def test_cli_open_mac_and_external_disk_only(self) -> None:
        local_rel = "2026-12/local_clip.jpg"
        local_file = self.media_root / local_rel
        _make_photo(local_file)
        local_sha = _sha256_file(local_file)
        self._add_asset(
            "asset-mac-1",
            rel=local_rel,
            sha=local_sha,
            size=local_file.stat().st_size,
            category="photo",
            locations=[{"path": local_rel, "locationId": "local", "kind": "original", "sha256": local_sha}],
        )

        ext_rel = "2026-12/ext_only.jpg"
        ext_file = self.ext_root / ext_rel
        _make_photo(ext_file, color=(200, 80, 40))
        ext_sha = _sha256_file(ext_file)
        self._add_asset(
            "asset-ext-1",
            rel=ext_rel,
            sha=ext_sha,
            size=ext_file.stat().st_size,
            category="photo",
            locations=[
                {"path": "cloud/ext_only.jpg", "locationId": "cloud", "kind": "original", "sha256": ext_sha},
                {"path": ext_rel, "locationId": self.ext_loc_id, "kind": "original", "sha256": ext_sha},
            ],
        )

        # CLI reads session token from HOME/.photo-content-os/studio
        cli_state = self.home_dir / ".photo-content-os" / "studio"
        server, port, thread = self._start_live_server()
        try:
            # Point CLI state to the live server's state dir via patching _state.
            with mock.patch.object(cli, "_state", return_value=self.state_dir), \
                 mock.patch.object(cli, "_spawn", side_effect=AssertionError("must not respawn")):
                import io
                from contextlib import redirect_stdout

                for aid, expected_path, expected_sha, expected_from, expected_label in (
                    ("asset-mac-1", local_file.resolve(), local_sha, "mac", None),
                    ("asset-ext-1", ext_file.resolve(), ext_sha, "disk", self.ext_label),
                ):
                    buf = io.StringIO()
                    with redirect_stdout(buf):
                        rc = cli.main(["footage", "open", aid], port=port)
                    self.assertEqual(rc, 0, buf.getvalue())
                    body = json.loads(buf.getvalue())
                    self.assertTrue(body["ok"])
                    data = body["data"]
                    self.assertEqual(data["assetId"], aid)
                    self.assertEqual(Path(data["path"]).resolve(), expected_path)
                    self.assertTrue(Path(data["path"]).is_file())
                    self.assertEqual(_sha256_file(Path(data["path"])), expected_sha)
                    self.assertEqual(data["sha256"], expected_sha)
                    self.assertEqual(data["from"], expected_from)
                    self.assertEqual(data["diskLabel"], expected_label)
                    self.assertFalse(data["cached"])
        finally:
            self._stop_live_server(server, thread)

    def test_cut_2997_and_60_fps_frame_exact_no_reencode_and_cached(self) -> None:
        if not _has_ffmpeg():
            self.skipTest("ffmpeg/ffprobe unavailable")

        for label, rate, gop in (("2997", "30000/1001", 45), ("60", "60", 90)):
            with self.subTest(fps=label):
                rel = f"2026-12/clip_{label}.mp4"
                src = self.media_root / rel
                _make_video(src, rate=rate, duration=7.0, gop=gop)
                src_sha = _sha256_file(src)
                aid = f"asset-vid-{label}"
                self._add_asset(
                    aid,
                    rel=rel,
                    sha=src_sha,
                    size=src.stat().st_size,
                    category="video",
                    locations=[{"path": rel, "locationId": "local", "kind": "original", "sha256": src_sha}],
                )

                res1 = fetch_asset.fetch_asset(
                    self.app,
                    aid,
                    from_ms=2000,
                    to_ms=5000,
                )
                self.assertFalse(res1["cached"])
                self.assertEqual(res1["from"], "mac")
                out_path = Path(res1["path"])
                self.assertTrue(out_path.is_file())
                self.assertEqual(out_path.parent.resolve(), self.cache_dir.resolve())
                self.assertTrue(out_path.name.startswith(src_sha[:32] + "-"))
                self.assertEqual(res1["bytes"], out_path.stat().st_size)
                self.assertEqual(res1["sha256"], _sha256_file(out_path))

                # Verify exact frame alignment against source decoded frames.
                probe = split_long_video._probe_media(src)
                sf = split_long_video._frame_index_for_pts(probe.frames, Fraction(2000, 1000))
                ef = split_long_video._frame_index_for_pts(probe.frames, Fraction(5000, 1000))
                self.assertEqual(res1["startFrame"], sf)
                self.assertEqual(res1["endFrame"], ef)

                # Confirm video codec unchanged and compressed packet MD5s match source slice.
                src_codec, src_pkts = _video_codec_and_packets(src)
                out_codec, out_pkts = _video_codec_and_packets(out_path)
                self.assertEqual(out_codec, src_codec)
                # Packet copy starts from preceding keyframe; the requested window's packets must be exact.
                src_window_pkts = src_pkts[sf:ef]
                self.assertTrue(
                    len(out_pkts) >= len(src_window_pkts)
                    and out_pkts[-len(src_window_pkts):] == src_window_pkts,
                    f"{label}: compressed video packets differ (possible re-encode)",
                )

                # Confirm decoded first and last frames match source frames sf and ef-1.
                src_md5s = _decode_all_frame_md5s(src)
                out_md5s = _decode_all_frame_md5s(out_path)
                self.assertGreater(len(out_md5s), 0)
                self.assertEqual(out_md5s[0], src_md5s[sf], f"{label}: first frame mismatch")
                self.assertEqual(out_md5s[-1], src_md5s[ef - 1], f"{label}: last frame mismatch")

                # Second call for the exact same segment must hit cache without re-cutting.
                with mock.patch.object(
                    split_long_video,
                    "_cut_with_ffmpeg",
                    side_effect=AssertionError("second fetch must hit cache"),
                ):
                    res2 = fetch_asset.fetch_asset(self.app, aid, from_ms=2000, to_ms=5000)
                self.assertTrue(res2["cached"])
                self.assertEqual(res2["path"], res1["path"])
                self.assertEqual(res2["sha256"], res1["sha256"])

    def test_drive_offline_and_preview_mode(self) -> None:
        ext_rel = "2026-12/offline_clip.jpg"
        ext_file = self.ext_root / ext_rel
        _make_photo(ext_file, color=(10, 200, 10))
        ext_sha = _sha256_file(ext_file)

        preview_rel = "proxies/offline_clip_preview.jpg"
        preview_file = self.media_root / preview_rel
        _make_photo(preview_file, color=(10, 120, 10))
        preview_sha = _sha256_file(preview_file)

        self._add_asset(
            "asset-offline-preview",
            rel=ext_rel,
            sha=ext_sha,
            size=ext_file.stat().st_size,
            category="photo",
            locations=[
                {"path": ext_rel, "locationId": self.ext_loc_id, "kind": "original", "sha256": ext_sha},
                {"path": preview_rel, "locationId": "local", "kind": "proxy", "sha256": preview_sha, "size": preview_file.stat().st_size},
            ],
        )
        ext_rel2 = "2026-12/offline_clip_nopreview.jpg"
        ext_file2 = self.ext_root / ext_rel2
        _make_photo(ext_file2, color=(12, 180, 12))
        ext_sha2 = _sha256_file(ext_file2)
        self._add_asset(
            "asset-offline-nopreview",
            rel=ext_rel2,
            sha=ext_sha2,
            size=ext_file2.stat().st_size,
            category="photo",
            locations=[
                {"path": ext_rel2, "locationId": self.ext_loc_id, "kind": "original", "sha256": ext_sha2},
            ],
        )

        # Unplug external disk by renaming folder away and returning None from probe.
        moved = self.ext_root.with_name("T7-Archive-unplugged")
        self.ext_root.rename(moved)
        self.ext_online = False

        # Without --preview: non-zero exit code, 409 drive_offline, message names the drive.
        with self.assertRaises(fetch_asset.FetchAssetError) as ctx:
            fetch_asset.fetch_asset(self.app, "asset-offline-preview")
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(ctx.exception.code, "drive_offline")
        self.assertEqual(ctx.exception.message, f"在「{self.ext_label}」上，插上再取")
        self.assertEqual(ctx.exception.data.get("path"), str(preview_file.resolve()))
        self.assertEqual(ctx.exception.data.get("from"), "preview")

        # Via CLI without --preview: non-zero exit code and drive label in error.say.
        server, port, thread = self._start_live_server()
        try:
            with mock.patch.object(cli, "_state", return_value=self.state_dir), \
                 mock.patch.object(cli, "_spawn", side_effect=AssertionError("must not respawn")):
                import io
                from contextlib import redirect_stdout

                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = cli.main(["footage", "open", "asset-offline-preview"], port=port)
                self.assertNotEqual(rc, 0)
                body = json.loads(buf.getvalue())
                self.assertFalse(body["ok"])
                self.assertEqual(body["error"]["code"], "drive_offline")
                self.assertIn(self.ext_label, body["error"]["say"])
                self.assertEqual(body["data"]["from"], "preview")
                self.assertEqual(Path(body["data"]["path"]).resolve(), preview_file.resolve())

                # With --preview: exit code 0, returns preview path.
                buf2 = io.StringIO()
                with redirect_stdout(buf2):
                    rc2 = cli.main(["footage", "open", "asset-offline-preview", "--preview"], port=port)
                self.assertEqual(rc2, 0, buf2.getvalue())
                body2 = json.loads(buf2.getvalue())
                self.assertTrue(body2["ok"])
                self.assertEqual(body2["data"]["from"], "preview")
                self.assertEqual(Path(body2["data"]["path"]).resolve(), preview_file.resolve())
                self.assertEqual(body2["data"]["sha256"], preview_sha)
                self.assertEqual(body2["data"]["diskLabel"], self.ext_label)

                # Without preview even with --preview: 409 drive_offline.
                buf3 = io.StringIO()
                with redirect_stdout(buf3):
                    rc3 = cli.main(["footage", "open", "asset-offline-nopreview", "--preview"], port=port)
                self.assertNotEqual(rc3, 0)
                body3 = json.loads(buf3.getvalue())
                self.assertEqual(body3["error"]["code"], "drive_offline")
                self.assertIn(self.ext_label, body3["error"]["say"])
        finally:
            self._stop_live_server(server, thread)

    def test_cache_eviction_lru_respects_active_window_format_and_symlinks(self) -> None:
        limit = 10 * 1024 * 1024  # 10 MB
        now = 1_700_000_000.0

        def make_cache_file(name: str, size_bytes: int, mtime: float) -> Path:
            p = self.cache_dir / name
            p.write_bytes(b"x" * size_bytes)
            os.utime(p, (mtime, mtime))
            return p

        # Archived original must never be touched.
        orig = self.media_root / "2026-12/orig.mp4"
        orig.parent.mkdir(parents=True, exist_ok=True)
        orig.write_bytes(b"o" * 4096)

        # Foreign file and symlink inside cache dir must never be touched.
        foreign = self.cache_dir / "notes.txt"
        foreign.write_bytes(b"do-not-delete")
        target = self.root / "outside.mp4"
        target.write_bytes(b"outside")
        link_name = f"{'9' * 32}-0-1000.mp4"
        symlink = self.cache_dir / link_name
        symlink.symlink_to(target)

        # 3 cache entries of 4 MB each = 12 MB (> 10 MB limit)
        oldest = make_cache_file(f"{'a' * 32}-0-1000.mp4", 4 * 1024 * 1024, now - 3600)
        active = make_cache_file(f"{'b' * 32}-0-1000.mp4", 4 * 1024 * 1024, now - 120)
        recent = make_cache_file(f"{'c' * 32}-0-1000.mp4", 4 * 1024 * 1024, now - 60)

        meta = {
            "version": 1,
            "entries": {
                oldest.name: now - 3600,
                active.name: now - 120,
                recent.name: now - 60,
            },
        }
        write_json_atomic(self.cache_dir / ".fetch-meta.json", meta, random_temp=True, cleanup="always")

        fetch_asset._evict_cache(
            self.cache_dir,
            limit_bytes=limit,
            active_window_seconds=600,
            protect_names={recent.name},
            now=now,
        )

        self.assertFalse(oldest.exists(), "oldest unused file should be evicted")
        self.assertTrue(active.exists(), "file used within 10 minutes must not be evicted")
        self.assertTrue(recent.exists(), "just-returned file must not be evicted")
        self.assertTrue(foreign.exists(), "non-cache-format file must not be touched")
        self.assertTrue(symlink.is_symlink() and target.exists(), "symlink must not be followed or removed")
        self.assertTrue(orig.exists(), "archived original must remain intact")

        # When all remaining files are active, even over limit, active files must stay.
        extra_active = make_cache_file(f"{'d' * 32}-0-1000.mp4", 4 * 1024 * 1024, now - 30)
        meta["entries"][extra_active.name] = now - 30
        write_json_atomic(self.cache_dir / ".fetch-meta.json", meta, random_temp=True, cleanup="always")
        fetch_asset._evict_cache(
            self.cache_dir,
            limit_bytes=limit,
            active_window_seconds=600,
            protect_names={extra_active.name},
            now=now,
        )
        self.assertTrue(active.exists())
        self.assertTrue(recent.exists())
        self.assertTrue(extra_active.exists())

    def test_renamed_asset_f07_remains_fetchable_by_id(self) -> None:
        rel = "2026-12/IMG_0001.jpg"
        photo = self.media_root / rel
        _make_photo(photo, color=(90, 90, 220))
        sha = _sha256_file(photo)
        aid = "asset-rename-1"
        self._add_asset(
            aid,
            rel=rel,
            sha=sha,
            size=photo.stat().st_size,
            category="photo",
            locations=[{"path": rel, "locationId": "local", "kind": "original", "sha256": sha}],
        )

        plan = archive_rename.plan_names(self.app, [{"assetId": aid, "what": "晚霞海边"}], mode="names")
        archive_rename.apply_names(self.app, plan["planId"], key="k-f19-rename")

        res = fetch_asset.fetch_asset(self.app, aid)
        self.assertEqual(res["assetId"], aid)
        self.assertEqual(res["from"], "mac")
        self.assertEqual(res["sha256"], sha)
        new_path = Path(res["path"])
        self.assertTrue(new_path.is_file())
        self.assertNotEqual(new_path.name, "IMG_0001.jpg")
        self.assertEqual(_sha256_file(new_path), sha)

    def test_work_copy_fallback_and_fingerprint_cache_reuse(self) -> None:
        ws = self.root / "work-project"
        work_rel = "unclassified/2026-12/work_only.jpg"
        work_file = ws / work_rel
        _make_photo(work_file, color=(220, 180, 40))
        sha = _sha256_file(work_file)
        proj = self.store.create_project(title="我的作品", local_workspace=str(ws))

        aid = "asset-work-1"
        self._add_asset(
            aid,
            rel="2026-12/work_only.jpg",
            sha=sha,
            size=work_file.stat().st_size,
            category="photo",
            locations=[{"path": "2026-12/work_only.jpg", "locationId": "local", "kind": "original", "sha256": sha}],
            usage={"added": [{"projectId": proj["id"], "projectTitle": "我的作品", "at": "2026-12-25T00:00:00Z", "receiptId": "r1"}], "used": []},
        )

        import media as media_mod
        media_mod._SHA256_CACHE.clear()
        orig_hash = media_mod.file_sha256
        calls = 0

        def counting_hash(path, *args, **kwargs):
            nonlocal calls
            calls += 1
            return orig_hash(path, *args, **kwargs)

        with mock.patch.object(media_mod, "file_sha256", side_effect=counting_hash):
            r1 = fetch_asset.fetch_asset(self.app, aid)
            r2 = fetch_asset.fetch_asset(self.app, aid)

        self.assertEqual(r1["from"], "work")
        self.assertEqual(Path(r1["path"]).resolve(), work_file.resolve())
        self.assertEqual(r2["sha256"], sha)
        self.assertEqual(calls, 1, "unchanged file must reuse cached_file_sha256 without re-reading")

    def test_photo_range_and_errors_distinguish_missing_vs_unreadable(self) -> None:
        rel = "2026-12/p.jpg"
        p = self.media_root / rel
        _make_photo(p)
        sha = _sha256_file(p)
        self._add_asset(
            "asset-photo-range",
            rel=rel,
            sha=sha,
            size=p.stat().st_size,
            category="photo",
            locations=[{"path": rel, "locationId": "local", "kind": "original", "sha256": sha}],
        )

        with self.assertRaises(fetch_asset.FetchAssetError) as ctx_range:
            fetch_asset.fetch_asset(self.app, "asset-photo-range", from_ms=0, to_ms=1000)
        self.assertEqual(ctx_range.exception.status, 422)
        self.assertEqual(ctx_range.exception.code, "invalid_range")

        with self.assertRaises(fetch_asset.FetchAssetError) as ctx_half:
            fetch_asset.fetch_asset(self.app, "asset-photo-range", from_ms=1000)
        self.assertEqual(ctx_half.exception.status, 422)
        self.assertEqual(ctx_half.exception.code, "invalid_range")

        with self.assertRaises(fetch_asset.FetchAssetError) as ctx_missing:
            fetch_asset.fetch_asset(self.app, "does-not-exist")
        self.assertEqual(ctx_missing.exception.status, 404)
        self.assertEqual(ctx_missing.exception.code, "asset_not_found")

        # Corrupt index -> 503 asset_unreadable, NOT 404 asset_not_found.
        write_bytes_atomic(self.app.asset_index_path, b"{not-json", random_temp=True, cleanup="always")
        with self.assertRaises(fetch_asset.FetchAssetError) as ctx_bad:
            fetch_asset.fetch_asset(self.app, "asset-photo-range")
        self.assertEqual(ctx_bad.exception.status, 503)
        self.assertEqual(ctx_bad.exception.code, "asset_unreadable")

    def test_in_process_fingerprint_cache_reuse_and_change_detection(self) -> None:
        orig_rel = "2026-12/inproc_orig.jpg"
        orig_file = self.media_root / orig_rel
        _make_photo(orig_file, color=(15, 160, 220))
        orig_sha = _sha256_file(orig_file)
        orig_size = orig_file.stat().st_size
        self._add_asset(
            "asset-inproc-orig",
            rel=orig_rel,
            sha=orig_sha,
            size=orig_size,
            category="photo",
            locations=[{"path": orig_rel, "locationId": "local", "kind": "original", "sha256": orig_sha}],
        )

        import media as media_mod
        media_mod._SHA256_CACHE.clear()
        orig_hash = media_mod.file_sha256
        calls = 0

        def counting_hash(path, *args, **kwargs):
            nonlocal calls
            calls += 1
            return orig_hash(path, *args, **kwargs)

        with mock.patch.object(media_mod, "file_sha256", side_effect=counting_hash):
            r1 = fetch_asset.fetch_asset(self.app, "asset-inproc-orig")
            r2 = fetch_asset.fetch_asset(self.app, "asset-inproc-orig")
        self.assertEqual(r1["from"], "mac")
        self.assertEqual(r1["sha256"], orig_sha)
        self.assertEqual(r2["sha256"], orig_sha)
        self.assertEqual(calls, 1, "second fetch in same process must reuse cached_file_sha256")
        self.assertFalse((self.cache_dir / ".fingerprints.json").exists())

        # Flip 1 byte with identical size and newer mtime -> must recompute AND fail to fetch.
        st_before = orig_file.stat()
        raw = bytearray(orig_file.read_bytes())
        raw[len(raw) // 2] ^= 0xFF
        self.assertEqual(len(raw), st_before.st_size)
        write_bytes_atomic(orig_file, bytes(raw), random_temp=True, cleanup="always")
        os.utime(orig_file, (st_before.st_atime + 5, st_before.st_mtime + 5))

        with mock.patch.object(media_mod, "file_sha256", side_effect=counting_hash):
            with self.assertRaises(fetch_asset.FetchAssetError) as ctx_changed:
                fetch_asset.fetch_asset(self.app, "asset-inproc-orig")
        self.assertEqual(calls, 2, "changed file with same size and new mtime must re-hash")
        self.assertEqual(ctx_changed.exception.status, 404)
        self.assertEqual(ctx_changed.exception.code, "asset_not_found")

    def test_unreadable_location_registry_returns_503_when_missing_else_serves_mac(self) -> None:
        mac_rel = "2026-12/reg_bad_mac.jpg"
        mac_file = self.media_root / mac_rel
        _make_photo(mac_file, color=(30, 140, 220))
        mac_sha = _sha256_file(mac_file)
        self._add_asset(
            "asset-reg-mac",
            rel=mac_rel,
            sha=mac_sha,
            size=mac_file.stat().st_size,
            category="photo",
            locations=[{"path": mac_rel, "locationId": "local", "kind": "original", "sha256": mac_sha}],
        )
        self._add_asset(
            "asset-reg-missing",
            rel="2026-12/reg_bad_ext_missing.jpg",
            sha="a" * 64,
            size=1234,
            category="photo",
            locations=[{"path": "2026-12/reg_bad_ext_missing.jpg", "locationId": self.ext_loc_id, "kind": "original", "sha256": "a" * 64}],
        )

        # Corrupt the archive location config JSON.
        write_bytes_atomic(self.app.archive_location_store.config_path, b"{not-json", random_temp=True, cleanup="always")

        # 1) Asset present on Mac still succeeds despite corrupt location registry.
        with self.assertLogs(fetch_asset.LOGGER, level="WARNING") as logs_mac:
            res_mac = fetch_asset.fetch_asset(self.app, "asset-reg-mac")
        self.assertEqual(res_mac["from"], "mac")
        self.assertEqual(res_mac["sha256"], mac_sha)
        self.assertTrue(any("外接盘登记读不到" in msg for msg in logs_mac.output))
        self.assertFalse(any(str(self.root) in msg for msg in logs_mac.output))

        # 2) Asset missing from Mac and works returns 503 (NOT 404 or 409).
        with self.assertLogs(fetch_asset.LOGGER, level="WARNING") as logs_missing:
            with self.assertRaises(fetch_asset.FetchAssetError) as ctx_err:
                fetch_asset.fetch_asset(self.app, "asset-reg-missing")
        self.assertEqual(ctx_err.exception.status, 503)
        self.assertEqual(ctx_err.exception.code, "asset_unreadable")
        self.assertEqual(ctx_err.exception.message, "外接盘登记读不到，没法确认在哪块盘上")
        self.assertTrue(any("外接盘登记读不到" in msg for msg in logs_missing.output))
        self.assertFalse(any(str(self.root) in msg for msg in logs_missing.output))

    def test_unreadable_project_list_returns_503_when_missing_else_serves_mac(self) -> None:
        mac_rel = "2026-12/work_bad_mac.jpg"
        mac_file = self.media_root / mac_rel
        _make_photo(mac_file, color=(90, 200, 110))
        mac_sha = _sha256_file(mac_file)
        self._add_asset(
            "asset-worklist-mac",
            rel=mac_rel,
            sha=mac_sha,
            size=mac_file.stat().st_size,
            category="photo",
            locations=[{"path": mac_rel, "locationId": "local", "kind": "original", "sha256": mac_sha}],
        )
        self._add_asset(
            "asset-worklist-missing",
            rel="2026-12/work_bad_missing.jpg",
            sha="b" * 64,
            size=2345,
            category="photo",
            locations=[{"path": "2026-12/work_bad_missing.jpg", "locationId": "local", "kind": "original", "sha256": "b" * 64}],
        )

        # Corrupt creative-projects.json.
        write_bytes_atomic(self.store.path, b"{not-json", random_temp=True, cleanup="always")

        # 1) Asset present on Mac still succeeds despite corrupt project list.
        res_mac = fetch_asset.fetch_asset(self.app, "asset-worklist-mac")
        self.assertEqual(res_mac["from"], "mac")
        self.assertEqual(res_mac["sha256"], mac_sha)

        # 2) Asset missing elsewhere returns 503 (NOT 404).
        with self.assertLogs(fetch_asset.LOGGER, level="WARNING") as logs_missing:
            with self.assertRaises(fetch_asset.FetchAssetError) as ctx_err:
                fetch_asset.fetch_asset(self.app, "asset-worklist-missing")
        self.assertEqual(ctx_err.exception.status, 503)
        self.assertEqual(ctx_err.exception.code, "asset_unreadable")
        self.assertEqual(ctx_err.exception.message, "作品清单读不到，没法确认作品里有没有")
        self.assertTrue(any("作品清单读不到" in msg for msg in logs_missing.output))
        self.assertFalse(any(str(self.root) in msg for msg in logs_missing.output))

    def test_unreadable_single_work_workspace_skips_and_finds_other_work(self) -> None:
        from studio.project_store import ProjectStoreError

        ws_bad = self.root / "work-bad"
        ws_good = self.root / "work-good"
        ws_bad.mkdir(parents=True, exist_ok=True)
        rel = "2026-12/in_good_work.jpg"
        good_file = ws_good / rel
        _make_photo(good_file, color=(220, 120, 60))
        sha = _sha256_file(good_file)

        proj_bad = self.store.create_project(title="坏目录作品", local_workspace=str(ws_bad))
        proj_good = self.store.create_project(title="好目录作品", local_workspace=str(ws_good))
        self._add_asset(
            "asset-skip-bad-work",
            rel=rel,
            sha=sha,
            size=good_file.stat().st_size,
            category="photo",
            locations=[{"path": rel, "locationId": "local", "kind": "original", "sha256": sha}],
            usage={
                "added": [{"projectId": proj_bad["id"], "projectTitle": "坏目录作品", "at": "2026-12-25T00:00:00Z", "receiptId": "rb"}],
                "used": [],
            },
        )

        orig_ws_path = self.store.local_workspace_path

        def flaky_ws_path(pid: str) -> Path:
            if pid == proj_bad["id"]:
                raise ProjectStoreError("workspace_not_found", f"路径不可用 {ws_bad}")
            return orig_ws_path(pid)

        with mock.patch.object(self.store, "local_workspace_path", side_effect=flaky_ws_path):
            with self.assertLogs(fetch_asset.LOGGER, level="WARNING") as logs:
                res = fetch_asset.fetch_asset(self.app, "asset-skip-bad-work")
        self.assertEqual(res["from"], "work")
        self.assertEqual(Path(res["path"]).resolve(), good_file.resolve())
        self.assertEqual(res["sha256"], sha)
        self.assertTrue(any("跳过该作品" in msg for msg in logs.output))
        self.assertFalse(any(str(self.root) in msg for msg in logs.output))
        self.assertNotEqual(proj_bad["id"], proj_good["id"])


if __name__ == "__main__":
    unittest.main()

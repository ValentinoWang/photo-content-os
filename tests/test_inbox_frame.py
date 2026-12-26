"""Tests for inbox frame extraction, HDR tonemapping, fallback lookup, and HTTP routes."""
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

SYSTEM = Path(__file__).resolve().parents[1]
SCRIPTS = SYSTEM / "scripts"
if str(SYSTEM) not in sys.path:
    sys.path.insert(0, str(SYSTEM))
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from PIL import Image, ImageDraw, ImageStat

from scripts.atomic_write import write_bytes_atomic, write_json_atomic
from scripts.intake import inbox_frame
from scripts.intake.asset_library_index import LEGACY_VERSION, empty_index, save_index, upsert_asset
from studio._project_paths import ProjectStoreError
from studio.constants import TRASH_RECEIPT_SCHEMA_VERSION
from studio.desk.sessions import agent_token, issue_session
from studio.project_store import ProjectStore
from studio.server import StudioApplication


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    return _sha256_bytes(path.read_bytes())


def _has_ffmpeg() -> bool:
    return shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def _make_portrait_exif_jpeg(path: Path) -> None:
    """Create a 640x320 landscape raster tagged with EXIF Orientation=6 (90 CW -> 320x640 portrait)."""
    img = Image.new("RGB", (640, 320), (30, 120, 220))
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, 0, 160, 320), fill=(240, 60, 60))
    exif = Image.Exif()
    exif[274] = 6  # Orientation: Rotate 90 CW
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=92, exif=exif.tobytes())
    write_bytes_atomic(path, buf.getvalue(), random_temp=True, cleanup="always")


def _make_black_then_sharp_video(path: Path) -> None:
    """Create a 4s video: 0-1.5s black, 1.5-2.7s crisp checkerboard, 2.7-4.0s solid gray."""
    # Concatenate three segments with identical codec/size/fps.
    work = path.parent
    seg1 = work / "_seg_black.mp4"
    seg2 = work / "_seg_sharp.mp4"
    seg3 = work / "_seg_flat.mp4"
    lst = work / "_concat.txt"

    sharp_png = work / "_sharp.png"
    img = Image.new("RGB", (320, 240), (20, 20, 20))
    draw = ImageDraw.Draw(img)
    step = 16
    for y in range(0, 240, step):
        for x in range(0, 320, step):
            color = (245, 245, 245) if ((x // step) + (y // step)) % 2 == 0 else (15, 15, 15)
            draw.rectangle((x, y, x + step - 1, y + step - 1), fill=color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    write_bytes_atomic(sharp_png, buf.getvalue(), random_temp=True, cleanup="always")

    common = ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "24", "-g", "12", "-an", "-y"]
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "color=black:s=320x240:d=1.5:r=24", *common, str(seg1)], check=True)
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-loop", "1", "-t", "1.2", "-i", str(sharp_png), *common, str(seg2)], check=True)
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "color=gray:s=320x240:d=1.3:r=24", *common, str(seg3)], check=True)
    write_bytes_atomic(lst, f"file '{seg1.name}'\nfile '{seg2.name}'\nfile '{seg3.name}'\n".encode("utf-8"), random_temp=True, cleanup="always")
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", "-movflags", "+faststart", "-y", str(path)], check=True)


def _make_red_then_blue_video(path: Path) -> None:
    """Create a 4s video: 0-2s solid red, 2-4s solid blue."""
    work = path.parent
    seg_red = work / "_seg_red.mp4"
    seg_blue = work / "_seg_blue.mp4"
    lst = work / "_concat_rb.txt"
    common = ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "24", "-g", "12", "-an", "-y"]
    subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "color=red:s=320x240:d=2.0:r=24", *common, str(seg_red)],
        check=True,
    )
    subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "color=blue:s=320x240:d=2.0:r=24", *common, str(seg_blue)],
        check=True,
    )
    write_bytes_atomic(
        lst,
        f"file '{seg_red.name}'\nfile '{seg_blue.name}'\n".encode("utf-8"),
        random_temp=True,
        cleanup="always",
    )
    subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", "-movflags", "+faststart", "-y", str(path)],
        check=True,
    )


def _make_hdr_video(path: Path) -> None:
    """Create a 2s 10-bit PQ BT.2020 test video."""
    # Draw vivid colored bars in 10-bit PQ/bt2020 so tonemapping keeps contrast and color.
    cmd = [
        "ffmpeg", "-nostdin", "-v", "error",
        "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=24:duration=2",
        "-c:v", "libx264",
        "-pix_fmt", "yuv420p10le",
        "-color_primaries", "bt2020",
        "-color_trc", "smpte2084",
        "-colorspace", "bt2020nc",
        "-x264-params", "colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc",
        "-movflags", "+faststart",
        "-an", "-y", str(path),
    ]
    subprocess.run(cmd, check=True)


class InboxFrameTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="inbox-frame-")
        self.root = Path(self._tmp.name).resolve()
        self.state_dir = self.root / "state"
        self.media_root = self.root / "media"
        self.staging_dir = self.media_root / ".inbox"
        self.project_dir = self.media_root / "trip-2026"
        self.trash_dir = self.root / "trash"
        for directory in (self.state_dir, self.media_root, self.staging_dir, self.project_dir, self.trash_dir):
            directory.mkdir(parents=True, exist_ok=True)

        self._env = mock.patch.dict(os.environ, {"LOCAL_MEDIA_ROOT": str(self.media_root)})
        self._env.start()

        self.store = ProjectStore(self.state_dir)
        self.app = StudioApplication(self.store)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self.app.handler())
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.app.video_workflow.origin = self.base
        self.app.server = self.server
        self.server.desk_sessions = issue_session(self.state_dir, self.base + "/")
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()

        sessions = self.server.desk_sessions
        self.cookie = sessions.exchange(sessions.link.split("#")[1]).split(";")[0]
        self.agent_name = "test-agent"
        self.agent_secret = agent_token(self.state_dir, self.agent_name)

        self.scan_id = "a" * 64
        self.project = self.store.create_project(title="测试项目", local_workspace=str(self.project_dir))
        self.project_id = self.project["id"]

    def tearDown(self) -> None:
        self.server.shutdown()
        self.app.review_jobs.close()
        try:
            self.app.video_workflow.close()
        finally:
            self.server.server_close()
        self._thread.join(timeout=5)
        self._env.stop()
        self._tmp.cleanup()

    def _write_manifest(self, items: list[dict[str, object]], *, scan_id: str | None = None,
                        project_dir: Path | None = None) -> str:
        sid = scan_id or self.scan_id
        payload = {
            "manifest_version": 2,
            "project_dir": str(project_dir or self.project_dir),
            "items": items,
        }
        write_json_atomic(self.staging_dir / f"{sid}.json", payload, random_temp=True, cleanup="always")
        return sid

    def _make_item(self, path: Path, asset_id: str, media_type: str, *, rel: str | None = None,
                   sha256: str | None = None, size: int | None = None) -> dict[str, object]:
        actual_sha = sha256 or _sha256_file(path)
        actual_size = size if size is not None else path.stat().st_size
        return {
            "assetId": asset_id,
            "media_id": asset_id[:12],
            "filename": path.name,
            "relative_path": rel or path.name,
            "absolute_path": str(path),
            "media_type": media_type,
            "sha256": actual_sha,
            "file_signature": [0, actual_size, 0, 0],
        }

    def _get(self, path: str, *, headers: dict[str, str] | None = None) -> tuple[int, dict[str, str], bytes]:
        req = urllib.request.Request(self.base + path, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw_headers = {k.lower(): v for k, v in resp.headers.items()}
                cache_vals = resp.headers.get_all("Cache-Control") or []
                if cache_vals:
                    raw_headers["cache-control-all"] = "|".join(cache_vals)
                return resp.status, raw_headers, resp.read()
        except urllib.error.HTTPError as err:
            raw_headers = {k.lower(): v for k, v in err.headers.items()}
            return err.code, raw_headers, err.read()

    def _browser_headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        return {"Cookie": self.cookie, "Origin": self.base, **(extra or {})}

    def test_auth_requires_browser_session_and_rejects_agent_token(self) -> None:
        photo = self.project_dir / "a.jpg"
        _make_portrait_exif_jpeg(photo)
        asset_id = "1" * 32
        self._write_manifest([self._make_item(photo, asset_id, "image")])

        agent_headers = {"X-Desk-Agent": self.agent_name, "Authorization": f"Bearer {self.agent_secret}"}
        bad_origin = {"Cookie": self.cookie, "Origin": "http://127.0.0.1:9999"}
        bad_cookie = {"Cookie": "invalid=nope", "Origin": self.base}

        for route in (f"/api/footage/frame/{self.scan_id}/{asset_id}?w=320",
                      f"/api/footage/clip/{self.scan_id}/{asset_id}"):
            for label, hdrs in (("none", {}), ("agent", agent_headers),
                                ("bad_origin", bad_origin), ("bad_cookie", bad_cookie),
                                ("agent_plus_cookie", {**self._browser_headers(), **agent_headers})):
                status, _, _ = self._get(route, headers=hdrs)
                self.assertEqual(status, 403, f"{route} with {label} returned {status}")

    def test_width_validation_and_immutable_cache_header(self) -> None:
        photo = self.project_dir / "portrait.jpg"
        _make_portrait_exif_jpeg(photo)
        asset_id = "2" * 32
        sha = _sha256_file(photo)
        self._write_manifest([self._make_item(photo, asset_id, "image", sha256=sha)])

        for bad in ("", "?w=0", "?w=500", "?w=abc", "?w=320&w=640", "?w=-320"):
            status, _, _ = self._get(f"/api/footage/frame/{self.scan_id}/{asset_id}{bad}", headers=self._browser_headers())
            self.assertEqual(status, 400, f"bad query {bad!r} returned {status}")

        for width in (320, 640, 1280):
            status, headers, body = self._get(
                f"/api/footage/frame/{self.scan_id}/{asset_id}?w={width}&path=/etc/passwd",
                headers={"Cookie": self.cookie},  # same-origin GET without Origin
            )
            self.assertEqual(status, 200)
            self.assertEqual(headers["content-type"], "image/jpeg")
            self.assertEqual(headers["cache-control-all"], "private, max-age=31536000, immutable")
            self.assertTrue(body.startswith(b"\xff\xd8"))
            cached_path = self.staging_dir / "frames" / f"{sha}_{width}.jpg"
            self.assertTrue(cached_path.is_file())
            with Image.open(io.BytesIO(body)) as out:
                # Portrait EXIF image must stay taller than wide.
                self.assertGreater(out.height, out.width, f"w={width} got {out.size}")

        # Second request must hit cache without calling _render_media.
        with mock.patch("scripts.intake.inbox_frame._render_media", side_effect=AssertionError("should hit cache")):
            status, headers, body = self._get(
                f"/api/footage/frame/{self.scan_id}/{asset_id}?w=320&v=2",
                headers=self._browser_headers(),
            )
        self.assertEqual(status, 200)
        self.assertEqual(headers["cache-control-all"], "private, max-age=31536000, immutable")
        self.assertTrue(body.startswith(b"\xff\xd8"))

    def test_video_black_first_frame_selects_sharp_frame(self) -> None:
        if not _has_ffmpeg():
            self.skipTest("ffmpeg not installed")
        clip = self.project_dir / "black_then_sharp.mp4"
        _make_black_then_sharp_video(clip)
        asset_id = "3" * 32
        self._write_manifest([self._make_item(clip, asset_id, "video")])

        status, headers, body = self._get(
            f"/api/footage/frame/{self.scan_id}/{asset_id}?w=320",
            headers=self._browser_headers(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers["cache-control-all"], "private, max-age=31536000, immutable")
        with Image.open(io.BytesIO(body)) as out:
            gray = out.convert("L")
            stat = ImageStat.Stat(gray)
            self.assertGreater(stat.stddev[0], 50.0, f"expected sharp checkerboard, got mean={stat.mean[0]} std={stat.stddev[0]}")

    def test_hdr_video_uses_tonemap_filter(self) -> None:
        if not _has_ffmpeg():
            self.skipTest("ffmpeg not installed")
        clip = self.project_dir / "hdr_pq.mp4"
        _make_hdr_video(clip)
        probed = inbox_frame._probe_video(clip, time.monotonic() + 12.0)
        self.assertIsNotNone(probed)
        assert probed is not None
        stream, _ = probed
        vf, is_hdr = inbox_frame._video_filter(stream, 320)
        self.assertTrue(is_hdr)
        self.assertIn("tonemap=tonemap=mobius:desat=0", vf)
        self.assertIn("p=bt709:t=bt709:m=bt709", vf)

        asset_id = "4" * 32
        self._write_manifest([self._make_item(clip, asset_id, "video")])
        status, _, body = self._get(
            f"/api/footage/frame/{self.scan_id}/{asset_id}?w=320",
            headers=self._browser_headers(),
        )
        self.assertEqual(status, 200)
        self.assertTrue(body.startswith(b"\xff\xd8"))
        with Image.open(io.BytesIO(body)) as out:
            stat = ImageStat.Stat(out.convert("L"))
            self.assertGreater(stat.stddev[0], 20.0, f"HDR frame looks flat/washed out: {stat.mean[0]}/{stat.stddev[0]}")

    def test_concurrency_capped_at_two(self) -> None:
        items = []
        for idx in range(4):
            path = self.project_dir / f"img_{idx}.jpg"
            img = Image.new("RGB", (64, 64), (idx * 50, 80, 120))
            buf = io.BytesIO()
            img.save(buf, format="JPEG")
            write_bytes_atomic(path, buf.getvalue(), random_temp=True, cleanup="always")
            items.append(self._make_item(path, f"{idx:032d}", "image"))
        self._write_manifest(items)

        lock = threading.Lock()
        active = 0
        max_active = 0

        def slow_render(path: Path, media_type: str, width: int, deadline: float) -> bytes:
            nonlocal active, max_active
            with lock:
                active += 1
                max_active = max(max_active, active)
            time.sleep(0.15)
            with lock:
                active -= 1
            buf = io.BytesIO()
            Image.new("RGB", (width, width), (10, 20, 30)).save(buf, format="JPEG")
            return buf.getvalue()

        results: list[Path | None] = []
        with mock.patch("scripts.intake.inbox_frame._render_media", side_effect=slow_render):
            threads = [
                threading.Thread(
                    target=lambda i=i: results.append(
                        inbox_frame.render_frame(self.app, self.scan_id, f"{i:032d}", width=320)
                    )
                )
                for i in range(4)
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=10)

        self.assertEqual(len(results), 4)
        self.assertTrue(all(isinstance(item, Path) and item.is_file() for item in results))
        self.assertLessEqual(max_active, 2)

    def test_timeout_and_corrupt_file_return_404_with_no_partial_cache(self) -> None:
        bad_file = self.project_dir / "corrupt.jpg"
        write_bytes_atomic(bad_file, b"not-a-valid-jpeg", random_temp=True, cleanup="always")
        bad_id = "5" * 32
        bad_sha = _sha256_file(bad_file)

        timeout_file = self.project_dir / "slow.mp4"
        write_bytes_atomic(timeout_file, b"\x00\x00\x00\x18ftypmp42", random_temp=True, cleanup="always")
        timeout_id = "6" * 32
        timeout_sha = _sha256_file(timeout_file)

        self._write_manifest([
            self._make_item(bad_file, bad_id, "image", sha256=bad_sha),
            self._make_item(timeout_file, timeout_id, "video", sha256=timeout_sha),
        ])

        status, _, _ = self._get(
            f"/api/footage/frame/{self.scan_id}/{bad_id}?w=320",
            headers=self._browser_headers(),
        )
        self.assertEqual(status, 404)
        self.assertFalse((self.staging_dir / "frames" / f"{bad_sha}_320.jpg").exists())

        def fake_timeout(*_args, **_kwargs):
            raise subprocess.TimeoutExpired(cmd="ffmpeg", timeout=12)

        with mock.patch("scripts.intake.inbox_frame.subprocess.run", side_effect=fake_timeout):
            status, _, _ = self._get(
                f"/api/footage/frame/{self.scan_id}/{timeout_id}?w=320",
                headers=self._browser_headers(),
            )
        self.assertEqual(status, 404)
        frames_dir = self.staging_dir / "frames"
        leftovers = list(frames_dir.iterdir()) if frames_dir.exists() else []
        self.assertEqual(leftovers, [])

    def test_symlink_and_traversal_are_rejected(self) -> None:
        outside = self.root / "secret.jpg"
        _make_portrait_exif_jpeg(outside)
        link = self.project_dir / "link.jpg"
        link.symlink_to(outside)

        link_id = "7" * 32
        escape_id = "8" * 32
        self._write_manifest([
            self._make_item(link, link_id, "image", rel="link.jpg", sha256=_sha256_file(outside), size=outside.stat().st_size),
            {
                "assetId": escape_id,
                "relative_path": "../secret.jpg",
                "absolute_path": str(outside),
                "media_type": "image",
                "sha256": _sha256_file(outside),
                "file_signature": [0, outside.stat().st_size, 0, 0],
            },
        ])

        self.assertIsNone(inbox_frame.resolve_asset_media(self.app, self.scan_id, link_id))
        self.assertIsNone(inbox_frame.resolve_asset_media(self.app, self.scan_id, escape_id))
        for bad_scan, bad_asset in (("not-hex", link_id), (self.scan_id, "../etc/passwd")):
            with self.assertRaises(ValueError):
                inbox_frame.resolve_asset_media(self.app, bad_scan, bad_asset)

        status, _, _ = self._get(
            f"/api/footage/frame/{self.scan_id}/{link_id}?w=320",
            headers=self._browser_headers(),
        )
        self.assertEqual(status, 404)
        status, _, _ = self._get(
            f"/api/footage/frame/bad-scan/{link_id}?w=320",
            headers=self._browser_headers(),
        )
        self.assertEqual(status, 400)

    def test_fallback_by_sha256_to_index_and_trash_and_clip_ranges(self) -> None:
        if not _has_ffmpeg():
            self.skipTest("ffmpeg not installed")
        # Asset A: moved from scan path into indexed workspace location.
        src_a = self.project_dir / "moved_a.mp4"
        _make_black_then_sharp_video(src_a)
        sha_a = _sha256_file(src_a)
        size_a = src_a.stat().st_size
        id_a = "a1" + "0" * 30
        item_a = self._make_item(src_a, id_a, "video", sha256=sha_a, size=size_a)

        moved_a = self.project_dir / "library" / "archived_a.mp4"
        moved_a.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src_a), str(moved_a))

        index, _ = upsert_asset(empty_index(), {
            "asset_id": "asset-archived-a",
            "title": "归档视频A",
            "category": "broll",
            "public_status": "internal",
            "card_path": "cards/archived_a.asset.md",
            "icloud_copy": None,
            "source_project": self.project_dir.name,
            "source_relative_path": "library/archived_a.mp4",
            "source_sha256": sha_a,
            "source_size": size_a,
            "notes": "",
            "tags": [],
            "uses": [],
            "cuts": [],
        })
        save_index(self.app.asset_index_path, index)

        # Asset B: moved to trash with receipt + system-trash mapping.
        src_b = self.project_dir / "trashed_b.jpg"
        _make_portrait_exif_jpeg(src_b)
        sha_b = _sha256_file(src_b)
        size_b = src_b.stat().st_size
        id_b = "b2" + "0" * 30
        item_b = self._make_item(src_b, id_b, "image", sha256=sha_b, size=size_b)

        trashed_b = self.trash_dir / "trashed_b.jpg"
        shutil.move(str(src_b), str(trashed_b))

        receipts_path = self.app.settings_dir / "trash-receipts" / f"{self.project_id}.json"
        write_json_atomic(receipts_path, {
            "schema_version": TRASH_RECEIPT_SCHEMA_VERSION,
            "receipts": {
                "r1": {
                    "receipt_id": "r1",
                    "status": "trashed",
                    "sha256": sha_b,
                    "content_sha256": sha_b,
                    "trash_location_id": "macos-test-b",
                }
            },
        }, random_temp=True, cleanup="always")
        registry_path = self.app.settings_dir / "system-trash" / f"{self.project_id}.json"
        write_json_atomic(registry_path, {
            "schema_version": 1,
            "locations": {"macos-test-b": str(trashed_b)},
        }, random_temp=True, cleanup="always")

        # Asset C: removed everywhere -> None / 404.
        id_c = "c3" + "0" * 30
        item_c = {
            "assetId": id_c,
            "relative_path": "gone.mp4",
            "absolute_path": str(self.project_dir / "gone.mp4"),
            "media_type": "video",
            "sha256": "f" * 64,
            "file_signature": [0, 123, 0, 0],
        }

        self._write_manifest([item_a, item_b, item_c])

        # Verify fallback resolution.
        self.assertEqual(inbox_frame.resolve_asset_media(self.app, self.scan_id, id_a), moved_a.resolve())
        self.assertEqual(inbox_frame.resolve_asset_media(self.app, self.scan_id, id_b), trashed_b.resolve())
        self.assertIsNone(inbox_frame.resolve_asset_media(self.app, self.scan_id, id_c))

        # Frame works for both index fallback and trash fallback.
        for aid in (id_a, id_b):
            status, headers, body = self._get(
                f"/api/footage/frame/{self.scan_id}/{aid}?w=320",
                headers=self._browser_headers(),
            )
            self.assertEqual(status, 200)
            self.assertTrue(body.startswith(b"\xff\xd8"))
            self.assertEqual(headers["cache-control-all"], "private, max-age=31536000, immutable")

        # Missing asset returns 404.
        status, _, _ = self._get(
            f"/api/footage/clip/{self.scan_id}/{id_c}",
            headers=self._browser_headers(),
        )
        self.assertEqual(status, 404)

        # Clip route reuses _media(): full 200, Range 206, unsatisfiable Range 416.
        full_bytes = moved_a.read_bytes()
        status, headers, body = self._get(
            f"/api/footage/clip/{self.scan_id}/{id_a}",
            headers=self._browser_headers(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("accept-ranges"), "bytes")
        self.assertEqual(body, full_bytes)

        status, headers, body = self._get(
            f"/api/footage/clip/{self.scan_id}/{id_a}",
            headers=self._browser_headers({"Range": "bytes=0-15"}),
        )
        self.assertEqual(status, 206)
        self.assertEqual(headers.get("content-range"), f"bytes 0-15/{len(full_bytes)}")
        self.assertEqual(body, full_bytes[:16])

        status, headers, _ = self._get(
            f"/api/footage/clip/{self.scan_id}/{id_a}",
            headers=self._browser_headers({"Range": f"bytes={len(full_bytes) + 100}-"}),
        )
        self.assertEqual(status, 416)
        self.assertEqual(headers.get("content-range"), f"bytes */{len(full_bytes)}")

    def _make_small_jpegs(self, count: int, prefix: str) -> list[tuple[str, Path]]:
        entries: list[tuple[str, Path]] = []
        items = []
        for idx in range(count):
            path = self.project_dir / f"{prefix}_{idx}.jpg"
            img = Image.new("RGB", (64, 64), ((idx * 19) % 256, 100, 160))
            buf = io.BytesIO()
            img.save(buf, format="JPEG")
            write_bytes_atomic(path, buf.getvalue(), random_temp=True, cleanup="always")
            asset_id = f"{prefix}{idx:04d}"
            entries.append((asset_id, path))
            items.append(self._make_item(path, asset_id, "image"))
        self._write_manifest(items)
        return entries

    def test_twelve_concurrent_frames_wait_in_queue_without_404(self) -> None:
        entries = self._make_small_jpegs(12, "qwait")

        def slow_render(path: Path, media_type: str, width: int, deadline: float) -> bytes:
            time.sleep(0.5)
            buf = io.BytesIO()
            Image.new("RGB", (width, width), (20, 40, 60)).save(buf, format="JPEG")
            return buf.getvalue()

        outcomes: list[tuple[str, int, bytes]] = []
        lock = threading.Lock()

        def worker(asset_id: str) -> None:
            status, _, body = self._get(
                f"/api/footage/frame/{self.scan_id}/{asset_id}?w=320",
                headers=self._browser_headers(),
            )
            with lock:
                outcomes.append((asset_id, status, body))

        with mock.patch("scripts.intake.inbox_frame.FRAME_TIMEOUT_SECONDS", 1.0), \
             mock.patch("scripts.intake.inbox_frame._render_media", side_effect=slow_render):
            threads = [threading.Thread(target=worker, args=(aid,)) for aid, _ in entries]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=20)

        self.assertEqual(len(outcomes), 12)
        non_200 = [(aid, st) for aid, st, _ in outcomes if st != 200]
        self.assertEqual(non_200, [], f"expected all 12 frames 200, got failures: {non_200}")
        for _, _, body in outcomes:
            self.assertTrue(body.startswith(b"\xff\xd8"))

    def test_singleflight_same_frame_five_requests_renders_once(self) -> None:
        entries = self._make_small_jpegs(1, "sf")
        asset_id = entries[0][0]
        count_lock = threading.Lock()
        render_count = 0

        def counting_render(path: Path, media_type: str, width: int, deadline: float) -> bytes:
            nonlocal render_count
            with count_lock:
                render_count += 1
            time.sleep(0.25)
            buf = io.BytesIO()
            Image.new("RGB", (width, width), (80, 90, 100)).save(buf, format="JPEG")
            return buf.getvalue()

        statuses: list[int] = []
        lock = threading.Lock()

        def worker() -> None:
            status, _, body = self._get(
                f"/api/footage/frame/{self.scan_id}/{asset_id}?w=320",
                headers=self._browser_headers(),
            )
            self.assertTrue(status != 200 or body.startswith(b"\xff\xd8"))
            with lock:
                statuses.append(status)

        with mock.patch("scripts.intake.inbox_frame._render_media", side_effect=counting_render):
            threads = [threading.Thread(target=worker) for _ in range(5)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=15)

        self.assertEqual(statuses, [200] * 5)
        self.assertEqual(render_count, 1)

    def test_queue_timeout_returns_503_with_retry_after(self) -> None:
        entries = self._make_small_jpegs(3, "qfull")
        started = threading.Event()
        entered = 0
        entered_lock = threading.Lock()

        def holding_render(path: Path, media_type: str, width: int, deadline: float) -> bytes:
            nonlocal entered
            with entered_lock:
                entered += 1
                if entered >= 2:
                    started.set()
            time.sleep(0.6)
            buf = io.BytesIO()
            Image.new("RGB", (width, width), (30, 50, 70)).save(buf, format="JPEG")
            return buf.getvalue()

        holders: list[threading.Thread] = []
        third_result: list[tuple[int, dict[str, str]]] = []

        def hold(asset_id: str) -> None:
            self._get(f"/api/footage/frame/{self.scan_id}/{asset_id}?w=320", headers=self._browser_headers())

        with mock.patch("scripts.intake.inbox_frame.QUEUE_TIMEOUT_SECONDS", 0.15, create=True), \
             mock.patch("scripts.intake.inbox_frame.FRAME_TIMEOUT_SECONDS", 2.0), \
             mock.patch("scripts.intake.inbox_frame._render_media", side_effect=holding_render):
            holders = [threading.Thread(target=hold, args=(entries[i][0],)) for i in (0, 1)]
            for thread in holders:
                thread.start()
            self.assertTrue(started.wait(timeout=5))
            status, headers, _ = self._get(
                f"/api/footage/frame/{self.scan_id}/{entries[2][0]}?w=320",
                headers=self._browser_headers(),
            )
            third_result.append((status, headers))
            for thread in holders:
                thread.join(timeout=10)

        status, headers = third_result[0]
        self.assertEqual(status, 503)
        self.assertEqual(headers.get("retry-after"), "2")

    def test_index_unreadable_logs_asset_id_without_absolute_path(self) -> None:
        photo = self.project_dir / "missing_after_move.jpg"
        _make_portrait_exif_jpeg(photo)
        asset_id = "idxerr01"
        sha = _sha256_file(photo)
        size = photo.stat().st_size
        self._write_manifest([self._make_item(photo, asset_id, "image", sha256=sha, size=size)])
        photo.unlink()

        with mock.patch.object(self.app, "load_asset_index", side_effect=RuntimeError("disk offline")), \
             self.assertLogs("scripts.intake.inbox_frame", level="WARNING") as captured:
            found = inbox_frame.resolve_asset_media(self.app, self.scan_id, asset_id)

        self.assertIsNone(found)
        joined = "\n".join(captured.output)
        self.assertIn("读不到索引", joined)
        self.assertIn(asset_id, joined)
        self.assertNotIn(str(self.root), joined)

    def test_index_fallback_by_asset_id_when_not_in_scan(self) -> None:
        lib_photo = self.project_dir / "library_only.jpg"
        _make_portrait_exif_jpeg(lib_photo)
        lib_aid = "libonly01"
        sha = _sha256_file(lib_photo)
        size = lib_photo.stat().st_size
        rel = lib_photo.relative_to(self.project_dir).as_posix()

        idx = empty_index()
        idx, _ = upsert_asset(idx, {
            "asset_id": lib_aid,
            "title": "library_only.jpg",
            "category": "photo",
            "card_path": "cards/libonly01.asset.md",
            "source_project": self.project_id,
            "source": "library",
            "source_relative_path": rel,
            "source_sha256": sha,
            "source_size": size,
            "public_status": "internal",
            "notes": "",
            "tags": [],
            "uses": [],
            "cuts": [],
            "icloud_copy": None,
        })
        save_index(self.app.asset_index_path, idx)
        # Write an empty scan manifest so lib_aid is definitely NOT in scan_id.
        self._write_manifest([])

        entry = inbox_frame._resolve_asset_entry(self.app, self.scan_id, lib_aid)
        self.assertIsNotNone(entry)
        path, found_sha, media_type = entry
        self.assertEqual(path, lib_photo.resolve())
        self.assertEqual(found_sha, sha)
        self.assertEqual(media_type, "image")

        rendered = inbox_frame.render_frame(self.app, self.scan_id, lib_aid, width=320)
        self.assertIsNotNone(rendered)
        self.assertTrue(rendered.is_file())

    def test_external_disk_online_preview_fallback_and_path_asset_id_rejected(self) -> None:
        from studio.settings.archive_location_config import register_location

        ext_root = self.root / "ext-vol"
        ext_root.mkdir(parents=True, exist_ok=True)
        online = True

        def probe(path: Path):
            resolved = Path(path).resolve()
            if resolved == self.media_root.resolve():
                return {"volumeId": "vol-local", "availableBytes": 100 * 1024 * 1024}
            if resolved == ext_root.resolve() and online:
                return {"volumeId": "vol-ext-frame", "availableBytes": 100 * 1024 * 1024}
            return None

        self.app.archive_volume_probe = probe
        self.app.media_root = self.media_root
        reg = register_location(
            self.app,
            folder_ref="ext-frame-ref",
            volume_id="vol-ext-frame",
            revision=0,
            label="外接测试盘",
            is_browser=True,
            folder_resolver=lambda _app, _ref: ext_root,
            volume_probe=probe,
            local_root=self.media_root,
        )
        ext_loc_id = reg["location"]["id"]
        self.app.archive_roots[ext_loc_id] = ext_root

        # Original lives ONLY on external disk; preview lives locally with different size and sha256.
        ext_rel = "2026-12/ext_only_photo.jpg"
        ext_photo = ext_root / ext_rel
        ext_photo.parent.mkdir(parents=True, exist_ok=True)
        _make_portrait_exif_jpeg(ext_photo)
        ext_sha = _sha256_file(ext_photo)
        ext_size = ext_photo.stat().st_size

        preview_rel = "proxies/ext_only_preview.jpg"
        preview_photo = self.media_root / preview_rel
        preview_photo.parent.mkdir(parents=True, exist_ok=True)
        img = Image.new("RGB", (120, 160), (20, 180, 90))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=70)
        write_bytes_atomic(preview_photo, buf.getvalue(), random_temp=True, cleanup="always")
        preview_sha = _sha256_file(preview_photo)
        preview_size = preview_photo.stat().st_size
        self.assertNotEqual(preview_size, ext_size)
        self.assertNotEqual(preview_sha, ext_sha)

        aid = "extframe01"
        idx = empty_index()
        idx, _ = upsert_asset(idx, {
            "asset_id": aid,
            "title": "ext_only_photo.jpg",
            "category": "photo",
            "card_path": "cards/extframe01.asset.md",
            "source_project": None,
            "source": "library",
            "source_relative_path": ext_rel,
            "source_sha256": ext_sha,
            "source_size": ext_size,
            "public_status": "internal",
            "notes": "",
            "tags": [],
            "uses": [],
            "cuts": [],
            "icloud_copy": None,
            "locations": [
                {"path": "cloud/skip.jpg", "locationId": "cloud", "kind": "original", "sha256": ext_sha},
                {"path": ext_rel, "locationId": ext_loc_id, "kind": "original", "sha256": ext_sha, "size": ext_size},
                {"path": preview_rel, "locationId": "local", "kind": "proxy", "sha256": preview_sha, "size": preview_size},
            ],
        })
        save_index(self.app.asset_index_path, idx)
        self._write_manifest([])

        # 1) External disk online -> resolves original on external disk and renders frame.
        entry_online = inbox_frame._resolve_in_asset_index_by_id(self.app, aid)
        self.assertIsNotNone(entry_online)
        self.assertEqual(entry_online[0], ext_photo.resolve())
        rendered_online = inbox_frame.render_frame(self.app, self.scan_id, aid, width=320)
        self.assertIsNotNone(rendered_online)
        self.assertTrue(rendered_online.is_file())

        # Remove cached frame so offline test truly renders from preview.
        rendered_online.unlink(missing_ok=True)

        # 2) External disk unplugged -> falls back to proxy preview (verified by preview sha256, not original size).
        online = False
        moved = ext_root.with_name("ext-vol-unplugged")
        ext_root.rename(moved)
        entry_offline = inbox_frame._resolve_in_asset_index_by_id(self.app, aid)
        self.assertIsNotNone(entry_offline)
        self.assertEqual(entry_offline[0], preview_photo.resolve())
        rendered_offline = inbox_frame.render_frame(self.app, self.scan_id, aid, width=320)
        self.assertIsNotNone(rendered_offline)
        self.assertTrue(rendered_offline.is_file())

        # 3) Asset ID written as path traversal or absolute path must not resolve.
        for bad_id in ("../etc/passwd", "/etc/passwd", "a/b", "..", "foo\\bar"):
            self.assertIsNone(inbox_frame._resolve_in_asset_index_by_id(self.app, bad_id))
            with self.assertRaises(ValueError):
                inbox_frame.resolve_asset_media(self.app, self.scan_id, bad_id)

    def test_originals_with_sha256_skip_hashing_and_bad_preview_sha_rejected(self) -> None:
        from studio.settings.archive_location_config import register_location

        ext_root = self.root / "ext-nohash"
        ext_root.mkdir(parents=True, exist_ok=True)
        online = True

        def probe(path: Path):
            resolved = Path(path).resolve()
            if resolved == self.media_root.resolve():
                return {"volumeId": "vol-local", "availableBytes": 100 * 1024 * 1024}
            if resolved == ext_root.resolve() and online:
                return {"volumeId": "vol-ext-nohash", "availableBytes": 100 * 1024 * 1024}
            return None

        self.app.archive_volume_probe = probe
        self.app.media_root = self.media_root
        reg = register_location(
            self.app,
            folder_ref="ext-nohash-ref",
            volume_id="vol-ext-nohash",
            revision=0,
            label="免算指纹盘",
            is_browser=True,
            folder_resolver=lambda _app, _ref: ext_root,
            volume_probe=probe,
            local_root=self.media_root,
        )
        ext_loc_id = reg["location"]["id"]
        self.app.archive_roots[ext_loc_id] = ext_root

        # Local original with sha256 in index
        local_rel = "2026-12/local_orig_nohash.jpg"
        local_photo = self.media_root / local_rel
        local_photo.parent.mkdir(parents=True, exist_ok=True)
        _make_portrait_exif_jpeg(local_photo)
        local_sha = _sha256_file(local_photo)
        local_size = local_photo.stat().st_size

        # External original with distinct content and sha256 in index
        ext_rel = "2026-12/ext_orig_nohash.jpg"
        ext_photo = ext_root / ext_rel
        ext_photo.parent.mkdir(parents=True, exist_ok=True)
        ext_img = Image.new("RGB", (640, 320), (40, 170, 90))
        ext_buf = io.BytesIO()
        ext_img.save(ext_buf, format="JPEG", quality=92)
        write_bytes_atomic(ext_photo, ext_buf.getvalue(), random_temp=True, cleanup="always")
        ext_sha = _sha256_file(ext_photo)
        ext_size = ext_photo.stat().st_size
        self.assertNotEqual(ext_sha, local_sha)

        # Local preview with DIFFERENT size and sha256 (used only when external original is offline)
        preview_rel = "proxies/ext_orig_preview.jpg"
        preview_photo = self.media_root / preview_rel
        preview_photo.parent.mkdir(parents=True, exist_ok=True)
        img = Image.new("RGB", (120, 160), (200, 80, 40))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=70)
        write_bytes_atomic(preview_photo, buf.getvalue(), random_temp=True, cleanup="always")
        good_preview_sha = _sha256_file(preview_photo)
        preview_size = preview_photo.stat().st_size
        bad_preview_sha = "0" * 64 if good_preview_sha != "0" * 64 else "1" * 64

        idx = empty_index()
        idx, _ = upsert_asset(idx, {
            "asset_id": "nohash_local",
            "title": "local_orig_nohash.jpg",
            "category": "photo",
            "card_path": "cards/nohash_local.asset.md",
            "source_project": None,
            "source": "library",
            "source_relative_path": local_rel,
            "source_sha256": local_sha,
            "source_size": local_size,
            "public_status": "internal",
            "notes": "",
            "tags": [],
            "uses": [],
            "cuts": [],
            "icloud_copy": None,
            "locations": [
                {"path": local_rel, "locationId": "local", "kind": "original", "sha256": local_sha, "size": local_size},
            ],
        })
        idx, _ = upsert_asset(idx, {
            "asset_id": "nohash_ext",
            "title": "ext_orig_nohash.jpg",
            "category": "photo",
            "card_path": "cards/nohash_ext.asset.md",
            "source_project": None,
            "source": "library",
            "source_relative_path": ext_rel,
            "source_sha256": ext_sha,
            "source_size": ext_size,
            "public_status": "internal",
            "notes": "",
            "tags": [],
            "uses": [],
            "cuts": [],
            "icloud_copy": None,
            "locations": [
                {"path": ext_rel, "locationId": ext_loc_id, "kind": "original", "sha256": ext_sha, "size": ext_size},
                {"path": preview_rel, "locationId": "local", "kind": "proxy", "sha256": bad_preview_sha, "size": preview_size},
            ],
        })
        save_index(self.app.asset_index_path, idx)
        self._write_manifest([])

        # 1) Rendering local and online-external originals must NEVER invoke cached_file_sha256.
        self.assertEqual(len(idx["assets"]), 2)
        with mock.patch.object(inbox_frame, "cached_file_sha256", side_effect=AssertionError("must not hash originals")) as mock_hash:
            entry_local = inbox_frame._resolve_in_asset_index_by_id(self.app, "nohash_local")
            entry_ext = inbox_frame._resolve_in_asset_index_by_id(self.app, "nohash_ext")
            local_rendered = inbox_frame.render_frame(self.app, self.scan_id, "nohash_local", width=320)
            ext_rendered = inbox_frame.render_frame(self.app, self.scan_id, "nohash_ext", width=320)
        self.assertEqual(mock_hash.call_count, 0)
        self.assertIsNotNone(entry_local)
        self.assertEqual(entry_local[0], local_photo.resolve())
        self.assertIsNotNone(entry_ext)
        self.assertEqual(entry_ext[0], ext_photo.resolve())
        self.assertIsNotNone(local_rendered)
        self.assertTrue(local_rendered.is_file())
        self.assertIsNotNone(ext_rendered)
        self.assertTrue(ext_rendered.is_file())

        # 2) External disk offline + preview with mismatched sha256 -> preview must NOT be used.
        online = False
        ext_root.rename(ext_root.with_name("ext-nohash-unplugged"))
        entry_bad_preview = inbox_frame._resolve_in_asset_index_by_id(self.app, "nohash_ext")
        self.assertIsNotNone(entry_bad_preview)
        self.assertIsNone(entry_bad_preview[0])

        # 3) Fixing preview sha256 -> preview IS verified and used.
        idx, _ = upsert_asset(
            idx,
            {
                "asset_id": "nohash_ext",
                "title": "ext_orig_nohash.jpg",
                "category": "photo",
                "card_path": "cards/nohash_ext.asset.md",
                "source_project": None,
                "source": "library",
                "source_relative_path": ext_rel,
                "source_sha256": ext_sha,
                "source_size": ext_size,
                "public_status": "internal",
                "notes": "",
                "tags": [],
                "uses": [],
                "cuts": [],
                "icloud_copy": None,
                "locations": [
                    {"path": ext_rel, "locationId": ext_loc_id, "kind": "original", "sha256": ext_sha, "size": ext_size},
                    {"path": preview_rel, "locationId": "local", "kind": "proxy", "sha256": good_preview_sha, "size": preview_size},
                ],
            },
            expectedRevision=idx["revision"],
        )
        save_index(self.app.asset_index_path, idx)
        ext_rendered.unlink(missing_ok=True)
        entry_good_preview = inbox_frame._resolve_in_asset_index_by_id(self.app, "nohash_ext")
        self.assertIsNotNone(entry_good_preview)
        self.assertEqual(entry_good_preview[0], preview_photo.resolve())
        rendered_preview = inbox_frame.render_frame(self.app, self.scan_id, "nohash_ext", width=320)
        self.assertIsNotNone(rendered_preview)
        self.assertTrue(rendered_preview.is_file())

    def _make_solid_jpeg(
        self, path: Path, color: tuple[int, int, int], *, numeric_sha_prefix: bool = False
    ) -> tuple[str, int]:
        path.parent.mkdir(parents=True, exist_ok=True)
        for nonce in range(5000):
            img = Image.new("RGB", (64, 64), color)
            if numeric_sha_prefix:
                img.putpixel((0, 0), (nonce % 256, (nonce // 256) % 256, color[2]))
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=90)
            data = buf.getvalue()
            digest = _sha256_bytes(data)
            if not numeric_sha_prefix or digest[:8].isdecimal():
                write_bytes_atomic(path, data, random_temp=True, cleanup="always")
                return digest, len(data)
        self.fail("failed to generate JPEG with all-numeric 8-char sha256 prefix")

    def _mean_rgb(self, jpeg_bytes: bytes) -> tuple[float, float, float]:
        with Image.open(io.BytesIO(jpeg_bytes)) as img:
            stat = ImageStat.Stat(img.convert("RGB"))
            return float(stat.mean[0]), float(stat.mean[1]), float(stat.mean[2])

    def _build_two_version_asset(
        self, asset_id: str, *, numeric_v1_prefix: bool = False
    ) -> tuple[str, str, Path, Path]:
        v1_path = self.project_dir / f"{asset_id}_v1.jpg"
        v2_path = self.project_dir / f"{asset_id}_v2.jpg"
        sha1, size1 = self._make_solid_jpeg(v1_path, (230, 20, 20), numeric_sha_prefix=numeric_v1_prefix)
        sha2, size2 = self._make_solid_jpeg(v2_path, (20, 40, 230))
        self.assertNotEqual(sha1, sha2)

        idx = empty_index()
        idx, _ = upsert_asset(idx, {
            "asset_id": asset_id,
            "title": f"{asset_id}.jpg",
            "category": "photo",
            "card_path": f"cards/{asset_id}.asset.md",
            "source_project": self.project_id,
            "source": "library",
            "source_relative_path": v1_path.name,
            "source_sha256": sha1,
            "source_size": size1,
            "public_status": "internal",
            "notes": "",
            "tags": [],
            "uses": [],
            "cuts": [],
            "icloud_copy": None,
            "locations": [
                {"path": v1_path.name, "locationId": "local", "kind": "original", "sha256": sha1, "size": size1},
            ],
        })
        idx, _ = upsert_asset(
            idx,
            {
                "asset_id": asset_id,
                "title": f"{asset_id}.jpg",
                "category": "photo",
                "card_path": f"cards/{asset_id}.asset.md",
                "source_project": self.project_id,
                "source": "library",
                "source_relative_path": v2_path.name,
                "source_sha256": sha2,
                "source_size": size2,
                "public_status": "internal",
                "notes": "",
                "tags": [],
                "uses": [],
                "cuts": [],
                "icloud_copy": None,
                "locations": [
                    {"path": v2_path.name, "locationId": "local", "kind": "original", "sha256": sha2, "size": size2},
                ],
            },
            expectedRevision=idx["revision"],
        )
        save_index(self.app.asset_index_path, idx)
        self._write_manifest([])
        return sha1, sha2, v1_path, v2_path

    def test_version_lookup_old_latest_missing_and_invalid(self) -> None:
        aid = "vertest01"
        sha1, sha2, _, _ = self._build_two_version_asset(aid)
        frames_dir = self.staging_dir / "frames"

        # 1) Missing version returns 404 version_not_found and creates no cached thumbnail.
        status, _, raw = self._get(
            f"/api/footage/frame/{self.scan_id}/{aid}?w=320&v=3",
            headers=self._browser_headers(),
        )
        self.assertEqual(status, 404)
        payload = json.loads(raw.decode("utf-8"))
        self.assertEqual(payload["error"]["code"], "version_not_found")
        self.assertEqual(payload["error"]["message"], "这一版找不到了")
        leftovers = list(frames_dir.iterdir()) if frames_dir.exists() else []
        self.assertEqual(leftovers, [])

        # 2) Malformed v values also return 404 version_not_found with no thumbnail created.
        for bad_v in ("bad", "v1", "123456789", "abcdef1", "0"):
            status, _, raw = self._get(
                f"/api/footage/frame/{self.scan_id}/{aid}?w=320&v={bad_v}",
                headers=self._browser_headers(),
            )
            self.assertEqual(status, 404, f"bad v={bad_v!r} got {status}")
            payload = json.loads(raw.decode("utf-8"))
            self.assertEqual(payload["error"]["code"], "version_not_found", f"bad v={bad_v!r} payload={payload}")
            self.assertEqual(payload["error"]["message"], "这一版找不到了")
        leftovers = list(frames_dir.iterdir()) if frames_dir.exists() else []
        self.assertEqual(leftovers, [])

        # 3) Explicit old version v=1 returns red v1 frame.
        status, _, body_v1 = self._get(
            f"/api/footage/frame/{self.scan_id}/{aid}?w=320&v=1",
            headers=self._browser_headers(),
        )
        self.assertEqual(status, 200)
        r1, _, b1 = self._mean_rgb(body_v1)
        self.assertGreater(r1, 180.0)
        self.assertLess(b1, 60.0)
        self.assertTrue((frames_dir / f"{sha1}_320.jpg").is_file())

        # 4) Unspecified v returns latest blue v2 frame.
        status, _, body_latest = self._get(
            f"/api/footage/frame/{self.scan_id}/{aid}?w=320",
            headers=self._browser_headers(),
        )
        self.assertEqual(status, 200)
        r2, _, b2 = self._mean_rgb(body_latest)
        self.assertGreater(b2, 180.0)
        self.assertLess(r2, 60.0)
        self.assertTrue((frames_dir / f"{sha2}_320.jpg").is_file())

    def test_version_missing_sha256_returns_version_not_found_without_fallback(self) -> None:
        aid = "vernosha01"
        v2_path = self.project_dir / f"{aid}_v2.jpg"
        sha2, size2 = self._make_solid_jpeg(v2_path, (20, 40, 230))
        self._write_manifest([])
        frames_dir = self.staging_dir / "frames"

        fake_index = {
            "assets": [{
                "asset_id": aid,
                "category": "photo",
                "source_project": self.project_id,
                "source_relative_path": v2_path.name,
                "source_sha256": sha2,
                "source_size": size2,
                "sha256": sha2,
                "version": 2,
                "versions": [
                    {"version": 1, "sha256": "", "size": 123, "locations": []},
                    {
                        "version": 2,
                        "sha256": sha2,
                        "size": size2,
                        "locations": [{"path": v2_path.name, "locationId": "local", "kind": "original", "sha256": sha2}],
                    },
                ],
            }],
        }

        with mock.patch.object(self.app, "load_asset_index", return_value=fake_index):
            status, _, raw = self._get(
                f"/api/footage/frame/{self.scan_id}/{aid}?w=320&v=1",
                headers=self._browser_headers(),
            )
        self.assertEqual(status, 404)
        payload = json.loads(raw.decode("utf-8"))
        self.assertEqual(payload["error"]["code"], "version_not_found")
        self.assertEqual(payload["error"]["message"], "这一版找不到了")
        leftovers = list(frames_dir.iterdir()) if frames_dir.exists() else []
        self.assertEqual(leftovers, [])

    def test_legacy_asset_without_version_numbers_allows_matching_version(self) -> None:
        self._write_manifest([])
        green_path = self.project_dir / "legacy_green.jpg"
        sha_g, size_g = self._make_solid_jpeg(green_path, (20, 200, 40))

        # 1) Legacy index without versions array at all -> v=1 works, v=2 returns version_not_found.
        legacy_no_versions = {
            "schema_version": LEGACY_VERSION,
            "revision": 1,
            "asset_count": 1,
            "assets": [{
                "asset_id": "legacy01",
                "category": "photo",
                "source_project": self.project_id,
                "source_relative_path": green_path.name,
                "source_sha256": sha_g,
                "source_size": size_g,
            }],
        }
        with mock.patch.object(self.app, "load_asset_index", return_value=legacy_no_versions):
            status, _, body = self._get(
                f"/api/footage/frame/{self.scan_id}/legacy01?w=320&v=1",
                headers=self._browser_headers(),
            )
            self.assertEqual(status, 200)
            r, g, b = self._mean_rgb(body)
            self.assertGreater(g, 160.0)
            self.assertLess(r, 60.0)
            self.assertLess(b, 80.0)

            status_miss, _, raw_miss = self._get(
                f"/api/footage/frame/{self.scan_id}/legacy01?w=320&v=2",
                headers=self._browser_headers(),
            )
            self.assertEqual(status_miss, 404)
            self.assertEqual(json.loads(raw_miss.decode("utf-8"))["error"]["code"], "version_not_found")

        # 2) Legacy asset where versions entries omit "version" and top-level version=2 -> v=2 works, v=1 fails.
        legacy_unnumbered_versions = {
            "assets": [{
                "asset_id": "legacy02",
                "category": "photo",
                "source_project": self.project_id,
                "source_relative_path": green_path.name,
                "source_sha256": sha_g,
                "source_size": size_g,
                "version": 2,
                "versions": [{
                    "sha256": sha_g,
                    "size": size_g,
                    "locations": [{"path": green_path.name, "locationId": "local", "kind": "original"}],
                }],
            }],
        }
        with mock.patch.object(self.app, "load_asset_index", return_value=legacy_unnumbered_versions):
            status_v2, _, _ = self._get(
                f"/api/footage/frame/{self.scan_id}/legacy02?w=320&v=2",
                headers=self._browser_headers(),
            )
            self.assertEqual(status_v2, 200)

            status_v1, _, raw_v1 = self._get(
                f"/api/footage/frame/{self.scan_id}/legacy02?w=320&v=1",
                headers=self._browser_headers(),
            )
            self.assertEqual(status_v1, 404)
            self.assertEqual(json.loads(raw_v1.decode("utf-8"))["error"]["code"], "version_not_found")

    def test_sha_prefix_lookup_including_all_numeric_8_digits_and_mismatch(self) -> None:
        aid = "verprefix01"
        sha1, sha2, _, _ = self._build_two_version_asset(aid, numeric_v1_prefix=True)
        self.assertTrue(sha1[:8].isdecimal(), f"expected all-numeric prefix, got {sha1[:8]}")
        frames_dir = self.staging_dir / "frames"

        # 1) All-numeric 8-char sha prefix resolves to v1 (red), not treated as a version number.
        status, _, body_v1 = self._get(
            f"/api/footage/frame/{self.scan_id}/{aid}?w=320&v={sha1[:8]}",
            headers=self._browser_headers(),
        )
        self.assertEqual(status, 200)
        r1, _, b1 = self._mean_rgb(body_v1)
        self.assertGreater(r1, 180.0)
        self.assertLess(b1, 60.0)

        # 2) Mismatched 8-char hex prefix returns 404 version_not_found and creates no new thumbnail.
        before = set(frames_dir.iterdir()) if frames_dir.exists() else set()
        mismatch = "deadbeef" if not (sha1.startswith("deadbeef") or sha2.startswith("deadbeef")) else "cafebabe"
        status, _, raw = self._get(
            f"/api/footage/frame/{self.scan_id}/{aid}?w=320&v={mismatch}",
            headers=self._browser_headers(),
        )
        self.assertEqual(status, 404)
        payload = json.loads(raw.decode("utf-8"))
        self.assertEqual(payload["error"]["code"], "version_not_found")
        self.assertEqual(payload["error"]["message"], "这一版找不到了")
        after = set(frames_dir.iterdir()) if frames_dir.exists() else set()
        self.assertEqual(after, before)

        # 3) Matching v2 prefix returns v2 (blue).
        status, _, body_v2 = self._get(
            f"/api/footage/frame/{self.scan_id}/{aid}?w=320&v={sha2[:8]}",
            headers=self._browser_headers(),
        )
        self.assertEqual(status, 200)
        r2, _, b2 = self._mean_rgb(body_v2)
        self.assertGreater(b2, 180.0)
        self.assertLess(r2, 60.0)

    def test_index_unreadable_and_missing_asset_not_reported_as_version_not_found(self) -> None:
        self._write_manifest([])
        aid = "veridxerr01"

        # 1) Index unreadable -> media_not_found, NEVER version_not_found.
        for exc in (RuntimeError("disk offline"), ProjectStoreError("asset_library_unavailable", "素材库索引不可用")):
            with mock.patch.object(self.app, "load_asset_index", side_effect=exc):
                status, _, raw = self._get(
                    f"/api/footage/frame/{self.scan_id}/{aid}?w=320&v=99",
                    headers=self._browser_headers(),
                )
            self.assertEqual(status, 404)
            payload = json.loads(raw.decode("utf-8"))
            self.assertEqual(payload["error"]["code"], "media_not_found")
            self.assertEqual(payload["error"]["message"], "这张读不出来")

        # 2) Asset does not exist in index -> media_not_found, NEVER version_not_found.
        _, _, v1_path, _ = self._build_two_version_asset("vermissingfile01")
        status, _, raw = self._get(
            f"/api/footage/frame/{self.scan_id}/nonexistent01?w=320&v=99",
            headers=self._browser_headers(),
        )
        self.assertEqual(status, 404)
        payload = json.loads(raw.decode("utf-8"))
        self.assertEqual(payload["error"]["code"], "media_not_found")
        self.assertEqual(payload["error"]["message"], "这张读不出来")

        # 3) Valid version exists in index, but file on disk is missing -> media_not_found.
        v1_path.unlink()
        status, _, raw = self._get(
            f"/api/footage/frame/{self.scan_id}/vermissingfile01?w=320&v=1",
            headers=self._browser_headers(),
        )
        self.assertEqual(status, 404)
        payload = json.loads(raw.decode("utf-8"))
        self.assertEqual(payload["error"]["code"], "media_not_found")
        self.assertEqual(payload["error"]["message"], "这张读不出来")

    def test_ms_selects_video_frame_and_caches_per_bucket(self) -> None:
        if not _has_ffmpeg():
            self.skipTest("ffmpeg not installed")
        clip = self.project_dir / "red_then_blue.mp4"
        _make_red_then_blue_video(clip)
        asset_id = "m" * 32
        sha = _sha256_file(clip)
        self._write_manifest([self._make_item(clip, asset_id, "video", sha256=sha)])
        frames_dir = self.staging_dir / "frames"

        with mock.patch("scripts.intake.inbox_frame._score_frame", side_effect=AssertionError("must not score ms frame")):
            # First half (red), including ms=0 and bucket rounding (550 -> 500).
            status0, headers0, body0 = self._get(
                f"/api/footage/frame/{self.scan_id}/{asset_id}?w=320&ms=0",
                headers=self._browser_headers(),
            )
            self.assertEqual(status0, 200)
            self.assertEqual(headers0["cache-control-all"], "private, max-age=31536000, immutable")
            r0, _, b0 = self._mean_rgb(body0)
            self.assertGreater(r0, 180.0)
            self.assertLess(b0, 60.0)
            self.assertTrue((frames_dir / f"{sha}_320_ms0.jpg").is_file())

            status1, _, body1 = self._get(
                f"/api/footage/frame/{self.scan_id}/{asset_id}?w=320&ms=500",
                headers=self._browser_headers(),
            )
            self.assertEqual(status1, 200)
            r1, _, b1 = self._mean_rgb(body1)
            self.assertGreater(r1, 180.0)
            self.assertLess(b1, 60.0)
            self.assertTrue((frames_dir / f"{sha}_320_ms500.jpg").is_file())

            # Second half (blue).
            status2, _, body2 = self._get(
                f"/api/footage/frame/{self.scan_id}/{asset_id}?w=320&ms=3000",
                headers=self._browser_headers(),
            )
            self.assertEqual(status2, 200)
            r2, _, b2 = self._mean_rgb(body2)
            self.assertGreater(b2, 180.0)
            self.assertLess(r2, 60.0)
            self.assertTrue((frames_dir / f"{sha}_320_ms3000.jpg").is_file())

            # Past video duration clamps near the last frame instead of failing.
            status3, _, body3 = self._get(
                f"/api/footage/frame/{self.scan_id}/{asset_id}?w=320&ms=99000",
                headers=self._browser_headers(),
            )
            self.assertEqual(status3, 200)
            r3, _, b3 = self._mean_rgb(body3)
            self.assertGreater(b3, 180.0)
            self.assertLess(r3, 60.0)
            self.assertTrue((frames_dir / f"{sha}_320_ms99000.jpg").is_file())

        # Same 100ms bucket (550 -> 500) hits cache without calling _render_media.
        with mock.patch("scripts.intake.inbox_frame._render_media", side_effect=AssertionError("should hit ms bucket cache")):
            status_hit, _, body_hit = self._get(
                f"/api/footage/frame/{self.scan_id}/{asset_id}?w=320&ms=550",
                headers=self._browser_headers(),
            )
        self.assertEqual(status_hit, 200)
        self.assertEqual(body_hit, body1)

        # Omitted ms keeps the legacy cache filename distinct from ms=0.
        status_default, _, body_default = self._get(
            f"/api/footage/frame/{self.scan_id}/{asset_id}?w=320",
            headers=self._browser_headers(),
        )
        self.assertEqual(status_default, 200)
        self.assertTrue(body_default.startswith(b"\xff\xd8"))
        self.assertTrue((frames_dir / f"{sha}_320.jpg").is_file())

    def test_ms_validation_rejects_invalid_values(self) -> None:
        clip = self.project_dir / "invalid_ms.jpg"
        _make_portrait_exif_jpeg(clip)
        asset_id = "n" * 32
        self._write_manifest([self._make_item(clip, asset_id, "image")])

        for bad in ("?w=320&ms=-100", "?w=320&ms=1.5", "?w=320&ms=abc", "?w=320&ms=", "?w=320&ms=100&ms=200", "?w=320&ms=+100"):
            status, _, raw = self._get(
                f"/api/footage/frame/{self.scan_id}/{asset_id}{bad}",
                headers=self._browser_headers(),
            )
            self.assertEqual(status, 400, f"bad query {bad!r} returned {status}")
            payload = json.loads(raw.decode("utf-8"))
            self.assertEqual(payload["error"]["code"], "invalid_ms", f"bad query {bad!r} payload={payload}")

        for bad_ms in (-1, 1.5, "100", True):
            with self.assertRaises(ValueError):
                inbox_frame.render_frame(self.app, self.scan_id, asset_id, width=320, ms=bad_ms)  # type: ignore[arg-type]

    def test_ms_ignored_for_photo_and_missing_version_stays_404(self) -> None:
        photo = self.project_dir / "photo_ms.jpg"
        _make_portrait_exif_jpeg(photo)
        asset_id = "p" * 32
        sha = _sha256_file(photo)
        self._write_manifest([self._make_item(photo, asset_id, "image", sha256=sha)])
        frames_dir = self.staging_dir / "frames"

        status, _, body1 = self._get(
            f"/api/footage/frame/{self.scan_id}/{asset_id}?w=320&ms=500",
            headers=self._browser_headers(),
        )
        self.assertEqual(status, 200)
        self.assertTrue((frames_dir / f"{sha}_320.jpg").is_file())
        self.assertFalse((frames_dir / f"{sha}_320_ms500.jpg").exists())

        with mock.patch("scripts.intake.inbox_frame._render_media", side_effect=AssertionError("photo should reuse cache")):
            status2, _, body2 = self._get(
                f"/api/footage/frame/{self.scan_id}/{asset_id}?w=320&ms=1200",
                headers=self._browser_headers(),
            )
        self.assertEqual(status2, 200)
        self.assertEqual(body2, body1)

        # Missing version with ms still returns 404 version_not_found and creates no cache file.
        aid = "verms01"
        self._build_two_version_asset(aid)
        before = set(frames_dir.iterdir()) if frames_dir.exists() else set()
        status_v, _, raw_v = self._get(
            f"/api/footage/frame/{self.scan_id}/{aid}?w=320&v=99&ms=500",
            headers=self._browser_headers(),
        )
        self.assertEqual(status_v, 404)
        payload = json.loads(raw_v.decode("utf-8"))
        self.assertEqual(payload["error"]["code"], "version_not_found")
        self.assertEqual(payload["error"]["message"], "这一版找不到了")
        after = set(frames_dir.iterdir()) if frames_dir.exists() else set()
        self.assertEqual(after, before)

    def test_singleflight_distinguishes_ms_values(self) -> None:
        clip = self.project_dir / "sf_ms.mp4"
        write_bytes_atomic(clip, b"\x00\x00\x00\x18ftypmp42", random_temp=True, cleanup="always")
        asset_id = "q" * 32
        sha = _sha256_file(clip)
        self._write_manifest([self._make_item(clip, asset_id, "video", sha256=sha)])

        calls: list[int | None] = []
        calls_lock = threading.Lock()
        barrier = threading.Event()

        def fake_render(path: Path, media_type: str, width: int, deadline: float, ms: int | None = None) -> bytes:
            with calls_lock:
                calls.append(ms)
                if len(calls) >= 2:
                    barrier.set()
            barrier.wait(timeout=2)
            time.sleep(0.15)
            color = (220, 20, 20) if ms is not None else (20, 20, 220)
            buf = io.BytesIO()
            Image.new("RGB", (width, width), color).save(buf, format="JPEG")
            return buf.getvalue()

        results: dict[str, Path | None] = {}
        res_lock = threading.Lock()

        def run(label: str, ms: int | None) -> None:
            path = inbox_frame.render_frame(self.app, self.scan_id, asset_id, width=320, ms=ms)
            with res_lock:
                results[label] = path

        with mock.patch("scripts.intake.inbox_frame._render_media", side_effect=fake_render):
            threads = [
                threading.Thread(target=run, args=("default", None)),
                threading.Thread(target=run, args=("ms500", 500)),
                threading.Thread(target=run, args=("ms550", 550)),
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10)

        self.assertEqual(sorted(calls, key=lambda x: -1 if x is None else x), [None, 500])
        self.assertEqual(results["default"].name, f"{sha}_320.jpg")
        self.assertEqual(results["ms500"].name, f"{sha}_320_ms500.jpg")
        self.assertEqual(results["ms550"].name, f"{sha}_320_ms500.jpg")


if __name__ == "__main__":
    unittest.main()

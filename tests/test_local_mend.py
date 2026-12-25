"""Tests for local ffmpeg auto-fix backend (F17a)."""
from __future__ import annotations

import errno
import hashlib
import json
import os
import random
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest
from PIL import Image, ImageCms, ImageDraw, ImageOps, ImageStat

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from atomic_write import write_json_atomic, write_text_atomic
from intake import asset_library_index as ali
from intake import project_usage
from media import file_sha256, now_iso
from media_ops import local_mend as lm
from media_ops import processing_history as ph
from studio.desk import jobs
from studio.desk.registry import Registry
from studio.project_store import ProjectStore
from studio.routes import footage, returned_media
from tests.test_inbox_walkthrough import _TempTrashBackend


def _has_ffmpeg() -> bool:
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def _make_srgb_icc() -> bytes:
    profile = ImageCms.createProfile("sRGB")
    return ImageCms.ImageCmsProfile(profile).tobytes()


def _make_noisy_dark_photo(
    path: Path,
    *,
    size: tuple[int, int] = (240, 160),
    fmt: str = "JPEG",
    orientation: int | None = None,
    exif_dt: str | None = "2026:12:20 10:20:30",
    with_gps: bool = False,
    with_icc: bool = False,
    alpha: bool = False,
    seed: int = 7,
) -> Path:
    rng = random.Random(seed)
    path.parent.mkdir(parents=True, exist_ok=True)
    w, h = size
    mode = "RGBA" if alpha else "RGB"
    img = Image.new(mode, size)
    pixels = img.load()
    for y in range(h):
        for x in range(w):
            n = rng.randint(-18, 18)
            base_r = max(0, min(255, 65 + (x * 40 // max(1, w)) + n))
            base_g = max(0, min(255, 70 + (y * 35 // max(1, h)) + n))
            base_b = max(0, min(255, 80 + n))
            if alpha:
                pixels[x, y] = (base_r, base_g, base_b, 200 if x < w // 2 else 255)
            else:
                pixels[x, y] = (base_r, base_g, base_b)
    draw = ImageDraw.Draw(img)
    draw.rectangle([w // 4, h // 4, w // 2, h // 2], fill=(120, 90, 70, 255) if alpha else (120, 90, 70))

    kwargs: dict = {}
    exif = img.getexif()
    if orientation is not None:
        exif[274] = orientation
    if exif_dt:
        exif[306] = exif_dt
        exif[36867] = exif_dt
    if with_gps:
        gps_ifd = exif.get_ifd(34853)
        gps_ifd[1] = "N"
        gps_ifd[2] = (31.0, 14.0, 0.0)
        gps_ifd[3] = "E"
        gps_ifd[4] = (121.0, 28.0, 0.0)
    if exif_dt or orientation is not None or with_gps:
        kwargs["exif"] = exif.tobytes()
    if with_icc:
        kwargs["icc_profile"] = _make_srgb_icc()

    if fmt == "HEIF":
        from pillow_heif import register_heif_opener
        register_heif_opener()
        kwargs["quality"] = 90
    elif fmt == "JPEG":
        kwargs["quality"] = 92
    img.save(path, format=fmt, **kwargs)
    return path


def _image_luma_and_noise(path: Path) -> tuple[float, float]:
    if path.suffix.lower() == ".heic":
        from pillow_heif import register_heif_opener
        register_heif_opener()
    with Image.open(path) as img:
        img.load()
        gray = ImageOps.exif_transpose(img).convert("L")
        mean_luma = float(ImageStat.Stat(gray).mean[0])
        w, h = gray.size
        px = gray.tobytes()
        # Mean absolute horizontal neighbor difference as a simple noise proxy.
        total = 0.0
        count = 0
        step = max(1, min(w, h) // 160)
        for y in range(0, h, step):
            row = y * w
            for x in range(0, w - 1, step):
                total += abs(px[row + x + 1] - px[row + x])
                count += 1
        noise = total / max(1, count)
    return mean_luma, noise


def _ffprobe_json(path: Path, *, count_packets: bool = False) -> dict:
    cmd = ["ffprobe", "-v", "error"]
    if count_packets:
        cmd.append("-count_packets")
    cmd.extend(["-show_format", "-show_streams", "-of", "json", str(path)])
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=True)
    return json.loads(proc.stdout)


def _packet_pts_list(path: Path, stream_sel: str = "v:0") -> list[float]:
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", stream_sel,
         "-show_entries", "packet=pts_time", "-of", "csv=p=0", str(path)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=True,
    )
    out: list[float] = []
    for line in proc.stdout.splitlines():
        text = line.strip().rstrip(",")
        if text and text != "N/A":
            out.append(float(text))
    return out


def _audio_packet_hashes(path: Path) -> list[str]:
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0",
         "-show_packets", "-show_data_hash", "sha256",
         "-of", "json", str(path)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=True,
    )
    data = json.loads(proc.stdout)
    return [str(p.get("data_hash")) for p in data.get("packets") or []]


def _video_mean_luma(path: Path) -> float:
    proc = subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
         "-i", str(path), "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "pipe:1"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True,
    )
    data = proc.stdout
    return sum(data) / max(1, len(data))


def _make_h264_portrait_audio_video(path: Path) -> Path:
    """Create a 29.97fps H.264 MOV with AAC audio, displaymatrix rotation 90, and metadata."""
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = path.with_name(f".raw-{path.name}")
    cmd = [
        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=30000/1001:duration=1.2",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=1.2",
        "-vf", "eq=brightness=-0.18:contrast=0.85,noise=alls=10:allf=t",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "96k",
        "-metadata", "creation_time=2026-12-20T09:15:00Z",
        "-metadata", "com.apple.quicktime.location.ISO6709=+31.2304+121.4737/",
        "-movflags", "+use_metadata_tags",
        str(raw),
    ]
    subprocess.run(cmd, check=True)
    try:
        subprocess.run(
            [
                "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                "-display_rotation", "90", "-i", str(raw),
                "-map", "0", "-c", "copy",
                "-map_metadata", "0",
                "-movflags", "+use_metadata_tags",
                str(path),
            ],
            check=True,
        )
    finally:
        raw.unlink(missing_ok=True)
    return path


def _make_hevc_vfr_10bit_video(path: Path) -> Path:
    """Create a 10-bit HEVC (hvc1) MP4 with real variable frame timing and bt709 color tags."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # Build VFR using setpts so consecutive frame intervals alternate between 0.03s and 0.11s.
    cmd = [
        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=0.6",
        "-vf", "eq=brightness=-0.20,setpts='if(eq(N,0),0,PREV_OUTPTS+if(mod(N,2),0.03,0.11)/TB)'",
        "-fps_mode", "passthrough",
        "-c:v", "libx265", "-tag:v", "hvc1", "-preset", "ultrafast", "-crf", "24",
        "-pix_fmt", "yuv420p10le",
        "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-color_range", "tv",
        "-x265-params", "log-level=error:colorprim=bt709:transfer=bt709:colormatrix=bt709:range=limited",
        str(path),
    ]
    subprocess.run(cmd, check=True)
    return path


def _make_truncated_jpeg_with_valid_header(path: Path, *, size: tuple[int, int] = (240, 160)) -> Path:
    """Create a JPEG whose header is valid for Image.open() but body fails during load()."""
    tmp_full = path.with_name(f".full-{path.name}")
    _make_noisy_dark_photo(tmp_full, size=size, fmt="JPEG", seed=99)
    raw = tmp_full.read_bytes()
    tmp_full.unlink(missing_ok=True)
    # Keep header + start of scan, drop the tail so Pillow fails when decoding pixels.
    cut = max(256, len(raw) // 3)
    path.write_bytes(raw[:cut])
    return path


def _make_hevc_422_10bit_video(path: Path) -> Path:
    """Create a 10-bit 4:2:2 HEVC (hvc1) MP4 with yuv422p10le pixel format."""
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=0.4",
        "-vf", "eq=brightness=-0.15",
        "-c:v", "libx265", "-tag:v", "hvc1", "-preset", "ultrafast", "-crf", "24",
        "-pix_fmt", "yuv422p10le",
        "-x265-params", "log-level=error",
        str(path),
    ]
    subprocess.run(cmd, check=True)
    return path


def _make_full_range_yuvj_video(path: Path) -> Path:
    """Create an H.264 MP4 with full-range yuvj420p (pc) pixel format."""
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=0.4",
        "-vf", "eq=brightness=-0.15,scale=in_range=limited:out_range=full",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23",
        "-pix_fmt", "yuvj420p", "-color_range", "pc",
        str(path),
    ]
    subprocess.run(cmd, check=True)
    return path


def _make_long_h264_video(path: Path, duration_sec: float = 12.0, *, size: str = "640x360") -> Path:
    """Create a moderately long noisy video so real ffmpeg encode stays running long enough to stop."""
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=30:duration={duration_sec}",
        "-vf", "noise=alls=20:allf=t",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23", "-pix_fmt", "yuv420p",
        str(path),
    ]
    subprocess.run(cmd, check=True)
    return path


def _add_asset(index_path: Path, *, asset_id: str, title: str, rel_path: str, disk_path: Path,
               location_id: str = "local", live_photo_id: str | None = None,
               sha_override: str | None = None, size_override: int | None = None,
               category: str = "photo") -> str:
    sha = sha_override if sha_override is not None else file_sha256(disk_path)
    size = size_override if size_override is not None else disk_path.stat().st_size
    with ali._locked(index_path):
        index = ali.load_index(index_path) if index_path.exists() else ali.empty_index()
        record: dict = {
            "asset_id": asset_id,
            "title": title,
            "category": category,
            "public_status": "private",
            "card_path": f"cards/{asset_id}.asset.md",
            "icloud_copy": None,
            "source_project": None,
            "source": "archive",
            "source_relative_path": rel_path,
            "source_sha256": sha,
            "source_size": size,
            "notes": "",
            "uses": [],
            "cuts": [],
            "tags": [],
            "facts": "合成测试素材",
            "locations": [{"locationId": location_id, "path": rel_path, "kind": "original", "verified": True, "sha256": sha}],
            "processing": [],
            "livePhotoId": live_photo_id,
            "originalFilename": Path(rel_path).name,
        }
        updated, _ = ali.upsert_asset(index, record)
        ali._write(index_path, updated)
    return sha


def _wait_job(app: object, job_id: str, timeout: float = 120.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        view = jobs.show_job(app, job_id)
        if view["state"] not in ("queued", "running", "stopping"):
            return view
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} did not finish in {timeout}s")


def _call_op(reg: Registry, app: object, op: str, body: dict, *, auth: str = "browser") -> tuple[int, dict]:
    ctx = SimpleNamespace(app=app, headers={}, authorization=auth)
    return reg.dispatch(ctx, op, body)


class LocalMendTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name).resolve()
        self.state_dir = self.base / "state"
        self.media_root = self.base / "media"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.media_root.mkdir(parents=True, exist_ok=True)
        self.index_path = self.state_dir / "asset-library" / ali.INDEX_NAME
        self.index_path.parent.mkdir(parents=True, exist_ok=True)
        write_json_atomic(self.index_path, ali.empty_index())
        self.store = ProjectStore(self.state_dir)
        self.app = SimpleNamespace(
            store=self.store,
            state_dir=self.state_dir,
            media_root=self.media_root,
            asset_index_path=self.index_path,
        )
        self.trash_patch = mock.patch(
            "media_ops.processing_history.get_system_trash_backend",
            return_value=_TempTrashBackend(self.base / "trash"),
        )
        self.trash_patch.start()
        lm.reset_filter_cache()

    def tearDown(self) -> None:
        self.trash_patch.stop()
        lm.reset_filter_cache()
        self._tmp.cleanup()

    def test_tools_defaults_save_persist_corrupt_and_browser_auth(self) -> None:
        reg = Registry()
        footage.register(reg)
        catalog = {entry["op"]: entry for entry in reg.catalog()["operations"]}
        for op in ("footage.mend.tools", "footage.mend.tools.save",
                   "footage.mend.autofix.check", "footage.mend.autofix"):
            self.assertIn(op, catalog)
            self.assertEqual(catalog[op]["authorization"], "browser")

        st, body = _call_op(reg, self.app, "footage.mend.tools", {})
        self.assertEqual(st, 200)
        tools = {t["id"]: t for t in body["data"]["tools"]}
        self.assertEqual(list(tools.keys()), ["brighten", "sharpen", "denoise", "stabilize"])
        self.assertEqual((tools["brighten"]["on"], tools["brighten"]["amount"]), (True, 62))
        self.assertEqual((tools["sharpen"]["on"], tools["sharpen"]["amount"]), (True, 50))
        self.assertEqual((tools["denoise"]["on"], tools["denoise"]["amount"]), (True, 40))
        self.assertEqual((tools["stabilize"]["on"], tools["stabilize"]["amount"]), (False, None))
        self.assertIsNone(body["data"]["running"])

        # Save custom values and re-open with fresh app instance.
        new_tools = [
            {"id": "brighten", "on": True, "amount": 80},
            {"id": "sharpen", "on": False, "amount": 0},
            {"id": "denoise", "on": True, "amount": 55},
            {"id": "stabilize", "on": True, "amount": None},
        ]
        st_s, body_s = _call_op(reg, self.app, "footage.mend.tools.save", {"tools": new_tools})
        self.assertEqual(st_s, 200)
        reopened = lm.list_tools(self.app)
        rmap = {t["id"]: t for t in reopened["tools"]}
        self.assertEqual(rmap["brighten"]["amount"], 80)
        self.assertEqual((rmap["sharpen"]["on"], rmap["sharpen"]["amount"]), (False, 0))
        self.assertEqual(rmap["denoise"]["amount"], 55)
        self.assertEqual((rmap["stabilize"]["on"], rmap["stabilize"]["amount"]), (True, None))

        # Validation rejects out-of-range amount and non-null stabilize amount.
        with self.assertRaises(lm.LocalMendError) as ctx1:
            lm.save_tools(self.app, [{"id": "brighten", "on": True, "amount": 101}])
        self.assertEqual(ctx1.exception.status, 422)
        with self.assertRaises(lm.LocalMendError) as ctx2:
            lm.save_tools(self.app, [{"id": "stabilize", "on": True, "amount": 50}])
        self.assertEqual(ctx2.exception.status, 422)

        # Corrupt settings file -> 503 settings_unreadable everywhere, never overwritten!
        settings_file = self.state_dir / "settings" / "local-mend.json"
        write_text_atomic(settings_file, "{not valid json")
        for fn in (
            lambda: lm.list_tools(self.app),
            lambda: lm.save_tools(self.app, new_tools),
            lambda: lm.check_autofix(self.app, ["a1"]),
            lambda: lm.autofix(self.app, ["a1"], key="k-corrupt"),
        ):
            with self.assertRaises(lm.LocalMendError) as ctx:
                fn()
            self.assertEqual(ctx.exception.status, 503)
            self.assertEqual(ctx.exception.code, "settings_unreadable")
        self.assertEqual(settings_file.read_text(encoding="utf-8"), "{not valid json")

    def test_real_ffmpeg_photos_jpg_png_heic_and_heic_fallback(self) -> None:
        if not _has_ffmpeg():
            pytest.skip("开发机没有安装 ffmpeg/ffprobe")

        jpg = self.media_root / "2026-12" / "p_exif.jpg"
        png = self.media_root / "2026-12" / "p_alpha.png"
        heic = self.media_root / "2026-12" / "p_apple.heic"
        _make_noisy_dark_photo(jpg, size=(240, 160), fmt="JPEG", orientation=6, with_gps=True, with_icc=True, seed=1)
        _make_noisy_dark_photo(png, size=(200, 150), fmt="PNG", alpha=True, with_icc=True, seed=2)
        _make_noisy_dark_photo(heic, size=(180, 120), fmt="HEIF", with_icc=True, seed=3)

        orig_shas = {p: file_sha256(p) for p in (jpg, png, heic)}
        orig_mtimes = {p: p.stat().st_mtime_ns for p in (jpg, png, heic)}
        orig_metrics = {p: _image_luma_and_noise(p) for p in (jpg, png, heic)}

        _add_asset(self.index_path, asset_id="a_jpg", title="夜景JPG", rel_path="2026-12/p_exif.jpg", disk_path=jpg)
        _add_asset(self.index_path, asset_id="a_png", title="透明PNG", rel_path="2026-12/p_alpha.png", disk_path=png)
        _add_asset(self.index_path, asset_id="a_heic", title="苹果HEIC", rel_path="2026-12/p_apple.heic", disk_path=heic)

        # Turn on brighten + sharpen + denoise + stabilize (photo ignores stabilize!)
        lm.save_tools(self.app, [
            {"id": "brighten", "on": True, "amount": 70},
            {"id": "sharpen", "on": True, "amount": 50},
            {"id": "denoise", "on": True, "amount": 75},
            {"id": "stabilize", "on": True, "amount": None},
        ])
        res = lm.autofix(self.app, ["a_jpg", "a_png", "a_heic"], key="k-photos")
        # Idempotent key returns same jobId
        self.assertEqual(lm.autofix(self.app, ["a_jpg", "a_png", "a_heic"], key="k-photos")["jobId"], res["jobId"])
        job = _wait_job(self.app, res["jobId"])
        self.assertEqual(job["state"], "done", job)
        done = {item["assetId"]: item for item in job["receipt"]["done"]}
        self.assertEqual(set(done.keys()), {"a_jpg", "a_png", "a_heic"})

        for aid, orig_p, exp_size, exp_ext in (
            ("a_jpg", jpg, (320, 480), ".jpg"),  # orientation=6 rotates 240x160 -> 160x240, 2x -> 320x480
            ("a_png", png, (400, 300), ".png"),
            ("a_heic", heic, (360, 240), ".heic"),
        ):
            # Original untouched
            self.assertEqual(file_sha256(orig_p), orig_shas[orig_p])
            self.assertEqual(orig_p.stat().st_mtime_ns, orig_mtimes[orig_p])

            rec = returned_media._read_receipt(self.app, done[aid]["returnId"])
            self.assertEqual(rec["from"], "local")
            self.assertEqual(rec["origAssetId"], aid)
            self.assertEqual(rec["did"], "调亮、变清晰、去噪点")  # stabilize ignored for photos
            out_p = Path(rec["path"])
            self.assertEqual(out_p.suffix.lower(), exp_ext)
            self.assertIn("修好的", out_p.parts)

            pair = ph._read_json_strict(ph._pair_path(self.app, done[aid]["pairId"]))
            self.assertEqual(pair["state"], "ready")
            self.assertEqual(pair["evidence"], ["local"])
            self.assertEqual(pair["returned"]["software"], "这台电脑")
            self.assertIsNotNone(pair["returned"]["frame"])
            self.assertTrue((self.state_dir / pair["returned"]["frame"]).is_file())

            if exp_ext == ".heic":
                from pillow_heif import register_heif_opener
                register_heif_opener()
            with Image.open(out_p) as out_img:
                out_img.load()
                upright = ImageOps.exif_transpose(out_img)
                self.assertEqual(upright.size, exp_size)
                if aid == "a_jpg":
                    exif = out_img.getexif()
                    self.assertEqual(exif.get(36867), "2026:12:20 10:20:30")
                    self.assertIn(34853, exif)
                    self.assertIn("icc_profile", out_img.info)
                if aid == "a_png":
                    self.assertEqual(out_img.mode, "RGBA")
                    self.assertIn("icc_profile", out_img.info)

            out_luma, _out_noise = _image_luma_and_noise(out_p)
            orig_luma, _orig_noise = orig_metrics[orig_p]
            self.assertGreater(out_luma, orig_luma + 5.0)

            # Re-running match_returned must not alter local pair
            rematched = ph.match_returned(self.app, [done[aid]["returnId"]])["pairs"][0]
            self.assertEqual(rematched["evidence"], ["local"])
            self.assertEqual(rematched["original"]["assetId"], aid)

        # Pure denoise strictly lowers high-frequency pixel noise on the photo.
        lm.save_tools(self.app, [
            {"id": "brighten", "on": False, "amount": 0},
            {"id": "sharpen", "on": False, "amount": 0},
            {"id": "denoise", "on": True, "amount": 80},
            {"id": "stabilize", "on": False, "amount": None},
        ])
        res_dn = lm.autofix(self.app, ["a_jpg"], key="k-denoise-only")
        job_dn = _wait_job(self.app, res_dn["jobId"])
        self.assertEqual(job_dn["state"], "done", job_dn)
        dn_item = job_dn["receipt"]["done"][0]
        self.assertEqual(dn_item["did"], "去噪点")
        dn_rec = returned_media._read_receipt(self.app, dn_item["returnId"])
        _, dn_noise = _image_luma_and_noise(Path(dn_rec["path"]))
        _, jpg_orig_noise = orig_metrics[jpg]
        self.assertLess(dn_noise, jpg_orig_noise)

        # HEIC write failure falls back to JPG with needsRelink=True
        orig_save = lm._save_image_atomic
        def _fail_heif(img, dest_path, *, ext, exif_bytes, icc_profile, pnginfo):
            if ext == ".heic":
                with mock.patch.object(lm, "_register_heif", return_value=False):
                    return orig_save(img, dest_path, ext=ext, exif_bytes=exif_bytes, icc_profile=icc_profile, pnginfo=pnginfo)
            return orig_save(img, dest_path, ext=ext, exif_bytes=exif_bytes, icc_profile=icc_profile, pnginfo=pnginfo)

        # Only fail the save step, not header/open step.
        with mock.patch.object(lm, "_save_image_atomic", side_effect=_fail_heif):
            res_fb = lm.autofix(self.app, ["a_heic"], key="k-heic-fallback")
            job_fb = _wait_job(self.app, res_fb["jobId"])
        self.assertEqual(job_fb["state"], "done", job_fb)
        fb_item = job_fb["receipt"]["done"][0]
        self.assertTrue(fb_item["needsRelink"])
        self.assertTrue(fb_item["name"].endswith(".jpg"))
        self.assertIn(lm.NEEDS_RELINK_NOTE, fb_item["notes"])
        fb_pair = ph._read_json_strict(ph._pair_path(self.app, fb_item["pairId"]))
        self.assertTrue(fb_pair.get("needsRelink"))
        self.assertEqual(fb_pair.get("needsRelinkNote"), lm.NEEDS_RELINK_NOTE)

    def test_real_ffmpeg_videos_h264_portrait_audio_and_hevc_vfr_10bit(self) -> None:
        if not _has_ffmpeg():
            pytest.skip("开发机没有安装 ffmpeg/ffprobe")

        v_h264 = self.media_root / "2026-12" / "portrait_2997.mov"
        v_hevc = self.media_root / "2026-12" / "hevc_vfr_10.mp4"
        _make_h264_portrait_audio_video(v_h264)
        _make_hevc_vfr_10bit_video(v_hevc)

        orig_h264_sha = file_sha256(v_h264)
        orig_hevc_sha = file_sha256(v_hevc)
        orig_h264_mtime = v_h264.stat().st_mtime_ns
        orig_hevc_mtime = v_hevc.stat().st_mtime_ns

        _add_asset(self.index_path, asset_id="v_h264", title="竖拍口播", rel_path="2026-12/portrait_2997.mov", disk_path=v_h264, category="video")
        _add_asset(self.index_path, asset_id="v_hevc", title="可变帧率HEVC", rel_path="2026-12/hevc_vfr_10.mp4", disk_path=v_hevc, category="video")

        lm.save_tools(self.app, [
            {"id": "brighten", "on": True, "amount": 62},
            {"id": "sharpen", "on": True, "amount": 50},
            {"id": "denoise", "on": True, "amount": 40},
            {"id": "stabilize", "on": False, "amount": None},
        ])
        res = lm.autofix(self.app, ["v_h264", "v_hevc"], key="k-videos")
        job = _wait_job(self.app, res["jobId"], timeout=180.0)
        self.assertEqual(job["state"], "done", job)
        done = {item["assetId"]: item for item in job["receipt"]["done"]}

        # Originals untouched
        self.assertEqual(file_sha256(v_h264), orig_h264_sha)
        self.assertEqual(v_h264.stat().st_mtime_ns, orig_h264_mtime)
        self.assertEqual(file_sha256(v_hevc), orig_hevc_sha)
        self.assertEqual(v_hevc.stat().st_mtime_ns, orig_hevc_mtime)

        # Verify H.264 portrait + AAC audio copy + metadata + luma + upscale
        rec1 = returned_media._read_receipt(self.app, done["v_h264"]["returnId"])
        out1 = Path(rec1["path"])
        self.assertEqual(out1.suffix.lower(), ".mov")
        p1_orig = lm._extract_video_info(_ffprobe_json(v_h264, count_packets=True))
        self.assertLess(p1_orig["display_width"], p1_orig["display_height"])  # fixture really is portrait
        p1_out = lm._extract_video_info(_ffprobe_json(out1, count_packets=True))
        self.assertEqual(p1_out["codec_name"], "h264")
        self.assertEqual((p1_out["display_width"], p1_out["display_height"]),
                         (p1_orig["display_width"] * 2, p1_orig["display_height"] * 2))
        self.assertLess(p1_out["display_width"], p1_out["display_height"])  # still portrait
        self.assertEqual(p1_out["frame_count"], p1_orig["frame_count"])
        one_frame = 1.0 / (p1_orig["fps"] or 29.97)
        self.assertLessEqual(abs(p1_out["duration_sec"] - p1_orig["duration_sec"]), one_frame + 0.002)
        self.assertEqual(_audio_packet_hashes(out1), _audio_packet_hashes(v_h264))
        self.assertGreater(_video_mean_luma(out1), _video_mean_luma(v_h264) + 5.0)
        fmt_tags_out = _ffprobe_json(out1).get("format", {}).get("tags", {})
        self.assertIn("2026-12-20", str(fmt_tags_out.get("creation_time", "")))

        # Verify HEVC hvc1 + 10-bit + color tags + VFR preserved
        rec2 = returned_media._read_receipt(self.app, done["v_hevc"]["returnId"])
        out2 = Path(rec2["path"])
        self.assertEqual(out2.suffix.lower(), ".mp4")
        p2_orig = lm._extract_video_info(_ffprobe_json(v_hevc, count_packets=True))
        p2_out = lm._extract_video_info(_ffprobe_json(out2, count_packets=True))
        self.assertEqual(p2_out["codec_name"], "hevc")
        self.assertEqual(p2_out["codec_tag"], "hvc1")
        self.assertIn("10", p2_out["pix_fmt"] or "")
        self.assertEqual(p2_out["color_primaries"], "bt709")
        self.assertEqual(p2_out["color_transfer"], "bt709")
        self.assertEqual(p2_out["color_space"], "bt709")
        self.assertEqual(p2_out["frame_count"], p2_orig["frame_count"])
        self.assertEqual((p2_out["display_width"], p2_out["display_height"]), (640, 480))
        pts_orig = sorted(_packet_pts_list(v_hevc))
        pts_out = sorted(_packet_pts_list(out2))
        self.assertEqual(len(pts_out), len(pts_orig))
        max_pts_diff = max(abs(a - b) for a, b in zip(pts_orig, pts_out))
        self.assertLessEqual(max_pts_diff, 0.001, f"VFR PTS drift {max_pts_diff:.6f}s > 1ms")
        deltas_out = [round(pts_out[i + 1] - pts_out[i], 3) for i in range(len(pts_out) - 1)]
        self.assertGreater(max(deltas_out) - min(deltas_out), 0.04, f"VFR lost: {deltas_out}")

    def test_already_large_live_photo_dolby_and_stabilize_mocked(self) -> None:
        if not _has_ffmpeg():
            pytest.skip("开发机没有安装 ffmpeg/ffprobe")

        # Live photo: only photo modified, video untouched, note recorded
        live_jpg = self.media_root / "2026-12" / "IMG_L1.jpg"
        live_mov = self.media_root / "2026-12" / "IMG_L1.mov"
        _make_noisy_dark_photo(live_jpg, size=(160, 120), fmt="JPEG", seed=9)
        _make_h264_portrait_audio_video(live_mov)
        live_mov_sha = file_sha256(live_mov)
        _add_asset(self.index_path, asset_id="a_live", title="实况照片", rel_path="2026-12/IMG_L1.jpg",
                   disk_path=live_jpg, live_photo_id="lp-1")

        chk = lm.check_autofix(self.app, ["a_live"])
        self.assertTrue(chk["items"][0]["ok"])
        self.assertIn(lm.LIVE_PHOTO_NOTE, chk["items"][0]["notes"])

        # Already-large photo (>=12000) -> only sharpen, no upscale
        big_fake_info = {"width": 12000, "height": 8000, "display_width": 12000, "display_height": 8000,
                         "rotation": 1, "captured_at": None}
        with mock.patch.object(lm, "_probe_image_header", return_value=big_fake_info):
            chk_big = lm.check_autofix(self.app, ["a_live"])
        self.assertIn(lm.ALREADY_LARGE_NOTE, chk_big["items"][0]["notes"])

        # Dolby Vision video detection using real ffprobe DOVI side_data structure
        v_dv = self.media_root / "2026-12" / "dv_sample.mov"
        _make_hevc_vfr_10bit_video(v_dv)
        _add_asset(self.index_path, asset_id="v_dv", title="杜比视界", rel_path="2026-12/dv_sample.mov", disk_path=v_dv, category="video")
        dv_ffprobe_payload = {
            "format": {"duration": "0.600000", "tags": {}},
            "streams": [{
                "index": 0, "codec_type": "video", "codec_name": "hevc", "codec_tag_string": "hvc1",
                "width": 3840, "height": 2160, "pix_fmt": "yuv420p10le",
                "color_range": "tv", "color_space": "bt2020nc",
                "color_primaries": "bt2020", "color_transfer": "arib-std-b67",
                "avg_frame_rate": "30/1", "r_frame_rate": "30/1", "nb_frames": "18",
                "side_data_list": [{
                    "side_data_type": "DOVI configuration record",
                    "dv_version_major": 1, "dv_version_minor": 0,
                    "dv_profile": 8, "dv_level": 6,
                    "rpu_present_flag": 1, "el_present_flag": 0, "bl_present_flag": 1,
                    "dv_bl_signal_compatibility_id": 4,
                }],
            }],
        }
        with mock.patch.object(lm, "_probe_video_header", return_value=dv_ffprobe_payload):
            chk_dv = lm.check_autofix(self.app, ["v_dv"])
        self.assertTrue(chk_dv["items"][0]["ok"])
        self.assertIn(lm.DOVI_NOTE, chk_dv["items"][0]["notes"])
        self.assertIn(lm.ALREADY_LARGE_NOTE, chk_dv["items"][0]["notes"])

        # Live video half stays completely untouched
        res_live = lm.autofix(self.app, ["a_live"], key="k-live")
        job_live = _wait_job(self.app, res_live["jobId"])
        self.assertEqual(job_live["state"], "done", job_live)
        self.assertIn(lm.LIVE_PHOTO_NOTE, job_live["receipt"]["done"][0]["notes"])
        self.assertEqual(file_sha256(live_mov), live_mov_sha)

        # Stabilize: mock missing vidstab -> available=False with exact why
        lm.reset_filter_cache()
        with mock.patch.object(lm, "_query_ffmpeg_filters", return_value=" ... eq  V->V Adjust brightness.\n"):
            tools_no_vs = {t["id"]: t for t in lm.list_tools(self.app)["tools"]}
            self.assertFalse(tools_no_vs["stabilize"]["available"])
            self.assertEqual(tools_no_vs["stabilize"]["why"], "这台电脑的 ffmpeg 没有防抖")

        # Stabilize: mock present vidstab -> runs 2 passes (vidstabdetect + vidstabtransform), deletes .trf
        lm.reset_filter_cache()
        seen_cmds: list[list[str]] = []
        trf_paths: list[Path] = []
        def _fake_run(cmd, **kwargs):
            seen_cmds.append(list(cmd))
            joined = " ".join(cmd)
            if "vidstabdetect" in joined:
                m = joined.split("result='", 1)[1].split("'", 1)[0].replace("\\", "")
                p = Path(m)
                p.write_text("dummy trf", encoding="utf-8")
                trf_paths.append(p)
            else:
                out_p = Path(cmd[-1])
                shutil.copy2(v_dv, out_p)

        with mock.patch.object(lm, "_query_ffmpeg_filters", return_value=" ... vidstabdetect\n ... vidstabtransform\n"):
            lm.save_tools(self.app, [
                {"id": "brighten", "on": False, "amount": 0},
                {"id": "sharpen", "on": False, "amount": 0},
                {"id": "denoise", "on": False, "amount": 0},
                {"id": "stabilize", "on": True, "amount": None},
            ])
            tools_vs = {t["id"]: t for t in lm.list_tools(self.app)["tools"]}
            self.assertTrue(tools_vs["stabilize"]["available"])
            with mock.patch.object(lm, "_run_ffmpeg_video", side_effect=_fake_run):
                res_vs = lm.autofix(self.app, ["v_dv"], key="k-vs-mock")
                job_vs = _wait_job(self.app, res_vs["jobId"])
        self.assertEqual(job_vs["state"], "done", job_vs)
        self.assertEqual(len(seen_cmds), 2)
        self.assertIn("vidstabdetect", " ".join(seen_cmds[0]))
        self.assertIn("vidstabtransform", " ".join(seen_cmds[1]))
        self.assertEqual(job_vs["receipt"]["done"][0]["did"], "防抖")
        self.assertTrue(trf_paths and not trf_paths[0].exists())

    def test_real_ffmpeg_stabilize_if_available(self) -> None:
        if not _has_ffmpeg():
            pytest.skip("开发机没有安装 ffmpeg/ffprobe")
        lm.reset_filter_cache()
        ok, why = lm._probe_vidstab_available(lm._ffmpeg_bin())
        if not ok:
            pytest.skip(f"开发机 ffmpeg 没有防抖滤镜：{why}")
        v = self.media_root / "2026-12" / "shake.mp4"
        _make_hevc_vfr_10bit_video(v)
        _add_asset(self.index_path, asset_id="v_shake", title="抖动视频", rel_path="2026-12/shake.mp4", disk_path=v, category="video")
        lm.save_tools(self.app, [
            {"id": "brighten", "on": False, "amount": 0},
            {"id": "sharpen", "on": False, "amount": 0},
            {"id": "denoise", "on": False, "amount": 0},
            {"id": "stabilize", "on": True, "amount": None},
        ])
        res = lm.autofix(self.app, ["v_shake"], key="k-vs-real")
        job = _wait_job(self.app, res["jobId"], timeout=120.0)
        self.assertEqual(job["state"], "done", job)
        self.assertEqual(job["receipt"]["done"][0]["did"], "防抖")

    def test_fix_three_swap_and_undo_preserves_archive_original(self) -> None:
        if not _has_ffmpeg():
            pytest.skip("开发机没有安装 ffmpeg/ffprobe")

        ws = self.base / "works" / "demo-work"
        (ws / "media").mkdir(parents=True, exist_ok=True)
        proj = self.store.create_project(title="演示作品", local_workspace=str(ws))
        pid = str(proj["id"])

        assets = []
        usage_items = []
        for idx in range(3):
            p = self.media_root / "2026-12" / f"S_{idx}.jpg"
            _make_noisy_dark_photo(p, size=(160, 120), fmt="JPEG", seed=20 + idx)
            sha = _add_asset(self.index_path, asset_id=f"a_s{idx}", title=f"素材{idx}", rel_path=f"2026-12/S_{idx}.jpg", disk_path=p)
            copy_p = ws / "media" / p.name
            shutil.copy2(p, copy_p)
            usage_items.append({"relPath": f"media/{p.name}", "assetId": f"a_s{idx}", "sha256": sha,
                                "size": p.stat().st_size, "ranges": [], "receiptIds": [f"r{idx}"]})
            assets.append((f"a_s{idx}", p, sha, copy_p))

        write_json_atomic(ws / project_usage.MATERIAL_USAGE_RELPATH, {
            "schema_version": 1, "revision": 1, "updated_at": now_iso(), "items": usage_items,
        })

        res = lm.autofix(self.app, [a[0] for a in assets], key="k-3", project_id=pid)
        job = _wait_job(self.app, res["jobId"])
        self.assertEqual(job["state"], "done", job)
        pair_ids = [item["pairId"] for item in job["receipt"]["done"]]
        self.assertEqual(len(pair_ids), 3)

        # Swap in using existing processing_history.swap_in
        swapped = ph.swap_in(self.app, pair_ids, key="k-swap-3")
        self.assertEqual(len(swapped["swapped"]), 3)
        for sw, (aid, orig_p, orig_sha, copy_p) in zip(swapped["swapped"], assets):
            self.assertEqual(file_sha256(orig_p), orig_sha)  # archive original untouched
            self.assertNotEqual(file_sha256(copy_p), orig_sha)  # work now holds repaired copy
            # Undo brings work back to exact original fingerprint
            ph.undo_swap(self.app, sw["swapId"])
            self.assertEqual(file_sha256(copy_p), orig_sha)
            self.assertEqual(file_sha256(orig_p), orig_sha)

    def test_preflight_no_hash_and_errors_match_run(self) -> None:
        if not _has_ffmpeg():
            pytest.skip("开发机没有安装 ffmpeg/ffprobe")

        # Format unsupported (.dng / .insv)
        dng = self.media_root / "2026-12" / "raw_shot.dng"
        insv = self.media_root / "2026-12" / "pano.insv"
        dng.parent.mkdir(parents=True, exist_ok=True)
        dng.write_bytes(b"RAW")
        insv.write_bytes(b"INSV")
        _add_asset(self.index_path, asset_id="a_dng", title="RAW", rel_path="2026-12/raw_shot.dng", disk_path=dng, category="photo")
        _add_asset(self.index_path, asset_id="a_insv", title="INSV", rel_path="2026-12/pano.insv", disk_path=insv, category="video")

        # Offline external disk
        _add_asset(self.index_path, asset_id="a_off", title="外接盘素材", rel_path="2026/off.jpg",
                   disk_path=dng, location_id="ext-1", sha_override="0" * 64, size_override=1234)
        fake_labels = ({"ext-1": {"id": "ext-1", "label": "旅拍盘", "online": False}}, False)

        # Check must NOT call cached_file_sha256 or file_sha256!
        with mock.patch("intake.fetch_asset._load_location_labels", return_value=fake_labels), \
             mock.patch("intake.fetch_asset.cached_file_sha256", side_effect=AssertionError("check must not hash")), \
             mock.patch("media.cached_file_sha256", side_effect=AssertionError("check must not hash")):
            chk = lm.check_autofix(self.app, ["a_dng", "a_insv", "a_off"])
        by_id = {it["assetId"]: it for it in chk["items"]}
        self.assertEqual(by_id["a_dng"]["why"], lm.UNSUPPORTED_FORMAT_WHY)
        self.assertEqual(by_id["a_insv"]["why"], lm.UNSUPPORTED_FORMAT_WHY)
        self.assertEqual(by_id["a_off"]["why"], "在「旅拍盘」上，插上再修")
        self.assertEqual(chk["needBytes"], 0)

        # Real run gives exact same reasons
        with mock.patch("intake.fetch_asset._load_location_labels", return_value=fake_labels):
            res = lm.autofix(self.app, ["a_dng", "a_insv", "a_off"], key="k-errs")
            job = _wait_job(self.app, res["jobId"])
        failed_map = {f["assetId"]: f["why"] for f in job["receipt"]["failed"]}
        self.assertEqual(failed_map["a_dng"], by_id["a_dng"]["why"])
        self.assertEqual(failed_map["a_insv"], by_id["a_insv"]["why"])
        self.assertEqual(failed_map["a_off"], by_id["a_off"]["why"])
        # Non-repair skips (unsupported format / offline disk) do NOT trigger consecutive failure stop.
        self.assertIsNone(job["receipt"]["stoppedReason"])

        # No space -> 507 no_space with shortfall, nothing created
        ok_p = self.media_root / "2026-12" / "need_space.jpg"
        _make_noisy_dark_photo(ok_p, size=(160, 120), fmt="JPEG", seed=40)
        _add_asset(self.index_path, asset_id="a_space", title="大文件", rel_path="2026-12/need_space.jpg", disk_path=ok_p)
        fake_usage = shutil._ntuple_diskusage(10**10, 10**10 - 1024, 1024)
        with mock.patch("shutil.disk_usage", return_value=fake_usage):
            chk_s = lm.check_autofix(self.app, ["a_space"])
            self.assertGreater(chk_s["needBytes"], lm.SPACE_RESERVE_BYTES)
            with self.assertRaises(lm.LocalMendError) as ctx:
                lm.autofix(self.app, ["a_space"], key="k-nospace")
        self.assertEqual(ctx.exception.status, 507)
        self.assertEqual(ctx.exception.code, "no_space")
        self.assertIn("还差", ctx.exception.message)
        self.assertFalse((self.media_root / "修好的").exists())

    def test_one_bad_continues_and_three_bad_stops(self) -> None:
        if not _has_ffmpeg():
            pytest.skip("开发机没有安装 ffmpeg/ffprobe")

        good1 = self.media_root / "2026-12" / "g1.jpg"
        bad1 = self.media_root / "2026-12" / "b1.jpg"
        good2 = self.media_root / "2026-12" / "g2.jpg"
        _make_noisy_dark_photo(good1, size=(120, 90), fmt="JPEG", seed=51)
        bad1.write_bytes(b"corrupt jpeg data")
        _make_noisy_dark_photo(good2, size=(120, 90), fmt="JPEG", seed=52)
        _add_asset(self.index_path, asset_id="g1", title="好1", rel_path="2026-12/g1.jpg", disk_path=good1)
        _add_asset(self.index_path, asset_id="b1", title="坏1", rel_path="2026-12/b1.jpg", disk_path=bad1)
        _add_asset(self.index_path, asset_id="g2", title="好2", rel_path="2026-12/g2.jpg", disk_path=good2)

        res = lm.autofix(self.app, ["g1", "b1", "g2"], key="k-partial")
        job = _wait_job(self.app, res["jobId"])
        self.assertEqual(job["state"], "done")
        self.assertEqual([d["assetId"] for d in job["receipt"]["done"]], ["g1", "g2"])
        self.assertEqual([f["assetId"] for f in job["receipt"]["failed"]], ["b1"])

        # 3 consecutive failures stop before the 4th item
        # 3 consecutive REAL repair failures (valid header, truncated body) stop before the 4th item.
        rb1 = self.media_root / "2026-12" / "rb1.jpg"
        rb2 = self.media_root / "2026-12" / "rb2.jpg"
        rb3 = self.media_root / "2026-12" / "rb3.jpg"
        _make_truncated_jpeg_with_valid_header(rb1)
        _make_truncated_jpeg_with_valid_header(rb2)
        _make_truncated_jpeg_with_valid_header(rb3)
        _add_asset(self.index_path, asset_id="rb1", title="真坏1", rel_path="2026-12/rb1.jpg", disk_path=rb1)
        _add_asset(self.index_path, asset_id="rb2", title="真坏2", rel_path="2026-12/rb2.jpg", disk_path=rb2)
        _add_asset(self.index_path, asset_id="rb3", title="真坏3", rel_path="2026-12/rb3.jpg", disk_path=rb3)
        res3 = lm.autofix(self.app, ["rb1", "rb2", "rb3", "g1"], key="k-3bad")
        job3 = _wait_job(self.app, res3["jobId"])
        self.assertEqual(job3["state"], "failed")
        self.assertEqual(len(job3["receipt"]["failed"]), 3)
        self.assertEqual(job3["receipt"]["done"], [])
        self.assertIn("连续失败 3 个", job3["receipt"]["stoppedReason"])

        # First 3 on offline external disk, 4th valid -> 4th MUST be repaired!
        off_dummy = self.media_root / "2026-12" / "off_dummy.jpg"
        off_dummy.write_bytes(b"OFFLINE")
        for idx in range(3):
            _add_asset(
                self.index_path,
                asset_id=f"off{idx}",
                title=f"离线{idx}",
                rel_path=f"2026/off{idx}.jpg",
                disk_path=off_dummy,
                location_id="ext-off",
                sha_override="0" * 64,
                size_override=1234,
            )
        fake_labels = ({"ext-off": {"id": "ext-off", "label": "旅拍盘", "online": False}}, False)
        with mock.patch("intake.fetch_asset._load_location_labels", return_value=fake_labels):
            res_off = lm.autofix(self.app, ["off0", "off1", "off2", "g1"], key="k-off3-then-good")
            job_off = _wait_job(self.app, res_off["jobId"])
        self.assertEqual(job_off["state"], "done", job_off)
        self.assertEqual([d["assetId"] for d in job_off["receipt"]["done"]], ["g1"])
        self.assertEqual(len(job_off["receipt"]["failed"]), 3)
        self.assertIsNone(job_off["receipt"]["stoppedReason"])

    def test_frame_count_skips_count_packets_when_nb_frames_present(self) -> None:
        if not _has_ffmpeg():
            pytest.skip("开发机没有安装 ffmpeg/ffprobe")
        v = self.media_root / "2026-12" / "has_nb.mov"
        _make_h264_portrait_audio_video(v)

        seen_cmds: list[tuple[list[str], float | None]] = []
        real_run_ffprobe = lm._run_ffprobe_json

        def _spy_ffprobe(cmd, *, timeout, should_stop=None):
            seen_cmds.append((list(cmd), timeout))
            return real_run_ffprobe(cmd, timeout=timeout, should_stop=should_stop)

        with mock.patch.object(lm, "_run_ffprobe_json", side_effect=_spy_ffprobe):
            payload = lm._probe_video_header(v, count_packets=True)
        info = lm._extract_video_info(payload)
        self.assertEqual(info["frame_count_method"], "nb_frames")
        self.assertTrue(seen_cmds)
        for cmd, _timeout in seen_cmds:
            self.assertNotIn("-count_packets", cmd, f"unexpected -count_packets: {cmd}")

        # Verify output with nb_frames also does NOT invoke -count_packets.
        seen_cmds.clear()
        plan = lm._AssetInspection(
            asset_id="v_nb", asset=None, latest=None, ok=True, why=None, notes=[],
            kind="video", src_path=v, size_bytes=v.stat().st_size,
            width=info["width"], height=info["height"],
            display_width=info["display_width"], display_height=info["display_height"],
            rotation=info["rotation"], codec_name=info["codec_name"], codec_tag=info["codec_tag"],
            pix_fmt=info["pix_fmt"], color_range=info["color_range"], color_space=info["color_space"],
            color_primaries=info["color_primaries"], color_transfer=info["color_transfer"],
            duration_sec=info["duration_sec"], fps=info["fps"], time_base=info["time_base"],
            frame_count=info["frame_count"], frame_count_method="nb_frames",
            has_dovi=False, has_hdr_gainmap=False, known_audio_maps=(), unknown_audio_count=0,
            is_live_only=False, ext=".mov", filename="has_nb.mov", orig_captured_at=None,
            upscale=False, out_width=info["display_width"], out_height=info["display_height"],
            active_actions=["brighten"], did_text="调亮",
        )
        with mock.patch.object(lm, "_run_ffprobe_json", side_effect=_spy_ffprobe):
            lm._verify_video_output(plan, v)
        for cmd, _timeout in seen_cmds:
            self.assertNotIn("-count_packets", cmd)

        # When header lacks nb_frames, count_packets runs with timeout=None.
        seen_cmds.clear()
        header_no_nb = {"format": {"duration": "1.0"}, "streams": [
            {"index": 0, "codec_type": "video", "codec_name": "h264", "width": 320, "height": 240}
        ]}
        counted_payload = {"format": {"duration": "1.0"}, "streams": [
            {"index": 0, "codec_type": "video", "codec_name": "h264", "width": 320, "height": 240, "nb_read_packets": "30"}
        ]}

        def _fake_ffprobe_no_nb(cmd, *, timeout, should_stop=None):
            seen_cmds.append((list(cmd), timeout))
            return counted_payload if "-count_packets" in cmd else header_no_nb

        with mock.patch.object(lm, "_run_ffprobe_json", side_effect=_fake_ffprobe_no_nb):
            res = lm._probe_video_header(v, count_packets=True)
        self.assertEqual(len(seen_cmds), 2)
        self.assertNotIn("-count_packets", seen_cmds[0][0])
        self.assertEqual(seen_cmds[0][1], 30)
        self.assertIn("-count_packets", seen_cmds[1][0])
        self.assertIsNone(seen_cmds[1][1])
        self.assertEqual(lm._extract_video_info(res)["frame_count_method"], "count_packets")

    def test_video_pix_fmt_422_10bit_and_full_range_preserved(self) -> None:
        if not _has_ffmpeg():
            pytest.skip("开发机没有安装 ffmpeg/ffprobe")

        v422 = self.media_root / "2026-12" / "cam_422_10.mp4"
        vfull = self.media_root / "2026-12" / "cam_fullrange.mp4"
        _make_hevc_422_10bit_video(v422)
        _make_full_range_yuvj_video(vfull)

        orig_422 = lm._extract_video_info(_ffprobe_json(v422))
        self.assertEqual(orig_422["pix_fmt"], "yuv422p10le")
        orig_full = lm._extract_video_info(_ffprobe_json(vfull))
        self.assertEqual(orig_full["color_range"], "pc")

        _add_asset(self.index_path, asset_id="v_422", title="422十位", rel_path="2026-12/cam_422_10.mp4", disk_path=v422, category="video")
        _add_asset(self.index_path, asset_id="v_full", title="全范围", rel_path="2026-12/cam_fullrange.mp4", disk_path=vfull, category="video")
        res = lm.autofix(self.app, ["v_422", "v_full"], key="k-pixfmt")
        job = _wait_job(self.app, res["jobId"], timeout=180.0)
        self.assertEqual(job["state"], "done", job)
        done = {d["assetId"]: d for d in job["receipt"]["done"]}

        out_422 = Path(returned_media._read_receipt(self.app, done["v_422"]["returnId"])["path"])
        out_422_info = lm._extract_video_info(_ffprobe_json(out_422))
        self.assertEqual(out_422_info["pix_fmt"], "yuv422p10le")

        out_full = Path(returned_media._read_receipt(self.app, done["v_full"]["returnId"])["path"])
        out_full_info = lm._extract_video_info(_ffprobe_json(out_full))
        self.assertEqual(out_full_info["color_range"], "pc")

    def test_spatial_audio_mixed_and_only_unknown_mocked(self) -> None:
        if not _has_ffmpeg():
            pytest.skip("开发机没有安装 ffmpeg/ffprobe")
        v = self.media_root / "2026-12" / "spatial.mov"
        v_only = self.media_root / "2026-12" / "spatial_only.mov"
        _make_h264_portrait_audio_video(v)
        _make_hevc_vfr_10bit_video(v_only)
        _add_asset(self.index_path, asset_id="v_sp_mix", title="空间混轨", rel_path="2026-12/spatial.mov", disk_path=v, category="video")
        _add_asset(self.index_path, asset_id="v_sp_only", title="纯空间音", rel_path="2026-12/spatial_only.mov", disk_path=v_only, category="video")

        # Mocked ffprobe output matching iPhone Spatial Audio (APAC / unknown stream)
        mixed_payload = {
            "format": {"duration": "1.2", "tags": {}},
            "streams": [
                {"index": 0, "codec_type": "video", "codec_name": "h264", "width": 320, "height": 240,
                 "pix_fmt": "yuv420p", "avg_frame_rate": "30/1", "nb_frames": "36"},
                {"index": 1, "codec_type": "audio", "codec_name": "aac", "channels": 2},
                {"index": 2, "codec_type": "audio", "codec_name": "unknown", "codec_tag_string": "apac"},
            ],
        }
        only_unknown_payload = {
            "format": {"duration": "1.2", "tags": {}},
            "streams": [
                {"index": 0, "codec_type": "video", "codec_name": "h264", "width": 320, "height": 240,
                 "pix_fmt": "yuv420p", "avg_frame_rate": "30/1", "nb_frames": "36"},
                {"index": 1, "codec_type": "audio"},  # missing codec_name
            ],
        }

        with mock.patch.object(lm, "_probe_video_header", return_value=mixed_payload):
            chk_mix = lm.check_autofix(self.app, ["v_sp_mix"])
        self.assertTrue(chk_mix["items"][0]["ok"])
        self.assertIn(lm.SPATIAL_AUDIO_NOTE, chk_mix["items"][0]["notes"])

        seen_cmds: list[list[str]] = []
        def _fake_ff(cmd, **kwargs):
            seen_cmds.append(list(cmd))
            shutil.copy2(v, Path(cmd[-1]))

        # Turn off sharpen so mocked 320x240 output matches expected size without 2x upscale.
        lm.save_tools(self.app, [
            {"id": "brighten", "on": True, "amount": 62},
            {"id": "sharpen", "on": False, "amount": 0},
            {"id": "denoise", "on": True, "amount": 40},
            {"id": "stabilize", "on": False, "amount": None},
        ])
        with mock.patch.object(lm, "_probe_video_header", return_value=mixed_payload), \
             mock.patch.object(lm, "_run_ffmpeg_video", side_effect=_fake_ff):
            res_mix = lm.autofix(self.app, ["v_sp_mix"], key="k-sp-mix")
            job_mix = _wait_job(self.app, res_mix["jobId"])
        self.assertEqual(job_mix["state"], "done", job_mix)
        self.assertIn(lm.SPATIAL_AUDIO_NOTE, job_mix["receipt"]["done"][0]["notes"])
        enc_cmd = seen_cmds[0]
        self.assertIn("0:1", enc_cmd)
        self.assertNotIn("0:2", enc_cmd)
        self.assertNotIn("0:a?", enc_cmd)

        with mock.patch.object(lm, "_probe_video_header", return_value=only_unknown_payload):
            chk_only = lm.check_autofix(self.app, ["v_sp_only"])
        self.assertFalse(chk_only["items"][0]["ok"])
        self.assertEqual(chk_only["items"][0]["why"], lm.UNSUPPORTED_AUDIO_WHY)

        with mock.patch.object(lm, "_probe_video_header", return_value=only_unknown_payload):
            res_only = lm.autofix(self.app, ["v_sp_only"], key="k-sp-only")
            job_only = _wait_job(self.app, res_only["jobId"])
        self.assertEqual(job_only["receipt"]["failed"][0]["why"], lm.UNSUPPORTED_AUDIO_WHY)

    def test_heic_hdr_gainmap_note_mocked(self) -> None:
        heic = self.media_root / "2026-12" / "hdr_sample.heic"
        _make_noisy_dark_photo(heic, size=(120, 90), fmt="HEIF", seed=71)
        _add_asset(self.index_path, asset_id="a_hdr", title="HDR图", rel_path="2026-12/hdr_sample.heic", disk_path=heic)

        class _FakeHeicImg:
            def __init__(self, aux):
                self.size = (120, 90)
                self.info = {"aux": aux} if aux is not None else {}

            def getexif(self):
                return {}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        # Mocked pillow_heif header containing Apple hdrgainmap aux entry
        with mock.patch("PIL.Image.open", return_value=_FakeHeicImg({"urn:com:apple:photo:2020:aux:hdrgainmap": [34]})):
            chk_hdr = lm.check_autofix(self.app, ["a_hdr"])
        self.assertTrue(chk_hdr["items"][0]["ok"])
        self.assertIn(lm.HDR_GAINMAP_NOTE, chk_hdr["items"][0]["notes"])

        # Without hdrgainmap, note must NOT appear
        with mock.patch("PIL.Image.open", return_value=_FakeHeicImg({"urn:mpeg:hevc:cicp": [1]})):
            chk_plain = lm.check_autofix(self.app, ["a_hdr"])
        self.assertNotIn(lm.HDR_GAINMAP_NOTE, chk_plain["items"][0]["notes"])

        # Real run with mocked _probe_image_header keeps note in result
        fake_hdr_info = {
            "width": 120, "height": 90, "display_width": 120, "display_height": 90,
            "rotation": 1, "captured_at": None, "has_hdr_gainmap": True,
        }
        with mock.patch.object(lm, "_probe_image_header", return_value=fake_hdr_info):
            res_hdr = lm.autofix(self.app, ["a_hdr"], key="k-hdr-run")
            job_hdr = _wait_job(self.app, res_hdr["jobId"])
        self.assertEqual(job_hdr["state"], "done", job_hdr)
        self.assertIn(lm.HDR_GAINMAP_NOTE, job_hdr["receipt"]["done"][0]["notes"])

    def test_free_bytes_unreadable_returns_503(self) -> None:
        p = self.media_root / "2026-12" / "sp_err.jpg"
        _make_noisy_dark_photo(p, size=(80, 60), fmt="JPEG", seed=72)
        _add_asset(self.index_path, asset_id="a_sperr", title="图", rel_path="2026-12/sp_err.jpg", disk_path=p)
        reg = Registry()
        footage.register(reg)
        with mock.patch("shutil.disk_usage", side_effect=OSError(errno.EIO, "io error")):
            st_chk, body_chk = _call_op(reg, self.app, "footage.mend.autofix.check", {"assetIds": ["a_sperr"]})
            st_run, body_run = _call_op(reg, self.app, "footage.mend.autofix", {"assetIds": ["a_sperr"], "key": "k-sp503"})
        self.assertEqual(st_chk, 503)
        self.assertEqual(body_chk["error"]["message"], "查不到剩余空间，先没动")
        self.assertEqual(st_run, 503)
        self.assertEqual(body_run["error"]["message"], "查不到剩余空间，先没动")

    def test_exif_unportable_fails_instead_of_dropping(self) -> None:
        class _NoExifImg:
            info: dict = {}

            def getexif(self):
                return {}

        class _BadGetExifImg:
            info = {"exif": b"Exif\x00\x00bad"}

            def getexif(self):
                raise ValueError("corrupt exif")

        class _EmptyParsedExifImg:
            info = {"exif": b"Exif\x00\x00nonempty"}

            def getexif(self):
                return {}

        class _BadToBytesExif:
            def __bool__(self):
                return True

            def __contains__(self, k):
                return False

            def tobytes(self):
                raise ValueError("cannot serialize")

        class _BadWriteExifImg:
            info = {"exif": b"Exif\x00\x00valid"}

            def getexif(self):
                return _BadToBytesExif()

        # No EXIF -> allowed (returns None)
        self.assertIsNone(lm._prepare_exif_for_upright(_NoExifImg()))
        # Has EXIF but unreadable / empty parse / unwritable -> raises LocalMendError
        for bad_img in (_BadGetExifImg(), _EmptyParsedExifImg(), _BadWriteExifImg()):
            with self.assertRaises(lm.LocalMendError) as ctx:
                lm._prepare_exif_for_upright(bad_img)
            self.assertEqual(ctx.exception.message, "拍摄信息带不过去，先没修")

    def test_decompression_bomb_and_unlisted_error_release_lock(self) -> None:
        p = self.media_root / "2026-12" / "bomb.jpg"
        _make_noisy_dark_photo(p, size=(80, 60), fmt="JPEG", seed=73)
        _add_asset(self.index_path, asset_id="a_bomb", title="超大", rel_path="2026-12/bomb.jpg", disk_path=p)

        with mock.patch("PIL.Image.open", side_effect=Image.DecompressionBombError("too big")):
            chk = lm.check_autofix(self.app, ["a_bomb"])
        self.assertFalse(chk["items"][0]["ok"])
        self.assertEqual(chk["items"][0]["why"], "这张照片太大，先不在这里修")

        class _WeirdBoom(Exception):
            pass

        with mock.patch.object(lm, "_process_photo", side_effect=_WeirdBoom("secret /Users/alice/private.jpg")):
            res = lm.autofix(self.app, ["a_bomb"], key="k-weird")
            job = _wait_job(self.app, res["jobId"])
        self.assertEqual(job["state"], "failed")
        self.assertEqual(job["step"], "没修好，原片没有动")
        self.assertNotIn("/", job["step"])
        self.assertIsNone(lm.list_tools(self.app)["running"])

        # Lock MUST be released so a follow-up autofix can start immediately.
        res2 = lm.autofix(self.app, ["a_bomb"], key="k-after-weird")
        job2 = _wait_job(self.app, res2["jobId"])
        self.assertEqual(job2["state"], "done", job2)

    def test_human_why_and_logs_contain_no_paths_or_english_errors(self) -> None:
        p = self.media_root / "2026-12" / "err_clean.jpg"
        _make_noisy_dark_photo(p, size=(80, 60), fmt="JPEG", seed=74)
        _add_asset(self.index_path, asset_id="a_ec", title="错图", rel_path="2026-12/err_clean.jpg", disk_path=p)

        cases = [
            OSError(errno.ENOSPC, "No space left on device /secret/disk/path"),
            OSError(errno.EIO, "Input/output error: '/secret/media/file.jpg'"),
            RuntimeError("ffmpeg 退出码 1: Error opening input /secret/media/file.jpg"),
            ValueError("bad value /secret/media/file.jpg"),
            lm.LocalMendError(422, "output_size_mismatch", "修出来的视频尺寸不对，先没用"),
            lm.LocalMendError(422, "output_frames_mismatch", "修出来的视频帧数不对，先没用"),
            lm.LocalMendError(422, "output_duration_mismatch", "修出来的视频时长不对，先没用"),
        ]
        for idx, exc in enumerate(cases):
            with self.assertLogs("media_ops.local_mend", level="WARNING") as cm, \
                 mock.patch.object(lm, "_process_photo", side_effect=exc):
                res = lm.autofix(self.app, ["a_ec"], key=f"k-ec-{idx}")
                job = _wait_job(self.app, res["jobId"])
            why = job["receipt"]["failed"][0]["why"]
            self.assertNotIn("/secret", why)
            self.assertIsNone(lm._ABS_PATH_RE.search(why), f"path leaked in why: {why}")
            self.assertIsNone(lm._ENGLISH_ERROR_RE.search(why), f"english error leaked in why: {why}")
            log_text = "\n".join(cm.output)
            self.assertNotIn("/secret", log_text, f"path leaked in log: {log_text}")

    def test_stop_real_ffmpeg_mid_encode_no_mocks(self) -> None:
        if not _has_ffmpeg():
            pytest.skip("开发机没有安装 ffmpeg/ffprobe")

        p1 = self.media_root / "2026-12" / "stop_first.jpg"
        v_long = self.media_root / "2026-12" / "stop_long.mp4"
        _make_noisy_dark_photo(p1, size=(120, 90), fmt="JPEG", seed=61)
        _make_long_h264_video(v_long, duration_sec=16.0)
        _add_asset(self.index_path, asset_id="st1", title="先修好", rel_path="2026-12/stop_first.jpg", disk_path=p1)
        _add_asset(self.index_path, asset_id="st_vid", title="长视频", rel_path="2026-12/stop_long.mp4", disk_path=v_long, category="video")

        res = lm.autofix(self.app, ["st1", "st_vid"], key="k-stop-real")
        job_id = res["jobId"]

        # Wait until real ffmpeg starts encoding the second item (video).
        active_file = self.state_dir / "local-mend" / "active.json"
        deadline = time.monotonic() + 30.0
        ff_pid: int | None = None
        while time.monotonic() < deadline:
            if active_file.exists():
                try:
                    active = json.loads(active_file.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    active = {}
                ff = active.get("ffmpeg") or {}
                if isinstance(ff.get("pid"), int) and str(active.get("workPath", "")).endswith(".mp4"):
                    ff_pid = ff["pid"]
                    break
            time.sleep(0.05)
        self.assertIsNotNone(ff_pid, "real ffmpeg did not start encoding the long video in time")

        # While running, a second job with a different key is blocked by machine lock.
        with self.assertRaises(lm.LocalMendError) as ctx_busy:
            lm.autofix(self.app, ["st1"], key="k-concurrent")
        self.assertEqual(ctx_busy.exception.status, 409)
        self.assertEqual(ctx_busy.exception.code, "in_use")

        jobs.stop_job(self.app, job_id)
        job = _wait_job(self.app, job_id, timeout=30.0)
        self.assertEqual(job["state"], "stopped")
        self.assertEqual([d["assetId"] for d in job["receipt"]["done"]], ["st1"])

        # Real ffmpeg process group must be completely gone.
        with self.assertRaises(ProcessLookupError):
            os.killpg(ff_pid, 0)

        # No leftover temp files or active.json.
        repaired_today = next((self.media_root / "修好的").iterdir())
        leftovers = [p for p in repaired_today.iterdir() if p.name.startswith(".")]
        self.assertEqual(leftovers, [])
        self.assertFalse(active_file.exists())

        # First item can still be swapped in cleanly.
        sw = ph.swap_in(self.app, [job["receipt"]["done"][0]["pairId"]], key="k-swap-after-stop")
        self.assertEqual(len(sw["swapped"]), 1)

    def test_sigkill_server_leaves_ffmpeg_then_footage_boot_cleans_up_and_mismatch_skips(self) -> None:
        if not _has_ffmpeg():
            pytest.skip("开发机没有安装 ffmpeg/ffprobe")

        v_long = self.media_root / "2026-12" / "sigkill_long.mp4"
        # 960x540 -> upscaled 1920x1080 with hqdn3d + eq + unsharp + libx264 medium takes
        # tens of seconds even on fast multi-core boxes, avoiding any race before SIGKILL.
        _make_long_h264_video(v_long, duration_sec=40.0, size="960x540")
        _add_asset(self.index_path, asset_id="sk_vid", title="被杀长视频", rel_path="2026-12/sigkill_long.mp4", disk_path=v_long, category="video")

        worker_script = (
            "import json, sys, time\n"
            "from pathlib import Path\n"
            "from types import SimpleNamespace\n"
            f"sys.path.insert(0, {str(SCRIPTS)!r})\n"
            f"sys.path.insert(0, {str(ROOT)!r})\n"
            "from studio.project_store import ProjectStore\n"
            "from media_ops import local_mend as lm\n"
            f"state_dir = Path({str(self.state_dir)!r})\n"
            f"media_root = Path({str(self.media_root)!r})\n"
            f"index_path = Path({str(self.index_path)!r})\n"
            "app = SimpleNamespace(store=ProjectStore(state_dir), state_dir=state_dir, media_root=media_root, asset_index_path=index_path)\n"
            "res = lm.autofix(app, ['sk_vid'], key='k-sigkill-child')\n"
            "active_file = state_dir / 'local-mend' / 'active.json'\n"
            "deadline = time.monotonic() + 30.0\n"
            "while time.monotonic() < deadline:\n"
            "    if active_file.exists():\n"
            "        try:\n"
            "            data = json.loads(active_file.read_text(encoding='utf-8'))\n"
            "        except Exception:\n"
            "            data = {}\n"
            "        if isinstance((data.get('ffmpeg') or {}).get('pid'), int):\n"
            "            print(json.dumps({'jobId': res['jobId'], 'active': data}), flush=True)\n"
            "            break\n"
            "    time.sleep(0.01)\n"
            "else:\n"
            "    sys.exit(2)\n"
            "time.sleep(60)\n"
        )
        child = subprocess.Popen(
            [sys.executable, "-c", worker_script],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        ff_pid: int | None = None
        try:
            assert child.stdout is not None
            ready_line = child.stdout.readline()
            self.assertTrue(ready_line, f"child exited early: {child.stderr.read() if child.stderr else ''}")
            payload = json.loads(ready_line)
            job_id = payload["jobId"]
            active_info = payload["active"]
            ff_pid = int(active_info["ffmpeg"]["pid"])
            temp_dir = Path(active_info["tempDir"])
            work_path = Path(active_info["workPath"])

            # Confirm ffmpeg is alive, then SIGKILL the python server child!
            try:
                os.killpg(ff_pid, 0)
            except ProcessLookupError as exc:
                self.fail(f"ffmpeg {ff_pid} already gone BEFORE SIGKILL: job={jobs.show_job(self.app, job_id)} active={active_info} exc={exc}")
            os.kill(child.pid, signal.SIGKILL)
            child.wait(timeout=10.0)

            # Orphan ffmpeg MUST still be alive right after SIGKILL.
            try:
                os.killpg(ff_pid, 0)
            except ProcessLookupError as exc:
                self.fail(f"ffmpeg {ff_pid} died WITH child SIGKILL: job={jobs.show_job(self.app, job_id)} active={active_info} exc={exc}")

            # Now footage_boot must kill the verified orphan ffmpeg, delete temps, and mark job interrupted.
            import logging as _logging
            captured_logs: list[str] = []
            class _Cap(_logging.Handler):
                def emit(self, record):
                    captured_logs.append(record.getMessage())
            _cap = _Cap()
            _lm_log = _logging.getLogger("media_ops.local_mend")
            _lm_log.addHandler(_cap)
            try:
                lm.footage_boot(self.app)
            finally:
                _lm_log.removeHandler(_cap)
            still_alive = True
            try:
                os.killpg(ff_pid, 0)
            except ProcessLookupError:
                still_alive = False
            if still_alive:
                # Give init/subreaper a brief window if already signaled to zombie state.
                zombie = lm._proc_is_zombie(ff_pid)
                stat_txt = ""
                try:
                    stat_txt = Path(f"/proc/{ff_pid}/stat").read_text(encoding="utf-8", errors="replace").strip()
                except OSError:
                    pass
                cmdline = lm._proc_cmdline_argv(ff_pid)
                if zombie:
                    deadline = time.monotonic() + 2.0
                    while time.monotonic() < deadline:
                        try:
                            os.killpg(ff_pid, 0)
                        except ProcessLookupError:
                            still_alive = False
                            break
                        time.sleep(0.05)
                if still_alive and not zombie:
                    self.fail(
                        f"ffmpeg {ff_pid} still alive (not zombie) after footage_boot: "
                        f"logs={captured_logs} active={active_info} actual_started={lm._proc_started_at(ff_pid)!r} "
                        f"actual_cmdline={cmdline!r} stat={stat_txt!r}"
                    )
            ff_pid = None
            self.assertEqual(jobs.show_job(self.app, job_id)["state"], "interrupted")
            self.assertFalse(temp_dir.exists())
            self.assertFalse(work_path.exists())
            self.assertFalse((self.state_dir / "local-mend" / "active.json").exists())
        finally:
            if child.poll() is None:
                os.kill(child.pid, signal.SIGKILL)
                child.wait(timeout=5.0)
            if ff_pid is not None:
                try:
                    os.killpg(ff_pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass

        # Identity mismatch (same PID, wrong startedAt) MUST NOT kill the process!
        bystander = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            start_new_session=True,
        )
        try:
            dead_job_id = "desk-" + "e" * 32
            jobs.start_job(
                self.app,
                kind="desk",
                inputRevision=1,
                key="e" * 32,
                jobId=dead_job_id,
                owner={"pid": 99999999},
                stepReceipt={"state": "running", "step": "正在修", "canStop": True},
            )
            write_json_atomic(self.state_dir / "local-mend" / "active.json", {
                "jobId": dead_job_id,
                "pid": 99999999,
                "ffmpeg": {
                    "pid": bystander.pid,
                    "pgid": bystander.pid,
                    "startedAt": "Mon Jan  1 00:00:00 1990",
                    "exe": os.path.basename(sys.executable),
                    "matchTokens": ["time.sleep"],
                },
            })
            with self.assertLogs("media_ops.local_mend", level="WARNING") as cm:
                lm.footage_boot(self.app)
            self.assertIsNone(bystander.poll(), "bystander with mismatched startedAt must NOT be killed")
            self.assertIn("启动时间不符", "\n".join(cm.output))

            # Matching PID + startedAt, mismatched cmdline MUST NOT kill the process!
            real_start = lm._proc_started_at(bystander.pid)
            dead_job_id2 = "desk-" + "f" * 32
            jobs.start_job(
                self.app,
                kind="desk",
                inputRevision=1,
                key="f" * 32,
                jobId=dead_job_id2,
                owner={"pid": 99999999},
                stepReceipt={"state": "running", "step": "正在修", "canStop": True},
            )
            write_json_atomic(self.state_dir / "local-mend" / "active.json", {
                "jobId": dead_job_id2,
                "pid": 99999999,
                "ffmpeg": {
                    "pid": bystander.pid,
                    "pgid": bystander.pid,
                    "startedAt": real_start,
                    "exe": "ffmpeg",
                    "matchTokens": ["not-this-process.mp4"],
                },
            })
            with self.assertLogs("media_ops.local_mend", level="WARNING") as cm2:
                lm.footage_boot(self.app)
            self.assertIsNone(bystander.poll(), "bystander with mismatched cmdline must NOT be killed")
            self.assertIn("命令行不符", "\n".join(cm2.output))
        finally:
            if bystander.poll() is None:
                os.killpg(bystander.pid, signal.SIGKILL)
                bystander.wait(timeout=5.0)

    def test_video_preview_timeout_still_ingests_without_thumbnail(self) -> None:
        if not _has_ffmpeg():
            pytest.skip("开发机没有安装 ffmpeg/ffprobe")
        real_ffmpeg = shutil.which("ffmpeg")
        assert real_ffmpeg is not None

        fake_bin = self.base / "fake-bin"
        fake_bin.mkdir(parents=True, exist_ok=True)
        fake_ffmpeg = fake_bin / "ffmpeg"
        wrapper = (
            "#!/usr/bin/env bash\n"
            "args=\"$*\"\n"
            "if [[ \"$args\" == *\"rawvideo\"* && \"$args\" == *\"rgb24\"* && \"$args\" == *\"pipe:1\"* ]]; then\n"
            "  sleep 30\n"
            "  exit 0\n"
            "fi\n"
            f"exec {real_ffmpeg!r} \"$@\"\n"
        )
        write_text_atomic(fake_ffmpeg, wrapper)
        os.chmod(fake_ffmpeg, 0o755)

        vid = self.media_root / "2026-12" / "preview_timeout.mov"
        _make_h264_portrait_audio_video(vid)
        _add_asset(
            self.index_path,
            asset_id="v_prev_to",
            title="小图超时视频",
            rel_path="2026-12/preview_timeout.mov",
            disk_path=vid,
            category="video",
        )
        lm.save_tools(self.app, [
            {"id": "brighten", "on": True, "amount": 55},
            {"id": "sharpen", "on": False, "amount": 0},
            {"id": "denoise", "on": False, "amount": 0},
            {"id": "stabilize", "on": False, "amount": None},
        ])

        old_path = os.environ.get("PATH", "")
        with mock.patch.dict(os.environ, {"PATH": f"{fake_bin}{os.pathsep}{old_path}"}):
            with self.assertLogs("media_ops.local_mend", level="WARNING") as cm:
                res = lm.autofix(self.app, ["v_prev_to"], key="k-preview-timeout")
                job = _wait_job(self.app, res["jobId"], timeout=180.0)
        self.assertEqual(job["state"], "done", job)
        self.assertEqual(len(job["receipt"]["done"]), 1, job)
        item = job["receipt"]["done"][0]
        pair = ph._read_json_strict(ph._pair_path(self.app, item["pairId"]))
        self.assertIsNotNone(pair)
        assert pair is not None
        self.assertIsNone(pair["returned"].get("frame"))
        self.assertIn("超时", "\n".join(cm.output))

    def test_binding_permission_error_returns_folder_denied(self) -> None:
        reg = Registry()
        footage.register(reg)
        with mock.patch.object(lm, "list_tools", side_effect=PermissionError("no folder access")):
            status, body = _call_op(reg, self.app, "footage.mend.tools", {})
        self.assertEqual(status, 403)
        self.assertEqual(body["error"]["code"], "folder_denied")
        self.assertEqual(body["error"]["message"], "没有读写这个文件夹的权限")


if __name__ == "__main__":
    unittest.main()

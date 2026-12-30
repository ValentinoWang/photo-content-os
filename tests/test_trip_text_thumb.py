"""Tests for segment thumbnail extraction and compression (trip_text_thumb)."""
from __future__ import annotations

import errno
import inspect
import io
import os
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SYSTEM = Path(__file__).resolve().parents[1]
SCRIPTS = SYSTEM / "scripts"
if str(SYSTEM) not in sys.path:
    sys.path.insert(0, str(SYSTEM))
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from PIL import Image, ImageDraw

from scripts.atomic_write import write_bytes_atomic
from scripts.intake import inbox_frame, trip_text_thumb


def _has_ffmpeg() -> bool:
    return shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def _run_ffmpeg(args: list[str]) -> None:
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", *args], check=True)


def _save_png(path: Path, img: Image.Image) -> None:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    write_bytes_atomic(path, buf.getvalue(), random_temp=True, cleanup="always")


def _image_to_mp4(png_path: Path, out_path: Path, *, duration: float, extra_out: list[str] | None = None) -> None:
    cmd = [
        "-loop", "1", "-t", f"{duration:.3f}", "-i", str(png_path),
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "24", "-g", "12", "-an",
    ]
    if extra_out:
        cmd.extend(extra_out)
    cmd.extend(["-movflags", "+faststart", "-y", str(out_path)])
    _run_ffmpeg(cmd)


def _concat_mp4s(segments: list[Path], out_path: Path) -> None:
    lst = out_path.parent / f"_{out_path.stem}_concat.txt"
    content = "".join(f"file '{seg.name}'\n" for seg in segments)
    write_bytes_atomic(lst, content.encode("utf-8"), random_temp=True, cleanup="always")
    _run_ffmpeg([
        "-f", "concat", "-safe", "0", "-i", str(lst),
        "-c", "copy", "-movflags", "+faststart", "-y", str(out_path),
    ])


def _decode_and_check_jpeg(data: bytes) -> Image.Image:
    assert data.startswith(b"\xff\xd8")
    assert len(data) <= trip_text_thumb.THUMB_MAX_BYTES
    img = Image.open(io.BytesIO(data))
    assert (img.format or "").upper() == "JPEG"
    assert img.size == (trip_text_thumb.THUMB_WIDTH, trip_text_thumb.THUMB_HEIGHT)
    assert len(img.getexif()) == 0
    assert not img.info.get("exif")
    img.load()
    return img


def _avg_rgb(img: Image.Image, box: tuple[int, int, int, int]) -> tuple[float, float, float]:
    crop = img.crop(box).convert("RGB")
    raw = crop.tobytes()
    n = len(raw) // 3
    return (
        sum(raw[0::3]) / n,
        sum(raw[1::3]) / n,
        sum(raw[2::3]) / n,
    )


def _is_green_dominant(rgb: tuple[float, float, float]) -> bool:
    r, g, b = rgb
    return g > 150 and r < 90 and b < 90


def _is_red_dominant(rgb: tuple[float, float, float]) -> bool:
    r, g, b = rgb
    return r > 150 and g < 90 and b < 90


def _is_blue_dominant(rgb: tuple[float, float, float]) -> bool:
    r, g, b = rgb
    return b > 150 and r < 90 and g < 90


@unittest.skipUnless(_has_ffmpeg(), "ffmpeg and ffprobe are required")
class TripTextThumbTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_landscape_video_center_crop_and_best_ms(self) -> None:
        """16:9 landscape video uses best_ms inside segment and center-crops to 4:3 480x360."""
        # 0-1s red, 1-2s blue edges (80px each side) + green 480x360 center, 2-3s yellow.
        seg0 = self.root / "land_0.mp4"
        seg1 = self.root / "land_1.mp4"
        seg2 = self.root / "land_2.mp4"
        p0 = self.root / "land_0.png"
        p1 = self.root / "land_1.png"
        p2 = self.root / "land_2.png"

        _save_png(p0, Image.new("RGB", (640, 360), (220, 30, 30)))
        mid = Image.new("RGB", (640, 360), (30, 60, 220))
        ImageDraw.Draw(mid).rectangle((80, 0, 559, 359), fill=(30, 210, 50))
        _save_png(p1, mid)
        _save_png(p2, Image.new("RGB", (640, 360), (220, 220, 30)))

        _image_to_mp4(p0, seg0, duration=1.0)
        _image_to_mp4(p1, seg1, duration=1.0)
        _image_to_mp4(p2, seg2, duration=1.0)
        clip = self.root / "landscape.mp4"
        _concat_mp4s([seg0, seg1, seg2], clip)

        res = trip_text_thumb.extract_segment_thumbnail(clip, 0, 3000, best_ms=1500)
        self.assertTrue(res.ok)
        self.assertIsNone(res.reason)
        self.assertEqual(res.picked_ms, 1500)
        assert res.data is not None

        img = _decode_and_check_jpeg(res.data)
        # Left, center, and right strips should all be green because 80px blue borders were cropped.
        self.assertTrue(_is_green_dominant(_avg_rgb(img, (10, 120, 70, 240))))
        self.assertTrue(_is_green_dominant(_avg_rgb(img, (200, 120, 280, 240))))
        self.assertTrue(_is_green_dominant(_avg_rgb(img, (410, 120, 470, 240))))

    def test_portrait_video_crops_middle_band(self) -> None:
        """9:16 portrait video crops top and bottom bands and keeps the centered 4:3 middle."""
        # 360x640 -> 4:3 center crop is 360x270 at y=[185, 455].
        canvas = Image.new("RGB", (360, 640), (30, 210, 50))
        draw = ImageDraw.Draw(canvas)
        draw.rectangle((0, 0, 359, 184), fill=(220, 30, 30))
        draw.rectangle((0, 455, 359, 639), fill=(30, 60, 220))
        png = self.root / "portrait.png"
        _save_png(png, canvas)

        clip = self.root / "portrait.mp4"
        _image_to_mp4(png, clip, duration=2.0)

        res = trip_text_thumb.extract_segment_thumbnail(clip, 200, 1800, best_ms=1000)
        self.assertTrue(res.ok)
        self.assertIsNone(res.reason)
        assert res.data is not None

        img = _decode_and_check_jpeg(res.data)
        # Top, middle, and bottom of the cropped 480x360 should all be green.
        self.assertTrue(_is_green_dominant(_avg_rgb(img, (120, 12, 360, 60))))
        self.assertTrue(_is_green_dominant(_avg_rgb(img, (120, 150, 360, 210))))
        self.assertTrue(_is_green_dominant(_avg_rgb(img, (120, 300, 360, 348))))

    def test_rotated_video_transposed_upright_and_cropped(self) -> None:
        """Video with 90-degree display rotation is turned upright before 4:3 center crop."""
        # Raw 640x360: left 185px red, center 270px green, right 185px blue.
        # If NOT rotated upright, a 4:3 crop of 640x360 takes x=[80, 560], keeping red on left
        # and blue on right. Once rotated 90deg into 360x640 portrait, the 4:3 middle crop
        # keeps only the 270px green center band.
        raw = Image.new("RGB", (640, 360), (30, 210, 50))
        draw = ImageDraw.Draw(raw)
        draw.rectangle((0, 0, 184, 359), fill=(220, 30, 30))
        draw.rectangle((455, 0, 639, 359), fill=(30, 60, 220))
        png = self.root / "rot.png"
        _save_png(png, raw)

        raw_clip = self.root / "rotated_raw.mp4"
        _image_to_mp4(png, raw_clip, duration=1.5)
        clip = self.root / "rotated.mp4"
        _run_ffmpeg([
            "-display_rotation", "90", "-i", str(raw_clip),
            "-c", "copy",
            "-metadata", "location=+35.0000+135.0000/",
            "-movflags", "+faststart", "-y", str(clip),
        ])

        res = trip_text_thumb.extract_segment_thumbnail(clip, 0, 1500, best_ms=750)
        self.assertTrue(res.ok)
        self.assertIsNone(res.reason)
        assert res.data is not None
        self.assertNotIn(b"35.0000", res.data)
        self.assertNotIn(b"135.0000", res.data)

        img = _decode_and_check_jpeg(res.data)
        self.assertTrue(_is_green_dominant(_avg_rgb(img, (12, 120, 72, 240))))
        self.assertTrue(_is_green_dominant(_avg_rgb(img, (200, 120, 280, 240))))
        self.assertTrue(_is_green_dominant(_avg_rgb(img, (408, 120, 468, 240))))

    def test_exif_orientation_and_gps_metadata_stripped(self) -> None:
        """EXIF orientation is transposed upright and GPS/EXIF tags are stripped from output."""
        # Raw 640x360 with Orientation=6 (90 CW -> 360x640 portrait):
        # left 185px red (becomes top), middle 270px green (stays center), right 185px blue (becomes bottom).
        raw = Image.new("RGB", (640, 360), (30, 210, 50))
        draw = ImageDraw.Draw(raw)
        draw.rectangle((0, 0, 184, 359), fill=(220, 30, 30))
        draw.rectangle((455, 0, 639, 359), fill=(30, 60, 220))
        exif = Image.Exif()
        exif[274] = 6  # Orientation: Rotate 90 CW
        exif[271] = "TestCam"
        exif[34853] = {1: "N", 2: (1.0, 2.0, 3.0), 3: "E", 4: (4.0, 5.0, 6.0)}  # GPSInfo IFD
        buf = io.BytesIO()
        raw.save(buf, format="JPEG", quality=92, exif=exif.tobytes())

        encoded, reason = trip_text_thumb._crop_and_encode_thumbnail(
            buf.getvalue(),
            max_bytes=trip_text_thumb.THUMB_MAX_BYTES,
        )
        self.assertIsNone(reason)
        assert encoded is not None
        self.assertNotIn(b"TestCam", encoded)

        img = _decode_and_check_jpeg(encoded)
        self.assertTrue(_is_green_dominant(_avg_rgb(img, (12, 120, 72, 240))))
        self.assertTrue(_is_green_dominant(_avg_rgb(img, (408, 120, 468, 240))))

    def test_short_segment_under_one_second(self) -> None:
        """Segments shorter than 1 second (and near-EOF best_ms) still extract cleanly."""
        png = self.root / "short.png"
        _save_png(png, Image.new("RGB", (640, 360), (40, 200, 60)))
        clip = self.root / "short.mp4"
        _image_to_mp4(png, clip, duration=0.4)

        res = trip_text_thumb.extract_segment_thumbnail(clip, 50, 350, best_ms=None)
        self.assertTrue(res.ok)
        self.assertEqual(res.picked_ms, 200)
        assert res.data is not None
        img = _decode_and_check_jpeg(res.data)
        self.assertTrue(_is_green_dominant(_avg_rgb(img, (100, 100, 380, 260))))

        # Edge: best_ms right at the end of a short segment recovers inside the segment.
        res_end = trip_text_thumb.extract_segment_thumbnail(clip, 0, 400, best_ms=400)
        self.assertTrue(res_end.ok)
        assert res_end.data is not None
        _decode_and_check_jpeg(res_end.data)

    def test_best_ms_out_of_range_or_missing_falls_back_to_midpoint(self) -> None:
        """Missing, out-of-range, negative, or bool best_ms falls back to segment midpoint."""
        # 0-1s red, 1-2s green, 2-3s blue.
        s0, s1, s2 = self.root / "b0.mp4", self.root / "b1.mp4", self.root / "b2.mp4"
        p0, p1, p2 = self.root / "b0.png", self.root / "b1.png", self.root / "b2.png"
        _save_png(p0, Image.new("RGB", (640, 360), (220, 30, 30)))
        _save_png(p1, Image.new("RGB", (640, 360), (30, 210, 50)))
        _save_png(p2, Image.new("RGB", (640, 360), (30, 60, 220)))
        _image_to_mp4(p0, s0, duration=1.0)
        _image_to_mp4(p1, s1, duration=1.0)
        _image_to_mp4(p2, s2, duration=1.0)
        clip = self.root / "three_color.mp4"
        _concat_mp4s([s0, s1, s2], clip)

        for bad_best in (None, 200, 2500, -50, True):
            res = trip_text_thumb.extract_segment_thumbnail(clip, 1000, 2000, best_ms=bad_best)  # type: ignore[arg-type]
            self.assertTrue(res.ok, f"expected ok for best_ms={bad_best!r}")
            self.assertEqual(res.picked_ms, 1500)
            assert res.data is not None
            img = _decode_and_check_jpeg(res.data)
            self.assertTrue(
                _is_green_dominant(_avg_rgb(img, (100, 100, 380, 260))),
                f"expected green midpoint frame for best_ms={bad_best!r}",
            )

        # In-range best_ms picks the requested moment inside [0, 3000].
        res_red = trip_text_thumb.extract_segment_thumbnail(clip, 0, 3000, best_ms=400)
        self.assertTrue(res_red.ok)
        self.assertEqual(res_red.picked_ms, 400)
        assert res_red.data is not None
        self.assertTrue(_is_red_dominant(_avg_rgb(_decode_and_check_jpeg(res_red.data), (100, 100, 380, 260))))

        res_blue = trip_text_thumb.extract_segment_thumbnail(clip, 0, 3000, best_ms=2500)
        self.assertTrue(res_blue.ok)
        self.assertEqual(res_blue.picked_ms, 2500)
        assert res_blue.data is not None
        self.assertTrue(_is_blue_dominant(_avg_rgb(_decode_and_check_jpeg(res_blue.data), (100, 100, 380, 260))))

    def test_source_missing_returns_reason_without_raising(self) -> None:
        """Missing path, directory, empty string, or None returns source_missing without raising."""
        for bad_source in (self.root / "does_not_exist.mp4", self.root, "", None):
            res = trip_text_thumb.extract_segment_thumbnail(bad_source, 0, 1000, best_ms=500)
            self.assertFalse(res.ok)
            self.assertIsNone(res.data)
            self.assertEqual(res.reason, trip_text_thumb.REASON_SOURCE_MISSING)

    def test_source_unreadable_on_permission_error(self) -> None:
        """PermissionError on stat or open returns source_unreadable instead of source_missing."""
        clip = self.root / "locked.mp4"
        write_bytes_atomic(clip, b"dummy media bytes", random_temp=True, cleanup="always")

        if hasattr(os, "geteuid") and os.geteuid() != 0:
            clip.chmod(0o000)
            try:
                res_real = trip_text_thumb.extract_segment_thumbnail(clip, 0, 1000, best_ms=500)
            finally:
                clip.chmod(0o600)
            self.assertFalse(res_real.ok)
            self.assertIsNone(res_real.data)
            self.assertEqual(res_real.reason, trip_text_thumb.REASON_SOURCE_UNREADABLE)

        with mock.patch.object(Path, "stat", side_effect=PermissionError("denied")):
            res_stat = trip_text_thumb.extract_segment_thumbnail(clip, 0, 1000, best_ms=500)
        self.assertFalse(res_stat.ok)
        self.assertIsNone(res_stat.data)
        self.assertEqual(res_stat.reason, trip_text_thumb.REASON_SOURCE_UNREADABLE)

    def test_source_unreadable_on_disk_io_error(self) -> None:
        """Disk I/O OSError during stat or read returns source_unreadable instead of source_missing."""
        clip = self.root / "io_err.mp4"
        write_bytes_atomic(clip, b"dummy media bytes", random_temp=True, cleanup="always")

        with mock.patch.object(Path, "stat", side_effect=OSError(errno.EIO, "I/O error")):
            res_stat = trip_text_thumb.extract_segment_thumbnail(clip, 0, 1000, best_ms=500)
        self.assertFalse(res_stat.ok)
        self.assertIsNone(res_stat.data)
        self.assertEqual(res_stat.reason, trip_text_thumb.REASON_SOURCE_UNREADABLE)

        with mock.patch.object(Path, "open", side_effect=OSError(errno.EIO, "Read error")):
            res_open = trip_text_thumb.extract_segment_thumbnail(clip, 0, 1000, best_ms=500)
        self.assertFalse(res_open.ok)
        self.assertIsNone(res_open.data)
        self.assertEqual(res_open.reason, trip_text_thumb.REASON_SOURCE_UNREADABLE)

    def test_extract_failed_and_invalid_segment_never_fallback_to_cover(self) -> None:
        """Corrupt media, audio-only, past-EOF segment, and invalid range return explicit reasons."""
        corrupt = self.root / "corrupt.mp4"
        write_bytes_atomic(corrupt, b"not a valid media file", random_temp=True, cleanup="always")
        res_corrupt = trip_text_thumb.extract_segment_thumbnail(corrupt, 0, 1000, best_ms=500)
        self.assertFalse(res_corrupt.ok)
        self.assertIsNone(res_corrupt.data)
        self.assertEqual(res_corrupt.reason, trip_text_thumb.REASON_EXTRACT_FAILED)

        audio_only = self.root / "audio_only.m4a"
        _run_ffmpeg([
            "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
            "-t", "1.0", "-c:a", "aac", "-y", str(audio_only),
        ])
        res_audio = trip_text_thumb.extract_segment_thumbnail(audio_only, 0, 1000, best_ms=500)
        self.assertFalse(res_audio.ok)
        self.assertIsNone(res_audio.data)
        self.assertEqual(res_audio.reason, trip_text_thumb.REASON_EXTRACT_FAILED)

        # Valid 1s video, but segment starts at 5000ms -> must fail, never return frame 0 cover.
        png = self.root / "valid.png"
        _save_png(png, Image.new("RGB", (640, 360), (30, 200, 50)))
        clip = self.root / "valid.mp4"
        _image_to_mp4(png, clip, duration=1.0)
        res_past = trip_text_thumb.extract_segment_thumbnail(clip, 5000, 6000, best_ms=5500)
        self.assertFalse(res_past.ok)
        self.assertIsNone(res_past.data)
        self.assertEqual(res_past.reason, trip_text_thumb.REASON_EXTRACT_FAILED)

        # Invalid segment bounds.
        for bad_start, bad_end in ((-10, 500), (500, 500), (600, 500), (False, 500)):
            res_bad = trip_text_thumb.extract_segment_thumbnail(clip, bad_start, bad_end)  # type: ignore[arg-type]
            self.assertFalse(res_bad.ok)
            self.assertIsNone(res_bad.data)
            self.assertEqual(res_bad.reason, trip_text_thumb.REASON_INVALID_SEGMENT)

    def test_compress_failed_when_frame_cannot_fit_60kb(self) -> None:
        """High-entropy noise frame that stays above 61,440 bytes returns compress_failed."""
        # Use 480x1280 so inbox_frame's 1280px fit-box keeps 1:1 pixels and the centered
        # 480x360 crop preserves full binary RGB noise (>61,440 bytes even at lowest quality).
        rng = random.Random(20261226)
        canvas = Image.new("RGB", (480, 1280), (0, 0, 0))
        noise_patch = Image.frombytes(
            "RGB",
            (480, 360),
            bytes(255 if rng.getrandbits(1) else 0 for _ in range(480 * 360 * 3)),
        )
        canvas.paste(noise_patch, (0, (1280 - 360) // 2))
        noise_png = self.root / "noise.png"
        _save_png(noise_png, canvas)

        # Lossless ffv1 preserves full per-pixel entropy so the extracted frame cannot fit 60 KiB.
        noise_clip = self.root / "noise.mkv"
        _run_ffmpeg([
            "-loop", "1", "-t", "1.0", "-i", str(noise_png),
            "-c:v", "ffv1", "-r", "12", "-an", "-y", str(noise_clip),
        ])

        res = trip_text_thumb.extract_segment_thumbnail(noise_clip, 0, 1000, best_ms=500)
        self.assertFalse(res.ok)
        self.assertIsNone(res.data)
        self.assertEqual(res.reason, trip_text_thumb.REASON_COMPRESS_FAILED)
        self.assertEqual(res.picked_ms, 500)

    def test_reuses_inbox_frame_and_recovers_after_failure(self) -> None:
        """Delegates ffmpeg calls to inbox_frame and succeeds on retry after transient failure."""
        src = inspect.getsource(trip_text_thumb)
        self.assertNotIn("subprocess", src)

        clip = self.root / "retry.mp4"
        # First call while source is missing fails cleanly with source_missing.
        first = trip_text_thumb.extract_segment_thumbnail(clip, 0, 1000, best_ms=500)
        self.assertFalse(first.ok)
        self.assertEqual(first.reason, trip_text_thumb.REASON_SOURCE_MISSING)

        # Create the source video and retry; verify inbox_frame helpers are invoked.
        png = self.root / "retry.png"
        _save_png(png, Image.new("RGB", (640, 360), (30, 210, 50)))
        _image_to_mp4(png, clip, duration=1.0)

        with (
            mock.patch.object(inbox_frame, "_probe_video", wraps=inbox_frame._probe_video) as probe_spy,
            mock.patch.object(inbox_frame, "_video_filter", wraps=inbox_frame._video_filter) as filter_spy,
            mock.patch.object(inbox_frame, "_extract_video_frame", wraps=inbox_frame._extract_video_frame) as extract_spy,
        ):
            second = trip_text_thumb.extract_segment_thumbnail(clip, 0, 1000, best_ms=500)

        self.assertTrue(second.ok)
        self.assertIsNone(second.reason)
        self.assertEqual(probe_spy.call_count, 1)
        self.assertEqual(filter_spy.call_count, 1)
        self.assertGreaterEqual(extract_spy.call_count, 1)


if __name__ == "__main__":
    unittest.main()

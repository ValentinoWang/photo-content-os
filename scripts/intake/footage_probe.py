#!/usr/bin/env python3
"""Media quality and perceptual-hash probing helpers for footage triage."""

from __future__ import annotations


import json
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord
    from PIL import Image as PILImage

from constants import MIN_USABLE_VIDEO_DURATION_SECONDS
from video_tools.video_black_frames import frame_content

_PROBE_TIMEOUT_SECONDS = 30.0


def _laplacian_variance(gray_img: PILImage.Image) -> float:
    """Compute discrete 4-neighbor Laplacian variance on a Pillow 'L' image."""
    width, height = gray_img.size
    if width < 3 or height < 3:
        return 0.0
    px = list(gray_img.tobytes())
    total = 0.0
    total_sq = 0.0
    count = (width - 2) * (height - 2)
    for y in range(1, height - 1):
        row = y * width
        row_up = row - width
        row_dn = row + width
        for x in range(1, width - 1):
            val = px[row_up + x] + px[row_dn + x] + px[row + x - 1] + px[row + x + 1] - 4 * px[row + x]
            total += val
            total_sq += val * val
    mean = total / count
    return max(0.0, (total_sq / count) - (mean * mean))


def _dhash_64(gray_img: PILImage.Image) -> int:
    """Compute a 64-bit difference hash (9x8 grayscale comparison)."""
    from PIL import Image

    resample = getattr(Image, "Resampling", Image).BILINEAR
    small = gray_img.resize((9, 8), resample)
    px = list(small.tobytes())
    bits = 0
    for row in range(8):
        base = row * 9
        for col in range(8):
            bits = (bits << 1) | (1 if px[base + col] > px[base + col + 1] else 0)
    return bits


def _hamming_distance(a: int, b: int) -> int:
    return (a ^ b).bit_count()


def _analyze_pil_image(image: PILImage.Image) -> JsonRecord:
    from PIL import Image, ImageOps

    rgb = ImageOps.exif_transpose(image).convert("RGB")
    thumb = rgb.copy()
    resample = getattr(Image, "Resampling", Image).BILINEAR
    thumb.thumbnail((256, 256), resample)
    content = frame_content(thumb)
    gray = thumb.convert("L")
    sharp_gray = gray.copy()
    sharp_gray.thumbnail((128, 128), resample)
    sharpness = _laplacian_variance(sharp_gray)
    dhash = _dhash_64(gray)
    return {
        "emptyDark": bool(content["emptyDark"]),
        "dark": bool(content["dark"]),
        "lumaStddev": float(content["lumaStddev"]),
        "edgePixels": int(content["edgePixels"]),
        "sharpness": round(sharpness, 4),
        "dhash": dhash,
    }


def _probe_image_file(path: Path) -> JsonRecord:
    from PIL import Image, UnidentifiedImageError

    try:
        size = path.stat().st_size
    except PermissionError:
        return {"probeStatus": "unavailable", "reason": "permission_denied"}
    except FileNotFoundError:
        return {"probeStatus": "missing", "reason": "file_missing"}
    except OSError:
        return {"probeStatus": "unavailable", "reason": "stat_failed"}

    if size == 0:
        return {"probeStatus": "corrupt", "sizeBytes": 0, "reason": "empty_file"}

    try:
        with Image.open(path) as img:
            img.load()
            metrics = _analyze_pil_image(img)
    except PermissionError:
        return {"probeStatus": "unavailable", "sizeBytes": size, "reason": "permission_denied"}
    except FileNotFoundError:
        return {"probeStatus": "missing", "sizeBytes": size, "reason": "file_missing"}
    except (UnidentifiedImageError, SyntaxError, ValueError):
        return {"probeStatus": "corrupt", "sizeBytes": size, "reason": "invalid_image"}
    except OSError:
        return {"probeStatus": "corrupt", "sizeBytes": size, "reason": "decode_failed"}
    except Exception:
        # BE-11: unexpected probe failure must not cause deletion recommendations.
        return {"probeStatus": "unavailable", "sizeBytes": size, "reason": "probe_failed"}

    return {"probeStatus": "ok", "sizeBytes": size, **metrics}


def _probe_video_frame(path: Path, timestamp_sec: float, width: int, height: int) -> JsonRecord | None:
    from PIL import Image

    out_w = min(256, max(16, width))
    out_h = max(16, round(height * out_w / max(1, width)))
    if out_w % 2:
        out_w -= 1
    if out_h % 2:
        out_h -= 1
    cmd = [
        "ffmpeg", "-nostdin", "-v", "error",
        "-ss", f"{max(0.0, timestamp_sec):.3f}",
        "-i", str(path),
        "-frames:v", "1",
        "-vf", f"scale={out_w}:{out_h}:flags=area",
        "-pix_fmt", "rgb24",
        "-f", "rawvideo",
        "-",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=_PROBE_TIMEOUT_SECONDS, check=False)
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return None
    expected = out_w * out_h * 3
    if proc.returncode != 0 or len(proc.stdout) < expected:
        return None
    frame = Image.frombytes("RGB", (out_w, out_h), proc.stdout[:expected])
    return _analyze_pil_image(frame)


def _probe_video_file(path: Path) -> JsonRecord:
    try:
        size = path.stat().st_size
    except PermissionError:
        return {"probeStatus": "unavailable", "reason": "permission_denied"}
    except FileNotFoundError:
        return {"probeStatus": "missing", "reason": "file_missing"}
    except OSError:
        return {"probeStatus": "unavailable", "reason": "stat_failed"}

    if size == 0:
        return {"probeStatus": "corrupt", "sizeBytes": 0, "reason": "empty_file"}

    cmd = [
        "ffprobe", "-v", "error",
        "-print_format", "json",
        "-show_format", "-show_streams",
        str(path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=_PROBE_TIMEOUT_SECONDS, check=False)
    except PermissionError:
        return {"probeStatus": "unavailable", "sizeBytes": size, "reason": "permission_denied"}
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return {"probeStatus": "unavailable", "sizeBytes": size, "reason": "probe_unavailable"}

    if proc.returncode != 0:
        return {"probeStatus": "corrupt", "sizeBytes": size, "reason": "invalid_video"}

    try:
        payload = json.loads(proc.stdout.decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        return {"probeStatus": "corrupt", "sizeBytes": size, "reason": "invalid_probe_json"}

    streams = payload.get("streams") or []
    fmt = payload.get("format") or {}
    video_streams = [s for s in streams if isinstance(s, Mapping) and s.get("codec_type") == "video"]
    if not video_streams:
        return {"probeStatus": "corrupt", "sizeBytes": size, "reason": "no_video_stream"}
    vstream = video_streams[0]
    dur_raw = vstream.get("duration") or fmt.get("duration")
    try:
        duration_sec = float(dur_raw) if dur_raw is not None else None
    except (TypeError, ValueError):
        duration_sec = None

    width = int(vstream.get("width") or 320)
    height = int(vstream.get("height") or 180)
    result: JsonRecord = {
        "probeStatus": "ok",
        "sizeBytes": size,
        "durationSec": duration_sec,
        "width": width,
        "height": height,
    }
    if duration_sec is not None and 0 <= duration_sec < MIN_USABLE_VIDEO_DURATION_SECONDS:
        return result

    # Sample up to 3 frames for dark/blur checks. If ffmpeg cannot extract frames, leave metrics absent (BE-11).
    sample_times = [0.25, 0.5, 0.75]
    if duration_sec is not None and duration_sec > 0:
        times = [duration_sec * frac for frac in sample_times]
    else:
        times = [0.1]
    frames: list[JsonRecord] = []
    for ts in times:
        m = _probe_video_frame(path, ts, width, height)
        if m is not None:
            frames.append(m)
    if frames:
        result["emptyDark"] = all(f["emptyDark"] for f in frames)
        result["dark"] = all(f["dark"] for f in frames)
        result["sharpness"] = round(max(f["sharpness"] for f in frames), 4)
        result["dhash"] = frames[len(frames) // 2]["dhash"]
    return result


__all__ = [
    "_PROBE_TIMEOUT_SECONDS",
    "_analyze_pil_image",
    "_dhash_64",
    "_hamming_distance",
    "_laplacian_variance",
    "_probe_image_file",
    "_probe_video_file",
    "_probe_video_frame",
]

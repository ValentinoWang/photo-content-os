"""Extract and compress fixed 480x360 JPEG thumbnails for footage text segments."""
from __future__ import annotations

from dataclasses import dataclass
import io
import logging
import math
import os
from pathlib import Path
import stat
import time
from typing import Any

from scripts.intake import inbox_frame
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonValue



_log = logging.getLogger("intake.trip_text_thumb")

THUMB_WIDTH = 480
THUMB_HEIGHT = 360
THUMB_MAX_BYTES = 61_440
THUMB_EXTRACT_WIDTH = max(inbox_frame.ALLOWED_WIDTHS)
THUMB_TIMEOUT_SECONDS = inbox_frame.FRAME_TIMEOUT_SECONDS
THUMB_JPEG_QUALITIES: tuple[int, ...] = (85, 72, 60, 48, 35)
THUMB_EOF_GUARD_SECONDS = 0.1
_JPEG_SOI = b"\xff\xd8"

REASON_SOURCE_MISSING = "source_missing"
REASON_SOURCE_UNREADABLE = "source_unreadable"
REASON_INVALID_SEGMENT = "invalid_segment"
REASON_EXTRACT_FAILED = "extract_failed"
REASON_COMPRESS_FAILED = "compress_failed"


@dataclass(frozen=True, slots=True)
class ThumbResult:
    """Structured outcome of segment thumbnail extraction (never raises to callers)."""

    data: bytes | None
    reason: str | None = None
    picked_ms: int | None = None

    @property
    def ok(self) -> bool:
        return self.data is not None and self.reason is None


def pick_segment_ms(start_ms: int, end_ms: int, best_ms: int | None = None) -> int:
    """Return best_ms when it falls within [start_ms, end_ms], else the segment midpoint."""
    if not _is_valid_segment(start_ms, end_ms):
        raise ValueError(REASON_INVALID_SEGMENT)
    if type(best_ms) is int and start_ms <= best_ms <= end_ms:
        return best_ms
    return (start_ms + end_ms) // 2


def _is_valid_segment(start_ms: JsonValue, end_ms: JsonValue) -> bool:
    return (
        type(start_ms) is int
        and type(end_ms) is int
        and start_ms >= 0
        and end_ms > start_ms
    )


def _resolve_source_path(source_path: JsonValue) -> tuple[Path | None, str | None]:
    if source_path is None or isinstance(source_path, bool):
        return None, REASON_SOURCE_MISSING
    try:
        raw = os.fspath(source_path)
    except TypeError:
        return None, REASON_SOURCE_MISSING
    if not isinstance(raw, str) or not raw.strip() or "\x00" in raw:
        return None, REASON_SOURCE_MISSING
    path = Path(raw)
    try:
        st = path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return None, REASON_SOURCE_MISSING
    except (PermissionError, OSError):
        return None, REASON_SOURCE_UNREADABLE
    if not stat.S_ISREG(st.st_mode):
        return None, REASON_SOURCE_MISSING
    try:
        with path.open("rb") as handle:
            handle.read(1)
    except (FileNotFoundError, NotADirectoryError):
        return None, REASON_SOURCE_MISSING
    except (PermissionError, OSError):
        return None, REASON_SOURCE_UNREADABLE
    return path, None


def _candidate_timestamps(start_ms: int, end_ms: int, picked_ms: int, duration: float) -> list[float]:
    """Build in-segment seek timestamps; never fall back outside [start_ms, end_ms]."""
    start_s = start_ms / 1000.0
    if start_s >= duration:
        return []
    seg_end_s = min(end_ms / 1000.0, duration)
    primary = min(picked_ms / 1000.0, seg_end_s)
    eof_safe = min(primary, max(start_s, duration - THUMB_EOF_GUARD_SECONDS))
    overlap_mid = (start_s + seg_end_s) / 2.0

    candidates: list[float] = []
    for ts in (primary, eof_safe, overlap_mid, start_s):
        clamped = max(start_s, min(ts, seg_end_s))
        if all(abs(clamped - prev) >= 0.001 for prev in candidates):
            candidates.append(clamped)
    return candidates


def _center_crop_box(width: int, height: int) -> tuple[int, int, int, int]:
    """Compute a centered 4:3 crop box (crops sides on landscape, top/bottom on portrait)."""
    if width * THUMB_HEIGHT > height * THUMB_WIDTH:
        crop_h = height
        crop_w = max(1, min(width, round(height * THUMB_WIDTH / THUMB_HEIGHT)))
        left = (width - crop_w) // 2
        return (left, 0, left + crop_w, crop_h)
    if width * THUMB_HEIGHT < height * THUMB_WIDTH:
        crop_w = width
        crop_h = max(1, min(height, round(width * THUMB_HEIGHT / THUMB_WIDTH)))
        top = (height - crop_h) // 2
        return (0, top, crop_w, top + crop_h)
    return (0, 0, width, height)


def _verify_encoded_jpeg(data: bytes, *, max_bytes: int) -> bool:
    """Decode-verify that the encoded bytes are a clean 480x360 JPEG within max_bytes."""
    if not data or len(data) > max_bytes or not data.startswith(_JPEG_SOI):
        return False
    try:
        from PIL import Image, UnidentifiedImageError
    except ImportError:
        return False
    try:
        with Image.open(io.BytesIO(data)) as verified:
            if (verified.format or "").upper() != "JPEG":
                return False
            if verified.size != (THUMB_WIDTH, THUMB_HEIGHT):
                return False
            if len(verified.getexif()) != 0 or verified.info.get("exif"):
                return False
            verified.load()
            return True
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError, SyntaxError, RuntimeError):
        return False


def _crop_and_encode_thumbnail(raw_bytes: bytes, *, max_bytes: int) -> tuple[bytes | None, str | None]:
    """Orient upright, center-crop 4:3 to 480x360, strip metadata, and compress under max_bytes."""
    if type(max_bytes) is not int or max_bytes <= 0:
        return None, REASON_COMPRESS_FAILED
    try:
        from PIL import Image, ImageOps, UnidentifiedImageError
    except ImportError:
        return None, REASON_EXTRACT_FAILED
    try:
        with Image.open(io.BytesIO(raw_bytes)) as opened:
            img = ImageOps.exif_transpose(opened)
            width, height = img.size
            if width <= 0 or height <= 0:
                return None, REASON_EXTRACT_FAILED
            crop_box = _center_crop_box(width, height)
            cropped = img.crop(crop_box) if crop_box != (0, 0, width, height) else img
            resized = (
                cropped.resize((THUMB_WIDTH, THUMB_HEIGHT), Image.Resampling.LANCZOS)
                if cropped.size != (THUMB_WIDTH, THUMB_HEIGHT)
                else cropped
            )
            if resized.mode != "RGB":
                resized = resized.convert("RGB")
            # Copy pixels onto a fresh RGB canvas so EXIF, GPS, XMP, and ICC metadata are dropped.
            clean = Image.new("RGB", (THUMB_WIDTH, THUMB_HEIGHT))
            clean.paste(resized)
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError, SyntaxError, RuntimeError) as exc:
        _log.warning("trip_text_thumb decode_failed reason=%s", type(exc).__name__)
        return None, REASON_EXTRACT_FAILED

    for quality in THUMB_JPEG_QUALITIES:
        buf = io.BytesIO()
        try:
            clean.save(buf, format="JPEG", quality=quality, optimize=True)
        except (OSError, ValueError, RuntimeError) as exc:
            _log.warning("trip_text_thumb encode_failed quality=%d reason=%s", quality, type(exc).__name__)
            return None, REASON_COMPRESS_FAILED
        if buf.tell() <= max_bytes:
            encoded = buf.getvalue()
            if _verify_encoded_jpeg(encoded, max_bytes=max_bytes):
                return encoded, None
    return None, REASON_COMPRESS_FAILED


def extract_segment_thumbnail(
    source_path: str | os.PathLike[str] | None,
    start_ms: int,
    end_ms: int,
    best_ms: int | None = None,
    *,
    timeout_seconds: float = THUMB_TIMEOUT_SECONDS,
    max_bytes: int = THUMB_MAX_BYTES,
) -> ThumbResult:
    """Extract one upright 480x360 JPEG thumbnail (<=60 KiB) from [start_ms, end_ms].

    Reuses ``scripts.intake.inbox_frame`` for probing, filtering, and frame extraction.
    Never raises on missing source, decode failure, or size overflow; returns a
    ``ThumbResult`` with ``data=None`` and a stable reason code instead.
    """
    path, source_reason = _resolve_source_path(source_path)
    if path is None:
        return ThumbResult(data=None, reason=source_reason or REASON_SOURCE_MISSING, picked_ms=None)

    if not _is_valid_segment(start_ms, end_ms):
        return ThumbResult(data=None, reason=REASON_INVALID_SEGMENT, picked_ms=None)

    picked_ms = pick_segment_ms(start_ms, end_ms, best_ms)

    if not isinstance(timeout_seconds, (int, float)) or isinstance(timeout_seconds, bool):
        return ThumbResult(data=None, reason=REASON_EXTRACT_FAILED, picked_ms=picked_ms)
    if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        return ThumbResult(data=None, reason=REASON_EXTRACT_FAILED, picked_ms=picked_ms)

    deadline = time.monotonic() + float(timeout_seconds)
    try:
        probed = inbox_frame._probe_video(path, deadline)
    except Exception as exc:  # noqa: BLE001 — boundary guarantee: never raise to caller
        _log.warning("trip_text_thumb probe_failed reason=%s", type(exc).__name__)
        return ThumbResult(data=None, reason=REASON_EXTRACT_FAILED, picked_ms=picked_ms)
    if probed is None:
        return ThumbResult(data=None, reason=REASON_EXTRACT_FAILED, picked_ms=picked_ms)

    stream, duration = probed
    candidates = _candidate_timestamps(start_ms, end_ms, picked_ms, duration)
    if not candidates:
        return ThumbResult(data=None, reason=REASON_EXTRACT_FAILED, picked_ms=picked_ms)

    try:
        vf, _ = inbox_frame._video_filter(stream, THUMB_EXTRACT_WIDTH)
    except Exception as exc:  # noqa: BLE001 — boundary guarantee: never raise to caller
        _log.warning("trip_text_thumb filter_failed reason=%s", type(exc).__name__)
        return ThumbResult(data=None, reason=REASON_EXTRACT_FAILED, picked_ms=picked_ms)

    raw_frame: bytes | None = None
    for ts in candidates:
        if time.monotonic() >= deadline:
            break
        try:
            raw_frame = inbox_frame._extract_video_frame(path, ts, vf, deadline)
        except Exception as exc:  # noqa: BLE001 — boundary guarantee: never raise to caller
            _log.warning("trip_text_thumb extract_failed reason=%s", type(exc).__name__)
            raw_frame = None
        if raw_frame:
            break

    if not raw_frame:
        return ThumbResult(data=None, reason=REASON_EXTRACT_FAILED, picked_ms=picked_ms)

    encoded, fail_reason = _crop_and_encode_thumbnail(raw_frame, max_bytes=max_bytes)
    if encoded is None:
        return ThumbResult(data=None, reason=fail_reason or REASON_COMPRESS_FAILED, picked_ms=picked_ms)
    return ThumbResult(data=encoded, reason=None, picked_ms=picked_ms)

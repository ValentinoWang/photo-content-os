#!/usr/bin/env python3
"""Match returned edited media to archived originals, swap safely, undo, and track lineage (F09)."""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Protocol
    from PIL.Image import Image as PILImage
    from scripts.media_ops.media_trash_flow import TrashBackend
    from scripts.json_types import JsonRecord, JsonValue
    from studio.server import StudioApplication
    from studio.routes import RequestContext

    class StateStore(Protocol):
        state_dir: Path

    class StudioApp(Protocol):
        store: StateStore
        media_root: Path | None
        asset_index_path: Path | None

_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
_REPO_ROOT_DIR = str(_Path(__file__).resolve().parents[2])
if _SCRIPTS_ROOT_DIR not in _sys.path:
    _sys.path.insert(0, _SCRIPTS_ROOT_DIR)
if _REPO_ROOT_DIR not in _sys.path:
    _sys.path.insert(0, _REPO_ROOT_DIR)

import errno
import fcntl
import hashlib
import io
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import uuid
from collections.abc import Callable, Mapping, Sequence
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

from atomic_write import write_bytes_atomic, write_json_atomic
from intake import asset_library_index, clone_copy, footage_probe, project_usage, take_assets, work_copies
from media import file_sha256, media_id, now_iso, path_inside, stable_json_hash
from media_ops.media_trash_flow import MediaTrashFlowError, get_system_trash_backend
from studio._project_paths import ProjectStoreError

_LOGGER = logging.getLogger(__name__)

# 阈值常量：以下数值均为初版工程估值，尚未用真实照片和实拍视频样本校准过。
IMAGE_DHASH_READY_MAX = 10
VIDEO_DHASH_READY_MAX = 12
CANDIDATE_DHASH_MAX = 20
TIME_DIFF_READY_MAX_SEC = 2.0
VIDEO_DURATION_READY_TOLERANCE = 0.01
ASPECT_RATIO_TOLERANCE = 0.03
MAX_CANDIDATES = 3
SWAP_BATCH_LIMIT = 50
SWAP_MAX_CONSECUTIVE_FAILURES = 3
VIDEO_SAMPLE_FRACTIONS = (0.10, 0.50, 0.90)

RETURNED_DIR_NAME = "returned"
TO_FIX_LEDGER_NAME = "to-fix.json"
SWAPS_DIR_NAME = "returned-swaps"
PAIRS_SUBDIR = "pairs"
BATCHES_SUBDIR = "batches"
FRAMES_DIR_NAME = "returned-frames"
PROBE_CACHE_NAME = "probe-cache.json"
_LOCK_NAME = ".lock"
_BOOT_LOCK_NAME = ".boot.lock"

IMAGE_EXTS = frozenset({"jpg", "jpeg", "png", "heic", "tif", "tiff"})
VIDEO_EXTS = frozenset({"mov", "mp4"})
ALLOWED_EXTS = IMAGE_EXTS | VIDEO_EXTS
_RETURN_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_EXIF_DT_RE = re.compile(r"^(\d{4}):(\d{2}):(\d{2})[ T](\d{2}):(\d{2}):(\d{2})")
_IMG_E_RE = re.compile(r"^IMG_E(\d+)$", re.IGNORECASE)
_STRIP_SUFFIX_RE = re.compile(
    r"(?:_已修\d*|\s*\(\d+\)|[-_]edited|[-_]wink)$",
    re.IGNORECASE,
)
_KNOWN_APP_KEYWORDS = (
    "wink",
    "meitu",
    "美图",
    "capcut",
    "剪映",
    "premiere",
    "davinci",
    "resolve",
    "final cut",
    "concat",
    "photoshop",
    "lightroom",
)
_COPY_CHUNK_BYTES = 256 * 1024
_TERMINAL_SWAP_STATES = frozenset({"done", "rolled_back", "undone"})
_PROBE_TIMEOUT_SECONDS = 30.0
PROBE_CACHE_FLUSH_INTERVAL = 20

StepHook = Callable[[str, str], None]
ProgressFn = Callable[..., None]
ShouldStopFn = Callable[[], bool]


class _OperationStopped(Exception):
    """Internal signal raised when cooperative stop is requested."""


class ProcessingHistoryError(RuntimeError):
    """Fail-closed domain error carrying HTTP status, stable code, and safe Chinese text."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = int(status)
        self.code = str(code)
        self.error_code = self.code
        self.message = str(message)


def _state_dir(app: StudioApplication) -> Path:
    store = getattr(app, "store", None)
    state_dir = getattr(store, "state_dir", None)
    if state_dir is None:
        raise ProcessingHistoryError(503, "mend_unreadable", "制作台状态目录不可用，先没动")
    return Path(state_dir).expanduser().resolve()


def _index_path(app: StudioApplication) -> Path:
    explicit = getattr(app, "asset_index_path", None)
    if explicit is not None:
        return Path(explicit)
    return _state_dir(app) / "asset-library" / asset_library_index.INDEX_NAME


def _local_media_root(app: StudioApplication) -> Path:
    explicit = getattr(app, "media_root", None)
    if explicit is not None:
        return Path(explicit).expanduser().resolve()
    from runtime_paths import local_media_root
    return local_media_root().resolve()


def _returned_dir(app: StudioApplication) -> Path:
    return _state_dir(app) / RETURNED_DIR_NAME


def _swaps_dir(app: StudioApplication) -> Path:
    return _state_dir(app) / SWAPS_DIR_NAME


def _pairs_dir(app: StudioApplication) -> Path:
    return _swaps_dir(app) / PAIRS_SUBDIR


def _batches_dir(app: StudioApplication) -> Path:
    return _swaps_dir(app) / BATCHES_SUBDIR


def _frames_dir(app: StudioApplication) -> Path:
    return _state_dir(app) / FRAMES_DIR_NAME


def _pair_path(app: StudioApplication, pair_id: str) -> Path:
    return _pairs_dir(app) / f"{pair_id}.json"


def _swap_path(app: StudioApplication, swap_id: str) -> Path:
    return _swaps_dir(app) / f"{swap_id}.json"


def _batch_path(app: StudioApplication, key: str) -> Path:
    return _batches_dir(app) / f"batch-{stable_json_hash(key)[:24]}.json"


def _probe_cache_path(app: StudioApplication) -> Path:
    return _swaps_dir(app) / PROBE_CACHE_NAME


def _pair_id_for_return(return_id: str) -> str:
    return f"pair-{return_id[:16]}"


def _save_json(path: Path, data: Mapping[str, JsonValue]) -> None:
    try:
        write_json_atomic(
            path,
            dict(data),
            random_temp=True,
            temp_prefix=f".{path.name}.",
            temp_suffix=".tmp",
            fsync=True,
            cleanup="error",
            ignore_cleanup_errors=True,
            allow_nan=False,
        )
    except OSError as exc:
        if exc.errno == errno.ENOSPC:
            raise ProcessingHistoryError(507, "no_space", "磁盘空间不够了，先腾出空间再试") from exc
        raise ProcessingHistoryError(503, "mend_unreadable", "记录没存好，请稍后再试") from exc


def _read_json_strict(path: Path, *, missing_error: tuple[int, str, str] | None = None) -> JsonRecord | None:
    try:
        st = path.lstat()
    except FileNotFoundError as exc:
        if missing_error is not None:
            raise ProcessingHistoryError(*missing_error) from exc
        return None
    except OSError as exc:
        raise ProcessingHistoryError(503, "mend_unreadable", "记录现在读不到，先没动") from exc
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise ProcessingHistoryError(503, "mend_unreadable", "记录文件异常，先没动")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        if missing_error is not None:
            raise ProcessingHistoryError(*missing_error) from exc
        return None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise ProcessingHistoryError(503, "mend_unreadable", "记录已损坏，先没动") from exc
    if not isinstance(raw, dict):
        raise ProcessingHistoryError(503, "mend_unreadable", "记录格式不对，先没动")
    return raw


@contextmanager
def _swaps_lock(app: StudioApplication, *, blocking: bool = True):
    lock_path = _swaps_dir(app) / _LOCK_NAME
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        flags = fcntl.LOCK_EX if blocking else (fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            fcntl.flock(fd, flags)
        except BlockingIOError as exc:
            raise ProcessingHistoryError(409, "in_use", "正在换上，等它做完再选") from exc
        except OSError as exc:
            if not blocking and exc.errno in (errno.EAGAIN, errno.EACCES):
                raise ProcessingHistoryError(409, "in_use", "正在换上，等它做完再选") from exc
            raise
        yield
    finally:
        os.close(fd)


@contextmanager
def _work_usage_lock(app: StudioApplication, workspace: Path):
    """Acquire shared locks in strict DAG order matching take_assets and work_copies."""
    with take_assets._state_lock(app), work_copies._state_lock(app), work_copies._project_lock(workspace):
        yield


def _file_fingerprint_stat(path: Path) -> tuple[int, int, int]:
    """Return ``(st_size, st_mtime_ns, st_ino)`` for a regular non-symlink file."""
    try:
        st = path.lstat()
    except OSError as exc:
        raise ProcessingHistoryError(409, "copy_changed", "换的时候这份被改过") from exc
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise ProcessingHistoryError(409, "copy_changed", "换的时候这份被改过")
    return (int(st.st_size), int(st.st_mtime_ns), int(st.st_ino))


def _index_has_asset(app: StudioApplication, asset_id: str) -> bool:
    """Strictly check whether ``asset_id`` is currently present in the asset index."""
    idx_path = _index_path(app)
    try:
        index = asset_library_index.load_index(idx_path)
    except FileNotFoundError:
        return False
    except (asset_library_index.AssetIndexError, OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
        raise ProcessingHistoryError(503, "mend_unreadable", "素材索引读不到，先没动") from exc
    return asset_library_index.get_asset(index, str(asset_id)) is not None


def _load_index_strict(app: StudioApplication) -> JsonRecord:
    path = _index_path(app)
    try:
        return asset_library_index.load_index(path)
    except FileNotFoundError:
        return asset_library_index.empty_index()
    except (asset_library_index.AssetIndexError, OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
        raise ProcessingHistoryError(503, "mend_unreadable", "素材索引读不到，先没动") from exc


def _check_stop(should_stop: ShouldStopFn | None) -> bool:
    if should_stop is None:
        return False
    try:
        return bool(should_stop())
    except (OSError, ValueError, RuntimeError, TypeError) as exc:
        _LOGGER.warning("检查停止信号失败：%s", type(exc).__name__)
        return True


def _emit_progress(
    report_progress: ProgressFn | None,
    *,
    step: str,
    done: int,
    total: int,
    bytes_done: int = 0,
    bytes_total: int = 0,
) -> None:
    if report_progress is None:
        return
    try:
        report_progress(
            step=step,
            done=int(done),
            total=int(total),
            bytesDone=int(bytes_done),
            bytesTotal=int(bytes_total),
        )
    except Exception:
        _LOGGER.warning("上报修图进度失败", exc_info=True)


def _normalize_stem(filename: str) -> str:
    stem = Path(str(filename or "")).stem.strip()
    while stem:
        next_stem = _STRIP_SUFFIX_RE.sub("", stem).strip()
        if next_stem == stem:
            break
        stem = next_stem
    m = _IMG_E_RE.fullmatch(stem)
    if m:
        stem = f"IMG_{m.group(1)}"
    return stem.casefold()


def _parse_datetime(raw: object) -> datetime | None:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw if raw.tzinfo is not None else raw.replace(tzinfo=timezone.utc)
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    exif_match = _EXIF_DT_RE.match(text)
    if exif_match:
        y, mo, d, h, mi, s = (int(g) for g in exif_match.groups())
        try:
            return datetime(y, mo, d, h, mi, s, tzinfo=timezone.utc)
        except ValueError:
            return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _format_iso_utc(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _clean_software(raw: object) -> str | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip().strip("\x00")
    if not text:
        return None
    return text[:120]


def _extract_xmp_software(raw_bytes: bytes | None) -> str | None:
    if not raw_bytes:
        return None
    text = raw_bytes.decode("utf-8", errors="ignore")
    for pat in (
        r'xmp:CreatorTool="([^"]+)"',
        r'<xmp:CreatorTool>([^<]+)</xmp:CreatorTool>',
        r'tiff:Software="([^"]+)"',
        r'<tiff:Software>([^<]+)</tiff:Software>',
        r'photoshop:Creator="([^"]+)"',
    ):
        m = re.search(pat, text)
        if m:
            cleaned = _clean_software(m.group(1))
            if cleaned:
                return cleaned
    return None


def _parse_fps(raw: object) -> float | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if "/" in text:
        parts = text.split("/", 1)
        try:
            num, den = float(parts[0]), float(parts[1])
        except ValueError:
            return None
        if den <= 0 or num <= 0:
            return None
        return num / den
    try:
        val = float(text)
    except ValueError:
        return None
    return val if val > 0 else None


def _media_kind_for_name(name: str) -> str | None:
    ext = Path(str(name or "")).suffix.lower().lstrip(".")
    if ext in IMAGE_EXTS:
        return "image"
    if ext in VIDEO_EXTS:
        return "video"
    return None


def _save_preview_jpeg(app: StudioApplication, return_id: str, rgb_img: PILImage) -> str | None:
    from PIL import Image

    try:
        resample = getattr(Image, "Resampling", Image).BILINEAR
        thumb = rgb_img.copy()
        thumb.thumbnail((1280, 1280), resample)
        buf = io.BytesIO()
        thumb.save(buf, format="JPEG", quality=80)
        rel_path = f"{FRAMES_DIR_NAME}/{return_id}.jpg"
        write_bytes_atomic(
            _state_dir(app) / rel_path,
            buf.getvalue(),
            random_temp=True,
            fsync=False,
            cleanup="error",
            ignore_cleanup_errors=True,
        )
        return rel_path
    except (OSError, ValueError, KeyError, SyntaxError, TypeError) as exc:
        _LOGGER.warning("保存修图预览图失败：%s", type(exc).__name__)
        return None


def _probe_image(path: Path, *, save_frame_app: StudioApp | None = None, return_id: str | None = None) -> JsonRecord:
    from PIL import Image, ImageOps, UnidentifiedImageError

    try:
        with Image.open(path) as img:
            img.load()
            info = dict(getattr(img, "info", {}) or {})
            exif = img.getexif()
            exif_ifd: Mapping[int, Any] = {}
            try:
                exif_ifd = exif.get_ifd(0x8769) or {}
            except (OSError, ValueError, KeyError, SyntaxError, TypeError, IndexError) as exc:
                _LOGGER.warning("读取图片 EXIF 子表失败：%s", type(exc).__name__)
                exif_ifd = {}

            raw_dt = (
                exif_ifd.get(36867)
                or exif.get(36867)
                or exif_ifd.get(36868)
                or exif.get(36868)
                or exif.get(306)
            )
            captured_at = _format_iso_utc(_parse_datetime(raw_dt))

            software = _clean_software(exif.get(305)) or _clean_software(exif_ifd.get(305))
            if software is None:
                for key in ("Software", "software", "CreatorTool", "creator_tool"):
                    software = _clean_software(info.get(key))
                    if software:
                        break
            if software is None:
                xmp_raw = info.get("XML:com.adobe.xmp") or info.get("xmp")
                if isinstance(xmp_raw, str):
                    software = _extract_xmp_software(xmp_raw.encode("utf-8", errors="ignore"))
                elif isinstance(xmp_raw, (bytes, bytearray)):
                    software = _extract_xmp_software(bytes(xmp_raw))

            rgb = ImageOps.exif_transpose(img).convert("RGB")
            width, height = rgb.size
            gray = rgb.convert("L")
            dhash = footage_probe._dhash_64(gray)
            frame_ref = None
            if save_frame_app is not None and return_id:
                frame_ref = _save_preview_jpeg(save_frame_app, return_id, rgb)
    except (FileNotFoundError, PermissionError, UnidentifiedImageError, SyntaxError, ValueError, OSError):
        return {
            "probeStatus": "unreadable",
            "kind": "image",
            "width": None,
            "height": None,
            "durationMs": None,
            "fps": None,
            "capturedAt": None,
            "software": None,
            "dhash": None,
            "dhashes": None,
            "frame": None,
        }
    return {
        "probeStatus": "ok",
        "kind": "image",
        "width": int(width),
        "height": int(height),
        "durationMs": None,
        "fps": None,
        "capturedAt": captured_at,
        "software": software,
        "dhash": int(dhash),
        "dhashes": None,
        "frame": frame_ref,
    }


def _extract_video_software(fmt_tags: Mapping[str, JsonValue], stream_tags: Mapping[str, JsonValue]) -> str | None:
    for tags in (fmt_tags, stream_tags):
        for key in ("software", "com.apple.quicktime.software", "creator_tool", "app"):
            for k, v in tags.items():
                if str(k).lower() == key:
                    cleaned = _clean_software(v)
                    if cleaned:
                        return cleaned
    for tags in (fmt_tags, stream_tags):
        for k, v in tags.items():
            if str(k).lower() == "encoder":
                cleaned = _clean_software(v)
                if cleaned and any(kw in cleaned.lower() for kw in _KNOWN_APP_KEYWORDS):
                    return cleaned
    return None


def _probe_video(path: Path, *, save_frame_app: StudioApp | None = None, return_id: str | None = None) -> JsonRecord:
    cmd = [
        "ffprobe", "-v", "error",
        "-print_format", "json",
        "-show_format", "-show_streams",
        str(path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=_PROBE_TIMEOUT_SECONDS, check=False)
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return {
            "probeStatus": "unreadable",
            "kind": "video",
            "width": None,
            "height": None,
            "durationMs": None,
            "fps": None,
            "capturedAt": None,
            "software": None,
            "dhash": None,
            "dhashes": None,
            "frame": None,
        }
    if proc.returncode != 0:
        return {
            "probeStatus": "unreadable",
            "kind": "video",
            "width": None,
            "height": None,
            "durationMs": None,
            "fps": None,
            "capturedAt": None,
            "software": None,
            "dhash": None,
            "dhashes": None,
            "frame": None,
        }
    try:
        payload = json.loads(proc.stdout.decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        return {
            "probeStatus": "unreadable",
            "kind": "video",
            "width": None,
            "height": None,
            "durationMs": None,
            "fps": None,
            "capturedAt": None,
            "software": None,
            "dhash": None,
            "dhashes": None,
            "frame": None,
        }

    streams = payload.get("streams") or []
    fmt = payload.get("format") or {}
    video_streams = [s for s in streams if isinstance(s, Mapping) and s.get("codec_type") == "video"]
    if not video_streams:
        return {
            "probeStatus": "unreadable",
            "kind": "video",
            "width": None,
            "height": None,
            "durationMs": None,
            "fps": None,
            "capturedAt": None,
            "software": None,
            "dhash": None,
            "dhashes": None,
            "frame": None,
        }

    vstream = video_streams[0]
    dur_raw = vstream.get("duration") or fmt.get("duration")
    try:
        duration_sec = float(dur_raw) if dur_raw is not None else None
    except (TypeError, ValueError):
        duration_sec = None
    duration_ms = round(duration_sec * 1000) if duration_sec is not None and duration_sec >= 0 else None
    width = int(vstream.get("width") or 0) or None
    height = int(vstream.get("height") or 0) or None
    fps = _parse_fps(vstream.get("avg_frame_rate")) or _parse_fps(vstream.get("r_frame_rate"))

    fmt_tags = fmt.get("tags") if isinstance(fmt.get("tags"), Mapping) else {}
    stream_tags = vstream.get("tags") if isinstance(vstream.get("tags"), Mapping) else {}
    raw_ct = None
    for tags in (fmt_tags, stream_tags):
        for k, v in tags.items():
            if str(k).lower() == "creation_time":
                raw_ct = v
                break
        if raw_ct is not None:
            break
    captured_at = _format_iso_utc(_parse_datetime(raw_ct))
    software = _extract_video_software(fmt_tags, stream_tags)

    dhashes: list[int] = []
    if duration_sec is not None and duration_sec > 0 and width and height:
        for frac in VIDEO_SAMPLE_FRACTIONS:
            ts = max(0.0, min(duration_sec * frac, max(0.0, duration_sec - 0.02)))
            metrics = footage_probe._probe_video_frame(path, ts, width, height)
            if metrics is None and ts > 0.05:
                metrics = footage_probe._probe_video_frame(path, max(0.0, duration_sec - 0.1), width, height)
            if metrics is not None:
                dhashes.append(int(metrics["dhash"]))

    frame_ref = None
    if save_frame_app is not None and return_id and duration_sec and width and height:
        frame_ref = _extract_video_preview(save_frame_app, return_id, path, duration_sec * 0.5, width, height)

    return {
        "probeStatus": "ok",
        "kind": "video",
        "width": width,
        "height": height,
        "durationMs": duration_ms,
        "fps": fps,
        "capturedAt": captured_at,
        "software": software,
        "dhash": dhashes[1] if len(dhashes) == 3 else (dhashes[0] if dhashes else None),
        "dhashes": dhashes if len(dhashes) == 3 else None,
        "frame": frame_ref,
    }


def _extract_video_preview(app: StudioApplication, return_id: str, path: Path, ts: float, width: int, height: int) -> str | None:
    from PIL import Image

    out_w = min(320, max(16, width))
    out_h = max(16, round(height * out_w / max(1, width)))
    if out_w % 2:
        out_w -= 1
    if out_h % 2:
        out_h -= 1
    cmd = [
        "ffmpeg", "-nostdin", "-v", "error",
        "-ss", f"{max(0.0, ts):.3f}",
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
    img = Image.frombytes("RGB", (out_w, out_h), proc.stdout[:expected])
    return _save_preview_jpeg(app, return_id, img)


def _probe_media(path: Path, *, kind: str | None = None, save_frame_app: StudioApp | None = None, return_id: str | None = None) -> JsonRecord:
    resolved_kind = kind or _media_kind_for_name(path.name)
    if resolved_kind == "image":
        return _probe_image(path, save_frame_app=save_frame_app, return_id=return_id)
    if resolved_kind == "video":
        return _probe_video(path, save_frame_app=save_frame_app, return_id=return_id)
    raise ProcessingHistoryError(422, "unsupported_file", "只支持常见图片和视频格式")


def _load_probe_cache(app: StudioApplication) -> JsonRecord:
    path = _probe_cache_path(app)
    try:
        data = _read_json_strict(path)
    except ProcessingHistoryError:
        return {}
    return data if isinstance(data, dict) else {}


def _save_probe_cache(app: StudioApplication, cache: Mapping[str, JsonValue]) -> None:
    try:
        _save_json(_probe_cache_path(app), cache)
    except ProcessingHistoryError:
        pass


def _probe_cached(app: StudioApplication, path: Path, sha256: str, *, kind: str | None = None, cache: JsonRecord | None = None) -> JsonRecord:
    if cache is not None and sha256 in cache and isinstance(cache[sha256], dict):
        cached = cache[sha256]
        if cached.get("probeStatus") == "ok":
            return cached
    probed = _probe_media(path, kind=kind)
    if cache is not None and probed.get("probeStatus") == "ok":
        cache[sha256] = probed
    return probed


def _load_receipt_strict(app: StudioApplication, return_id: str) -> JsonRecord:
    if not isinstance(return_id, str) or not _RETURN_ID_RE.fullmatch(return_id):
        raise ProcessingHistoryError(400, "invalid_parameters", "回传编号无效，请刷新页面后再试")
    path = _returned_dir(app) / f"{return_id}.json"
    data = _read_json_strict(
        path,
        missing_error=(404, "pair_not_found", "找不到这份收回来的文件记录"),
    )
    assert data is not None
    if data.get("returnId") != return_id:
        raise ProcessingHistoryError(503, "mend_unreadable", "收回来的文件记录损坏，先没动")
    required = ("name", "path", "sha256", "bytes", "from", "at")
    if any(k not in data for k in required):
        raise ProcessingHistoryError(503, "mend_unreadable", "收回来的文件记录不完整，先没动")
    sha = data.get("sha256")
    if not isinstance(sha, str) or not _SHA256_RE.fullmatch(sha):
        raise ProcessingHistoryError(503, "mend_unreadable", "收回来的文件记录指纹有误，先没动")
    return data


def _asset_primary_filename(asset: Mapping[str, JsonValue]) -> str:
    orig_name = asset.get("originalFilename") or asset.get("original_filename")
    if isinstance(orig_name, str) and orig_name.strip():
        return Path(orig_name.strip()).name
    rel = asset.get("source_relative_path")
    if isinstance(rel, str) and rel.strip():
        return PurePosixPath(rel.strip()).name
    return str(asset.get("title") or asset.get("asset_id") or "")


def _asset_frame(asset: Mapping[str, JsonValue]) -> str | None:
    latest = (asset.get("versions") or [{}])[-1]
    thumbs = latest.get("thumbnails") or []
    if thumbs:
        first = thumbs[0]
        if isinstance(first, dict):
            return first.get("path")
        if isinstance(first, str):
            return first
    aid = str(asset.get("asset_id") or asset.get("assetId") or "").strip()
    if aid:
        version = int(latest.get("version") or asset.get("version") or 1)
        return f"/api/footage/frame/{'0' * 64}/{aid}?v={version}&w=640"
    return None


def _asset_stem_candidates(asset: Mapping[str, JsonValue]) -> set[str]:
    stems: set[str] = set()
    for key in ("originalFilename", "original_filename", "source_relative_path"):
        val = asset.get(key)
        if isinstance(val, str) and val.strip():
            norm = _normalize_stem(val)
            if norm:
                stems.add(norm)
    latest = (asset.get("versions") or [{}])[-1]
    for loc in latest.get("locations") or []:
        if isinstance(loc, Mapping) and loc.get("path"):
            norm = _normalize_stem(str(loc["path"]))
            if norm:
                stems.add(norm)
    return stems


def _asset_captured_at(asset: Mapping[str, JsonValue], probed: Mapping[str, JsonValue] | None) -> datetime | None:
    latest = (asset.get("versions") or [{}])[-1]
    for raw in (
        asset.get("capturedAt"),
        asset.get("captured_at"),
        latest.get("capturedAt"),
        (probed or {}).get("capturedAt"),
    ):
        dt = _parse_datetime(raw)
        if dt is not None:
            return dt
    return None


def _resolve_asset_archive_location(
    app: StudioApplication,
    asset: Mapping[str, JsonValue],
    *,
    verify_sha: bool = False,
) -> tuple[Path | None, str, str]:
    """Return ``(abs_path_or_none, location_id, rel_posix)`` for the asset's archive copy."""
    local_root = _local_media_root(app)
    latest = (asset.get("versions") or [{}])[-1]
    expected_sha = str(latest.get("sha256") or asset.get("source_sha256") or "")
    locs = list(latest.get("locations") or [])

    def _sort_key(loc: Mapping[str, JsonValue]) -> tuple[int, int]:
        kind = str(loc.get("kind") or "")
        loc_id = str(loc.get("locationId") or "local")
        return (0 if kind == "original" else 1, 0 if loc_id != "local" else 1)

    candidates = [loc for loc in sorted(locs, key=_sort_key) if isinstance(loc, Mapping) and loc.get("path")]
    if not candidates and asset.get("source_relative_path"):
        candidates.append({"path": asset["source_relative_path"], "locationId": "local", "kind": "original"})

    for loc in candidates:
        loc_id = str(loc.get("locationId") or "local")
        if loc_id == "cloud":
            continue
        try:
            rel_posix = asset_library_index.validate_relative_path(loc.get("path"), "location")
        except asset_library_index.AssetIndexError:
            continue
        root, state = take_assets._resolve_location_root(app, loc_id, local_root)
        if state != "online" or root is None:
            continue
        cand = root / rel_posix
        try:
            st = cand.lstat()
        except OSError:
            continue
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            continue
        try:
            resolved = cand.resolve()
        except OSError:
            continue
        if not path_inside(resolved, root):
            continue
        if verify_sha and expected_sha:
            try:
                if file_sha256(resolved) != expected_sha:
                    continue
            except OSError:
                continue
        return resolved, loc_id, rel_posix

    return None, "", ""


def _resolve_location_path(app: StudioApplication, loc_id: str, rel_posix: str) -> Path | None:
    local_root = _local_media_root(app)
    root, state = take_assets._resolve_location_root(app, loc_id or "local", local_root)
    if state != "online" or root is None:
        return None
    try:
        validated = asset_library_index.validate_relative_path(rel_posix, "location")
    except asset_library_index.AssetIndexError:
        return None
    cand = root / validated
    try:
        parent_resolved = cand.parent.resolve()
    except OSError:
        return None
    if not path_inside(parent_resolved, root):
        return None
    return parent_resolved / cand.name


def _repaired_lineage_base(assets_by_id: Mapping[str, Mapping[str, JsonValue]], start_id: str) -> str:
    """Walk non-part ``originalAssetId`` links to the lineage base; raise 422 on cycles."""
    seen: set[str] = set()
    curr = str(start_id)
    while True:
        if curr in seen:
            raise ProcessingHistoryError(422, "lineage_cycle", "这张素材的修改关系兜成圈了，先没动")
        seen.add(curr)
        asset = assets_by_id.get(curr)
        if asset is None:
            return curr
        latest = (asset.get("versions") or [{}])[-1]
        if latest.get("part") is not None:
            return curr
        parent = latest.get("originalAssetId") or asset.get("originalAssetId")
        if not parent or str(parent) == curr:
            return curr
        if str(parent) not in assets_by_id:
            return curr
        curr = str(parent)


def _repaired_lineage_members(assets_by_id: Mapping[str, Mapping[str, JsonValue]], asset_id: str) -> tuple[str, set[str]]:
    """Return ``(base_id, all_non_part_lineage_ids)`` for an asset and its repaired versions."""
    base_id = _repaired_lineage_base(assets_by_id, asset_id)
    members: set[str] = {base_id}
    for aid, asset in assets_by_id.items():
        if aid == base_id:
            continue
        latest = (asset.get("versions") or [{}])[-1]
        if latest.get("part") is not None:
            continue
        try:
            a_base = _repaired_lineage_base(assets_by_id, aid)
        except ProcessingHistoryError:
            continue
        if a_base == base_id:
            members.add(aid)
    return base_id, members


def _projects_using_asset_detail(
    app: StudioApplication,
    asset_id: str,
    *,
    assets_by_id: Mapping[str, Mapping[str, JsonValue]] | None = None,
    usage_cache: JsonRecord | None = None,
) -> tuple[list[JsonRecord], list[str]]:
    """Return ``(used_in_list, unreadable_project_titles)`` matching the asset's repaired lineage."""
    store = getattr(app, "store", None)
    if store is None or not hasattr(store, "list_projects") or not hasattr(store, "local_workspace_path"):
        return [], []
    if assets_by_id is None:
        index = _load_index_strict(app)
        assets_by_id = {str(a["asset_id"]): a for a in index.get("assets") or []}
    try:
        _, lineage_ids = _repaired_lineage_members(assets_by_id, asset_id)
    except ProcessingHistoryError:
        lineage_ids = {str(asset_id)}

    try:
        projects = store.list_projects()
    except Exception as exc:
        raise ProcessingHistoryError(503, "mend_unreadable", "作品列表读不到，先没动") from exc

    used: list[dict[str, str]] = []
    unreadable: list[str] = []
    seen_used: set[str] = set()
    seen_unreadable: set[str] = set()
    for project in projects or []:
        if not isinstance(project, Mapping):
            continue
        pid = str(project.get("id") or "").strip()
        if not pid:
            continue
        title = str(project.get("title") or project.get("name") or pid).strip()
        try:
            ws = store.local_workspace_path(pid)
        except Exception:
            if title not in seen_unreadable:
                seen_unreadable.add(title)
                unreadable.append(title)
            continue
        if not ws:
            continue
        ws_path = Path(ws)
        try:
            is_dir = ws_path.is_dir()
        except OSError:
            is_dir = False
        if not is_dir:
            if title not in seen_unreadable:
                seen_unreadable.add(title)
                unreadable.append(title)
            continue

        cached = usage_cache.get(pid) if usage_cache is not None else None
        if isinstance(cached, Exception):
            if title not in seen_unreadable:
                seen_unreadable.add(title)
                unreadable.append(title)
            continue
        if cached is not None:
            _, usage_doc = cached
        else:
            try:
                exists, usage_doc = project_usage.load_material_usage(ws_path)
            except (project_usage.UsageUnreadable, OSError) as exc:
                if usage_cache is not None:
                    usage_cache[pid] = exc
                if title not in seen_unreadable:
                    seen_unreadable.add(title)
                    unreadable.append(title)
                continue
            if usage_cache is not None:
                usage_cache[pid] = (exists, usage_doc)

        if pid not in seen_used and any(item.get("assetId") in lineage_ids for item in usage_doc.get("items") or []):
            seen_used.add(pid)
            used.append({
                "projectId": pid,
                "title": title,
            })
    return used, unreadable


def _projects_using_asset(app: StudioApplication, asset_id: str) -> list[JsonRecord]:
    used, _ = _projects_using_asset_detail(app, asset_id)
    return used


def _aspect_ratio_cropped(w1: int | None, h1: int | None, w2: int | None, h2: int | None) -> bool:
    if not (w1 and h1 and w2 and h2 and w1 > 0 and h1 > 0 and w2 > 0 and h2 > 0):
        return False
    r1 = w1 / h1
    r2 = w2 / h2
    return abs(r1 - r2) / max(r1, r2) > ASPECT_RATIO_TOLERANCE


def _compare_pair(
    returned_name: str,
    returned_probe: Mapping[str, JsonValue],
    asset: Mapping[str, JsonValue],
    orig_probe: Mapping[str, JsonValue],
) -> JsonRecord:
    ret_stem = _normalize_stem(returned_name)
    name_match = bool(ret_stem) and (ret_stem in _asset_stem_candidates(asset))

    ret_dt = _parse_datetime(returned_probe.get("capturedAt"))
    orig_dt = _asset_captured_at(asset, orig_probe)
    time_match = (
        ret_dt is not None
        and orig_dt is not None
        and abs((ret_dt - orig_dt).total_seconds()) <= TIME_DIFF_READY_MAX_SEC
    )

    kind = returned_probe.get("kind")
    picture_match = False
    distance: int | None = None
    cropped = False

    if returned_probe.get("probeStatus") == "ok" and orig_probe.get("probeStatus") == "ok":
        cropped = _aspect_ratio_cropped(
            returned_probe.get("width"),
            returned_probe.get("height"),
            orig_probe.get("width"),
            orig_probe.get("height"),
        )
        if kind == "image":
            rd = returned_probe.get("dhash")
            od = orig_probe.get("dhash")
            if isinstance(rd, int) and isinstance(od, int):
                distance = footage_probe._hamming_distance(rd, od)
                picture_match = distance <= IMAGE_DHASH_READY_MAX
        elif kind == "video":
            rds = returned_probe.get("dhashes")
            ods = orig_probe.get("dhashes")
            r_dur = returned_probe.get("durationMs")
            o_dur = orig_probe.get("durationMs")
            if isinstance(rds, list) and isinstance(ods, list) and len(rds) == 3 and len(ods) == 3:
                frame_dists = [footage_probe._hamming_distance(int(a), int(b)) for a, b in zip(rds, ods)]
                distance = max(frame_dists)
                dur_ok = (
                    isinstance(r_dur, int)
                    and isinstance(o_dur, int)
                    and o_dur > 0
                    and (abs(r_dur - o_dur) / o_dur) <= VIDEO_DURATION_READY_TOLERANCE
                )
                picture_match = all(d <= VIDEO_DHASH_READY_MAX for d in frame_dists) and dur_ok

    evidence: list[str] = []
    if name_match:
        evidence.append("name")
    if time_match:
        evidence.append("time")
    if picture_match:
        evidence.append("picture")

    strong_pass = picture_match and (name_match or time_match) and not cropped
    return {
        "asset": asset,
        "nameMatch": name_match,
        "timeMatch": time_match,
        "pictureMatch": picture_match,
        "cropped": cropped,
        "distance": distance,
        "evidence": evidence,
        "strongPass": strong_pass,
    }


def _original_summary(asset: Mapping[str, JsonValue]) -> JsonRecord:
    latest = (asset.get("versions") or [{}])[-1]
    return {
        "assetId": str(asset["asset_id"]),
        "version": int(latest.get("version") or asset.get("version") or 1),
        "title": str(asset.get("title") or _asset_primary_filename(asset)),
        "fileName": _asset_primary_filename(asset),
        "frame": _asset_frame(asset),
    }


def _asset_indexed_time_matches(asset: Mapping[str, JsonValue], ret_dt: datetime | None) -> bool:
    if ret_dt is None:
        return False
    orig_dt = _asset_captured_at(asset, None)
    if orig_dt is None:
        return False
    return abs((ret_dt - orig_dt).total_seconds()) <= TIME_DIFF_READY_MAX_SEC


def _probe_and_compare_asset(
    app: StudioApplication,
    asset: Mapping[str, JsonValue],
    *,
    ret_name: str,
    ret_kind: str,
    ret_probe: Mapping[str, JsonValue],
    cache: JsonRecord,
) -> tuple[JsonRecord, bool]:
    arch_path, _, _ = _resolve_asset_archive_location(app, asset, verify_sha=False)
    latest = (asset.get("versions") or [{}])[-1]
    orig_sha = str(latest.get("sha256") or asset.get("source_sha256") or "")
    newly_cached = False
    if arch_path is not None and orig_sha:
        before = orig_sha in cache
        orig_probe = _probe_cached(app, arch_path, orig_sha, kind=ret_kind, cache=cache)
        newly_cached = (not before) and (orig_sha in cache)
    else:
        orig_probe = {"probeStatus": "unreadable", "kind": ret_kind}
    return _compare_pair(ret_name, ret_probe, asset, orig_probe), newly_cached


def match_returned(
    app: StudioApplication,
    return_ids: Sequence[str],
    *,
    _report_progress: ProgressFn | None = None,
    _should_stop: ShouldStopFn | None = None,
) -> JsonRecord:
    """Match returned edited media receipts against archived originals."""
    if not isinstance(return_ids, Sequence) or isinstance(return_ids, (str, bytes)):
        raise ProcessingHistoryError(400, "invalid_parameters", "请提供回传文件编号列表")
    index = _load_index_strict(app)
    all_assets = list(index.get("assets") or [])
    assets_by_id = {str(a["asset_id"]): a for a in all_assets}

    # Skip derived edited children (non-part assets with originalAssetId) so they do not
    # compete with their own root original and trigger false burst ties.
    candidate_assets: list[dict[str, Any]] = []
    for asset in all_assets:
        latest = (asset.get("versions") or [{}])[-1]
        orig_ref = latest.get("originalAssetId") or asset.get("originalAssetId")
        part_ref = latest.get("part")
        if orig_ref and part_ref is None and orig_ref in assets_by_id:
            continue
        candidate_assets.append(asset)

    cache = _load_probe_cache(app)
    cache_dirty = False
    new_probes_since_flush = 0
    usage_cache: dict[str, tuple[bool, dict[str, Any]] | Exception] = {}
    pairs_out: list[dict[str, Any]] = []
    total_returns = len(return_ids)

    def _maybe_flush_cache(*, force: bool = False) -> None:
        nonlocal cache_dirty, new_probes_since_flush
        if cache_dirty and (force or new_probes_since_flush >= PROBE_CACHE_FLUSH_INTERVAL):
            _save_probe_cache(app, cache)
            cache_dirty = False
            new_probes_since_flush = 0

    try:
        for ret_idx, raw_id in enumerate(return_ids):
            if _check_stop(_should_stop):
                raise _OperationStopped()
            _emit_progress(
                _report_progress,
                step=f"正在认第 {ret_idx + 1} 个，一共 {total_returns} 个",
                done=ret_idx,
                total=total_returns,
            )
            receipt = _load_receipt_strict(app, str(raw_id))
            return_id = str(receipt["returnId"])
            pair_id = _pair_id_for_return(return_id)
            existing_pair = _read_json_strict(_pair_path(app, pair_id))
            if existing_pair is not None and (
                existing_pair.get("state") == "swapped"
                or existing_pair.get("chosenBy") == "human"
                or receipt.get("from") == "local"
                or "local" in (existing_pair.get("evidence") or ())
            ):
                pairs_out.append(existing_pair)
                continue

            ret_name = str(receipt["name"])
            ret_kind = _media_kind_for_name(ret_name)
            if ret_kind is None:
                raise ProcessingHistoryError(422, "unsupported_file", "只支持常见图片和视频格式")
            ret_path = Path(str(receipt["path"]))
            if ret_path.is_symlink() or not ret_path.is_file():
                raise ProcessingHistoryError(404, "pair_not_found", "收回来的文件找不到了")

            ret_probe = _probe_media(ret_path, kind=ret_kind, save_frame_app=app, return_id=return_id)
            ret_stem = _normalize_stem(ret_name)
            ret_dt = _parse_datetime(ret_probe.get("capturedAt"))

            # Split same-kind assets purely in memory: priority = name match or indexed time match.
            priority: list[dict[str, Any]] = []
            rest: list[dict[str, Any]] = []
            for asset in candidate_assets:
                arch_name = _asset_primary_filename(asset)
                if _media_kind_for_name(arch_name) != ret_kind:
                    continue
                name_hit = bool(ret_stem) and (ret_stem in _asset_stem_candidates(asset))
                time_hit = _asset_indexed_time_matches(asset, ret_dt)
                if name_hit or time_hit:
                    priority.append(asset)
                else:
                    rest.append(asset)

            evaluated: list[dict[str, Any]] = []
            for asset in priority:
                if _check_stop(_should_stop):
                    raise _OperationStopped()
                row, newly_cached = _probe_and_compare_asset(
                    app, asset, ret_name=ret_name, ret_kind=ret_kind, ret_probe=ret_probe, cache=cache,
                )
                evaluated.append(row)
                if newly_cached:
                    cache_dirty = True
                    new_probes_since_flush += 1
                    _maybe_flush_cache()

            strong = [row for row in evaluated if row["strongPass"]]

            # Only scan the rest of the library when priority candidates did not match cleanly.
            if not strong:
                for asset in rest:
                    if _check_stop(_should_stop):
                        raise _OperationStopped()
                    row, newly_cached = _probe_and_compare_asset(
                        app, asset, ret_name=ret_name, ret_kind=ret_kind, ret_probe=ret_probe, cache=cache,
                    )
                    evaluated.append(row)
                    if newly_cached:
                        cache_dirty = True
                        new_probes_since_flush += 1
                        _maybe_flush_cache()
                strong = [row for row in evaluated if row["strongPass"]]

            within_cand = sorted(
                [row for row in evaluated if row["distance"] is not None and row["distance"] <= CANDIDATE_DHASH_MAX],
                key=lambda r: (int(r["distance"]), 0 if r["nameMatch"] else 1, 0 if r["timeMatch"] else 1, str(r["asset"]["asset_id"])),
            )

            original_info: dict[str, Any] | None = None
            evidence: list[str] = []
            candidates: list[dict[str, Any]] = []
            used_in: list[dict[str, str]] = []
            used_unreadable: list[str] = []

            if len(strong) == 1:
                winner = strong[0]
                state = "ready"
                original_info = _original_summary(winner["asset"])
                evidence = list(winner["evidence"])
                used_in, used_unreadable = _projects_using_asset_detail(
                    app,
                    original_info["assetId"],
                    assets_by_id=assets_by_id,
                    usage_cache=usage_cache,
                )
            elif len(strong) >= 2 or within_cand:
                state = "unsure"
                top = within_cand[:MAX_CANDIDATES]
                candidates = [
                    {
                        "assetId": str(row["asset"]["asset_id"]),
                        "title": str(row["asset"].get("title") or _asset_primary_filename(row["asset"])),
                        "frame": _asset_frame(row["asset"]),
                        "distance": int(row["distance"]),
                    }
                    for row in top
                ]
            else:
                state = "unknown"

            pair: dict[str, Any] = {
                "pairId": pair_id,
                "state": state,
                "returned": {
                    "returnId": return_id,
                    "name": ret_name,
                    "frame": ret_probe.get("frame"),
                    "software": ret_probe.get("software"),
                    "width": ret_probe.get("width"),
                    "height": ret_probe.get("height"),
                    "durationMs": ret_probe.get("durationMs"),
                    "capturedAt": ret_probe.get("capturedAt"),
                },
                "original": original_info,
                "evidence": evidence,
                "candidates": candidates,
                "usedIn": used_in,
                "usedInUnreadable": used_unreadable,
                "swapId": None,
            }
            _save_json(_pair_path(app, pair_id), pair)
            pairs_out.append(pair)
            _maybe_flush_cache(force=True)

        _emit_progress(_report_progress, step="已完成", done=total_returns, total=total_returns)
    finally:
        _maybe_flush_cache(force=True)

    return {"pairs": pairs_out}


def _check_no_lineage_cycle(assets_by_id: Mapping[str, Mapping[str, JsonValue]], start_id: str) -> str:
    """Walk ``originalAssetId`` to root; raise 422 ``lineage_cycle`` on cycles."""
    seen: set[str] = set()
    curr = start_id
    while True:
        if curr in seen:
            raise ProcessingHistoryError(422, "lineage_cycle", "这张素材的修改关系兜成圈了，先没动")
        seen.add(curr)
        asset = assets_by_id.get(curr)
        if asset is None:
            return curr
        latest = (asset.get("versions") or [{}])[-1]
        parent = latest.get("originalAssetId") or asset.get("originalAssetId")
        if not parent or parent == curr:
            return curr
        if parent not in assets_by_id:
            return curr
        curr = str(parent)


def choose_pair(app: StudioApplication, pair_id: str, asset_id: str | None) -> JsonRecord:
    """Manually bind a pair to an original asset, or mark it as new (``None``)."""
    with _swaps_lock(app, blocking=False):
        pair = _read_json_strict(
            _pair_path(app, str(pair_id)),
            missing_error=(404, "pair_not_found", "找不到这一对修图记录"),
        )
        assert pair is not None
        if pair.get("state") == "swapped":
            raise ProcessingHistoryError(409, "in_use", "这一对已经换上了，先撤回再改")

        if asset_id is None:
            pair["state"] = "new"
            pair["original"] = None
            pair["evidence"] = []
            pair["usedIn"] = []
            pair["usedInUnreadable"] = []
            pair["candidates"] = []
            pair["chosenBy"] = "human"
            _save_json(_pair_path(app, str(pair_id)), pair)
            return pair

        index = _load_index_strict(app)
        assets_by_id = {str(a["asset_id"]): a for a in index.get("assets") or []}
        target = assets_by_id.get(str(asset_id))
        if target is None:
            raise ProcessingHistoryError(404, "asset_not_found", "找不到那张原片")
        _check_no_lineage_cycle(assets_by_id, str(asset_id))

        used_in, used_unreadable = _projects_using_asset_detail(app, str(asset_id), assets_by_id=assets_by_id)
        pair["state"] = "ready"
        pair["original"] = _original_summary(target)
        pair["evidence"] = ["human"]
        pair["usedIn"] = used_in
        pair["usedInUnreadable"] = used_unreadable
        pair["chosenBy"] = "human"
        _save_json(_pair_path(app, str(pair_id)), pair)
        return pair


def _next_repaired_relpath(
    app: StudioApplication,
    loc_id: str,
    orig_rel_path: str,
    returned_ext: str,
    index: Mapping[str, JsonValue],
) -> str:
    local_root = _local_media_root(app)
    root, state = take_assets._resolve_location_root(app, loc_id or "local", local_root)
    if state != "online" or root is None:
        raise ProcessingHistoryError(409, "in_use", "原片所在的归档盘没插上，先没换")

    orig_posix = PurePosixPath(orig_rel_path)
    parent = orig_posix.parent
    stem = orig_posix.stem
    ext = returned_ext.lower()
    if not ext.startswith("."):
        ext = f".{ext}"

    used_relpaths: set[str] = set()
    for a in index.get("assets") or []:
        srp = a.get("source_relative_path")
        if isinstance(srp, str):
            used_relpaths.add(srp)
        for v in a.get("versions") or []:
            for loc in v.get("locations") or []:
                if isinstance(loc, Mapping) and loc.get("path"):
                    used_relpaths.add(str(loc["path"]))

    for n in range(1, 1000):
        name = f"{stem}_已修{ext}" if n == 1 else f"{stem}_已修{n:02d}{ext}"
        rel_candidate = (parent / name).as_posix() if str(parent) not in ("", ".") else name
        if rel_candidate in used_relpaths:
            continue
        disk_path = root / rel_candidate
        if disk_path.exists() or disk_path.is_symlink():
            continue
        return rel_candidate
    raise ProcessingHistoryError(507, "no_space", "归档文件夹里已修版本太多，先整理一下再换")


def _next_alongside_relpath(copy_path: Path, returned_ext: str) -> str:
    stem = copy_path.stem
    ext = returned_ext.lower()
    if not ext.startswith("."):
        ext = f".{ext}"
    for n in range(1, 1000):
        name = f"{stem}_已修{ext}" if n == 1 else f"{stem}_已修{n:02d}{ext}"
        cand = copy_path.parent / name
        if not cand.exists() and not cand.is_symlink():
            return name
    raise ProcessingHistoryError(507, "no_space", "作品文件夹里同名文件太多，先整理一下再换")


def _copy_verified_atomic(
    src: Path,
    dest: Path,
    *,
    expected_sha: str,
    expected_size: int | None = None,
    overwrite: bool,
    expected_dest_stat: tuple[int, int, int] | None = None,
    replace_lock: Callable[[], JsonValue] | None = None,
    before_replace: Callable[[], None] | None = None,
    after_replace: Callable[[], None] | None = None,
    restore_mtime_ns: int | None = None,
    temp_prefix: str = ".mend-swap.",
    should_stop: ShouldStopFn | None = None,
) -> str:
    """Copy ``src`` to ``dest`` atomically, trying CoW clone first and verifying SHA-256.

    When CoW clone succeeds, verifies the staged clone in 1 pass.
    When falling back to stream copy, stream-hashes ``src`` while writing (pass 1)
    and verifies the written staging file before publishing (pass 2).
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    needed = expected_size if expected_size is not None else src.stat().st_size

    if _check_stop(should_stop):
        raise _OperationStopped()

    tmp_path: Path | None = dest.parent / f"{temp_prefix}{dest.name}.{uuid.uuid4().hex[:12]}.mend.tmp"
    cloned = False
    try:
        # Try same-device CoW clone first (zero extra data blocks, near-instant).
        if clone_copy.can_same_device_clone(src, dest.parent):
            try:
                clone_copy._try_clone(src, tmp_path)
                clone_copy._fsync_file(tmp_path)
                cloned = True
            except OSError as exc:
                if exc.errno == errno.ENOSPC:
                    raise ProcessingHistoryError(507, "no_space", "磁盘空间不够了，先腾出空间再换") from exc
                if exc.errno not in clone_copy._UNSUPPORTED_ERRNOS:
                    raise ProcessingHistoryError(503, "mend_unreadable", "复制文件没成功，原文件没有动") from exc
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
                cloned = False

        if not cloned:
            try:
                free = int(shutil.disk_usage(dest.parent).free)
            except OSError as exc:
                raise ProcessingHistoryError(503, "mend_unreadable", "暂时无法检查目标盘空间，先没动") from exc
            if free < needed:
                raise ProcessingHistoryError(507, "no_space", "磁盘空间不够了，先腾出空间再换")

            if _check_stop(should_stop):
                raise _OperationStopped()

            # Pass 1: stream-hash source while writing staging temp file.
            fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            src_digest = hashlib.sha256()
            written = 0
            with os.fdopen(fd, "wb") as out_h, src.open("rb") as in_h:
                while True:
                    if _check_stop(should_stop):
                        raise _OperationStopped()
                    chunk = in_h.read(_COPY_CHUNK_BYTES)
                    if not chunk:
                        break
                    out_h.write(chunk)
                    src_digest.update(chunk)
                    written += len(chunk)
                out_h.flush()
                os.fsync(out_h.fileno())
            if expected_size is not None and written != expected_size:
                raise ProcessingHistoryError(503, "mend_unreadable", "复制时文件大小变了，原文件没有动")
            if src_digest.hexdigest() != expected_sha:
                raise ProcessingHistoryError(409, "copy_changed", "源文件在复制前被改过了，先没动")

        # Verify written/cloned staging file before atomic publish.
        written_digest = hashlib.sha256()
        verified_size = 0
        with tmp_path.open("rb") as check_h:
            while True:
                if _check_stop(should_stop):
                    raise _OperationStopped()
                chunk = check_h.read(_COPY_CHUNK_BYTES)
                if not chunk:
                    break
                written_digest.update(chunk)
                verified_size += len(chunk)
        if expected_size is not None and verified_size != expected_size:
            raise ProcessingHistoryError(503, "mend_unreadable", "复制时文件大小变了，原文件没有动")
        if written_digest.hexdigest() != expected_sha:
            raise ProcessingHistoryError(503, "mend_unreadable", "写完核对指纹没通过，原文件没有动")

        if restore_mtime_ns is not None:
            os.utime(tmp_path, ns=(restore_mtime_ns, restore_mtime_ns))

        def _publish() -> None:
            nonlocal tmp_path
            if before_replace is not None:
                before_replace()
            if overwrite:
                if expected_dest_stat is not None:
                    actual_stat = _file_fingerprint_stat(dest)
                    if actual_stat != expected_dest_stat:
                        raise ProcessingHistoryError(409, "copy_changed", "换的时候这份被改过")
                assert tmp_path is not None
                os.replace(tmp_path, dest)
                tmp_path = None
                if after_replace is not None:
                    after_replace()
            else:
                assert tmp_path is not None
                try:
                    os.link(tmp_path, dest)
                except FileExistsError as exc:
                    raise ProcessingHistoryError(409, "in_use", "目标位置已经有别的文件了，没有覆盖") from exc
                except OSError:
                    if dest.exists() or dest.is_symlink():
                        raise ProcessingHistoryError(409, "in_use", "目标位置已经有别的文件了，没有覆盖")
                    os.replace(tmp_path, dest)
                    tmp_path = None
                else:
                    tmp_path.unlink(missing_ok=True)
                    tmp_path = None
                if after_replace is not None:
                    after_replace()

        if replace_lock is not None:
            with replace_lock():
                _publish()
        else:
            _publish()
        return expected_sha
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


def _cleanup_mend_temps(directory: Path, prefix: str = ".mend-swap.") -> None:
    if not directory.is_dir():
        return
    try:
        for entry in list(directory.iterdir()):
            if entry.name.startswith(prefix) and entry.name.endswith(".mend.tmp"):
                try:
                    entry.unlink(missing_ok=True)
                except OSError as exc:
                    _LOGGER.warning("清理临时文件失败：%s", type(exc).__name__)
    except OSError as exc:
        _LOGGER.warning("扫描临时文件失败：%s", type(exc).__name__)


def _is_live_photo_asset(asset: Mapping[str, JsonValue], index: Mapping[str, JsonValue]) -> bool:
    latest = (asset.get("versions") or [{}])[-1]
    if latest.get("livePhotoId") or asset.get("livePhotoId"):
        return True
    if asset.get("live_photo_status") in ("paired", "live", "live_photo"):
        return True
    return False


def _build_repaired_asset_record(
    orig: Mapping[str, JsonValue],
    *,
    new_asset_id: str,
    repaired_rel_path: str,
    repaired_loc_id: str,
    returned_sha: str,
    returned_size: int,
    returned_software: str | None,
    action_text: str,
    at_iso: str,
    existing_card_paths: set[str],
    returned_captured_at: str | None,
) -> JsonRecord:
    orig_latest = (orig.get("versions") or [{}])[-1]
    orig_card = str(orig.get("card_path") or f"cards/{orig['asset_id']}.asset.md")
    base_stem = PurePosixPath(repaired_rel_path).stem
    card_candidate = str(PurePosixPath(orig_card).with_name(f"{base_stem}.asset.md"))
    if card_candidate in existing_card_paths:
        card_candidate = str(PurePosixPath(orig_card).with_name(f"{base_stem}-{new_asset_id[-6:]}.asset.md"))

    orig_facts = str(orig_latest.get("facts") or "").strip()
    if orig_facts:
        copied_facts = orig_facts if "照原片写的" in orig_facts else f"{orig_facts}（照原片写的）"
    else:
        copied_facts = "照原片写的"

    copied_tags = deepcopy(list(orig_latest.get("tags") or []))
    proc_entry = {
        "at": at_iso,
        "software": returned_software,
        "action": action_text,
        "sourceAssetId": str(orig["asset_id"]),
        "sourceVersion": int(orig_latest.get("version") or orig.get("version") or 1),
        "resultSha256": returned_sha,
    }
    captured_at = (
        orig.get("capturedAt")
        or orig.get("captured_at")
        or orig_latest.get("capturedAt")
        or returned_captured_at
    )
    record: dict[str, Any] = {
        "asset_id": new_asset_id,
        "assetId": new_asset_id,
        "title": f"{orig.get('title') or PurePosixPath(repaired_rel_path).stem}（已修）",
        "category": str(orig.get("category") or "photo"),
        "public_status": str(orig.get("public_status") or "private"),
        "card_path": card_candidate,
        "icloud_copy": None,
        "source_project": orig.get("source_project"),
        "source": str(orig.get("source") or orig.get("source_project") or "archive"),
        "source_relative_path": repaired_rel_path,
        "source_sha256": returned_sha,
        "sha256": returned_sha,
        "source_size": int(returned_size),
        "version": 1,
        "notes": str(orig.get("notes") or ""),
        "uses": list(orig.get("uses") or []),
        "cuts": list(orig.get("cuts") or []),
        "tags": copied_tags,
        "facts": copied_facts,
        "story": "",
        "fit": "",
        "annotations": [],
        "segments": [],
        "thumbnails": [],
        "locations": [
            {
                "locationId": repaired_loc_id or "local",
                "path": repaired_rel_path,
                "kind": "repaired",
                "verified": True,
                "sha256": returned_sha,
            }
        ],
        "processing": [proc_entry],
        "speech": [],
        "usage": {"favorites": [], "added": [], "used": []},
        "tier": orig_latest.get("tier"),
        "tierBy": orig_latest.get("tierBy"),
        "tierReason": orig_latest.get("tierReason"),
        "livePhotoId": orig_latest.get("livePhotoId"),
        "originalAssetId": str(orig["asset_id"]),
        "part": None,
    }
    if orig.get("place") is not None:
        record["place"] = deepcopy(orig["place"])
    orig_scene = orig.get("scene") if orig.get("scene") is not None else orig_latest.get("scene")
    if orig_scene is not None:
        record["scene"] = deepcopy(orig_scene)
    if captured_at is not None:
        record["capturedAt"] = captured_at
    if orig.get("originalFilename"):
        record["originalFilename"] = orig["originalFilename"]
    return record


def _update_usage_file(
    workspace: Path,
    *,
    rel_path: str,
    old_asset_id: str,
    new_asset_id: str,
    new_sha256: str,
    new_size: int,
    new_version: int = 1,
) -> bool:
    usage_path = workspace / project_usage.MATERIAL_USAGE_RELPATH
    exists, usage_doc = project_usage.load_material_usage(workspace)
    if not exists:
        return False
    changed = False
    for item in usage_doc.get("items") or []:
        if item.get("relPath") == rel_path and item.get("assetId") in (old_asset_id, new_asset_id):
            if (
                item.get("assetId") != new_asset_id
                or item.get("sha256") != new_sha256
                or item.get("size") != int(new_size)
            ):
                item["assetId"] = new_asset_id
                item["sha256"] = new_sha256
                item["size"] = int(new_size)
                item["version"] = int(new_version)
                changed = True
    if changed:
        usage_doc["revision"] = int(usage_doc.get("revision") or 0) + 1
        usage_doc["updated_at"] = now_iso()
        _save_json(usage_path, usage_doc)
    return changed


def _dedupe_append_usage(target: list[JsonValue], items: Sequence[JsonValue]) -> bool:
    seen = {json.dumps(x, sort_keys=True, ensure_ascii=False) for x in target}
    changed = False
    for item in items:
        key = json.dumps(item, sort_keys=True, ensure_ascii=False)
        if key not in seen:
            target.append(deepcopy(item))
            seen.add(key)
            changed = True
    return changed


def _transfer_work_usage_in_index(
    app: StudioApplication,
    *,
    from_asset_id: str,
    to_asset_id: str,
    project_id: str,
    remove_from_source: bool,
    preset_migrated: Mapping[str, JsonValue] | None = None,
) -> JsonRecord:
    """Move or copy usage entries for one project from ``from_asset_id`` to ``to_asset_id``."""
    idx_path = _index_path(app)
    migrated: dict[str, list[Any]] = {
        "added": deepcopy(list((preset_migrated or {}).get("added") or [])),
        "used": deepcopy(list((preset_migrated or {}).get("used") or [])),
    }
    with asset_library_index._locked(idx_path):
        try:
            raw = asset_library_index._read(idx_path)
            index = asset_library_index._upgrade(raw)
        except FileNotFoundError:
            return migrated
        except (asset_library_index.AssetIndexError, OSError, ValueError, TypeError) as exc:
            raise ProcessingHistoryError(503, "mend_unreadable", "素材索引读不到，先没更新用处") from exc

        from_asset = asset_library_index.get_asset(index, from_asset_id)
        to_asset = asset_library_index.get_asset(index, to_asset_id)
        if from_asset is None or to_asset is None:
            return migrated

        from_latest = deepcopy((from_asset.get("versions") or [{}])[-1])
        to_latest = deepcopy((to_asset.get("versions") or [{}])[-1])
        from_usage = dict(from_latest.get("usage") or {"favorites": [], "added": [], "used": []})
        to_usage = dict(to_latest.get("usage") or {"favorites": [], "added": [], "used": []})
        for bucket in ("added", "used"):
            from_usage[bucket] = list(from_usage.get(bucket) or [])
            to_usage[bucket] = list(to_usage.get(bucket) or [])

        src_changed = False
        dst_changed = False
        for bucket in ("added", "used"):
            matched = [
                deepcopy(item)
                for item in from_usage[bucket]
                if isinstance(item, Mapping) and str(item.get("projectId") or "") == project_id
            ]
            if matched:
                if _dedupe_append_usage(migrated[bucket], matched):
                    pass
            to_add = migrated[bucket]
            if to_add and _dedupe_append_usage(to_usage[bucket], to_add):
                dst_changed = True
            if remove_from_source:
                kept = [
                    item
                    for item in from_usage[bucket]
                    if not (isinstance(item, Mapping) and str(item.get("projectId") or "") == project_id)
                ]
                if len(kept) != len(from_usage[bucket]):
                    from_usage[bucket] = kept
                    src_changed = True

        if not src_changed and not dst_changed:
            return migrated

        assets = list(index.get("assets") or [])
        for i, asset in enumerate(assets):
            aid = str(asset.get("asset_id") or "")
            if aid == from_asset_id and src_changed:
                new_asset = deepcopy(asset)
                new_latest = dict(new_asset["versions"][-1])
                new_latest["usage"] = from_usage
                new_asset["versions"] = [*new_asset["versions"][:-1], new_latest]
                if "usage" in new_asset:
                    new_asset["usage"] = deepcopy(from_usage)
                assets[i] = new_asset
            elif aid == to_asset_id and dst_changed:
                new_asset = deepcopy(asset)
                new_latest = dict(new_asset["versions"][-1])
                new_latest["usage"] = to_usage
                new_asset["versions"] = [*new_asset["versions"][:-1], new_latest]
                if "usage" in new_asset:
                    new_asset["usage"] = deepcopy(to_usage)
                assets[i] = new_asset

        rebuilt = asset_library_index._build_index(index, int(index["revision"]) + 1, assets)
        asset_library_index._write(idx_path, rebuilt)
    return migrated


def _restore_work_usage_in_index(
    app: StudioApplication,
    *,
    repaired_asset_id: str,
    prev_asset_id: str,
    project_id: str,
    remove_from_repaired: bool,
    saved_usage: Mapping[str, JsonValue] | None = None,
) -> None:
    """Move usage entries for one project back from ``repaired_asset_id`` to ``prev_asset_id``."""
    idx_path = _index_path(app)
    with asset_library_index._locked(idx_path):
        try:
            raw = asset_library_index._read(idx_path)
            index = asset_library_index._upgrade(raw)
        except FileNotFoundError:
            return
        except (asset_library_index.AssetIndexError, OSError, ValueError, TypeError) as exc:
            raise ProcessingHistoryError(503, "mend_unreadable", "素材索引读不到，先没撤回用处") from exc

        prev_asset = asset_library_index.get_asset(index, prev_asset_id)
        rep_asset = asset_library_index.get_asset(index, repaired_asset_id)
        if prev_asset is None:
            return

        prev_latest = deepcopy((prev_asset.get("versions") or [{}])[-1])
        prev_usage = dict(prev_latest.get("usage") or {"favorites": [], "added": [], "used": []})
        rep_latest = deepcopy((rep_asset.get("versions") or [{}])[-1]) if rep_asset is not None else None
        rep_usage = dict((rep_latest or {}).get("usage") or {"favorites": [], "added": [], "used": []})
        for bucket in ("added", "used"):
            prev_usage[bucket] = list(prev_usage.get(bucket) or [])
            rep_usage[bucket] = list(rep_usage.get(bucket) or [])

        prev_changed = False
        rep_changed = False
        for bucket in ("added", "used"):
            to_restore = list((saved_usage or {}).get(bucket) or [])
            if not to_restore and rep_asset is not None:
                to_restore = [
                    deepcopy(item)
                    for item in rep_usage[bucket]
                    if isinstance(item, Mapping) and str(item.get("projectId") or "") == project_id
                ]
            if to_restore and _dedupe_append_usage(prev_usage[bucket], to_restore):
                prev_changed = True
            if remove_from_repaired and rep_asset is not None:
                kept = [
                    item
                    for item in rep_usage[bucket]
                    if not (isinstance(item, Mapping) and str(item.get("projectId") or "") == project_id)
                ]
                if len(kept) != len(rep_usage[bucket]):
                    rep_usage[bucket] = kept
                    rep_changed = True

        if not prev_changed and not rep_changed:
            return

        assets = list(index.get("assets") or [])
        for i, asset in enumerate(assets):
            aid = str(asset.get("asset_id") or "")
            if aid == prev_asset_id and prev_changed:
                new_asset = deepcopy(asset)
                new_latest = dict(new_asset["versions"][-1])
                new_latest["usage"] = prev_usage
                new_asset["versions"] = [*new_asset["versions"][:-1], new_latest]
                if "usage" in new_asset:
                    new_asset["usage"] = deepcopy(prev_usage)
                assets[i] = new_asset
            elif aid == repaired_asset_id and rep_changed:
                new_asset = deepcopy(asset)
                new_latest = dict(new_asset["versions"][-1])
                new_latest["usage"] = rep_usage
                new_asset["versions"] = [*new_asset["versions"][:-1], new_latest]
                if "usage" in new_asset:
                    new_asset["usage"] = deepcopy(rep_usage)
                assets[i] = new_asset

        rebuilt = asset_library_index._build_index(index, int(index["revision"]) + 1, assets)
        asset_library_index._write(idx_path, rebuilt)


def _workspace_for_project(app: StudioApplication, project_id: str) -> Path | None:
    store = getattr(app, "store", None)
    if store is None or not hasattr(store, "local_workspace_path"):
        return None
    try:
        raw = store.local_workspace_path(project_id)
    except ProjectStoreError as exc:
        if exc.code in ("project_not_found", "workspace_not_connected", "workspace_not_found"):
            return None
        _LOGGER.warning("读取作品目录失败：%s", exc.code)
        raise ProcessingHistoryError(503, "mend_unreadable", "作品没读到") from exc
    except (OSError, ValueError, TypeError, RuntimeError) as exc:
        _LOGGER.warning("读取作品目录失败：%s", type(exc).__name__)
        raise ProcessingHistoryError(503, "mend_unreadable", "作品没读到") from exc
    if not raw:
        return None
    try:
        ws = Path(raw)
        return ws.resolve() if ws.is_dir() else None
    except OSError as exc:
        _LOGGER.warning("访问作品目录失败：%s", type(exc).__name__)
        raise ProcessingHistoryError(503, "mend_unreadable", "作品没读到") from exc


def _get_trash_backend(app: StudioApplication) -> TrashBackend:
    backend = getattr(app, "trash_backend", None)
    if backend is not None:
        return backend
    return get_system_trash_backend(registry_path=_state_dir(app) / "trash-registry.json")


def _check_trash_registry_readable(trash_backend: TrashBackend) -> None:
    reg_path = getattr(trash_backend, "registry_path", None)
    if not reg_path:
        return
    path = Path(reg_path)
    if not path.exists() and not path.is_symlink():
        return
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
        _LOGGER.warning("废纸篓登记读取失败：%s", type(exc).__name__)
        raise ProcessingHistoryError(503, "mend_unreadable", "废纸篓登记读坏了，先没核对") from exc
    if (
        not isinstance(payload, Mapping)
        or set(payload) != {"schema_version", "locations"}
        or payload.get("schema_version") != 1
        or not isinstance(payload.get("locations"), Mapping)
    ):
        _LOGGER.warning("废纸篓登记格式异常")
        raise ProcessingHistoryError(503, "mend_unreadable", "废纸篓登记读坏了，先没核对")


def _find_in_trash(trash_backend: TrashBackend, expected_sha: str, recorded_loc: str | None) -> str | None:
    if trash_backend is None or not callable(getattr(trash_backend, "verify_in_trash", None)):
        return None
    _check_trash_registry_readable(trash_backend)
    if recorded_loc:
        try:
            if trash_backend.verify_in_trash(recorded_loc, expected_sha) is True:
                return recorded_loc
        except (OSError, MediaTrashFlowError, ValueError, TypeError, RuntimeError) as exc:
            _LOGGER.warning("核对废纸篓记录失败：%s", type(exc).__name__)
            raise ProcessingHistoryError(503, "mend_unreadable", "废纸篓没核对成，先停下了") from exc
    for attr in ("locations", "_locations"):
        mapping = getattr(trash_backend, attr, None)
        if isinstance(mapping, Mapping):
            for loc_id in mapping:
                try:
                    if trash_backend.verify_in_trash(loc_id, expected_sha) is True:
                        return str(loc_id)
                except (OSError, MediaTrashFlowError, ValueError, TypeError, RuntimeError) as exc:
                    _LOGGER.warning("核对废纸篓条目失败：%s", type(exc).__name__)
                    raise ProcessingHistoryError(503, "mend_unreadable", "废纸篓没核对成，先停下了") from exc
    return None


def _record_undo_failure(app: StudioApplication, journal: JsonRecord, message: str) -> None:
    swap_id = str(journal.get("swapId") or "")
    if not swap_id:
        return
    journal["undoError"] = str(message)
    try:
        _save_json(_swap_path(app, swap_id), journal)
    except (ProcessingHistoryError, OSError) as exc:
        _LOGGER.warning("保存撤回失败原因未成功：%s", type(exc).__name__)


def _find_active_swap_for_pair(app: StudioApplication, pair_id: str) -> JsonRecord | None:
    swaps_dir = _swaps_dir(app)
    if not swaps_dir.is_dir():
        return None
    matches: list[dict[str, Any]] = []
    for jpath in sorted(swaps_dir.glob("swap-*.json")):
        try:
            journal = _read_json_strict(jpath)
        except ProcessingHistoryError:
            continue
        if not journal or journal.get("pairId") != str(pair_id):
            continue
        if journal.get("status") not in _TERMINAL_SWAP_STATES:
            matches.append(journal)
    if not matches:
        return None
    matches.sort(key=lambda j: (int(j.get("lineageSeq") or 0), str(j.get("at") or ""), str(j.get("swapId") or "")), reverse=True)
    return matches[0]


def _next_lineage_seq(app: StudioApplication, root_asset_id: str) -> int:
    swaps_dir = _swaps_dir(app)
    if not swaps_dir.is_dir():
        return 1
    max_seq = 0
    for jpath in swaps_dir.glob("swap-*.json"):
        try:
            journal = _read_json_strict(jpath)
        except ProcessingHistoryError:
            continue
        if not journal:
            continue
        j_root = str(journal.get("rootAssetId") or journal.get("origAssetId") or "")
        if j_root == str(root_asset_id):
            max_seq = max(max_seq, int(journal.get("lineageSeq") or 0))
    return max_seq + 1


def _find_later_active_swap(app: StudioApplication, journal: Mapping[str, JsonValue]) -> JsonRecord | None:
    swaps_dir = _swaps_dir(app)
    if not swaps_dir.is_dir():
        return None
    my_id = str(journal["swapId"])
    my_root = str(journal.get("rootAssetId") or journal.get("origAssetId") or "")
    my_repaired = str(journal.get("repairedAssetId") or "")
    my_seq = int(journal.get("lineageSeq") or 0)
    my_key = (my_seq, str(journal.get("at") or ""), my_id)

    for jpath in sorted(swaps_dir.glob("swap-*.json")):
        try:
            other = _read_json_strict(jpath)
        except ProcessingHistoryError:
            continue
        if not other or str(other.get("swapId") or "") == my_id:
            continue
        if other.get("status") in ("rolled_back", "undone"):
            continue
        other_root = str(other.get("rootAssetId") or other.get("origAssetId") or "")
        if other_root != my_root:
            continue
        # Explicit chain link or strictly later swap in the same lineage.
        used_my_repaired = any(
            isinstance(p, Mapping) and not p.get("skipped") and str(p.get("prevAssetId") or "") == my_repaired
            for p in other.get("plannedProjects") or []
        )
        other_key = (int(other.get("lineageSeq") or 0), str(other.get("at") or ""), str(other.get("swapId") or ""))
        if used_my_repaired or other_key > my_key:
            return other
    return None


def _finish_swap_journal(
    app: StudioApplication,
    journal: JsonRecord,
    *,
    after_step: StepHook | None = None,
    should_stop: ShouldStopFn | None = None,
) -> JsonRecord:
    swap_id = str(journal["swapId"])
    jpath = _swap_path(app, swap_id)
    status = str(journal["status"])
    repaired_loc_id = str(journal["repairedLocationId"])
    repaired_rel = str(journal["repairedRelPath"])
    repaired_path = _resolve_location_path(app, repaired_loc_id, repaired_rel)
    if repaired_path is None:
        raise ProcessingHistoryError(409, "in_use", "归档盘现在连不上，先没继续换")

    returned_path = Path(str(journal["returnedPath"]))
    returned_sha = str(journal["returnedSha256"])
    returned_size = int(journal["returnedSize"])
    orig_loc_id = str(journal["origLocationId"])
    orig_rel = str(journal["origRelPath"])
    orig_sha = str(journal["origSha256"])
    orig_path = _resolve_location_path(app, orig_loc_id, orig_rel)
    if orig_path is None or not orig_path.is_file() or orig_path.is_symlink():
        raise ProcessingHistoryError(409, "copy_changed", "归档里的原片现在读不到，先没换")

    # Recovery guard: if index already contains repairedAssetId, promote instead of copying/rolling back.
    if status in ("prepared", "archive_copied") and _index_has_asset(app, str(journal["repairedAssetId"])):
        journal["status"] = "index_updated"
        _save_json(jpath, journal)
        status = "index_updated"

    # Step 1: Copy returned file into archive as <orig>_已修.<ext> (stop allowed here)
    if status == "prepared":
        if not (repaired_path.is_file() and not repaired_path.is_symlink() and file_sha256(repaired_path) == returned_sha):
            _copy_verified_atomic(
                returned_path,
                repaired_path,
                expected_sha=returned_sha,
                expected_size=returned_size,
                overwrite=False,
                should_stop=should_stop,
            )
        journal["status"] = "archive_copied"
        _save_json(jpath, journal)
        status = "archive_copied"
        if after_step is not None:
            after_step("after_archive_copy", swap_id)

    # Step 2: Insert new asset into index (last point where stop is honored for this pair)
    if status == "archive_copied":
        if _check_stop(should_stop):
            raise _OperationStopped()
        idx_path = _index_path(app)
        wrote_index = False
        with asset_library_index._locked(idx_path):
            try:
                raw = asset_library_index._read(idx_path)
                index = asset_library_index._upgrade(raw)
            except FileNotFoundError as exc:
                raise ProcessingHistoryError(503, "mend_unreadable", "素材索引读不到，先没换") from exc
            except (asset_library_index.AssetIndexError, OSError, ValueError, TypeError) as exc:
                raise ProcessingHistoryError(503, "mend_unreadable", "素材索引读不到，先没换") from exc
            existing = asset_library_index.get_asset(index, str(journal["repairedAssetId"]))
            if existing is None:
                orig = asset_library_index.get_asset(index, str(journal["origAssetId"]))
                if orig is None:
                    raise ProcessingHistoryError(404, "asset_not_found", "找不到那张原片")
                existing_cards = {str(a.get("card_path")) for a in index.get("assets") or []}
                new_record = _build_repaired_asset_record(
                    orig,
                    new_asset_id=str(journal["repairedAssetId"]),
                    repaired_rel_path=repaired_rel,
                    repaired_loc_id=repaired_loc_id,
                    returned_sha=returned_sha,
                    returned_size=returned_size,
                    returned_software=journal.get("returnedSoftware"),
                    action_text=str(journal["actionText"]),
                    at_iso=str(journal["at"]),
                    existing_card_paths=existing_cards,
                    returned_captured_at=journal.get("returnedCapturedAt"),
                )
                updated, changed = asset_library_index.upsert_asset(index, new_record)
                if changed:
                    asset_library_index._write(idx_path, updated)
                    wrote_index = True
        if wrote_index and after_step is not None:
            after_step("after_index_write_before_journal", swap_id)
        journal["status"] = "index_updated"
        _save_json(jpath, journal)
        status = "index_updated"
        if after_step is not None:
            after_step("after_index_update", swap_id)

    # Step 3: Update referencing projects (NO cooperative stop once index is written; finish this pair)
    if status in ("index_updated", "projects_updating"):
        journal["status"] = "projects_updating"
        _save_json(jpath, journal)
        for proj in journal.get("plannedProjects") or []:
            if proj.get("done"):
                continue
            pid = str(proj["projectId"])
            rel = str(proj["relPath"])
            prev_asset_id = str(proj.get("prevAssetId") or journal["origAssetId"])
            prev_sha = str(proj.get("prevSha256") or proj.get("origSha256") or orig_sha)
            try:
                ws = _workspace_for_project(app, pid)
            except ProcessingHistoryError as exc:
                proj_title = str(proj.get("title") or pid)
                proj["skipped"] = True
                proj["code"] = exc.code
                proj["message"] = f"作品「{proj_title}」没读到，先没替换"
                proj["done"] = True
                journal.setdefault("skippedProjects", []).append({
                    "projectId": pid, "relPath": rel, "code": exc.code, "message": proj["message"],
                })
                _save_json(jpath, journal)
                continue
            if ws is None:
                proj["skipped"] = True
                proj["code"] = "in_use"
                proj["message"] = "作品文件夹现在读不到，先没替换"
                proj["done"] = True
                journal.setdefault("skippedProjects", []).append({
                    "projectId": pid, "relPath": rel, "code": "in_use", "message": proj["message"],
                })
                _save_json(jpath, journal)
                continue

            if work_copies._is_project_busy(app, pid, ws):
                proj["skipped"] = True
                proj["code"] = "in_use"
                proj["message"] = "剪辑软件正开着这个工程，先没替换"
                proj["done"] = True
                journal.setdefault("skippedProjects", []).append({
                    "projectId": pid, "relPath": rel, "code": "in_use", "message": proj["message"],
                })
                _save_json(jpath, journal)
                continue

            # Re-verify archive original is intact before touching the project copy.
            try:
                if file_sha256(orig_path) != orig_sha:
                    raise ProcessingHistoryError(409, "copy_changed", "归档里的原片校验没通过，先没替换")
            except OSError as exc:
                raise ProcessingHistoryError(409, "copy_changed", "归档里的原片现在读不到，先没替换") from exc

            copy_path = ws / asset_library_index.validate_relative_path(rel, "relPath")
            already_replaced_before_check = (
                proj["mode"] == "replace"
                and copy_path.is_file()
                and not copy_path.is_symlink()
                and file_sha256(copy_path) == returned_sha
            )
            if not already_replaced_before_check and prev_asset_id != str(journal["origAssetId"]):
                prev_loc_id = str(proj.get("prevLocationId") or orig_loc_id)
                prev_rel = str(proj.get("prevRelPath") or orig_rel)
                prev_arch_ok = False
                if (prev_loc_id, prev_rel) != (orig_loc_id, orig_rel):
                    prev_arch_path = _resolve_location_path(app, prev_loc_id, prev_rel)
                    if prev_arch_path is not None and prev_arch_path.is_file() and not prev_arch_path.is_symlink():
                        try:
                            prev_arch_ok = (file_sha256(prev_arch_path) == prev_sha)
                        except OSError:
                            prev_arch_ok = False
                else:
                    try:
                        prev_arch_ok = (file_sha256(orig_path) == prev_sha)
                    except OSError:
                        prev_arch_ok = False
                if not prev_arch_ok:
                    proj["skipped"] = True
                    proj["code"] = "copy_changed"
                    proj["message"] = "归档里上一版修好的文件读不到或指纹对不上，这件作品先没换"
                    proj["done"] = True
                    journal.setdefault("skippedProjects", []).append({
                        "projectId": pid, "relPath": rel, "code": "copy_changed", "message": proj["message"],
                    })
                    _save_json(jpath, journal)
                    continue
            if proj["mode"] == "replace":
                already_replaced = False
                if copy_path.is_file() and not copy_path.is_symlink():
                    current_sha = file_sha256(copy_path)
                    if current_sha == returned_sha:
                        already_replaced = True
                    elif current_sha != prev_sha:
                        proj["skipped"] = True
                        proj["code"] = "copy_changed"
                        proj["message"] = "作品里这份被人改过，没有替换"
                        proj["done"] = True
                        journal.setdefault("skippedProjects", []).append({
                            "projectId": pid, "relPath": rel, "code": "copy_changed", "message": proj["message"],
                        })
                        _save_json(jpath, journal)
                        continue
                    else:
                        expected_stat = _file_fingerprint_stat(copy_path)

                        def _before_proj_replace(*, _pid: str = pid, _ws: Path = ws) -> None:
                            if work_copies._is_project_busy(app, _pid, _ws):
                                raise ProcessingHistoryError(409, "in_use", "剪辑软件正开着这个工程，先没替换")
                            try:
                                project_usage.load_material_usage(_ws)
                            except (project_usage.UsageUnreadable, OSError) as exc:
                                raise ProcessingHistoryError(503, "mend_unreadable", "作品素材清单读不到，先没替换") from exc

                        def _after_proj_replace(
                            *,
                            _ws: Path = ws,
                            _rel: str = rel,
                            _old_id: str = prev_asset_id,
                        ) -> None:
                            _update_usage_file(
                                _ws,
                                rel_path=_rel,
                                old_asset_id=_old_id,
                                new_asset_id=str(journal["repairedAssetId"]),
                                new_sha256=returned_sha,
                                new_size=returned_size,
                                new_version=1,
                            )

                        try:
                            _copy_verified_atomic(
                                repaired_path,
                                copy_path,
                                expected_sha=returned_sha,
                                expected_size=returned_size,
                                overwrite=True,
                                expected_dest_stat=expected_stat,
                                replace_lock=lambda _ws=ws: _work_usage_lock(app, _ws),
                                before_replace=_before_proj_replace,
                                after_replace=_after_proj_replace,
                                should_stop=None,
                            )
                        except ProcessingHistoryError as exc:
                            if exc.code in ("copy_changed", "in_use"):
                                proj["skipped"] = True
                                proj["code"] = exc.code
                                proj["message"] = exc.message
                                proj["done"] = True
                                journal.setdefault("skippedProjects", []).append({
                                    "projectId": pid, "relPath": rel, "code": exc.code, "message": exc.message,
                                })
                                _save_json(jpath, journal)
                                continue
                            raise
                        if after_step is not None:
                            after_step(f"after_project_file:{pid}", swap_id)
                else:
                    proj["skipped"] = True
                    proj["code"] = "copy_changed"
                    proj["message"] = "作品里的这份副本不在了，没有替换"
                    proj["done"] = True
                    journal.setdefault("skippedProjects", []).append({
                        "projectId": pid, "relPath": rel, "code": "copy_changed", "message": proj["message"],
                    })
                    _save_json(jpath, journal)
                    continue

                if already_replaced:
                    with _work_usage_lock(app, ws):
                        _update_usage_file(
                            ws,
                            rel_path=rel,
                            old_asset_id=prev_asset_id,
                            new_asset_id=str(journal["repairedAssetId"]),
                            new_sha256=returned_sha,
                            new_size=returned_size,
                            new_version=1,
                        )
                proj["done"] = True
                other_unswapped = any(
                    other is not proj
                    and str(other.get("projectId") or "") == pid
                    and str(other.get("prevAssetId") or journal["origAssetId"]) == prev_asset_id
                    and (other.get("skipped") or other.get("mode") != "replace" or not other.get("done"))
                    for other in (journal.get("plannedProjects") or [])
                )
                proj["migratedUsage"] = _transfer_work_usage_in_index(
                    app,
                    from_asset_id=prev_asset_id,
                    to_asset_id=str(journal["repairedAssetId"]),
                    project_id=pid,
                    remove_from_source=not other_unswapped,
                    preset_migrated=proj.get("migratedUsage"),
                )
                _save_json(jpath, journal)
                if after_step is not None:
                    after_step(f"after_project_usage:{pid}", swap_id)
            else:
                # mode == "alongside": keep original copy and usage untouched, set needsRelink
                placed_name = str(proj["placedName"])
                placed_path = copy_path.parent / placed_name
                if not (placed_path.is_file() and not placed_path.is_symlink() and file_sha256(placed_path) == returned_sha):
                    _copy_verified_atomic(
                        repaired_path,
                        placed_path,
                        expected_sha=returned_sha,
                        expected_size=returned_size,
                        overwrite=False,
                        should_stop=None,
                    )
                proj["placedRelPath"] = str((PurePosixPath(rel).parent / placed_name).as_posix()) if str(PurePosixPath(rel).parent) not in ("", ".") else placed_name
                proj["done"] = True
                journal["needsRelink"] = True
                _save_json(jpath, journal)
                if after_step is not None:
                    after_step(f"after_project_alongside:{pid}", swap_id)

        # Update pair file to swapped.
        pair = _read_json_strict(_pair_path(app, str(journal["pairId"])))
        if pair is not None:
            pair["state"] = "swapped"
            pair["swapId"] = swap_id
            _save_json(_pair_path(app, str(journal["pairId"])), pair)

        swapped_projects = [
            {
                "projectId": p["projectId"],
                "relPath": p["relPath"],
                "mode": p["mode"],
                "placedRelPath": p.get("placedRelPath"),
            }
            for p in journal.get("plannedProjects") or []
            if p.get("done") and not p.get("skipped")
        ]
        result = {
            "pairId": str(journal["pairId"]),
            "swapId": swap_id,
            "assetId": str(journal["repairedAssetId"]),
            "fileName": PurePosixPath(repaired_rel).name,
            "projects": swapped_projects,
            "needsRelink": bool(journal.get("needsRelink")),
            "skippedProjects": list(journal.get("skippedProjects") or []),
        }
        journal["result"] = result
        journal["status"] = "done"
        _save_json(jpath, journal)
        if after_step is not None:
            after_step("after_done", swap_id)
        return result

    return dict(journal.get("result") or {})


def _rollback_early_swap(app: StudioApplication, journal: JsonRecord) -> bool:
    """Cleanly roll back a swap that stopped or failed before updating the asset index.

    Returns True when cleanly marked ``rolled_back``; False if cleanup could not finish
    (e.g. archive disk offline), leaving the journal intact for the next retry/recovery.
    """
    swap_id = str(journal["swapId"])
    jpath = _swap_path(app, swap_id)
    cleaned_archive = True
    repaired_path = _resolve_location_path(app, str(journal["repairedLocationId"]), str(journal["repairedRelPath"]))
    if repaired_path is None:
        cleaned_archive = False
    else:
        _cleanup_mend_temps(repaired_path.parent)
        try:
            if repaired_path.is_file() and not repaired_path.is_symlink():
                if file_sha256(repaired_path) == str(journal["returnedSha256"]):
                    repaired_path.unlink(missing_ok=True)
        except OSError:
            cleaned_archive = False
    for proj in journal.get("plannedProjects") or []:
        try:
            ws = _workspace_for_project(app, str(proj["projectId"]))
        except ProcessingHistoryError as exc:
            _LOGGER.warning("回滚清理时作品没读到：%s", exc.code)
            continue
        if ws is not None:
            try:
                copy_path = ws / asset_library_index.validate_relative_path(str(proj["relPath"]), "relPath")
                _cleanup_mend_temps(copy_path.parent)
            except (asset_library_index.AssetIndexError, OSError, ValueError) as exc:
                _LOGGER.warning("回滚清理作品临时文件失败：%s", type(exc).__name__)
    if not cleaned_archive:
        return False
    journal["status"] = "rolled_back"
    _save_json(jpath, journal)
    return True


def _swap_single_pair(
    app: StudioApplication,
    pair_id: str,
    *,
    key: str,
    after_step: StepHook | None = None,
    should_stop: ShouldStopFn | None = None,
) -> JsonRecord:
    pair = _read_json_strict(
        _pair_path(app, str(pair_id)),
        missing_error=(404, "pair_not_found", "找不到这一对修图记录"),
    )
    assert pair is not None
    state = pair.get("state")
    if state == "swapped" and pair.get("swapId"):
        existing_swap = _read_json_strict(_swap_path(app, str(pair["swapId"])))
        if existing_swap and existing_swap.get("status") == "done" and existing_swap.get("result"):
            return dict(existing_swap["result"])

    # Reuse an existing unfinished swap journal for this pair instead of creating _已修02.
    active_journal = _find_active_swap_for_pair(app, str(pair_id))
    if active_journal is not None:
        if active_journal.get("status") == "undoing":
            raise ProcessingHistoryError(409, "in_use", "这次换上正在撤回，先等它撤回完")
        try:
            return _finish_swap_journal(app, active_journal, after_step=after_step, should_stop=should_stop)
        except (_OperationStopped, ProcessingHistoryError, OSError):
            if active_journal.get("status") in ("prepared", "archive_copied"):
                try:
                    if _index_has_asset(app, str(active_journal["repairedAssetId"])):
                        active_journal["status"] = "index_updated"
                        _save_json(_swap_path(app, str(active_journal["swapId"])), active_journal)
                    else:
                        _rollback_early_swap(app, active_journal)
                except (ProcessingHistoryError, OSError, ValueError, TypeError, json.JSONDecodeError) as rb_exc:
                    _LOGGER.warning("撤回未完成的换上失败：%s", type(rb_exc).__name__)
                    rb_msg = rb_exc.message if isinstance(rb_exc, ProcessingHistoryError) else "撤回未完成的换上没做完，下次会接着撤"
                    _record_undo_failure(app, active_journal, rb_msg)
            raise

    if state != "ready" or not isinstance(pair.get("original"), Mapping):
        raise ProcessingHistoryError(409, "match_uncertain", "这张还没认准是哪张修的，先点一下候选再换")

    ret_info = pair.get("returned") or {}
    return_id = str(ret_info.get("returnId") or "")
    receipt = _load_receipt_strict(app, return_id)
    returned_path = Path(str(receipt["path"]))
    if returned_path.is_symlink() or not returned_path.is_file():
        raise ProcessingHistoryError(404, "pair_not_found", "收回来的文件找不到了")
    returned_sha = str(receipt["sha256"])
    returned_size = int(receipt["bytes"])
    returned_ext = Path(str(receipt["name"])).suffix.lower()
    returned_kind = _media_kind_for_name(str(receipt["name"]))

    orig_id = str(pair["original"]["assetId"])
    index = _load_index_strict(app)
    assets_by_id = {str(a["asset_id"]): a for a in index.get("assets") or []}
    orig = assets_by_id.get(orig_id)
    if orig is None:
        raise ProcessingHistoryError(404, "asset_not_found", "找不到那张原片")

    root_id, lineage_ids = _repaired_lineage_members(assets_by_id, orig_id)
    root_asset = assets_by_id.get(root_id, orig)
    orig_latest = (orig.get("versions") or [{}])[-1]
    orig_sha = str(orig_latest.get("sha256") or orig.get("source_sha256") or "")
    orig_size = int(orig_latest.get("size") or orig.get("source_size") or 0)
    orig_arch_path, orig_loc_id, orig_rel = _resolve_asset_archive_location(app, orig, verify_sha=False)
    if orig_arch_path is None:
        raise ProcessingHistoryError(409, "copy_changed", "归档里的原片现在读不到，先没换")

    # Verify archive original is intact RIGHT NOW before doing any swap.
    try:
        actual_orig_sha = file_sha256(orig_arch_path)
        orig_mtime_ns = int(orig_arch_path.stat().st_mtime_ns)
    except OSError as exc:
        raise ProcessingHistoryError(409, "copy_changed", "归档里的原片现在读不到，先没换") from exc
    if actual_orig_sha != orig_sha:
        raise ProcessingHistoryError(409, "copy_changed", "归档里的原片指纹对不上，先没换")

    _, _, root_rel = _resolve_asset_archive_location(app, root_asset, verify_sha=False)
    naming_base_rel = root_rel or orig_rel
    repaired_rel = _next_repaired_relpath(app, orig_loc_id, naming_base_rel, returned_ext, index)

    is_live_only = returned_kind == "image" and _is_live_photo_asset(orig, index)
    action_text = "只修了照片" if is_live_only else "外部修图"

    orig_ext = Path(orig_rel).suffix.lower()
    orig_dur_ms: int | None = None
    orig_fps: float | None = None
    ret_dur_ms = ret_info.get("durationMs")
    if returned_kind == "video":
        orig_probe = _probe_video(orig_arch_path)
        orig_dur_ms = orig_probe.get("durationMs")
        orig_fps = orig_probe.get("fps")

    def _same_duration_within_one_frame(prev_dur_ms: int | None, prev_fps: float | None) -> bool:
        if returned_kind != "video":
            return True
        if not isinstance(ret_dur_ms, int) or not isinstance(prev_dur_ms, int):
            return False
        diff = abs(ret_dur_ms - prev_dur_ms)
        if prev_fps and prev_fps > 0:
            one_frame_ms = 1000.0 / prev_fps
            return diff <= one_frame_ms + 1.0
        return diff == 0

    # Plan project updates across the entire repaired lineage (original + earlier repaired versions).
    planned_projects: list[dict[str, Any]] = []
    skipped_projects: list[dict[str, Any]] = []
    store = getattr(app, "store", None)
    projects = []
    if store is not None and hasattr(store, "list_projects") and hasattr(store, "local_workspace_path"):
        try:
            projects = store.list_projects() or []
        except Exception as exc:
            raise ProcessingHistoryError(503, "mend_unreadable", "作品列表读不到，先没换") from exc

    for project in projects:
        if not isinstance(project, Mapping):
            continue
        pid = str(project.get("id") or "").strip()
        if not pid:
            continue
        proj_title = str(project.get("title") or project.get("name") or pid).strip()
        try:
            ws = _workspace_for_project(app, pid)
        except ProcessingHistoryError as exc:
            skipped_projects.append({
                "projectId": pid, "relPath": "", "code": exc.code, "message": f"作品「{proj_title}」没读到，先没替换",
            })
            continue
        if ws is None:
            continue
        try:
            exists, usage_doc = project_usage.load_material_usage(ws)
        except project_usage.UsageUnreadable:
            skipped_projects.append({
                "projectId": pid, "relPath": "", "code": "mend_unreadable", "message": f"作品「{proj_title}」素材清单读不到，先没替换",
            })
            continue
        if not exists:
            continue
        matching_items = [it for it in usage_doc.get("items") or [] if it.get("assetId") in lineage_ids]
        if not matching_items:
            continue
        if work_copies._is_project_busy(app, pid, ws):
            for it in matching_items:
                skipped_projects.append({
                    "projectId": pid, "relPath": str(it["relPath"]),
                    "code": "in_use", "message": "剪辑软件正开着这个工程，先没替换",
                })
            continue

        for it in matching_items:
            rel = str(it["relPath"])
            prev_asset_id = str(it["assetId"])
            prev_asset = assets_by_id.get(prev_asset_id, orig)
            prev_latest = (prev_asset.get("versions") or [{}])[-1]
            prev_version = int(it.get("version") or prev_latest.get("version") or prev_asset.get("version") or 1)
            prev_arch_path, prev_loc_id, prev_rel = _resolve_asset_archive_location(app, prev_asset, verify_sha=False)
            if prev_arch_path is None:
                prev_loc_id = orig_loc_id
                prev_rel = orig_rel
                prev_arch_path = orig_arch_path
            prev_ext = Path(prev_rel).suffix.lower() or orig_ext
            prev_dur_ms, prev_fps = orig_dur_ms, orig_fps
            if returned_kind == "video" and prev_asset_id != orig_id and prev_arch_path.is_file():
                p_probe = _probe_video(prev_arch_path)
                prev_dur_ms = p_probe.get("durationMs")
                prev_fps = p_probe.get("fps")
            same_format_and_dur = (prev_ext == returned_ext) and _same_duration_within_one_frame(prev_dur_ms, prev_fps)

            copy_path = ws / asset_library_index.validate_relative_path(rel, "relPath")
            if same_format_and_dur:
                if not copy_path.is_file() or copy_path.is_symlink():
                    skipped_projects.append({
                        "projectId": pid, "relPath": rel,
                        "code": "copy_changed", "message": "作品里的这份副本不在了，没有替换",
                    })
                    continue
                copy_sha = file_sha256(copy_path)
                if copy_sha != str(it["sha256"]):
                    skipped_projects.append({
                        "projectId": pid, "relPath": rel,
                        "code": "copy_changed", "message": "作品里这份被人改过，没有替换",
                    })
                    continue
                st = copy_path.stat()
                planned_projects.append({
                    "projectId": pid,
                    "title": str(project.get("title") or project.get("name") or pid),
                    "relPath": rel,
                    "prevAssetId": prev_asset_id,
                    "prevVersion": prev_version,
                    "prevSha256": str(it["sha256"]),
                    "prevSize": int(it.get("size", st.st_size)),
                    "prevLocationId": prev_loc_id,
                    "prevRelPath": prev_rel,
                    "origSha256": str(it["sha256"]),
                    "origSize": int(it.get("size", st.st_size)),
                    "origMtimeNs": int(st.st_mtime_ns),
                    "mode": "replace",
                    "placedName": None,
                    "placedRelPath": None,
                    "done": False,
                })
            else:
                placed_name = _next_alongside_relpath(copy_path, returned_ext)
                planned_projects.append({
                    "projectId": pid,
                    "title": str(project.get("title") or project.get("name") or pid),
                    "relPath": rel,
                    "prevAssetId": prev_asset_id,
                    "prevVersion": prev_version,
                    "prevSha256": str(it["sha256"]),
                    "prevSize": int(it.get("size", orig_size)),
                    "prevLocationId": prev_loc_id,
                    "prevRelPath": prev_rel,
                    "origSha256": str(it["sha256"]),
                    "origSize": int(it.get("size", orig_size)),
                    "origMtimeNs": orig_mtime_ns,
                    "mode": "alongside",
                    "placedName": placed_name,
                    "placedRelPath": None,
                    "done": False,
                })

    swap_id = f"swap-{uuid.uuid4().hex[:16]}"
    repaired_asset_id = f"mend-{media_id(f'{orig_id}:{repaired_rel}:{returned_sha}')}"
    journal: dict[str, Any] = {
        "schema": 1,
        "action": "swap",
        "swapId": swap_id,
        "pairId": str(pair_id),
        "returnId": return_id,
        "key": key,
        "at": now_iso(),
        "lineageSeq": _next_lineage_seq(app, root_id),
        "rootAssetId": root_id,
        "status": "prepared",
        "origAssetId": orig_id,
        "origVersion": int(orig_latest.get("version") or orig.get("version") or 1),
        "origSha256": orig_sha,
        "origSize": orig_size,
        "origMtimeNs": orig_mtime_ns,
        "origLocationId": orig_loc_id,
        "origRelPath": orig_rel,
        "returnedPath": str(returned_path),
        "returnedSha256": returned_sha,
        "returnedSize": returned_size,
        "returnedExt": returned_ext,
        "returnedSoftware": ret_info.get("software"),
        "returnedCapturedAt": ret_info.get("capturedAt"),
        "repairedAssetId": repaired_asset_id,
        "repairedLocationId": orig_loc_id,
        "repairedRelPath": repaired_rel,
        "isLivePhotoOnly": is_live_only,
        "actionText": action_text,
        "plannedProjects": planned_projects,
        "skippedProjects": skipped_projects,
        "needsRelink": False,
    }
    _save_json(_swap_path(app, swap_id), journal)
    if after_step is not None:
        after_step("after_prepare", swap_id)

    try:
        return _finish_swap_journal(app, journal, after_step=after_step, should_stop=should_stop)
    except (_OperationStopped, ProcessingHistoryError, OSError):
        if journal.get("status") in ("prepared", "archive_copied"):
            try:
                if _index_has_asset(app, repaired_asset_id):
                    journal["status"] = "index_updated"
                    _save_json(_swap_path(app, swap_id), journal)
                else:
                    _rollback_early_swap(app, journal)
            except (ProcessingHistoryError, OSError, ValueError, TypeError, json.JSONDecodeError) as rb_exc:
                _LOGGER.warning("撤回未完成的换上失败：%s", type(rb_exc).__name__)
                rb_msg = rb_exc.message if isinstance(rb_exc, ProcessingHistoryError) else "撤回未完成的换上没做完，下次会接着撤"
                _record_undo_failure(app, journal, rb_msg)
        raise


def swap_in(
    app: StudioApplication,
    pair_ids: Sequence[str],
    *,
    key: str,
    _after_step: StepHook | None = None,
    _report_progress: ProgressFn | None = None,
    _should_stop: ShouldStopFn | None = None,
) -> JsonRecord:
    """Swap matched edited files into archive and referencing works (batch max 50, stop on 3 consecutive failures)."""
    if not isinstance(pair_ids, Sequence) or isinstance(pair_ids, (str, bytes)) or not pair_ids:
        raise ProcessingHistoryError(400, "invalid_parameters", "请先选好要换上的文件")
    clean_key = str(key or "").strip()
    if not clean_key:
        raise ProcessingHistoryError(400, "invalid_parameters", "缺少操作编号，请重试")

    ids = [str(pid) for pid in pair_ids]
    digest = stable_json_hash({"op": "swap_in", "pairIds": ids})

    with _swaps_lock(app):
        bpath = _batch_path(app, clean_key)
        existing_batch = _read_json_strict(bpath)
        if existing_batch is not None:
            if existing_batch.get("digest") != digest:
                raise ProcessingHistoryError(409, "in_use", "这次操作内容和上次不一样，请重新发起")
            return dict(existing_batch["result"])

        batch_ids = ids[:SWAP_BATCH_LIMIT]
        overflow_ids = ids[SWAP_BATCH_LIMIT:]
        swapped: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        remaining: list[str] = list(overflow_ids)
        stopped_at: str | None = None
        consecutive_failures = 0
        total = len(batch_ids)
        is_single = len(ids) == 1

        for idx, pid in enumerate(batch_ids):
            if _check_stop(_should_stop):
                remaining = batch_ids[idx:] + overflow_ids
                break
            _emit_progress(
                _report_progress,
                step=f"正在换第 {idx + 1} 个，一共 {total} 个",
                done=idx,
                total=total,
            )
            try:
                res = _swap_single_pair(
                    app,
                    pid,
                    key=clean_key,
                    after_step=_after_step,
                    should_stop=_should_stop,
                )
            except _OperationStopped:
                remaining = batch_ids[idx:] + overflow_ids
                break
            except ProcessingHistoryError as exc:
                if is_single:
                    raise
                skipped.append({"pairId": pid, "code": exc.code, "message": exc.message})
                consecutive_failures += 1
                if consecutive_failures >= SWAP_MAX_CONSECUTIVE_FAILURES:
                    stopped_at = pid
                    remaining = batch_ids[idx + 1:] + overflow_ids
                    break
            except OSError as exc:
                if is_single:
                    if exc.errno == errno.ENOSPC:
                        raise ProcessingHistoryError(507, "no_space", "磁盘空间不够了，先腾出空间再换") from exc
                    raise ProcessingHistoryError(503, "mend_unreadable", "换上时出错了，原来的文件没有动") from exc
                code = "no_space" if exc.errno == errno.ENOSPC else "mend_unreadable"
                msg = "磁盘空间不够了，先腾出空间再换" if code == "no_space" else "换上时出错了，原来的文件没有动"
                skipped.append({"pairId": pid, "code": code, "message": msg})
                consecutive_failures += 1
                if consecutive_failures >= SWAP_MAX_CONSECUTIVE_FAILURES:
                    stopped_at = pid
                    remaining = batch_ids[idx + 1:] + overflow_ids
                    break
            else:
                swapped.append(res)
                consecutive_failures = 0

        _emit_progress(_report_progress, step="已完成", done=len(swapped) + len(skipped), total=total)
        result: dict[str, Any] = {
            "swapped": swapped,
            "skipped": skipped,
            "stoppedAt": stopped_at,
            "batchLimit": SWAP_BATCH_LIMIT,
            "remaining": remaining,
        }
        _save_json(bpath, {"digest": digest, "result": result})
        return result


def _undo_precheck(app: StudioApplication, journal: Mapping[str, JsonValue]) -> None:
    """Validate lineage order, workspace readability, busy state, usage readability, and source integrity."""
    later = _find_later_active_swap(app, journal)
    if later is not None:
        raise ProcessingHistoryError(409, "in_use", "先撤回后面那一次")

    orig_sha = str(journal["origSha256"])
    orig_loc_id = str(journal["origLocationId"])
    orig_rel = str(journal["origRelPath"])
    orig_path = _resolve_location_path(app, orig_loc_id, orig_rel)
    if orig_path is None or not orig_path.is_file() or orig_path.is_symlink():
        raise ProcessingHistoryError(409, "copy_changed", "归档里的原片现在读不到，先没撤回")
    try:
        if file_sha256(orig_path) != orig_sha:
            raise ProcessingHistoryError(409, "copy_changed", "归档里的原片校验没通过，先没撤回")
    except OSError as exc:
        raise ProcessingHistoryError(409, "copy_changed", "归档里的原片现在读不到，先没撤回") from exc

    restored_keys = {(str(x["projectId"]), str(x["relPath"])) for x in journal.get("undoRestored") or []}
    for proj in journal.get("plannedProjects") or []:
        if proj.get("skipped"):
            continue
        pid = str(proj["projectId"])
        rel = str(proj["relPath"])
        if (pid, rel) in restored_keys:
            continue
        proj_title = str(proj.get("title") or pid)
        ws = _workspace_for_project(app, pid)
        if ws is None:
            raise ProcessingHistoryError(409, "in_use", f"作品「{proj_title}」的文件夹现在读不到，先没撤回")
        if work_copies._is_project_busy(app, pid, ws):
            raise ProcessingHistoryError(409, "in_use", f"剪辑软件正开着「{proj_title}」，先关掉再撤回")
        if proj["mode"] == "replace":
            try:
                project_usage.load_material_usage(ws)
            except (project_usage.UsageUnreadable, OSError) as exc:
                raise ProcessingHistoryError(503, "mend_unreadable", f"作品「{proj_title}」的素材清单读不到，先没撤回") from exc
            prev_loc_id = str(proj.get("prevLocationId") or orig_loc_id)
            prev_rel = str(proj.get("prevRelPath") or orig_rel)
            prev_sha = str(proj.get("prevSha256") or proj.get("origSha256") or orig_sha)
            prev_path = _resolve_location_path(app, prev_loc_id, prev_rel)
            if prev_path is None or not prev_path.is_file() or prev_path.is_symlink():
                raise ProcessingHistoryError(409, "copy_changed", "要恢复的上一版文件现在读不到，先没撤回")
            try:
                if file_sha256(prev_path) != prev_sha:
                    raise ProcessingHistoryError(409, "copy_changed", "要恢复的上一版文件校验没通过，先没撤回")
            except OSError as exc:
                raise ProcessingHistoryError(409, "copy_changed", "要恢复的上一版文件现在读不到，先没撤回") from exc


def _finish_undo_journal(
    app: StudioApplication,
    journal: JsonRecord,
    *,
    after_step: StepHook | None = None,
    should_stop: ShouldStopFn | None = None,
) -> JsonRecord:
    swap_id = str(journal["swapId"])
    jpath = _swap_path(app, swap_id)
    orig_id = str(journal["origAssetId"])
    orig_sha = str(journal["origSha256"])
    orig_size = int(journal["origSize"])
    orig_mtime_ns = journal.get("origMtimeNs")
    orig_loc_id = str(journal["origLocationId"])
    orig_rel = str(journal["origRelPath"])
    repaired_id = str(journal["repairedAssetId"])
    repaired_sha = str(journal["returnedSha256"])
    repaired_loc_id = str(journal["repairedLocationId"])
    repaired_rel = str(journal["repairedRelPath"])

    # Pre-check ALL active projects before changing anything (fail closed on unreadable/busy/later swap).
    _undo_precheck(app, journal)

    undo_skipped: list[dict[str, Any]] = []
    restored_projects: list[dict[str, Any]] = list(journal.get("undoRestored") or [])
    done_proj_keys = {(str(x["projectId"]), str(x["relPath"])) for x in restored_projects}

    trash_backend = _get_trash_backend(app)

    # Step 1: Restore project copies & usage back to their previous lineage version
    for proj in journal.get("plannedProjects") or []:
        if proj.get("skipped"):
            continue
        pid = str(proj["projectId"])
        rel = str(proj["relPath"])
        if (pid, rel) in done_proj_keys:
            continue
        proj_title = str(proj.get("title") or pid)
        ws = _workspace_for_project(app, pid)
        if ws is None:
            raise ProcessingHistoryError(409, "in_use", f"作品「{proj_title}」的文件夹现在读不到，先没撤回")

        prev_asset_id = str(proj.get("prevAssetId") or orig_id)
        prev_version = int(proj.get("prevVersion") or journal.get("origVersion") or 1)
        prev_sha = str(proj.get("prevSha256") or proj.get("origSha256") or orig_sha)
        prev_size = int(proj.get("prevSize") or proj.get("origSize") or orig_size)
        prev_loc_id = str(proj.get("prevLocationId") or orig_loc_id)
        prev_rel = str(proj.get("prevRelPath") or orig_rel)
        prev_path = _resolve_location_path(app, prev_loc_id, prev_rel)
        if prev_path is None or not prev_path.is_file() or prev_path.is_symlink():
            raise ProcessingHistoryError(409, "copy_changed", "要恢复的上一版文件现在读不到，先没撤回")

        copy_path = ws / asset_library_index.validate_relative_path(rel, "relPath")
        if proj["mode"] == "replace":
            already_restored = False
            if copy_path.is_file() and not copy_path.is_symlink():
                current_sha = file_sha256(copy_path)
                if current_sha == prev_sha:
                    already_restored = True
                elif current_sha != repaired_sha:
                    undo_skipped.append({
                        "projectId": pid,
                        "relPath": rel,
                        "code": "copy_changed",
                        "message": "作品里这份在换上后又改过，没有覆盖",
                    })
                    continue
                else:
                    expected_stat = _file_fingerprint_stat(copy_path)

                    def _before_undo_replace(*, _pid: str = pid, _ws: Path = ws, _title: str = proj_title) -> None:
                        if work_copies._is_project_busy(app, _pid, _ws):
                            raise ProcessingHistoryError(409, "in_use", f"剪辑软件正开着「{_title}」，先关掉再撤回")
                        try:
                            project_usage.load_material_usage(_ws)
                        except (project_usage.UsageUnreadable, OSError) as exc:
                            raise ProcessingHistoryError(503, "mend_unreadable", f"作品「{_title}」的素材清单读不到，先没撤回") from exc

                    def _after_undo_replace(
                        *,
                        _ws: Path = ws,
                        _rel: str = rel,
                        _prev_id: str = prev_asset_id,
                        _prev_sha: str = prev_sha,
                        _prev_size: int = prev_size,
                        _prev_ver: int = prev_version,
                    ) -> None:
                        _update_usage_file(
                            _ws,
                            rel_path=_rel,
                            old_asset_id=repaired_id,
                            new_asset_id=_prev_id,
                            new_sha256=_prev_sha,
                            new_size=_prev_size,
                            new_version=_prev_ver,
                        )

                    try:
                        _copy_verified_atomic(
                            prev_path,
                            copy_path,
                            expected_sha=prev_sha,
                            expected_size=prev_size,
                            overwrite=True,
                            expected_dest_stat=expected_stat,
                            replace_lock=lambda _ws=ws: _work_usage_lock(app, _ws),
                            before_replace=_before_undo_replace,
                            after_replace=_after_undo_replace,
                            restore_mtime_ns=int(proj.get("origMtimeNs") or orig_mtime_ns or 0) or None,
                            should_stop=should_stop,
                        )
                    except ProcessingHistoryError as exc:
                        if exc.code == "copy_changed":
                            undo_skipped.append({
                                "projectId": pid,
                                "relPath": rel,
                                "code": "copy_changed",
                                "message": exc.message,
                            })
                            continue
                        raise
                    if after_step is not None:
                        after_step(f"after_undo_project_file:{pid}", swap_id)
            else:
                undo_skipped.append({
                    "projectId": pid, "relPath": rel, "code": "copy_changed", "message": "作品里的这份副本不在了，没有恢复",
                })
                continue

            if already_restored:
                with _work_usage_lock(app, ws):
                    _update_usage_file(
                        ws,
                        rel_path=rel,
                        old_asset_id=repaired_id,
                        new_asset_id=prev_asset_id,
                        new_sha256=prev_sha,
                        new_size=prev_size,
                        new_version=prev_version,
                    )
            restored_projects.append({"projectId": pid, "relPath": rel, "mode": "replace"})
            journal["undoRestored"] = restored_projects
            other_still_swapped = any(
                other is not proj
                and not other.get("skipped")
                and other.get("mode") == "replace"
                and str(other.get("projectId") or "") == pid
                and (str(other["projectId"]), str(other["relPath"])) not in {
                    (str(x["projectId"]), str(x["relPath"])) for x in restored_projects
                }
                for other in (journal.get("plannedProjects") or [])
            )
            _restore_work_usage_in_index(
                app,
                repaired_asset_id=repaired_id,
                prev_asset_id=prev_asset_id,
                project_id=pid,
                remove_from_repaired=not other_still_swapped,
                saved_usage=proj.get("migratedUsage"),
            )
            _save_json(jpath, journal)
            if after_step is not None:
                after_step(f"after_undo_project_usage:{pid}", swap_id)
        else:
            placed_rel = proj.get("placedRelPath")
            if placed_rel:
                placed_path = ws / asset_library_index.validate_relative_path(str(placed_rel), "placedRelPath")
                if placed_path.is_file() and not placed_path.is_symlink():
                    if file_sha256(placed_path) == repaired_sha:
                        trash_backend.move_to_trash(placed_path, candidate_number=f"{swap_id}-alongside")
            restored_projects.append({"projectId": pid, "relPath": rel, "mode": "alongside"})
            journal["undoRestored"] = restored_projects
            _save_json(jpath, journal)

    # Guard: if any project copy was NOT restored (e.g. edited after swap), KEEP the repaired
    # archive file and index entry intact and report how many works still use it.
    if undo_skipped:
        still_in_use_count = len({str(x["projectId"]) for x in undo_skipped})
        result = {
            "swapId": swap_id,
            "pairId": str(journal["pairId"]),
            "restored": restored_projects,
            "skipped": undo_skipped,
            "stillInUseCount": still_in_use_count,
            "keptArchive": True,
            "message": f"还有 {still_in_use_count} 件作品在用修好的那份，没有删",
            "trashLocationId": None,
        }
        journal.pop("undoError", None)
        journal["undoSkipped"] = []
        journal["lastUndoResult"] = result
        journal["status"] = "done"
        _save_json(jpath, journal)
        return result

    # Step 2: Remove repaired asset from index
    idx_path = _index_path(app)
    with asset_library_index._locked(idx_path):
        try:
            raw = asset_library_index._read(idx_path)
            index = asset_library_index._upgrade(raw)
        except FileNotFoundError:
            index = None
        except (asset_library_index.AssetIndexError, OSError, ValueError, TypeError) as exc:
            raise ProcessingHistoryError(503, "mend_unreadable", "素材索引读不到，先没撤回") from exc
        if index is not None:
            remaining_assets = [a for a in index.get("assets") or [] if a.get("asset_id") != repaired_id]
            if len(remaining_assets) != len(index.get("assets") or []):
                rebuilt = asset_library_index._build_index(index, int(index["revision"]) + 1, remaining_assets)
                asset_library_index._write(idx_path, rebuilt)
    if after_step is not None:
        after_step("after_undo_index", swap_id)

    # Step 3: Move archive _已修 file to trash
    repaired_path = _resolve_location_path(app, repaired_loc_id, repaired_rel)
    trash_loc = journal.get("trashLocationId")
    if repaired_path is not None and repaired_path.is_file() and not repaired_path.is_symlink():
        if file_sha256(repaired_path) == repaired_sha:
            try:
                trash_loc = trash_backend.move_to_trash(repaired_path, candidate_number=swap_id)
            except MediaTrashFlowError as exc:
                raise ProcessingHistoryError(503, "mend_unreadable", "没能把修好的文件移进废纸篓，请检查系统权限") from exc
            journal["trashLocationId"] = trash_loc
            _save_json(jpath, journal)
    elif not trash_loc:
        trash_loc = _find_in_trash(trash_backend, repaired_sha, None)
        if trash_loc:
            journal["trashLocationId"] = trash_loc
            _save_json(jpath, journal)
    if after_step is not None:
        after_step("after_undo_trash", swap_id)

    # Step 4: Reset pair back to ready
    pair = _read_json_strict(_pair_path(app, str(journal["pairId"])))
    if pair is not None and pair.get("swapId") == swap_id:
        pair["state"] = "ready"
        pair["swapId"] = None
        _save_json(_pair_path(app, str(journal["pairId"])), pair)

    result = {
        "swapId": swap_id,
        "pairId": str(journal["pairId"]),
        "restored": restored_projects,
        "skipped": [],
        "stillInUseCount": 0,
        "keptArchive": False,
        "trashLocationId": trash_loc,
    }
    journal.pop("undoError", None)
    journal["undoSkipped"] = []
    journal["undoResult"] = result
    journal["status"] = "undone"
    _save_json(jpath, journal)
    return result


def undo_swap(
    app: StudioApplication,
    swap_id: str,
    *,
    _after_step: StepHook | None = None,
    _should_stop: ShouldStopFn | None = None,
) -> JsonRecord:
    """Undo a completed swap: restore previous version in works (unless modified), remove index row, trash _已修."""
    with _swaps_lock(app):
        jpath = _swap_path(app, str(swap_id))
        journal = _read_json_strict(
            jpath,
            missing_error=(404, "pair_not_found", "找不到这次换上的记录"),
        )
        assert journal is not None
        status = journal.get("status")
        if status == "undone":
            return dict(journal.get("undoResult") or {"swapId": swap_id, "restored": [], "skipped": []})
        if status not in ("done", "undoing"):
            raise ProcessingHistoryError(409, "in_use", "这次换上还没完成，先不能撤回")
        if status == "done":
            _undo_precheck(app, journal)
            journal["status"] = "undoing"
            _save_json(jpath, journal)
            if _after_step is not None:
                _after_step("after_undo_prepare", str(swap_id))
        try:
            return _finish_undo_journal(app, journal, after_step=_after_step, should_stop=_should_stop)
        except (_OperationStopped, ProcessingHistoryError, OSError) as exc:
            if not isinstance(exc, _OperationStopped):
                msg = exc.message if isinstance(exc, ProcessingHistoryError) else "撤回没做完，下次会接着撤"
                _record_undo_failure(app, journal, msg)
            raise


def recover_swaps(app: StudioApplication) -> JsonRecord:
    """Recover any swap/undo journals left unfinished by a crash."""
    swaps_dir = _swaps_dir(app)
    if not swaps_dir.is_dir():
        return {"rolledBack": 0, "finished": 0, "undone": 0}
    counts = {"rolledBack": 0, "finished": 0, "undone": 0}
    with _swaps_lock(app):
        for jpath in sorted(swaps_dir.glob("swap-*.json")):
            try:
                journal = _read_json_strict(jpath)
            except ProcessingHistoryError:
                continue
            if not journal:
                continue
            status = journal.get("status")
            if status in _TERMINAL_SWAP_STATES:
                continue
            try:
                if status in ("prepared", "archive_copied"):
                    if _index_has_asset(app, str(journal["repairedAssetId"])):
                        journal["status"] = "index_updated"
                        _save_json(jpath, journal)
                        _finish_swap_journal(app, journal)
                        counts["finished"] += 1
                    elif _rollback_early_swap(app, journal):
                        counts["rolledBack"] += 1
                elif status in ("index_updated", "projects_updating"):
                    _finish_swap_journal(app, journal)
                    counts["finished"] += 1
                elif status == "undoing":
                    _finish_undo_journal(app, journal)
                    counts["undone"] += 1
            except Exception as exc:
                _LOGGER.warning("恢复修图记录失败 %s：%s", jpath.name, type(exc).__name__)
    return counts


def footage_boot(app: StudioApplication) -> None:
    """Return within 1s and spawn at most one background daemon thread to recover unfinished swaps."""
    try:
        swaps_dir = _swaps_dir(app)
        if not swaps_dir.is_dir():
            return
        has_active = False
        for jpath in sorted(swaps_dir.glob("swap-*.json")):
            try:
                journal = _read_json_strict(jpath)
            except ProcessingHistoryError:
                continue
            if journal and journal.get("status") not in _TERMINAL_SWAP_STATES:
                has_active = True
                break
        if not has_active:
            return
        lock_path = swaps_dir / _BOOT_LOCK_NAME
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return

        def _worker() -> None:
            try:
                recover_swaps(app)
            finally:
                try:
                    os.close(fd)
                except OSError:
                    pass

        thread = threading.Thread(target=_worker, name="processing-history-boot", daemon=True)
        try:
            thread.start()
        except Exception:
            os.close(fd)
            raise
    except Exception as exc:
        _LOGGER.warning("修图开机恢复启动跳过：%s", type(exc).__name__)


def record_processing(
    app: StudioApplication,
    *,
    asset_id: str,
    software: str | None,
    action: str,
    result_sha256: str,
    at: str | None = None,
) -> JsonRecord:
    """Record a processing step performed directly by Studio on an asset."""
    clean_id = str(asset_id or "").strip()
    clean_action = str(action or "").strip()
    clean_sha = str(result_sha256 or "").strip().lower()
    if not clean_id or not clean_action:
        raise ProcessingHistoryError(400, "invalid_parameters", "缺少素材编号或处理说明")
    if not _SHA256_RE.fullmatch(clean_sha):
        raise ProcessingHistoryError(400, "invalid_parameters", "处理后的文件指纹格式不对")
    at_iso = _format_iso_utc(_parse_datetime(at)) if at else now_iso()
    if at_iso is None:
        raise ProcessingHistoryError(400, "invalid_parameters", "处理时间格式不对")
    clean_sw = _clean_software(software)

    idx_path = _index_path(app)
    with asset_library_index._locked(idx_path):
        try:
            raw = asset_library_index._read(idx_path)
            index = asset_library_index._upgrade(raw)
        except FileNotFoundError as exc:
            raise ProcessingHistoryError(404, "asset_not_found", "找不到这份素材") from exc
        except (asset_library_index.AssetIndexError, OSError, ValueError, TypeError) as exc:
            raise ProcessingHistoryError(503, "mend_unreadable", "素材索引读不到，先没记") from exc

        existing = asset_library_index.get_asset(index, clean_id)
        if existing is None:
            raise ProcessingHistoryError(404, "asset_not_found", "找不到这份素材")
        latest = existing["versions"][-1]
        proc_list = list(latest.get("processing") or [])
        entry = {
            "at": at_iso,
            "software": clean_sw,
            "action": clean_action,
            "sourceAssetId": clean_id,
            "sourceVersion": int(latest["version"]),
            "resultSha256": clean_sha,
        }
        already = any(
            isinstance(p, Mapping)
            and p.get("at") == entry["at"]
            and p.get("action") == entry["action"]
            and p.get("resultSha256") == entry["resultSha256"]
            and p.get("software") == entry["software"]
            for p in proc_list
        )
        if not already:
            proc_list.append(entry)
            updated, changed = asset_library_index.upsert_asset(index, {**existing, "processing": proc_list})
            if changed:
                asset_library_index._write(idx_path, updated)
    return entry


def history(app: StudioApplication, asset_id: str) -> list[JsonRecord]:
    """Return chronological lineage history from original to current."""
    clean_id = str(asset_id or "").strip()
    if not clean_id:
        raise ProcessingHistoryError(400, "invalid_parameters", "缺少素材编号")
    index = _load_index_strict(app)
    assets_by_id = {str(a["asset_id"]): a for a in index.get("assets") or []}
    if clean_id not in assets_by_id:
        raise ProcessingHistoryError(404, "asset_not_found", "找不到这份素材")

    root_id = _check_no_lineage_cycle(assets_by_id, clean_id)
    # Collect all assets belonging to this lineage
    lineage_assets: list[dict[str, Any]] = []
    for aid, asset in assets_by_id.items():
        if _check_no_lineage_cycle(assets_by_id, aid) == root_id:
            lineage_assets.append(asset)

    entries: list[tuple[tuple[str, int, int, int], dict[str, Any]]] = []
    seq = 0
    for asset in lineage_assets:
        aid = str(asset["asset_id"])
        latest = (asset.get("versions") or [{}])[-1]
        fname = _asset_primary_filename(asset)
        ver = int(latest.get("version") or asset.get("version") or 1)
        is_root = aid == root_id
        if is_root:
            base_at = (
                _format_iso_utc(_parse_datetime(asset.get("capturedAt") or asset.get("captured_at") or latest.get("capturedAt")))
                or "0000-01-01T00:00:00Z"
            )
            entries.append((
                (base_at, 0, ver, seq),
                {
                    "at": base_at if base_at != "0000-01-01T00:00:00Z" else "",
                    "software": _clean_software(asset.get("software")),
                    "action": "原片",
                    "fileName": fname,
                    "assetId": aid,
                    "version": ver,
                    "current": False,
                },
            ))
            seq += 1

        for proc in latest.get("processing") or []:
            if not isinstance(proc, Mapping):
                continue
            p_at = _format_iso_utc(_parse_datetime(proc.get("at"))) or str(proc.get("at") or "")
            entries.append((
                (p_at or "9999-12-31T23:59:59Z", 1, ver, seq),
                {
                    "at": p_at,
                    "software": _clean_software(proc.get("software")),
                    "action": str(proc.get("action") or "处理"),
                    "fileName": fname,
                    "assetId": aid,
                    "version": ver,
                    "current": False,
                },
            ))
            seq += 1

    entries.sort(key=lambda pair: pair[0])
    result = [item for _, item in entries]
    if result:
        result[-1]["current"] = True
    return result


def _extract_todo_note(tag_values: Sequence[str]) -> str:
    for val in tag_values:
        if any(tok in val for tok in ("画面抖", "抖动", "抖", "shaky")):
            return "画面抖"
    for val in tag_values:
        if any(tok in val for tok in ("太暗", "偏暗", "欠曝")):
            return "太暗"
    for val in tag_values:
        if any(tok in val for tok in ("发灰", "灰")):
            return "发灰"
    return "要修"


def show_mend(app: StudioApplication, project_id: str | None = None) -> JsonRecord:
    """List current match pairs, todo items (shaky / toFix), and swapped count."""
    scope_ids: set[str] | None = None
    works_unreadable = False
    if project_id:
        target_id = str(project_id)
        scope_ids = {target_id}

        def _group_id_for_ws(ws_path: Path | None) -> str | None:
            if ws_path is None:
                return None
            parent_manifest = ws_path.parent / "project-manifest.json"
            if not parent_manifest.is_file() or parent_manifest.is_symlink():
                return None
            try:
                parent_doc = json.loads(parent_manifest.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return None
            if (
                isinstance(parent_doc, Mapping)
                and isinstance(parent_doc.get("title"), str)
                and parent_doc["title"].strip()
            ):
                return hashlib.sha256(
                    json.dumps(str(ws_path.parent), sort_keys=True, ensure_ascii=False).encode()
                ).hexdigest()[:20]
            return None

        try:
            target_ws = _workspace_for_project(app, target_id)
        except ProcessingHistoryError as exc:
            _LOGGER.warning("读取当前作品目录失败：%s", exc.code)
            works_unreadable = True
            target_ws = None
        target_group = _group_id_for_ws(target_ws)
        store = getattr(app, "store", None)
        if target_group is not None and store is not None and hasattr(store, "list_projects"):
            try:
                all_projects = store.list_projects() or []
            except (ProjectStoreError, OSError, ValueError, TypeError, RuntimeError) as exc:
                _LOGGER.warning("读取作品清单失败：%s", type(exc).__name__)
                works_unreadable = True
                all_projects = []
            for proj in all_projects:
                if not isinstance(proj, Mapping):
                    continue
                other_id = str(proj.get("id") or "").strip()
                if not other_id or other_id in scope_ids:
                    continue
                try:
                    other_ws = _workspace_for_project(app, other_id)
                except ProcessingHistoryError as exc:
                    _LOGGER.warning("读取同组候选作品目录失败：%s", exc.code)
                    works_unreadable = True
                    continue
                if _group_id_for_ws(other_ws) == target_group:
                    scope_ids.add(other_id)

    active_undo_errors: dict[str, str] = {}
    swaps_dir = _swaps_dir(app)
    if swaps_dir.is_dir():
        for jpath in sorted(swaps_dir.glob("swap-*.json")):
            try:
                journal = _read_json_strict(jpath)
            except ProcessingHistoryError as exc:
                _LOGGER.warning("读取换上流水失败：%s", exc.code)
                continue
            if not journal:
                continue
            j_status = journal.get("status")
            j_pid = str(journal.get("pairId") or "")
            if not j_pid:
                continue
            if j_status == "undoing":
                active_undo_errors[j_pid] = str(journal.get("undoError") or "").strip() or "上次撤回没做完，点撤回会接着撤"
            elif j_status in ("prepared", "archive_copied") and journal.get("undoError"):
                active_undo_errors[j_pid] = str(journal["undoError"]).strip()

    pairs_dir = _pairs_dir(app)
    pairs: list[dict[str, Any]] = []
    local_fixed_ids: set[str] = set()
    if pairs_dir.is_dir():
        for ppath in sorted(pairs_dir.glob("pair-*.json")):
            pair = _read_json_strict(ppath)
            if not pair:
                continue
            if pair.get("state") in ("ready", "swapped") and "local" in (pair.get("evidence") or ()):
                orig = pair.get("original")
                if isinstance(orig, Mapping) and orig.get("assetId"):
                    local_fixed_ids.add(str(orig["assetId"]))
            if scope_ids is not None:
                used = pair.get("usedIn") or []
                if used and not any(u.get("projectId") in scope_ids for u in used):
                    continue
            pid_key = str(pair.get("pairId") or "")
            if pid_key in active_undo_errors:
                pair = {**pair, "undoError": active_undo_errors[pid_key]}
            pairs.append(pair)

    swapped_count = sum(1 for p in pairs if p.get("state") == "swapped")
    index = _load_index_strict(app)
    assets = list(index.get("assets") or [])
    assets_by_id = {str(a["asset_id"]): a for a in assets}

    # Build set of assets that already have a repaired version (non-part child pointing via originalAssetId).
    fixed_ids: set[str] = set(local_fixed_ids)
    for lfid in list(local_fixed_ids):
        try:
            fixed_ids.add(_repaired_lineage_base(assets_by_id, lfid))
        except ProcessingHistoryError:
            pass
    derived_ids: set[str] = set()
    for asset in assets:
        aid = str(asset["asset_id"])
        latest = (asset.get("versions") or [{}])[-1]
        orig_ref = latest.get("originalAssetId") or asset.get("originalAssetId")
        if orig_ref and latest.get("part") is None:
            derived_ids.add(aid)
            fixed_ids.add(str(orig_ref))
            try:
                fixed_ids.add(_repaired_lineage_base(assets_by_id, str(orig_ref)))
            except ProcessingHistoryError:
                pass

    project_asset_ids: set[str] | None = None
    if scope_ids is not None:
        project_asset_ids = set()
        for sid in sorted(scope_ids):
            try:
                ws = _workspace_for_project(app, sid)
            except ProcessingHistoryError as exc:
                _LOGGER.warning("列出待修素材时作品目录没读到：%s", exc.code)
                works_unreadable = True
                continue
            if ws is None:
                continue
            try:
                exists, usage_doc = project_usage.load_material_usage(ws)
            except (project_usage.UsageUnreadable, OSError) as exc:
                raise ProcessingHistoryError(503, "mend_unreadable", "作品素材清单读不到，先没列") from exc
            if exists:
                for it in usage_doc.get("items") or []:
                    it_id = str(it.get("assetId") or "").strip()
                    if it_id:
                        project_asset_ids.add(it_id)
                        try:
                            project_asset_ids.add(_repaired_lineage_base(assets_by_id, it_id))
                        except ProcessingHistoryError:
                            pass

    to_fix_hashes: set[str] = set()
    to_fix_path = _returned_dir(app) / TO_FIX_LEDGER_NAME
    if to_fix_path.exists():
        tf_data = _read_json_strict(to_fix_path)
        if tf_data:
            for rec in tf_data.values():
                if isinstance(rec, Mapping) and isinstance(rec.get("sha256"), str):
                    to_fix_hashes.add(rec["sha256"].lower())

    todo: list[dict[str, Any]] = []
    for asset in assets:
        aid = str(asset["asset_id"])
        if aid in fixed_ids or aid in derived_ids:
            continue
        if project_asset_ids is not None and aid not in project_asset_ids:
            continue
        latest = (asset.get("versions") or [{}])[-1]
        sha = str(latest.get("sha256") or "").lower()
        tags = latest.get("tags") or []
        tag_values = [
            str(t.get("value") or "") if isinstance(t, Mapping) else str(t or "")
            for t in tags
        ]
        orig_name = str(asset.get("originalFilename") or asset.get("original_filename") or "")

        why: str | None = None
        if any("待防抖" in v for v in tag_values) or "待防抖" in orig_name:
            why = "shaky"
        elif any("待修" in v for v in tag_values) or "待修" in orig_name or (sha and sha in to_fix_hashes):
            why = "toFix"

        if why:
            todo.append({
                "assetId": aid,
                "title": str(asset.get("title") or _asset_primary_filename(asset)),
                "frame": _asset_frame(asset),
                "why": why,
                "note": _extract_todo_note(tag_values),
            })

    result: dict[str, Any] = {
        "pairs": pairs,
        "todo": todo,
        "swappedCount": swapped_count,
        "revision": int(index.get("revision") or 0),
    }
    if works_unreadable:
        result["worksUnreadable"] = True
    return result


def _launch_match_job(app: StudioApplication, return_ids: Sequence[str]) -> str:
    from studio.desk import jobs

    if not isinstance(return_ids, Sequence) or isinstance(return_ids, (str, bytes)) or not return_ids:
        raise ProcessingHistoryError(400, "invalid_parameters", "请提供回传文件编号列表")
    ids = [str(rid) for rid in return_ids]

    index = _load_index_strict(app)
    revision = int(index.get("revision") or 0)
    execution_id = uuid.uuid4().hex
    job_id = "desk-" + execution_id
    args = dict(kind="desk", inputRevision=revision, key=execution_id, jobId=job_id)
    last_progress: dict[str, Any] = {"done": 0, "total": len(ids), "bytesDone": 0, "bytesTotal": 0}
    jobs.start_job(
        app,
        **args,
        owner={"pid": os.getpid()},
        stepReceipt={"state": "running", "step": "准备认图", "canStop": True, "progress": dict(last_progress)},
    )

    def report_progress(**progress: JsonValue) -> None:
        step = progress.pop("step", "正在认图")
        last_progress.clear()
        last_progress.update(progress)
        jobs.start_job(
            app,
            **args,
            stepReceipt={"state": "running", "step": step, "progress": dict(progress), "canStop": True},
        )

    def run() -> None:
        try:
            data = match_returned(
                app,
                ids,
                _report_progress=report_progress,
                _should_stop=lambda: jobs.is_stopping(app, job_id),
            )
            receipt = {"state": "done", "step": "已完成", "result": data, "progress": dict(last_progress)}
        except _OperationStopped:
            receipt = {"state": "stopped", "step": "已停下", "progress": dict(last_progress)}
        except ProcessingHistoryError as exc:
            receipt = {
                "state": "failed",
                "step": exc.message,
                "result": {"code": exc.code, "message": exc.message},
                "progress": dict(last_progress),
            }
        except Exception as exc:
            _LOGGER.warning("后台认图失败：%s", type(exc).__name__)
            receipt = {
                "state": "failed",
                "step": "认图没完成，请稍后再试",
                "result": {"code": "mend_unreadable", "message": "认图没完成，请稍后再试"},
                "progress": dict(last_progress),
            }
        jobs.start_job(app, **args, stepReceipt=receipt)

    threading.Thread(target=run, name=job_id, daemon=True).start()
    return job_id


def _launch_swap_job(app: StudioApplication, pair_ids: Sequence[str], raw_key: str) -> str:
    from studio.desk import jobs

    ids = [str(pid) for pid in pair_ids]
    if len(ids) == 1:
        pair = _read_json_strict(
            _pair_path(app, ids[0]),
            missing_error=(404, "pair_not_found", "找不到这一对修图记录"),
        )
        assert pair is not None
        if pair.get("state") != "ready" and pair.get("state") != "swapped":
            raise ProcessingHistoryError(409, "match_uncertain", "这张还没认准是哪张修的，先点一下候选再换")

    index = _load_index_strict(app)
    revision = int(index.get("revision") or 0)
    execution_id = uuid.uuid4().hex
    job_id = "desk-" + execution_id
    args = dict(kind="desk", inputRevision=revision, key=execution_id, jobId=job_id)
    last_progress: dict[str, Any] = {"done": 0, "total": min(len(ids), SWAP_BATCH_LIMIT), "bytesDone": 0, "bytesTotal": 0}
    jobs.start_job(
        app,
        **args,
        owner={"pid": os.getpid()},
        stepReceipt={"state": "running", "step": "准备换上", "canStop": True, "progress": dict(last_progress)},
    )

    def report_progress(**progress: JsonValue) -> None:
        step = progress.pop("step", "正在换上")
        last_progress.clear()
        last_progress.update(progress)
        jobs.start_job(
            app,
            **args,
            stepReceipt={"state": "running", "step": step, "progress": dict(progress), "canStop": True},
        )

    def run() -> None:
        try:
            data = swap_in(
                app,
                ids,
                key=raw_key,
                _report_progress=report_progress,
                _should_stop=lambda: jobs.is_stopping(app, job_id),
            )
            state = "stopped" if data.get("remaining") and jobs.is_stopping(app, job_id) else "done"
            receipt = {"state": state, "step": "已停下" if state == "stopped" else "已完成", "result": data, "progress": dict(last_progress)}
        except ProcessingHistoryError as exc:
            receipt = {
                "state": "failed",
                "step": exc.message,
                "result": {"code": exc.code, "message": exc.message},
                "progress": dict(last_progress),
            }
        except Exception as exc:
            _LOGGER.warning("后台换上失败：%s", type(exc).__name__)
            receipt = {
                "state": "failed",
                "step": "换上没完成，原来的文件没有动",
                "result": {"code": "mend_unreadable", "message": "换上没完成，原来的文件没有动"},
                "progress": dict(last_progress),
            }
        jobs.start_job(app, **args, stepReceipt=receipt)

    threading.Thread(target=run, name=job_id, daemon=True).start()
    return job_id


def _launch_undo_job(app: StudioApplication, swap_id: str) -> str:
    from studio.desk import jobs

    journal = _read_json_strict(
        _swap_path(app, str(swap_id)),
        missing_error=(404, "pair_not_found", "找不到这次换上的记录"),
    )
    assert journal is not None
    if journal.get("status") not in ("done", "undoing", "undone"):
        raise ProcessingHistoryError(409, "in_use", "这次换上还没完成，先不能撤回")

    index = _load_index_strict(app)
    revision = int(index.get("revision") or 0)
    execution_id = uuid.uuid4().hex
    job_id = "desk-" + execution_id
    args = dict(kind="desk", inputRevision=revision, key=execution_id, jobId=job_id)
    jobs.start_job(
        app,
        **args,
        owner={"pid": os.getpid()},
        stepReceipt={"state": "running", "step": "准备撤回", "canStop": True},
    )

    def run() -> None:
        try:
            data = undo_swap(app, str(swap_id), _should_stop=lambda: jobs.is_stopping(app, job_id))
            receipt = {"state": "done", "step": "已撤回", "result": data}
        except _OperationStopped:
            receipt = {"state": "stopped", "step": "已停下"}
        except ProcessingHistoryError as exc:
            receipt = {"state": "failed", "step": exc.message, "result": {"code": exc.code, "message": exc.message}}
        except Exception as exc:
            _LOGGER.warning("后台撤回失败：%s", type(exc).__name__)
            receipt = {
                "state": "failed",
                "step": "撤回没完成，请再试一次",
                "result": {"code": "mend_unreadable", "message": "撤回没完成，请再试一次"},
            }
        jobs.start_job(app, **args, stepReceipt=receipt)

    threading.Thread(target=run, name=job_id, daemon=True).start()
    return job_id


def _handle_binding(ctx: RequestContext, op: str, value: JsonRecord) -> tuple[int, JsonRecord]:
    try:
        if op == "footage.mend.show":
            data = show_mend(ctx.app, value.get("projectId"))
        elif op == "footage.mend.match":
            job_id = _launch_match_job(ctx.app, value["returnIds"])
            data = {"jobId": job_id}
        elif op == "footage.mend.choose":
            data = choose_pair(ctx.app, value["pairId"], value.get("assetId"))
        elif op == "footage.mend.swap":
            raw_key = value.get("key") or ctx.headers.get("Idempotency-Key")
            job_id = _launch_swap_job(ctx.app, value["pairIds"], raw_key)
            data = {"jobId": job_id}
        elif op == "footage.mend.undo":
            job_id = _launch_undo_job(ctx.app, value["swapId"])
            data = {"jobId": job_id}
        elif op == "footage.show":
            index = _load_index_strict(ctx.app)
            asset = asset_library_index.get_asset(index, value["assetId"])
            if asset is None:
                raise ProcessingHistoryError(404, "asset_not_found", "找不到这份素材")
            data = {"asset": asset, "history": history(ctx.app, value["assetId"])}
        else:
            return 404, {"ok": False, "error": {"code": "route_not_found", "message": "接口不存在"}}
        return 200, {"ok": True, "data": data}
    except ProcessingHistoryError as exc:
        return exc.status, {"ok": False, "error": {"code": exc.code, "message": exc.message}}
    except PermissionError:
        return 403, {"ok": False, "error": {"code": "folder_denied", "message": "没有读写这个文件夹的权限"}}
    except OSError as exc:
        if exc.errno == errno.ENOSPC:
            return 507, {"ok": False, "error": {"code": "no_space", "message": "磁盘空间不够了，先腾出空间再试"}}
        return 503, {"ok": False, "error": {"code": "mend_unreadable", "message": "操作暂时没完成，原来的文件没有动"}}


def footage_bindings():
    """Register footage.mend.* and footage.show operations."""
    text = {"type": "string", "minLength": 1, "maxLength": 256}
    nullable_text = {"type": ["string", "null"]}
    revision = {"type": ["integer", "string"]}
    failure = {"type": "object", "required": ["ok", "error"], "properties": {"ok": {"const": False}}}

    def ok(*names: str) -> JsonRecord:
        return {
            "type": "object",
            "required": ["ok", "data"],
            "properties": {"ok": {"const": True}, "data": {"type": "object", "required": list(names)}},
        }

    error_codes = ("400", "403", "404", "409", "422", "503", "507")
    definitions = [
        (
            "footage.mend.show",
            True,
            False,
            False,
            {"projectId": nullable_text},
            [],
            ("pairs", "todo", "swappedCount", "revision"),
        ),
        (
            "footage.mend.match",
            False,
            True,
            True,
            {"returnIds": {"type": "array", "minItems": 1, "items": text}},
            ["returnIds"],
            ("jobId",),
        ),
        (
            "footage.mend.choose",
            False,
            False,
            False,
            {"pairId": text, "assetId": nullable_text},
            ["pairId"],
            ("pairId", "state"),
        ),
        (
            "footage.mend.swap",
            False,
            True,
            True,
            {"pairIds": {"type": "array", "minItems": 1, "items": text}},
            ["pairIds", "key"],
            ("jobId",),
        ),
        (
            "footage.mend.undo",
            False,
            True,
            True,
            {"swapId": text},
            ["swapId"],
            ("jobId",),
        ),
        (
            "footage.show",
            True,
            False,
            False,
            {"assetId": text},
            ["assetId"],
            ("asset", "history"),
        ),
    ]
    for op, read_only, stoppable, resumable, fields, required, result_fields in definitions:
        spec: dict[str, Any] = {
            "op": op,
            "authorization": "agent",
            "cost": False,
            "stoppable": stoppable,
            "resumable": resumable,
            "parameters": {
                "type": "object",
                "additionalProperties": False,
                "required": required,
                "properties": {**fields, "key": text, "revision": revision},
            },
            "responses": {"200": ok(*result_fields), **{code: failure for code in error_codes}},
        }
        if read_only:
            spec["readOnly"] = True
        yield spec, _handle_binding


__all__ = [
    "ASPECT_RATIO_TOLERANCE",
    "CANDIDATE_DHASH_MAX",
    "IMAGE_DHASH_READY_MAX",
    "MAX_CANDIDATES",
    "ProcessingHistoryError",
    "SWAP_BATCH_LIMIT",
    "SWAP_MAX_CONSECUTIVE_FAILURES",
    "TIME_DIFF_READY_MAX_SEC",
    "VIDEO_DHASH_READY_MAX",
    "VIDEO_DURATION_READY_TOLERANCE",
    "choose_pair",
    "footage_bindings",
    "footage_boot",
    "history",
    "match_returned",
    "record_processing",
    "recover_swaps",
    "show_mend",
    "swap_in",
    "undo_swap",
]

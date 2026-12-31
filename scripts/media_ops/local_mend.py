#!/usr/bin/env python3
"""Local ffmpeg auto-fix for small photo/video issues (F17a).

Guarantees:
- Original media is strictly read-only (never modified, mtime untouched).
- Hash verification reuses ``scripts.media.cached_file_sha256`` via ``fetch_asset._verify_file``.
- Pre-flight ``check_autofix`` reads headers only (no hashing) and shares exact rules/messages with ``autofix``.
- Each file is encoded at most once with filter order: stabilize -> denoise -> brighten -> upscale -> sharpen.
- All outputs go through ``returned_media`` receipts (``from: "local"``) and direct ``processing_history``
  pairs (``state: "ready"``, ``evidence: ["local"]``, ``returned.software: "这台电脑"``).
- At most one job runs machine-wide (non-blocking flock) at ``nice -n 10`` in its own process group.
- Settings corruption fails closed with 503 ``settings_unreadable`` (never silently falls back to defaults).
"""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import BinaryIO
    from PIL.Image import Image as PILImage
    from PIL.PngImagePlugin import PngInfo
    from scripts.json_types import JsonRecord, JsonValue
    from studio.server import StudioApplication
    from studio.routes import RequestContext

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
import math
import os
import re
import select
import shlex
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from atomic_write import write_json_atomic
from intake import asset_library_index, fetch_asset, split_long_video, take_assets
from media import file_sha256, now_iso, path_inside, stable_json_hash
from media_ops import processing_history as ph
from studio.routes import returned_media

_LOGGER = logging.getLogger(__name__)

SETTINGS_RELPATH = Path("settings") / "local-mend.json"
WORK_DIR_NAME = "local-mend"
RUN_LOCK_NAME = ".run.lock"
ACTIVE_RECORD_NAME = "active.json"
KEYS_SUBDIR = "keys"

SUPPORTED_PHOTO_EXTS = frozenset({".jpg", ".jpeg", ".png", ".tif", ".tiff", ".heic"})
SUPPORTED_VIDEO_EXTS = frozenset({".mov", ".mp4"})
SUPPORTED_VIDEO_CODECS = frozenset({"h264", "hevc"})

VIDEO_MAX_LONG_EDGE = 3840
PHOTO_MAX_LONG_EDGE = 12000
SPACE_RESERVE_BYTES = 1024 ** 3  # 1 GB
PHOTO_SPACE_MULTIPLIER = 6
VIDEO_SPACE_MULTIPLIER = 3
MAX_CONSECUTIVE_FAILURES = 3

TOOL_ORDER = ("brighten", "sharpen", "denoise", "stabilize")
TOOL_LABELS = {
    "brighten": "调亮",
    "sharpen": "变清晰",
    "denoise": "去噪点",
    "stabilize": "防抖",
}
DEFAULT_TOOLS: tuple[dict[str, Any], ...] = (
    {"id": "brighten", "on": True, "amount": 62},
    {"id": "sharpen", "on": True, "amount": 50},
    {"id": "denoise", "on": True, "amount": 40},
    {"id": "stabilize", "on": False, "amount": None},
)

DOVI_NOTE = "杜比视界修完会变成普通 HDR"
ALREADY_LARGE_NOTE = "已经够大，只做了锐化"
LIVE_PHOTO_NOTE = "只修了照片"
HDR_GAINMAP_NOTE = "修完没有原来的 HDR 高光"
SPATIAL_AUDIO_NOTE = "空间音频留不住，普通立体声还在"
NEEDS_RELINK_NOTE = "格式不一样，要在剪辑软件里换一下"
UNSUPPORTED_FORMAT_WHY = "这种格式先不在这里修"
UNSUPPORTED_AUDIO_WHY = "这条视频的声音格式先不在这里修"
IMAGE_TOO_LARGE_WHY = "这张照片太大，先不在这里修"
EXIF_FAIL_WHY = "拍摄信息带不过去，先没修"
SPACE_UNREADABLE_WHY = "查不到剩余空间，先没动"
NO_SPACE_WHY = "磁盘空间不够了，先腾出空间再试"
GENERIC_FAIL_WHY = "没修好，原片没有动"
NO_FFMPEG_WHY = "这台电脑还没装 ffmpeg"
NO_VIDSTAB_WHY = "这台电脑的 ffmpeg 没有防抖"
LOCAL_SOFTWARE_NAME = "这台电脑"

_ACTIVE_LOCK = threading.Lock()
_FILTER_CACHE_LOCK = threading.Lock()
_FILTER_CACHE: dict[str, tuple[bool, str | None]] = {}
_ENCODER_PIX_FMTS_CACHE: dict[tuple[str, str], frozenset[str]] = {}
_ABS_PATH_RE = re.compile(r"(?:^|(?<=[\s:'\"=(\[,]))(?:/[^\s:'\",;\)\]]+)+")
_ENGLISH_ERROR_RE = re.compile(
    r"(?:\bErrno\b|\bTraceback\b|\bError\b|\bException\b|\bNo such file\b|\bPermission denied\b|\bfailed\b)",
    re.IGNORECASE,
)

ProgressFn = Callable[..., None]
ShouldStopFn = Callable[[], bool]


class LocalMendError(RuntimeError):
    """Fail-closed domain error carrying HTTP status, stable code, and Chinese message."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = int(status)
        self.code = str(code)
        self.error_code = self.code
        self.message = str(message)


class _MendStopped(Exception):
    """Internal control signal when the user stops the running mend job."""


@dataclass(frozen=True)
class _AssetInspection:
    asset_id: str
    asset: JsonRecord | None
    latest: JsonRecord | None
    ok: bool
    why: str | None
    notes: list[str]
    kind: str | None  # "image" | "video"
    src_path: Path | None
    size_bytes: int
    width: int | None
    height: int | None
    display_width: int | None
    display_height: int | None
    rotation: int
    codec_name: str | None
    codec_tag: str | None
    pix_fmt: str | None
    color_range: str | None
    color_space: str | None
    color_primaries: str | None
    color_transfer: str | None
    duration_sec: float | None
    fps: float | None
    time_base: str | None
    frame_count: int | None
    frame_count_method: str | None
    has_dovi: bool
    has_hdr_gainmap: bool
    known_audio_maps: tuple[str, ...]
    unknown_audio_count: int
    is_live_only: bool
    ext: str
    filename: str
    orig_captured_at: str | None
    upscale: bool
    out_width: int | None
    out_height: int | None
    active_actions: list[str]
    did_text: str


# ---------------------------------------------------------------------------
# Filter capability probing (cached once per ffmpeg binary path)
# ---------------------------------------------------------------------------

def _ffmpeg_bin() -> str | None:
    return shutil.which("ffmpeg")


def _ffprobe_bin() -> str | None:
    return shutil.which("ffprobe")


def _nice_prefix() -> list[str]:
    nice = shutil.which("nice")
    if nice:
        return [nice, "-n", "10"]
    return []


def _query_ffmpeg_filters(ffmpeg_path: str) -> str:
    proc = subprocess.run(
        [ffmpeg_path, "-hide_banner", "-filters"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg -filters exited {proc.returncode}")
    return proc.stdout


def _probe_vidstab_available(ffmpeg_path: str | None) -> tuple[bool, str | None]:
    if not ffmpeg_path:
        return False, NO_FFMPEG_WHY
    with _FILTER_CACHE_LOCK:
        cached = _FILTER_CACHE.get(ffmpeg_path)
    if cached is not None:
        return cached
    try:
        output = _query_ffmpeg_filters(ffmpeg_path)
    except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
        _LOGGER.warning("查询 ffmpeg 防抖滤镜失败：%s", type(exc).__name__)
        result = (False, NO_VIDSTAB_WHY)
    else:
        has_detect = "vidstabdetect" in output
        has_transform = "vidstabtransform" in output
        if has_detect and has_transform:
            result = (True, None)
        else:
            result = (False, NO_VIDSTAB_WHY)
    with _FILTER_CACHE_LOCK:
        _FILTER_CACHE[ffmpeg_path] = result
    return result


def _redact_paths(text: str) -> str:
    return _ABS_PATH_RE.sub("<path>", text)


def _format_log_error(exc: BaseException) -> str:
    parts = [type(exc).__name__]
    if isinstance(exc, OSError) and exc.errno is not None:
        parts.append(errno.errorcode.get(exc.errno, str(exc.errno)))
    detail = _redact_paths(str(exc)).strip()
    if detail:
        parts.append(detail[:200])
    return ": ".join(parts)


def _human_why_from_error(exc: BaseException) -> str:
    if isinstance(exc, LocalMendError):
        if exc.message and not _ABS_PATH_RE.search(exc.message):
            return exc.message
        return GENERIC_FAIL_WHY
    if isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
        return NO_SPACE_WHY
    if isinstance(exc, (returned_media.ReturnedMediaError, ph.ProcessingHistoryError)):
        if getattr(exc, "code", None) == "no_space":
            return NO_SPACE_WHY
        msg = str(getattr(exc, "message", "") or "").strip()
        if msg and not _ABS_PATH_RE.search(msg) and not _ENGLISH_ERROR_RE.search(msg):
            return msg
        return GENERIC_FAIL_WHY
    return GENERIC_FAIL_WHY


def _query_encoder_help(ffmpeg_path: str, encoder: str) -> str:
    proc = subprocess.run(
        [ffmpeg_path, "-hide_banner", "-h", f"encoder={encoder}"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg -h encoder={encoder} exited {proc.returncode}")
    return proc.stdout


def _probe_encoder_pix_fmts(ffmpeg_path: str | None, encoder: str) -> frozenset[str]:
    if not ffmpeg_path:
        return frozenset()
    key = (ffmpeg_path, encoder)
    with _FILTER_CACHE_LOCK:
        cached = _ENCODER_PIX_FMTS_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        output = _query_encoder_help(ffmpeg_path, encoder)
    except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
        _LOGGER.warning("查询编码器像素格式失败 %s：%s", encoder, type(exc).__name__)
        return frozenset()
    fmts: set[str] = set()
    for line in output.splitlines():
        stripped = line.strip()
        if stripped.startswith("Supported pixel formats:"):
            raw = stripped.split(":", 1)[1].strip()
            fmts.update(tok for tok in raw.split() if tok)
            break
    result = frozenset(fmts)
    with _FILTER_CACHE_LOCK:
        _ENCODER_PIX_FMTS_CACHE[key] = result
    return result


def reset_filter_cache() -> None:
    """Clear cached ffmpeg filter and encoder capabilities (intended for tests)."""
    with _FILTER_CACHE_LOCK:
        _FILTER_CACHE.clear()
        _ENCODER_PIX_FMTS_CACHE.clear()


# ---------------------------------------------------------------------------
# Paths, settings, and state persistence
# ---------------------------------------------------------------------------

def _state_dir(app: StudioApplication) -> Path:
    store = getattr(app, "store", None)
    state_dir = getattr(store, "state_dir", None)
    if state_dir is None:
        raise LocalMendError(503, "settings_unreadable", "制作台状态目录不可用")
    return Path(state_dir).expanduser().resolve()


def _media_root(app: StudioApplication) -> Path:
    explicit = getattr(app, "media_root", None)
    if explicit is not None:
        return Path(explicit).expanduser().resolve()
    from runtime_paths import local_media_root
    return local_media_root().expanduser().resolve()


def _index_path(app: StudioApplication) -> Path:
    explicit = getattr(app, "asset_index_path", None)
    if explicit is not None:
        return Path(explicit)
    return _state_dir(app) / "asset-library" / asset_library_index.INDEX_NAME


def _settings_path(app: StudioApplication) -> Path:
    return _state_dir(app) / SETTINGS_RELPATH


def _work_dir(app: StudioApplication) -> Path:
    return _state_dir(app) / WORK_DIR_NAME


def _lock_path(app: StudioApplication) -> Path:
    return _work_dir(app) / RUN_LOCK_NAME


def _active_path(app: StudioApplication) -> Path:
    return _work_dir(app) / ACTIVE_RECORD_NAME


def _key_record_path(app: StudioApplication, key: str) -> Path:
    digest = stable_json_hash(key)[:24]
    return _work_dir(app) / KEYS_SUBDIR / f"key-{digest}.json"


def _default_tools_list() -> list[JsonRecord]:
    return [dict(item) for item in DEFAULT_TOOLS]


def _validate_tool_entry(raw: object) -> JsonRecord:
    if not isinstance(raw, Mapping):
        raise LocalMendError(422, "invalid_parameters", "工具设置格式不对")
    tool_id = raw.get("id")
    if tool_id not in TOOL_ORDER:
        raise LocalMendError(422, "invalid_parameters", "有不认识的修复项目")
    on = raw.get("on")
    if type(on) is not bool:
        raise LocalMendError(422, "invalid_parameters", "开关必须是开或关")
    amount = raw.get("amount")
    if tool_id == "stabilize":
        if amount is not None:
            raise LocalMendError(422, "invalid_parameters", "防抖没有强度选项")
        return {"id": tool_id, "on": on, "amount": None}
    if isinstance(amount, bool) or not isinstance(amount, (int, float)) or not math.isfinite(float(amount)):
        raise LocalMendError(422, "invalid_parameters", "强度必须是 0 到 100 之间的数字")
    numeric = float(amount)
    if numeric < 0 or numeric > 100:
        raise LocalMendError(422, "invalid_parameters", "强度必须在 0 到 100 之间")
    clean_amount: int | float = int(numeric) if numeric.is_integer() else round(numeric, 2)
    return {"id": tool_id, "on": on, "amount": clean_amount}


def _load_saved_tools(app: StudioApplication) -> list[JsonRecord]:
    """Read `<state_dir>/settings/local-mend.json`; fail closed with 503 if unreadable."""
    path = _settings_path(app)
    try:
        st = path.lstat()
    except FileNotFoundError:
        return _default_tools_list()
    except OSError as exc:
        _LOGGER.warning("读取修复设置失败：%s", type(exc).__name__)
        raise LocalMendError(503, "settings_unreadable", "修复设置读不到，先没有覆盖") from exc
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise LocalMendError(503, "settings_unreadable", "修复设置文件异常，先没有覆盖")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return _default_tools_list()
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        _LOGGER.warning("解析修复设置失败：%s", type(exc).__name__)
        raise LocalMendError(503, "settings_unreadable", "修复设置已损坏，先没有覆盖") from exc
    if not isinstance(raw, dict):
        raise LocalMendError(503, "settings_unreadable", "修复设置格式损坏，先没有覆盖")
    entries = raw.get("tools")
    if not isinstance(entries, list):
        raise LocalMendError(503, "settings_unreadable", "修复设置格式损坏，先没有覆盖")
    merged = {item["id"]: dict(item) for item in DEFAULT_TOOLS}
    seen: set[str] = set()
    for entry in entries:
        try:
            validated = _validate_tool_entry(entry)
        except LocalMendError as exc:
            raise LocalMendError(503, "settings_unreadable", "修复设置内容已损坏，先没有覆盖") from exc
        if validated["id"] in seen:
            raise LocalMendError(503, "settings_unreadable", "修复设置里有重复项目，先没有覆盖")
        seen.add(validated["id"])
        merged[validated["id"]] = validated
    return [merged[tid] for tid in TOOL_ORDER]


def _read_json_optional(path: Path) -> JsonRecord | None:
    try:
        st = path.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        _LOGGER.warning("读取状态文件失败 %s：%s", path.name, type(exc).__name__)
        return None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        _LOGGER.warning("解析状态文件失败 %s：%s", path.name, type(exc).__name__)
        return None
    return raw if isinstance(raw, dict) else None


def _save_json(path: Path, payload: Mapping[str, JsonValue]) -> None:
    try:
        write_json_atomic(
            path,
            dict(payload),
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
            raise LocalMendError(507, "no_space", "磁盘空间不够了，先腾出空间再试") from exc
        raise LocalMendError(503, "settings_unreadable", "修复记录没存好，请再试一次") from exc


def _current_running_job(app: StudioApplication) -> JsonRecord | None:
    from studio.desk import jobs

    active = _read_json_optional(_active_path(app))
    if not active:
        return None
    job_id = active.get("jobId")
    if not isinstance(job_id, str) or not job_id:
        return None
    try:
        rec = jobs._read(jobs._path(app, job_id))
    except (jobs.JobError, OSError):
        return None
    if not rec:
        return None
    if rec.get("state") in ("running", "stopping") and jobs._live(rec.get("owner")):
        return {"jobId": job_id}
    return None


def _decorate_tools(saved: list[JsonRecord]) -> list[JsonRecord]:
    ffmpeg_path = _ffmpeg_bin()
    has_ffmpeg = bool(ffmpeg_path)
    vidstab_ok, vidstab_why = _probe_vidstab_available(ffmpeg_path)
    out: list[dict[str, Any]] = []
    for item in saved:
        tid = item["id"]
        if tid == "stabilize":
            available, why = vidstab_ok, vidstab_why
        else:
            available, why = (has_ffmpeg, None if has_ffmpeg else NO_FFMPEG_WHY)
        out.append({
            "id": tid,
            "on": bool(item["on"]),
            "amount": item["amount"],
            "available": available,
            "why": why,
        })
    return out


def list_tools(app: StudioApplication) -> JsonRecord:
    """Return tool settings, availability, and currently running job (if any)."""
    saved = _load_saved_tools(app)
    return {
        "tools": _decorate_tools(saved),
        "running": _current_running_job(app),
    }


def save_tools(app: StudioApplication, tools: Sequence[Mapping[str, JsonValue]]) -> JsonRecord:
    """Validate and atomically persist tool settings."""
    if not isinstance(tools, Sequence) or isinstance(tools, (str, bytes)) or not tools:
        raise LocalMendError(422, "invalid_parameters", "请提供要保存的修复项目")
    # Fail closed BEFORE overwriting if existing settings file is corrupted.
    current = {item["id"]: dict(item) for item in _load_saved_tools(app)}
    seen: set[str] = set()
    for entry in tools:
        validated = _validate_tool_entry(entry)
        tid = validated["id"]
        if tid in seen:
            raise LocalMendError(422, "invalid_parameters", "有重复的修复项目")
        seen.add(tid)
        current[tid] = validated
    ordered = [current[tid] for tid in TOOL_ORDER]
    _save_json(_settings_path(app), {"schema": 1, "tools": ordered})
    return {
        "tools": _decorate_tools(ordered),
        "running": _current_running_job(app),
    }


# ---------------------------------------------------------------------------
# Filter formulas (single source of truth for plan & execution)
# ---------------------------------------------------------------------------

def _effective_tools(saved: list[JsonRecord]) -> JsonRecord:
    return {item["id"]: item for item in saved}


def _tool_is_active(entry: Mapping[str, JsonValue] | None, *, is_video: bool, vidstab_ok: bool) -> bool:
    if not entry or not entry.get("on"):
        return False
    tid = entry.get("id")
    if tid == "stabilize":
        return bool(is_video and vidstab_ok)
    amount = entry.get("amount")
    if amount is None:
        return False
    return float(amount) > 0.0


def _denoise_filter(amount: float, *, is_video: bool) -> str:
    t = max(0.0, min(100.0, float(amount))) / 100.0
    if is_video:
        ls = round(0.5 + 3.5 * t, 2)
        cs = round(0.4 + 2.6 * t, 2)
        lt = round(0.8 + 5.2 * t, 2)
        ct = round(0.6 + 3.9 * t, 2)
        return f"hqdn3d={ls}:{cs}:{lt}:{ct}"
    # Single-frame photos lack temporal neighbors, so spatial coefficients need a stronger range.
    ls = round(1.5 + 15.0 * t, 2)
    cs = round(1.2 + 11.2 * t, 2)
    return f"hqdn3d={ls}:{cs}:0:0"


def _brighten_filter(amount: float) -> str:
    t = max(0.0, min(100.0, float(amount))) / 100.0
    brightness = round(0.14 * t, 4)
    contrast = round(1.0 + 0.18 * t, 4)
    gamma = round(1.0 + 0.25 * t, 4)
    saturation = round(1.0 + 0.12 * t, 4)
    return f"eq=brightness={brightness}:contrast={contrast}:gamma={gamma}:saturation={saturation}"


def _sharpen_filter(amount: float) -> str:
    t = max(0.0, min(100.0, float(amount))) / 100.0
    luma_amt = round(0.2 + 1.4 * t, 3)
    return f"unsharp=5:5:{luma_amt}:5:5:0.0"


def _escape_filter_path(path: Path) -> str:
    text = str(path)
    for ch in ("\\", ":", "'", ",", ";", "[", "]"):
        text = text.replace(ch, f"\\{ch}")
    return text


def _compute_output_dimensions(
    disp_w: int,
    disp_h: int,
    *,
    is_video: bool,
    want_sharpen: bool,
) -> tuple[int, int, bool, bool]:
    """Return ``(out_w, out_h, did_upscale, already_large)``."""
    max_long = VIDEO_MAX_LONG_EDGE if is_video else PHOTO_MAX_LONG_EDGE
    long_edge = max(disp_w, disp_h)
    if not want_sharpen:
        return disp_w, disp_h, False, False
    if long_edge >= max_long:
        return disp_w, disp_h, False, True
    factor = min(2.0, max_long / float(long_edge))
    out_w = max(2, int(round(disp_w * factor)))
    out_h = max(2, int(round(disp_h * factor)))
    if is_video:
        out_w = max(2, (out_w // 2) * 2)
        out_h = max(2, (out_h // 2) * 2)
    if out_w <= disp_w and out_h <= disp_h:
        return disp_w, disp_h, False, True
    return out_w, out_h, True, False


def _is_full_range(pix_fmt: str | None, color_range: str | None) -> bool:
    if color_range and color_range.lower() in ("pc", "jpeg", "full"):
        return True
    if pix_fmt and pix_fmt.lower().startswith("yuvj"):
        return True
    return False


def _build_filter_chain(
    tools_map: Mapping[str, Mapping[str, JsonValue]],
    *,
    is_video: bool,
    out_w: int,
    out_h: int,
    upscale: bool,
    vidstab_trf: Path | None,
    full_range: bool = False,
) -> list[str]:
    """Build single-pass filter chain in exact order: stabilize -> denoise -> brighten -> upscale -> sharpen."""
    filters: list[str] = []
    if is_video and vidstab_trf is not None:
        escaped = _escape_filter_path(vidstab_trf)
        filters.append(f"vidstabtransform=input='{escaped}':smoothing=15:zoom=0:optzoom=1:interpol=bicubic")
    denoise = tools_map.get("denoise")
    if _tool_is_active(denoise, is_video=is_video, vidstab_ok=False):
        filters.append(_denoise_filter(float(denoise["amount"]), is_video=is_video))
    brighten = tools_map.get("brighten")
    if _tool_is_active(brighten, is_video=is_video, vidstab_ok=False):
        filters.append(_brighten_filter(float(brighten["amount"])))
    if upscale:
        if is_video and full_range:
            filters.append(f"scale={out_w}:{out_h}:flags=lanczos:in_range=full:out_range=full")
        else:
            filters.append(f"scale={out_w}:{out_h}:flags=lanczos")
    sharpen = tools_map.get("sharpen")
    if _tool_is_active(sharpen, is_video=is_video, vidstab_ok=False):
        filters.append(_sharpen_filter(float(sharpen["amount"])))
    return filters


# ---------------------------------------------------------------------------
# Source lookup & header-only / verified inspection (shared by check & run)
# ---------------------------------------------------------------------------

def _load_index_strict(app: StudioApplication) -> JsonRecord:
    try:
        return asset_library_index.load_index(_index_path(app))
    except FileNotFoundError:
        return asset_library_index.empty_index()
    except (asset_library_index.AssetIndexError, OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
        raise LocalMendError(503, "asset_unreadable", "素材索引读不到，先没动") from exc


def _stat_file_no_hash(
    root: Path,
    rel_posix: str,
    *,
    expected_size: int | None,
) -> tuple[Path | None, int | None, bool]:
    """Locate a regular non-symlink file inside ``root`` without reading its contents."""
    cand = root
    st: os.stat_result | None = None
    for part in PurePosixPath(rel_posix).parts:
        if part in ("", ".", ".."):
            return None, None, False
        cand = cand / part
        try:
            st = cand.lstat()
        except FileNotFoundError:
            return None, None, False
        except OSError as exc:
            return None, None, take_assets._is_disconnect(exc)
        if stat.S_ISLNK(st.st_mode):
            return None, None, False
    if st is None or not stat.S_ISREG(st.st_mode):
        return None, None, False
    try:
        root_resolved = root.resolve(strict=True)
        resolved = cand.resolve(strict=True)
    except OSError as exc:
        return None, None, take_assets._is_disconnect(exc)
    if not path_inside(resolved, root_resolved):
        return None, None, False
    actual_size = int(st.st_size)
    if expected_size is not None and actual_size != expected_size:
        return None, None, False
    return resolved, actual_size, False


def _locate_original(
    app: StudioApplication,
    asset: JsonRecord,
    latest: JsonRecord,
    index: JsonRecord,
    *,
    verify_hash: bool,
) -> tuple[Path | None, int, str | None, str | None]:
    """Locate original following fetch_asset order (mac -> work -> external disk).

    Returns ``(path_or_none, size_bytes, error_code_or_none, error_why_or_none)``.
    When ``verify_hash`` is True, delegates to ``fetch_asset._verify_file`` which uses
    ``scripts.media.cached_file_sha256``.
    """
    local_root = fetch_asset._resolve_local_root(app)
    loc_info_map, locations_unreadable = fetch_asset._load_location_labels(app)
    originals, _ = fetch_asset._collect_locations(asset, latest, index)
    expected_sha = str(latest.get("sha256") or "")
    expected_size = latest.get("size") if type(latest.get("size")) is int and latest["size"] >= 0 else None
    asset_id = str(asset.get("asset_id") or asset.get("assetId") or "")

    offline_labels: list[str] = []
    for loc in originals:
        loc_id = loc["locationId"]
        if loc_id == "local":
            continue
        info = loc_info_map.get(loc_id)
        label = str((info or {}).get("label") or loc_id)
        if info is not None and (info.get("volumeChanged") is True or info.get("online") is False):
            if label not in offline_labels:
                offline_labels.append(label)
            continue
        root, state = take_assets._resolve_location_root(app, loc_id, local_root)
        if state != "online" or root is None:
            if label not in offline_labels:
                offline_labels.append(label)

    def _try(root: Path, rel_posix: str) -> tuple[Path | None, int | None, bool, bool]:
        """Return ``(path, size, disconnected, hash_mismatch)``."""
        if verify_hash:
            found, _sha, actual_size, disconnected = fetch_asset._verify_file(
                root, rel_posix, expected_size=expected_size, expected_sha=expected_sha or None,
            )
            if found is not None and actual_size is not None:
                return found, actual_size, False, False
            if disconnected:
                return None, None, True, False
            # Distinguish missing vs fingerprint mismatch for better error reporting.
            exists_path, _, _ = _stat_file_no_hash(root, rel_posix, expected_size=None)
            return None, None, False, exists_path is not None
        found, actual_size, disconnected = _stat_file_no_hash(root, rel_posix, expected_size=expected_size)
        return found, actual_size, disconnected, False

    saw_offline_disk = False
    saw_corrupt = False

    # 1. Computer archive (local)
    for loc in originals:
        if loc["locationId"] != "local":
            continue
        try:
            rel_posix = asset_library_index.validate_relative_path(loc.get("path"), "location")
        except asset_library_index.AssetIndexError:
            saw_corrupt = True
            continue
        root, state = take_assets._resolve_location_root(app, "local", local_root)
        if state != "online" or root is None:
            continue
        found, actual_size, disconnected, mismatch = _try(root, rel_posix)
        if disconnected:
            continue
        if mismatch:
            saw_corrupt = True
            continue
        if found is not None and actual_size is not None:
            return found, actual_size, None, None

    # 2. Connected project work copies
    rel_hints = [str(loc["path"]) for loc in originals if isinstance(loc.get("path"), str)]
    if isinstance(asset.get("source_relative_path"), str) and asset["source_relative_path"] not in rel_hints:
        rel_hints.append(asset["source_relative_path"])
    work_rels = fetch_asset._work_relative_candidates(asset_id, rel_hints)
    work_dirs, works_unreadable = fetch_asset._work_workspaces(app, asset, latest)
    for ws_root in work_dirs:
        for rel_posix in work_rels:
            found, actual_size, _disc, mismatch = _try(ws_root, rel_posix)
            if mismatch:
                saw_corrupt = True
                continue
            if found is not None and actual_size is not None:
                return found, actual_size, None, None

    # 3. Online external disks
    for loc in originals:
        loc_id = loc["locationId"]
        if loc_id == "local":
            continue
        info = loc_info_map.get(loc_id)
        label = str((info or {}).get("label") or loc_id)
        if info is not None and (info.get("volumeChanged") is True or info.get("online") is False):
            saw_offline_disk = True
            continue
        root, state = take_assets._resolve_location_root(app, loc_id, local_root)
        if state != "online" or root is None:
            saw_offline_disk = True
            if label not in offline_labels:
                offline_labels.append(label)
            continue
        try:
            rel_posix = asset_library_index.validate_relative_path(loc.get("path"), "location")
        except asset_library_index.AssetIndexError:
            saw_corrupt = True
            continue
        found, actual_size, disconnected, mismatch = _try(root, rel_posix)
        if disconnected:
            saw_offline_disk = True
            if label not in offline_labels:
                offline_labels.append(label)
            continue
        if mismatch:
            saw_corrupt = True
            continue
        if found is not None and actual_size is not None:
            return found, actual_size, None, None

    if locations_unreadable:
        return None, 0, "asset_unreadable", "外接盘登记读不到，没法确认在哪块盘上"
    if saw_offline_disk or offline_labels:
        label = offline_labels[0] if offline_labels else "外接盘"
        return None, 0, "drive_offline", f"在「{label}」上，插上再修"
    if works_unreadable:
        return None, 0, "asset_unreadable", "作品清单读不到，没法确认作品里有没有"
    if saw_corrupt:
        return None, 0, "hash_mismatch", "原片指纹和登记的对不上，先没修"
    return None, 0, "asset_not_found", "找不到这份原片"


def _register_heif() -> bool:
    try:
        from pillow_heif import register_heif_opener
    except ImportError:
        return False
    register_heif_opener()
    return True


def _parse_fps(raw: object) -> float | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if "/" in text:
        num_s, den_s = text.split("/", 1)
        try:
            num, den = float(num_s), float(den_s)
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


def _parse_float(raw: object) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    return val if math.isfinite(val) else None


def _parse_int(raw: object) -> int | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _run_ffprobe_json(
    cmd: list[str],
    *,
    timeout: float | None,
    should_stop: ShouldStopFn | None = None,
) -> JsonRecord:
    if timeout is not None and should_stop is None:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        if proc.returncode != 0:
            raise ValueError(f"ffprobe failed ({proc.returncode}): {_redact_paths(proc.stderr.strip())[:200]}")
        payload = json.loads(proc.stdout)
        if not isinstance(payload, dict):
            raise ValueError("ffprobe output is not a JSON object")
        return payload

    deadline = (time.monotonic() + timeout) if timeout is not None else None
    out_chunks: list[bytes] = []
    with tempfile.TemporaryFile() as err_file:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=err_file,
            start_new_session=True,
        )
        assert proc.stdout is not None
        try:
            fd = proc.stdout.fileno()
            os.set_blocking(fd, False)
            while True:
                if should_stop is not None and should_stop():
                    _kill_process_group(proc)
                    raise _MendStopped()
                if deadline is not None and time.monotonic() >= deadline:
                    _kill_process_group(proc)
                    raise subprocess.TimeoutExpired(cmd, timeout or 0)
                ready, _, _ = select.select([fd], [], [], 0.1)
                if ready:
                    chunk = os.read(fd, 65536)
                    if not chunk:
                        break
                    out_chunks.append(chunk)
                elif proc.poll() is not None:
                    break
            rc = proc.wait(timeout=10.0)
        except _MendStopped:
            raise
        except Exception:
            _kill_process_group(proc)
            raise
        finally:
            try:
                proc.stdout.close()
            except OSError as exc:
                _LOGGER.warning("关闭 ffprobe stdout 失败：%s", type(exc).__name__)
        if rc != 0:
            err_tail = _read_temp_stderr_tail(err_file)
            raise ValueError(f"ffprobe failed ({rc}): {_redact_paths(err_tail)[:200]}")
    payload = json.loads(b"".join(out_chunks).decode("utf-8", errors="replace"))
    if not isinstance(payload, dict):
        raise ValueError("ffprobe output is not a JSON object")
    return payload


def _read_temp_stderr_tail(err_file: BinaryIO, max_bytes: int = 800, max_chars: int = 300) -> str:
    try:
        err_file.seek(0, os.SEEK_END)
        size = err_file.tell()
        err_file.seek(max(0, size - max_bytes))
        return err_file.read().decode("utf-8", errors="replace")[-max_chars:].strip()
    except OSError as exc:
        _LOGGER.warning("读取 ffmpeg 错误输出失败：%s", type(exc).__name__)
        return ""


def _has_header_nb_frames(payload: Mapping[str, JsonValue]) -> bool:
    for s in payload.get("streams") or []:
        if not isinstance(s, Mapping) or s.get("codec_type") != "video":
            continue
        disp = s.get("disposition") or {}
        if disp.get("attached_pic"):
            continue
        nb = _parse_int(s.get("nb_frames"))
        return nb is not None and nb > 0
    return False


def _probe_video_header(
    path: Path,
    *,
    count_packets: bool = False,
    force_count_packets: bool = False,
    should_stop: ShouldStopFn | None = None,
) -> JsonRecord:
    """Run ffprobe to inspect video header; count packets only when header lacks nb_frames."""
    ffprobe = _ffprobe_bin()
    if not ffprobe:
        raise LocalMendError(503, "ffprobe_missing", "这台电脑还没装 ffprobe")
    if force_count_packets:
        cmd = [ffprobe, "-v", "error", "-count_packets", "-show_format", "-show_streams", "-of", "json", str(path)]
        return _run_ffprobe_json(cmd, timeout=None, should_stop=should_stop)
    header_cmd = [ffprobe, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)]
    header_payload = _run_ffprobe_json(header_cmd, timeout=30, should_stop=should_stop)
    if not count_packets or _has_header_nb_frames(header_payload):
        return header_payload
    count_cmd = [ffprobe, "-v", "error", "-count_packets", "-show_format", "-show_streams", "-of", "json", str(path)]
    return _run_ffprobe_json(count_cmd, timeout=None, should_stop=should_stop)


def _extract_video_info(payload: Mapping[str, JsonValue], *, prefer_packets: bool = False) -> JsonRecord:
    streams = payload.get("streams") or []
    fmt = payload.get("format") or {}
    vstream: Mapping[str, Any] | None = None
    known_audio_maps: list[str] = []
    unknown_audio_count = 0
    audio_pos = 0
    for s in streams:
        if not isinstance(s, Mapping):
            continue
        if s.get("codec_type") == "video" and vstream is None:
            # Skip embedded cover art streams if another real video stream exists.
            disp = s.get("disposition") or {}
            if disp.get("attached_pic"):
                continue
            vstream = s
        elif s.get("codec_type") == "audio":
            audio_codec = str(s.get("codec_name") or "").strip().lower()
            if audio_codec and audio_codec not in ("unknown", "none"):
                stream_idx = _parse_int(s.get("index"))
                if stream_idx is not None and stream_idx >= 0:
                    known_audio_maps.append(f"0:{stream_idx}")
                else:
                    known_audio_maps.append(f"0:a:{audio_pos}")
            else:
                unknown_audio_count += 1
            audio_pos += 1
    if vstream is None:
        raise ValueError("没有找到视频画面")
    width = _parse_int(vstream.get("width"))
    height = _parse_int(vstream.get("height"))
    if not width or not height or width <= 0 or height <= 0:
        raise ValueError("读不到视频尺寸")
    rotation = split_long_video._extract_rotation(vstream)
    if rotation in (90, 270):
        disp_w, disp_h = height, width
    else:
        disp_w, disp_h = width, height
    codec_name = str(vstream.get("codec_name") or "").lower() or None
    codec_tag = str(vstream.get("codec_tag_string") or "").strip() or None
    pix_fmt = str(vstream.get("pix_fmt") or "").strip() or None
    color_range = str(vstream.get("color_range") or "").strip() or None
    color_space = str(vstream.get("color_space") or "").strip() or None
    color_primaries = str(vstream.get("color_primaries") or "").strip() or None
    color_transfer = str(vstream.get("color_transfer") or "").strip() or None
    duration_sec = _parse_float(vstream.get("duration"))
    if duration_sec is None:
        duration_sec = _parse_float(fmt.get("duration"))
    fps = _parse_fps(vstream.get("avg_frame_rate")) or _parse_fps(vstream.get("r_frame_rate"))
    time_base = str(vstream.get("time_base") or "").strip() or None
    nb_frames = _parse_int(vstream.get("nb_frames"))
    if nb_frames is not None and nb_frames <= 0:
        nb_frames = None
    nb_packets = _parse_int(vstream.get("nb_read_packets"))
    if nb_packets is not None and nb_packets <= 0:
        nb_packets = None
    if prefer_packets:
        frame_count = nb_packets
        frame_count_method = "count_packets" if nb_packets is not None else None
    elif nb_frames is not None:
        frame_count = nb_frames
        frame_count_method = "nb_frames"
    elif nb_packets is not None:
        frame_count = nb_packets
        frame_count_method = "count_packets"
    else:
        frame_count = None
        frame_count_method = None
    has_dovi = split_long_video._extract_dovi(vstream)
    tags = vstream.get("tags") or {}
    fmt_tags = fmt.get("tags") or {}
    captured_at = None
    for src_tags in (fmt_tags, tags):
        if isinstance(src_tags, Mapping):
            for key in ("com.apple.quicktime.creationdate", "creation_time"):
                val = src_tags.get(key)
                if isinstance(val, str) and val.strip():
                    captured_at = val.strip()
                    break
        if captured_at:
            break
    return {
        "width": width,
        "height": height,
        "display_width": disp_w,
        "display_height": disp_h,
        "rotation": rotation,
        "codec_name": codec_name,
        "codec_tag": codec_tag,
        "pix_fmt": pix_fmt,
        "color_range": color_range,
        "color_space": color_space,
        "color_primaries": color_primaries,
        "color_transfer": color_transfer,
        "duration_sec": duration_sec,
        "fps": fps,
        "time_base": time_base,
        "frame_count": frame_count,
        "frame_count_method": frame_count_method,
        "has_dovi": has_dovi,
        "audio_count": len(known_audio_maps) + unknown_audio_count,
        "known_audio_maps": tuple(known_audio_maps),
        "unknown_audio_count": unknown_audio_count,
        "captured_at": captured_at,
    }


def _has_heic_hdr_gainmap(img: PILImage) -> bool:
    info = getattr(img, "info", None)
    if not isinstance(info, Mapping):
        return False
    aux = info.get("aux")
    if isinstance(aux, Mapping):
        return any("hdrgainmap" in str(k).lower() for k in aux.keys())
    if isinstance(aux, (list, tuple, set)):
        return any("hdrgainmap" in str(item).lower() for item in aux)
    return False


def _probe_image_header(path: Path) -> JsonRecord:
    """Read image header (dimensions, orientation, capture time, HDR gainmap) without decoding pixels."""
    from PIL import Image, UnidentifiedImageError

    ext = path.suffix.lower()
    has_hdr_gainmap = False
    if ext == ".heic" and not _register_heif():
        raise LocalMendError(503, "heif_missing", "这台电脑读不了 HEIC 照片")
    try:
        with Image.open(path) as img:
            width, height = img.size
            exif = img.getexif()
            orientation = _parse_int(exif.get(274)) or 1
            captured_at = None
            raw_dt = exif.get(36867) or exif.get(306)
            if isinstance(raw_dt, str) and raw_dt.strip():
                captured_at = raw_dt.strip()
            if ext == ".heic":
                has_hdr_gainmap = _has_heic_hdr_gainmap(img)
    except Image.DecompressionBombError as exc:
        raise LocalMendError(422, "image_too_large", IMAGE_TOO_LARGE_WHY) from exc
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as exc:
        raise ValueError(f"无法读取照片头：{type(exc).__name__}") from exc
    if width <= 0 or height <= 0:
        raise ValueError("照片尺寸不对")
    if orientation in (5, 6, 7, 8):
        disp_w, disp_h = height, width
    else:
        disp_w, disp_h = width, height
    return {
        "width": width,
        "height": height,
        "display_width": disp_w,
        "display_height": disp_h,
        "rotation": orientation,
        "captured_at": captured_at,
        "has_hdr_gainmap": has_hdr_gainmap,
    }


def _empty_failed_inspection(asset_id: str, why: str, asset: JsonRecord | None = None, latest: JsonRecord | None = None) -> _AssetInspection:
    return _AssetInspection(
        asset_id=asset_id,
        asset=asset,
        latest=latest,
        ok=False,
        why=why,
        notes=[],
        kind=None,
        src_path=None,
        size_bytes=0,
        width=None,
        height=None,
        display_width=None,
        display_height=None,
        rotation=0,
        codec_name=None,
        codec_tag=None,
        pix_fmt=None,
        color_range=None,
        color_space=None,
        color_primaries=None,
        color_transfer=None,
        duration_sec=None,
        fps=None,
        time_base=None,
        frame_count=None,
        frame_count_method=None,
        has_dovi=False,
        has_hdr_gainmap=False,
        known_audio_maps=(),
        unknown_audio_count=0,
        is_live_only=False,
        ext="",
        filename="",
        orig_captured_at=None,
        upscale=False,
        out_width=None,
        out_height=None,
        active_actions=[],
        did_text="",
    )


def _inspect_asset_plan(
    app: StudioApplication,
    asset_id: str,
    index: JsonRecord,
    tools_map: Mapping[str, Mapping[str, JsonValue]],
    *,
    verify_hash: bool,
    count_packets: bool,
    vidstab_ok: bool,
    should_stop: ShouldStopFn | None = None,
) -> _AssetInspection:
    asset = asset_library_index.get_asset(index, asset_id)
    if asset is None:
        return _empty_failed_inspection(asset_id, "找不到这份素材")
    versions = asset.get("versions") or []
    latest = versions[-1] if versions and isinstance(versions[-1], dict) else {}
    src_path, size_bytes, err_code, err_why = _locate_original(
        app, asset, latest, index, verify_hash=verify_hash,
    )
    if src_path is None:
        return _empty_failed_inspection(asset_id, err_why or "找不到这份原片", asset=asset, latest=latest)

    ext = src_path.suffix.lower()
    if ext in SUPPORTED_PHOTO_EXTS:
        kind = "image"
    elif ext in SUPPORTED_VIDEO_EXTS:
        kind = "video"
    else:
        return _empty_failed_inspection(asset_id, UNSUPPORTED_FORMAT_WHY, asset=asset, latest=latest)

    is_video = kind == "video"
    notes: list[str] = []
    is_live_only = (not is_video) and ph._is_live_photo_asset(asset, index)
    if is_live_only:
        notes.append(LIVE_PHOTO_NOTE)

    active_actions: list[str] = []
    for tid in TOOL_ORDER:
        if _tool_is_active(tools_map.get(tid), is_video=is_video, vidstab_ok=vidstab_ok):
            active_actions.append(tid)
    if not active_actions:
        if (not is_video) and tools_map.get("stabilize", {}).get("on"):
            return _empty_failed_inspection(asset_id, "防抖只对视频有效，照片没有要修的项目", asset=asset, latest=latest)
        return _empty_failed_inspection(asset_id, "还没有打开任何能做的修复项目", asset=asset, latest=latest)

    want_sharpen = "sharpen" in active_actions
    did_text = "、".join(TOOL_LABELS[tid] for tid in active_actions)

    if is_video:
        try:
            payload = _probe_video_header(src_path, count_packets=count_packets, should_stop=should_stop)
            info = _extract_video_info(payload)
        except _MendStopped:
            raise
        except LocalMendError as exc:
            return _empty_failed_inspection(asset_id, exc.message, asset=asset, latest=latest)
        except (OSError, subprocess.SubprocessError, ValueError, json.JSONDecodeError) as exc:
            _LOGGER.warning("读取视频头失败 %s：%s", asset_id, _format_log_error(exc))
            return _empty_failed_inspection(asset_id, "这条视频读不开，先没修", asset=asset, latest=latest)
        if info["codec_name"] not in SUPPORTED_VIDEO_CODECS:
            return _empty_failed_inspection(asset_id, UNSUPPORTED_FORMAT_WHY, asset=asset, latest=latest)
        unknown_audio_count = int(info.get("unknown_audio_count") or 0)
        known_audio_maps = tuple(info.get("known_audio_maps") or ())
        if unknown_audio_count > 0 and not known_audio_maps:
            return _empty_failed_inspection(asset_id, UNSUPPORTED_AUDIO_WHY, asset=asset, latest=latest)
        if unknown_audio_count > 0 and known_audio_maps:
            notes.append(SPATIAL_AUDIO_NOTE)
        if info["has_dovi"]:
            notes.append(DOVI_NOTE)
        out_w, out_h, upscale, already_large = _compute_output_dimensions(
            info["display_width"], info["display_height"], is_video=True, want_sharpen=want_sharpen,
        )
        if already_large:
            notes.append(ALREADY_LARGE_NOTE)
        return _AssetInspection(
            asset_id=asset_id,
            asset=asset,
            latest=latest,
            ok=True,
            why=None,
            notes=notes,
            kind="video",
            src_path=src_path,
            size_bytes=size_bytes,
            width=info["width"],
            height=info["height"],
            display_width=info["display_width"],
            display_height=info["display_height"],
            rotation=info["rotation"],
            codec_name=info["codec_name"],
            codec_tag=info["codec_tag"],
            pix_fmt=info["pix_fmt"],
            color_range=info["color_range"],
            color_space=info["color_space"],
            color_primaries=info["color_primaries"],
            color_transfer=info["color_transfer"],
            duration_sec=info["duration_sec"],
            fps=info["fps"],
            time_base=info.get("time_base"),
            frame_count=info["frame_count"],
            frame_count_method=info.get("frame_count_method"),
            has_dovi=bool(info["has_dovi"]),
            has_hdr_gainmap=False,
            known_audio_maps=known_audio_maps,
            unknown_audio_count=unknown_audio_count,
            is_live_only=False,
            ext=ext,
            filename=src_path.name,
            orig_captured_at=info["captured_at"],
            upscale=upscale,
            out_width=out_w,
            out_height=out_h,
            active_actions=active_actions,
            did_text=did_text,
        )

    try:
        img_info = _probe_image_header(src_path)
    except LocalMendError as exc:
        return _empty_failed_inspection(asset_id, exc.message, asset=asset, latest=latest)
    except ValueError as exc:
        _LOGGER.warning("读取照片头失败 %s：%s", asset_id, _format_log_error(exc))
        return _empty_failed_inspection(asset_id, "这张照片读不开，先没修", asset=asset, latest=latest)
    has_hdr_gainmap = bool(img_info.get("has_hdr_gainmap"))
    if has_hdr_gainmap:
        notes.append(HDR_GAINMAP_NOTE)
    out_w, out_h, upscale, already_large = _compute_output_dimensions(
        img_info["display_width"], img_info["display_height"], is_video=False, want_sharpen=want_sharpen,
    )
    if already_large:
        notes.append(ALREADY_LARGE_NOTE)
    return _AssetInspection(
        asset_id=asset_id,
        asset=asset,
        latest=latest,
        ok=True,
        why=None,
        notes=notes,
        kind="image",
        src_path=src_path,
        size_bytes=size_bytes,
        width=img_info["width"],
        height=img_info["height"],
        display_width=img_info["display_width"],
        display_height=img_info["display_height"],
        rotation=img_info["rotation"],
        codec_name=None,
        codec_tag=None,
        pix_fmt=None,
        color_range=None,
        color_space=None,
        color_primaries=None,
        color_transfer=None,
        duration_sec=None,
        fps=None,
        time_base=None,
        frame_count=None,
        frame_count_method=None,
        has_dovi=False,
        has_hdr_gainmap=has_hdr_gainmap,
        known_audio_maps=(),
        unknown_audio_count=0,
        is_live_only=is_live_only,
        ext=ext,
        filename=src_path.name,
        orig_captured_at=img_info["captured_at"],
        upscale=upscale,
        out_width=out_w,
        out_height=out_h,
        active_actions=active_actions,
        did_text=did_text,
    )


def _validate_asset_ids(raw: object) -> list[str]:
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)) or not raw:
        raise LocalMendError(400, "invalid_parameters", "请先选择要修的素材")
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            raise LocalMendError(400, "invalid_parameters", "素材编号无效")
        aid = item.strip()
        if aid not in seen:
            seen.add(aid)
            out.append(aid)
    return out


def _space_target_dir(app: StudioApplication) -> Path:
    candidate = _media_root(app) / returned_media.REPAIRED_DIR
    while not candidate.exists():
        parent = candidate.parent
        if parent == candidate:
            break
        candidate = parent
    return candidate


def _free_bytes(app: StudioApplication) -> int:
    try:
        return int(shutil.disk_usage(_space_target_dir(app)).free)
    except OSError as exc:
        _LOGGER.warning("查询可用空间失败：%s", type(exc).__name__)
        raise LocalMendError(503, "space_unreadable", SPACE_UNREADABLE_WHY) from exc


def _required_bytes_for_plans(plans: Sequence[_AssetInspection]) -> int:
    total = 0
    ok_count = 0
    for plan in plans:
        if not plan.ok:
            continue
        ok_count += 1
        mult = VIDEO_SPACE_MULTIPLIER if plan.kind == "video" else PHOTO_SPACE_MULTIPLIER
        total += max(0, int(plan.size_bytes)) * mult
    if ok_count == 0:
        return 0
    return total + SPACE_RESERVE_BYTES


def check_autofix(app: StudioApplication, asset_ids: Sequence[str]) -> JsonRecord:
    """Header-only preflight check matching the exact rules and wording of ``autofix``."""
    ids = _validate_asset_ids(asset_ids)
    saved = _load_saved_tools(app)
    tools_map = _effective_tools(saved)
    ffmpeg_path = _ffmpeg_bin()
    vidstab_ok, _ = _probe_vidstab_available(ffmpeg_path)
    index = _load_index_strict(app)
    plans = [
        _inspect_asset_plan(
            app, aid, index, tools_map,
            verify_hash=False, count_packets=False, vidstab_ok=vidstab_ok,
        )
        for aid in ids
    ]
    items = [
        {
            "assetId": plan.asset_id,
            "ok": plan.ok,
            "why": plan.why,
            "notes": list(plan.notes),
        }
        for plan in plans
    ]
    return {
        "items": items,
        "needBytes": _required_bytes_for_plans(plans),
        "freeBytes": _free_bytes(app),
    }


# ---------------------------------------------------------------------------
# Subprocess helpers with process-group cancellation
# ---------------------------------------------------------------------------

def _proc_started_at(pid: int) -> str | None:
    from studio.desk import jobs

    try:
        return jobs._started(pid)
    except jobs.JobError as exc:
        _LOGGER.warning("查询进程启动时间失败 pid=%s：%s", pid, type(exc).__name__)
        return None


def _proc_cmdline_argv(pid: int) -> list[str] | None:
    proc_cmdline = Path(f"/proc/{pid}/cmdline")
    try:
        if proc_cmdline.exists():
            raw = proc_cmdline.read_bytes()
            if not raw:
                return None
            parts = [chunk.decode("utf-8", errors="replace") for chunk in raw.split(b"\x00") if chunk]
            return parts or None
    except OSError:
        pass
    try:
        proc = subprocess.run(
            ["/bin/ps", "-p", str(pid), "-o", "args="],
            check=False,
            timeout=3,
            capture_output=True,
            text=True,
            env={"LC_ALL": "C"},
        )
    except (FileNotFoundError, ProcessLookupError):
        return None
    except (OSError, subprocess.SubprocessError) as exc:
        _LOGGER.warning("查询进程命令行失败 pid=%s：%s", pid, type(exc).__name__)
        return None
    text = proc.stdout.strip()
    if not text:
        return None
    try:
        return shlex.split(text)
    except ValueError:
        return text.split()


def _proc_is_zombie(pid: int) -> bool:
    stat_path = Path(f"/proc/{pid}/stat")
    try:
        if stat_path.exists():
            content = stat_path.read_text(encoding="utf-8", errors="replace")
            rparen = content.rfind(")")
            if rparen != -1:
                fields = content[rparen + 2:].split()
                return bool(fields and fields[0] == "Z")
            return False
    except OSError:
        pass
    try:
        proc = subprocess.run(
            ["/bin/ps", "-p", str(pid), "-o", "stat="],
            check=False,
            timeout=3,
            capture_output=True,
            text=True,
            env={"LC_ALL": "C"},
        )
    except (OSError, subprocess.SubprocessError):
        return False
    st = proc.stdout.strip()
    return bool(st and st[0] == "Z")


def _cmdline_matches_ffmpeg(argv: Sequence[str] | None, expected_exe: str, match_tokens: Sequence[str]) -> bool:
    if not argv or not expected_exe:
        return False
    idx = 0
    if os.path.basename(argv[idx]) == "nice":
        idx += 1
        while idx < len(argv):
            tok = argv[idx]
            if tok == "-n" and idx + 1 < len(argv):
                idx += 2
            elif tok.startswith("-n") and len(tok) > 2:
                idx += 1
            elif tok.startswith("-") and tok[1:].isdigit():
                idx += 1
            elif tok == "--":
                idx += 1
                break
            else:
                break
    if idx >= len(argv):
        return False
    if os.path.basename(argv[idx]) != expected_exe:
        return False
    joined = " ".join(argv)
    for token in match_tokens:
        if token and token not in joined:
            return False
    return True


def _build_ffmpeg_identity(pid: int, ffmpeg_bin: str, match_tokens: Sequence[str]) -> JsonRecord:
    return {
        "pid": int(pid),
        "pgid": int(pid),
        "startedAt": _proc_started_at(pid),
        "exe": os.path.basename(ffmpeg_bin) or "ffmpeg",
        "matchTokens": [str(t) for t in match_tokens if t],
    }


def _kill_verified_ffmpeg_group(record: Mapping[str, JsonValue]) -> bool:
    pid = record.get("pid")
    pgid_expected = record.get("pgid")
    started_expected = record.get("startedAt")
    exe_expected = record.get("exe")
    match_tokens = record.get("matchTokens")
    if (
        type(pid) is not int
        or pid <= 1
        or pid == os.getpid()
        or not isinstance(started_expected, str)
        or not started_expected.strip()
        or not isinstance(exe_expected, str)
        or not exe_expected.strip()
    ):
        _LOGGER.warning("跳过停止残留进程：active 记录身份字段不全")
        return False
    if not isinstance(match_tokens, list) or not match_tokens or not all(isinstance(t, str) and t for t in match_tokens):
        _LOGGER.warning("跳过停止残留进程 pid=%s：缺少命令行标识", pid)
        return False
    if type(pgid_expected) is not int or pgid_expected != pid:
        _LOGGER.warning("跳过停止残留进程 pid=%s：进程组记录不符", pid)
        return False
    actual_started = _proc_started_at(pid)
    if not actual_started:
        _LOGGER.info("跳过停止残留进程 pid=%s：进程已不在", pid)
        return False
    if actual_started != started_expected:
        _LOGGER.warning("跳过停止残留进程 pid=%s：启动时间不符", pid)
        return False
    actual_argv = _proc_cmdline_argv(pid)
    if not _cmdline_matches_ffmpeg(actual_argv, exe_expected, match_tokens):
        _LOGGER.warning("跳过停止残留进程 pid=%s：命令行不符", pid)
        return False
    try:
        actual_pgid = os.getpgid(pid)
    except ProcessLookupError:
        return False
    except OSError as exc:
        _LOGGER.warning("查询进程组失败 pid=%s：%s", pid, type(exc).__name__)
        return False
    if actual_pgid != pgid_expected or actual_pgid == os.getpgrp():
        _LOGGER.warning("跳过停止残留进程 pid=%s：实际进程组不符", pid)
        return False
    try:
        os.killpg(actual_pgid, signal.SIGTERM)
    except ProcessLookupError:
        return True
    except OSError as exc:
        _LOGGER.warning("停止残留 ffmpeg 进程组失败 pid=%s：%s", pid, type(exc).__name__)
        return False
    deadline = time.monotonic() + 1.5
    while time.monotonic() < deadline:
        try:
            os.killpg(actual_pgid, 0)
        except ProcessLookupError:
            return True
        if _proc_is_zombie(pid):
            return True
        time.sleep(0.05)
    try:
        os.killpg(actual_pgid, signal.SIGKILL)
    except ProcessLookupError:
        return True
    except OSError as exc:
        _LOGGER.warning("强制结束残留 ffmpeg 进程组失败 pid=%s：%s", pid, type(exc).__name__)
        return False
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        try:
            os.killpg(actual_pgid, 0)
        except ProcessLookupError:
            return True
        if _proc_is_zombie(pid):
            return True
        time.sleep(0.05)
    _LOGGER.warning("等待残留 ffmpeg 进程组退出超时 pid=%s", pid)
    return False


def _kill_process_group(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    except OSError as exc:
        _LOGGER.warning("停止 ffmpeg 进程组失败：%s", type(exc).__name__)
    deadline = time.monotonic() + 1.5
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return
        time.sleep(0.05)
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        return
    except OSError as exc:
        _LOGGER.warning("强制结束 ffmpeg 进程组失败：%s", type(exc).__name__)
    try:
        proc.wait(timeout=3.0)
    except subprocess.TimeoutExpired:
        _LOGGER.warning("等待 ffmpeg 进程退出超时 pid=%s", proc.pid)


def _run_ffmpeg_video(
    cmd: list[str],
    *,
    duration_sec: float | None,
    pct_start: int,
    pct_end: int,
    stderr_path: Path | None = None,
    on_percent: Callable[[int], None],
    should_stop: ShouldStopFn | None,
    on_ffmpeg_start: Callable[JsonRecord, None] | None = None,
    on_ffmpeg_end: Callable[[], None] | None = None,
    match_tokens: Sequence[str] = (),
) -> None:
    del stderr_path  # unused; stderr goes to an anonymous TemporaryFile
    full_cmd = [*_nice_prefix(), *cmd]
    tokens = list(match_tokens) or [Path(cmd[-1]).name if cmd else "ffmpeg"]
    ffmpeg_exe = cmd[0] if cmd else "ffmpeg"
    with tempfile.TemporaryFile() as err_file:
        proc = subprocess.Popen(
            full_cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=err_file,
            start_new_session=True,
        )
        assert proc.stdout is not None
        last_pct = pct_start
        last_emit = 0.0
        buf = b""
        try:
            if on_ffmpeg_start is not None:
                on_ffmpeg_start(_build_ffmpeg_identity(proc.pid, ffmpeg_exe, tokens))
            fd = proc.stdout.fileno()
            os.set_blocking(fd, False)
            while True:
                if should_stop is not None and should_stop():
                    _kill_process_group(proc)
                    raise _MendStopped()
                ready, _, _ = select.select([fd], [], [], 0.1)
                if ready:
                    chunk = os.read(fd, 8192)
                    if not chunk:
                        break
                    buf += chunk
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        text = line.decode("utf-8", errors="replace").strip()
                        if text.startswith("out_time_us=") or text.startswith("out_time_ms="):
                            raw_val = text.split("=", 1)[1].strip()
                            us = _parse_int(raw_val)
                            if us is not None and duration_sec and duration_sec > 0:
                                frac = max(0.0, min(1.0, us / (duration_sec * 1_000_000.0)))
                                pct = int(pct_start + frac * (pct_end - pct_start))
                                pct = max(last_pct, min(pct_end, pct))
                                now = time.monotonic()
                                if pct >= last_pct + 2 or (pct != last_pct and now - last_emit >= 0.25):
                                    last_pct = pct
                                    last_emit = now
                                    on_percent(pct)
                elif proc.poll() is not None:
                    break
            rc = proc.wait(timeout=10.0)
        except _MendStopped:
            raise
        except Exception:
            _kill_process_group(proc)
            raise
        finally:
            if on_ffmpeg_end is not None:
                on_ffmpeg_end()
            try:
                proc.stdout.close()
            except OSError as exc:
                _LOGGER.warning("关闭 ffmpeg stdout 失败：%s", type(exc).__name__)
        if rc != 0:
            err_tail = _redact_paths(_read_temp_stderr_tail(err_file))
            raise RuntimeError(f"ffmpeg 退出码 {rc}: {err_tail}")
    if pct_end > last_pct:
        on_percent(pct_end)


def _run_ffmpeg_rawvideo_filter(
    ffmpeg_path: str,
    raw_in: bytes,
    *,
    in_w: int,
    in_h: int,
    pix_fmt: str,
    out_w: int,
    out_h: int,
    channels: int,
    vf: str,
    stderr_path: Path | None = None,
    should_stop: ShouldStopFn | None,
    on_ffmpeg_start: Callable[JsonRecord, None] | None = None,
    on_ffmpeg_end: Callable[[], None] | None = None,
) -> bytes:
    del stderr_path  # unused; stderr goes to an anonymous TemporaryFile
    # Run photo filters in full-resolution 4:4:4 YUV to avoid implicit 4:2:0 chroma subsampling.
    work_fmt = "yuva444p" if pix_fmt == "rgba" else "yuv444p"
    wrapped_vf = f"format={work_fmt},{vf},format={pix_fmt}"
    cmd = [
        *_nice_prefix(),
        ffmpeg_path, "-nostdin", "-hide_banner", "-loglevel", "error",
        "-f", "rawvideo", "-pix_fmt", pix_fmt, "-s", f"{in_w}x{in_h}", "-i", "pipe:0",
        "-vf", wrapped_vf,
        "-f", "rawvideo", "-pix_fmt", pix_fmt, "pipe:1",
    ]
    with tempfile.TemporaryFile() as err_file:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=err_file,
            start_new_session=True,
        )
        assert proc.stdin is not None and proc.stdout is not None
        write_errors: list[BaseException] = []

        def _feed() -> None:
            try:
                view = memoryview(raw_in)
                step = 64 * 1024
                for off in range(0, len(view), step):
                    if should_stop is not None and should_stop():
                        break
                    proc.stdin.write(view[off:off + step])
                proc.stdin.close()
            except (BrokenPipeError, OSError, ValueError) as exc:
                write_errors.append(exc)
                try:
                    proc.stdin.close()
                except OSError:
                    pass

        feeder = threading.Thread(target=_feed, daemon=True)
        out_chunks: list[bytes] = []
        try:
            if on_ffmpeg_start is not None:
                on_ffmpeg_start(_build_ffmpeg_identity(proc.pid, ffmpeg_path, ("rawvideo", "pipe:1")))
            feeder.start()
            fd = proc.stdout.fileno()
            os.set_blocking(fd, False)
            while True:
                if should_stop is not None and should_stop():
                    _kill_process_group(proc)
                    raise _MendStopped()
                ready, _, _ = select.select([fd], [], [], 0.1)
                if ready:
                    chunk = os.read(fd, 128 * 1024)
                    if not chunk:
                        break
                    out_chunks.append(chunk)
                elif proc.poll() is not None:
                    break
            rc = proc.wait(timeout=15.0)
        except _MendStopped:
            raise
        except Exception:
            _kill_process_group(proc)
            raise
        finally:
            if feeder.is_alive():
                feeder.join(timeout=2.0)
            if on_ffmpeg_end is not None:
                on_ffmpeg_end()
            try:
                proc.stdout.close()
            except OSError as exc:
                _LOGGER.warning("关闭 rawvideo stdout 失败：%s", type(exc).__name__)
        if rc != 0:
            err_tail = _redact_paths(_read_temp_stderr_tail(err_file))
            raise RuntimeError(f"ffmpeg 照片滤镜退出码 {rc}: {err_tail}")
    data = b"".join(out_chunks)
    expected = out_w * out_h * channels
    if len(data) != expected:
        raise ValueError(f"照片滤镜输出字节数不符：实际 {len(data)}，预期 {expected}")
    if write_errors and len(data) != expected:
        raise RuntimeError("写入照片像素到 ffmpeg 失败")
    return data


# ---------------------------------------------------------------------------
# Color metadata & encoder argument helpers
# ---------------------------------------------------------------------------

def _x265_color_params(plan: _AssetInspection) -> list[str]:
    prim_map = {
        "bt709": "bt709",
        "bt470m": "bt470m",
        "bt470bg": "bt470bg",
        "smpte170m": "smpte170m",
        "smpte240m": "smpte240m",
        "film": "film",
        "bt2020": "bt2020",
        "smpte428": "smpte428",
        "smpte431": "smpte431",
        "smpte432": "smpte432",
    }
    trc_map = {
        "bt709": "bt709",
        "gamma22": "bt470m",
        "gamma28": "bt470bg",
        "smpte170m": "smpte170m",
        "smpte240m": "smpte240m",
        "linear": "linear",
        "smpte2084": "smpte2084",
        "arib-std-b67": "arib-std-b67",
    }
    mat_map = {
        "rgb": "gbr",
        "bt709": "bt709",
        "fcc": "fcc",
        "bt470bg": "bt470bg",
        "smpte170m": "smpte170m",
        "smpte240m": "smpte240m",
        "bt2020nc": "bt2020nc",
        "bt2020c": "bt2020c",
    }
    params: list[str] = []
    if plan.color_primaries and plan.color_primaries.lower() in prim_map:
        params.append(f"colorprim={prim_map[plan.color_primaries.lower()]}")
    if plan.color_transfer and plan.color_transfer.lower() in trc_map:
        params.append(f"transfer={trc_map[plan.color_transfer.lower()]}")
    if plan.color_space and plan.color_space.lower() in mat_map:
        params.append(f"colormatrix={mat_map[plan.color_space.lower()]}")
    if _is_full_range(plan.pix_fmt, plan.color_range):
        params.append("range=full")
    elif plan.color_range and plan.color_range.lower() in ("tv", "mpeg", "limited"):
        params.append("range=limited")
    return params


_YUVJ_EQUIVALENT = {
    "yuvj420p": "yuv420p",
    "yuvj422p": "yuv422p",
    "yuvj444p": "yuv444p",
}


def _choose_output_pix_fmt(plan: _AssetInspection, supported: frozenset[str]) -> str:
    src = (plan.pix_fmt or "").strip().lower()
    if src and src.startswith("yuv") and (not supported or src in supported):
        return src
    mapped = _YUVJ_EQUIVALENT.get(src)
    if mapped and (not supported or mapped in supported):
        return mapped
    if src and "10" in src:
        for cand in ("yuv420p10le", "yuv420p"):
            if not supported or cand in supported:
                return cand
    return "yuv420p"


def _parse_timescale(time_base: str | None) -> int | None:
    if not time_base or "/" not in time_base:
        return None
    num_s, den_s = time_base.split("/", 1)
    try:
        num = int(num_s.strip())
        den = int(den_s.strip())
    except ValueError:
        return None
    if num <= 0 or den <= 0:
        return None
    scale = (den // num) if (den % num == 0) else den
    if 1 <= scale <= 2_147_483_647:
        return scale
    return None


def _video_codec_args(plan: _AssetInspection, *, ffmpeg_path: str | None = None) -> list[str]:
    encoder = "libx265" if plan.codec_name == "hevc" else "libx264"
    supported = _probe_encoder_pix_fmts(ffmpeg_path or _ffmpeg_bin(), encoder)
    out_pix_fmt = _choose_output_pix_fmt(plan, supported)
    args: list[str] = []
    if encoder == "libx265":
        args.extend(["-c:v", "libx265", "-crf", "18", "-preset", "medium"])
        tag = plan.codec_tag if plan.codec_tag in ("hvc1", "hev1") else "hvc1"
        args.extend(["-tag:v", tag])
        x265_params = ["log-level=error", *_x265_color_params(plan)]
        args.extend(["-x265-params", ":".join(x265_params)])
    else:
        args.extend(["-c:v", "libx264", "-crf", "18", "-preset", "medium"])
    args.extend(["-pix_fmt", out_pix_fmt])
    if _is_full_range(plan.pix_fmt, plan.color_range):
        args.extend(["-color_range", "pc"])
    elif plan.color_range and plan.color_range.lower() not in ("unknown", ""):
        args.extend(["-color_range", plan.color_range])
    if plan.color_space and plan.color_space.lower() not in ("unknown", ""):
        args.extend(["-colorspace", plan.color_space])
    if plan.color_primaries and plan.color_primaries.lower() not in ("unknown", ""):
        args.extend(["-color_primaries", plan.color_primaries])
    if plan.color_transfer and plan.color_transfer.lower() not in ("unknown", ""):
        args.extend(["-color_trc", plan.color_transfer])
    return args


def _extract_video_preview_rgb(ffmpeg_path: str, video_path: Path, duration_sec: float | None, width: int, height: int) -> PILImage | None:
    from PIL import Image

    seek = max(0.0, (duration_sec or 0.0) * 0.5)
    out_w = min(640, max(16, width))
    out_h = max(16, int(round(height * out_w / max(1, width))))
    cmd = [
        ffmpeg_path, "-nostdin", "-hide_banner", "-loglevel", "error",
        "-ss", f"{seek:.3f}", "-i", str(video_path),
        "-frames:v", "1", "-vf", f"scale={out_w}:{out_h}",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
    ]
    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20, check=False)
        if proc.returncode != 0 or len(proc.stdout) != out_w * out_h * 3:
            cmd_fallback = [
                ffmpeg_path, "-nostdin", "-hide_banner", "-loglevel", "error",
                "-i", str(video_path),
                "-frames:v", "1", "-vf", f"scale={out_w}:{out_h}",
                "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
            ]
            proc = subprocess.run(cmd_fallback, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20, check=False)
    except subprocess.TimeoutExpired:
        _LOGGER.warning("提取修好视频预览图超时，跳过小图")
        return None
    if proc.returncode != 0 or len(proc.stdout) != out_w * out_h * 3:
        return None
    return Image.frombytes("RGB", (out_w, out_h), proc.stdout)


# ---------------------------------------------------------------------------
# Single-file processing & output verification
# ---------------------------------------------------------------------------

def _verify_video_output(
    plan: _AssetInspection,
    out_path: Path,
    *,
    should_stop: ShouldStopFn | None = None,
) -> tuple[int, int, int | None]:
    """Re-probe encoded video using the same frame-count method as the original."""
    use_packets = plan.frame_count_method == "count_packets"
    try:
        payload = _probe_video_header(
            out_path,
            count_packets=False,
            force_count_packets=use_packets,
            should_stop=should_stop,
        )
        info = _extract_video_info(payload, prefer_packets=use_packets)
    except _MendStopped:
        raise
    except LocalMendError:
        raise
    except (OSError, subprocess.SubprocessError, ValueError, json.JSONDecodeError) as exc:
        _LOGGER.warning("复核修后视频失败 %s：%s", plan.asset_id, _format_log_error(exc))
        raise LocalMendError(422, "output_unreadable", "修出来的视频读不开，先没用") from exc
    if info["codec_name"] != plan.codec_name:
        _LOGGER.warning("修后视频编码不对 %s：%s -> %s", plan.asset_id, plan.codec_name, info["codec_name"])
        raise LocalMendError(422, "output_mismatch", "修出来的视频编码不对，先没用")
    if plan.out_width and plan.out_height:
        if info["display_width"] != plan.out_width or info["display_height"] != plan.out_height:
            _LOGGER.warning(
                "修后视频尺寸不对 %s：预期 %sx%s，实际 %sx%s",
                plan.asset_id, plan.out_width, plan.out_height, info["display_width"], info["display_height"],
            )
            raise LocalMendError(422, "output_size_mismatch", "修出来的视频尺寸不对，先没用")
    if plan.frame_count is not None and info["frame_count"] is not None:
        if info["frame_count"] != plan.frame_count:
            _LOGGER.warning(
                "修后视频帧数不对 %s：预期 %s，实际 %s（%s）",
                plan.asset_id, plan.frame_count, info["frame_count"], plan.frame_count_method,
            )
            raise LocalMendError(422, "output_frames_mismatch", "修出来的视频帧数不对，先没用")
    if plan.duration_sec is not None and info["duration_sec"] is not None:
        tol = (1.0 / plan.fps) + 0.002 if (plan.fps and plan.fps > 0) else 0.05
        if abs(info["duration_sec"] - plan.duration_sec) > tol:
            _LOGGER.warning(
                "修后视频时长不对 %s：原片 %.4fs，修后 %.4fs",
                plan.asset_id, plan.duration_sec, info["duration_sec"],
            )
            raise LocalMendError(422, "output_duration_mismatch", "修出来的视频时长不对，先没用")
    duration_ms = int(round(info["duration_sec"] * 1000.0)) if info["duration_sec"] is not None else None
    return info["display_width"], info["display_height"], duration_ms


def _process_video(
    plan: _AssetInspection,
    tools_map: Mapping[str, Mapping[str, JsonValue]],
    *,
    work_path: Path,
    temp_dir: Path,
    on_percent: Callable[[int], None],
    should_stop: ShouldStopFn | None,
    on_ffmpeg_start: Callable[JsonRecord, None] | None = None,
    on_ffmpeg_end: Callable[[], None] | None = None,
) -> tuple[Path, str, int, int, int | None, bool, PILImage | None]:
    assert plan.src_path is not None and plan.out_width and plan.out_height
    ffmpeg_path = _ffmpeg_bin()
    if not ffmpeg_path:
        raise LocalMendError(503, "ffprobe_missing", NO_FFMPEG_WHY)
    use_stab = "stabilize" in plan.active_actions
    trf_path: Path | None = None

    if use_stab:
        trf_path = temp_dir / "vidstab.trf"
        escaped_trf = _escape_filter_path(trf_path)
        detect_cmd = [
            ffmpeg_path, "-nostdin", "-hide_banner", "-y",
            "-progress", "pipe:1", "-nostats",
            "-i", str(plan.src_path),
            "-vf", f"vidstabdetect=shakiness=5:accuracy=15:result='{escaped_trf}'",
            "-f", "null", "-",
        ]
        _run_ffmpeg_video(
            detect_cmd,
            duration_sec=plan.duration_sec,
            pct_start=0,
            pct_end=45,
            on_percent=on_percent,
            should_stop=should_stop,
            on_ffmpeg_start=on_ffmpeg_start,
            on_ffmpeg_end=on_ffmpeg_end,
            match_tokens=(trf_path.name,),
        )

    filters = _build_filter_chain(
        tools_map,
        is_video=True,
        out_w=plan.out_width,
        out_h=plan.out_height,
        upscale=plan.upscale,
        vidstab_trf=trf_path,
        full_range=_is_full_range(plan.pix_fmt, plan.color_range),
    )
    if not filters:
        raise LocalMendError(422, "nothing_enabled", "还没有打开任何能做的修复项目")

    audio_map_args: list[str] = []
    audio_codec_args: list[str] = []
    if plan.known_audio_maps:
        for stream_map in plan.known_audio_maps:
            audio_map_args.extend(["-map", stream_map])
        audio_codec_args = ["-c:a", "copy"]

    timescale = _parse_timescale(plan.time_base)
    timebase_args: list[str] = []
    if timescale is not None:
        # Use explicit positive rational 1/timescale (works across ffmpeg 5/6/7/8/9,
        # unlike "-enc_time_base -1" which older Linux ffmpeg rejects).
        timebase_args = [
            "-enc_time_base:v", f"1/{timescale}",
            "-video_track_timescale", str(timescale),
        ]

    encode_cmd = [
        ffmpeg_path, "-nostdin", "-hide_banner", "-y",
        "-progress", "pipe:1", "-nostats",
        "-i", str(plan.src_path),
        "-map", "0:v:0",
        *audio_map_args,
        "-vf", ",".join(filters),
        *_video_codec_args(plan, ffmpeg_path=ffmpeg_path),
        *audio_codec_args,
        "-fps_mode", "passthrough",
        *timebase_args,
        "-map_metadata", "0",
        "-movflags", "+use_metadata_tags",
        str(work_path),
    ]
    _run_ffmpeg_video(
        encode_cmd,
        duration_sec=plan.duration_sec,
        pct_start=45 if use_stab else 0,
        pct_end=99,
        on_percent=on_percent,
        should_stop=should_stop,
        on_ffmpeg_start=on_ffmpeg_start,
        on_ffmpeg_end=on_ffmpeg_end,
        match_tokens=(work_path.name,),
    )

    out_w, out_h, duration_ms = _verify_video_output(plan, work_path, should_stop=should_stop)
    preview_rgb = _extract_video_preview_rgb(ffmpeg_path, work_path, plan.duration_sec, out_w, out_h)
    return work_path, plan.ext, out_w, out_h, duration_ms, False, preview_rgb


def _prepare_exif_for_upright(img: PILImage) -> bytes | None:
    info = getattr(img, "info", None)
    raw_exif_present = bool(isinstance(info, Mapping) and info.get("exif"))
    try:
        exif = img.getexif()
    except (OSError, ValueError, SyntaxError, TypeError) as exc:
        _LOGGER.warning("读取 EXIF 失败：%s", type(exc).__name__)
        raise LocalMendError(422, "exif_unreadable", EXIF_FAIL_WHY) from exc
    if not exif:
        if raw_exif_present:
            _LOGGER.warning("原片含 EXIF 但解析结果为空")
            raise LocalMendError(422, "exif_unreadable", EXIF_FAIL_WHY)
        return None
    if 274 in exif and exif[274] != 1:
        exif[274] = 1
    try:
        data = exif.tobytes()
    except (OSError, ValueError, TypeError) as exc:
        _LOGGER.warning("序列化 EXIF 失败：%s", type(exc).__name__)
        raise LocalMendError(422, "exif_unwritable", EXIF_FAIL_WHY) from exc
    if not data:
        _LOGGER.warning("序列化 EXIF 得到空字节")
        raise LocalMendError(422, "exif_unwritable", EXIF_FAIL_WHY)
    return data


def _save_image_atomic(
    img: PILImage,
    dest_path: Path,
    *,
    ext: str,
    exif_bytes: bytes | None,
    icc_profile: bytes | None,
    pnginfo: PngInfo | None,
) -> tuple[Path, str, bool]:
    """Encode image once to ``dest_path``. Falls back HEIC -> JPG with ``needs_relink=True``."""
    fmt_map = {
        ".jpg": "JPEG",
        ".jpeg": "JPEG",
        ".png": "PNG",
        ".tif": "TIFF",
        ".tiff": "TIFF",
        ".heic": "HEIF",
    }
    target_fmt = fmt_map.get(ext, "JPEG")

    def _encode_to(path: Path, fmt: str, target_img: PILImage) -> None:
        buf = io.BytesIO()
        kwargs: dict[str, Any] = {}
        if icc_profile:
            kwargs["icc_profile"] = icc_profile
        if exif_bytes and fmt in ("JPEG", "TIFF", "HEIF", "PNG"):
            kwargs["exif"] = exif_bytes
        if fmt == "JPEG":
            kwargs["quality"] = 92
            if target_img.mode not in ("RGB", "L"):
                target_img = target_img.convert("RGB")
        elif fmt == "HEIF":
            kwargs["quality"] = 92
            if target_img.mode not in ("RGB", "RGBA"):
                target_img = target_img.convert("RGB")
        elif fmt == "PNG" and pnginfo is not None:
            kwargs["pnginfo"] = pnginfo
        target_img.save(buf, format=fmt, **kwargs)
        from atomic_write import write_bytes_atomic
        write_bytes_atomic(path, buf.getvalue(), random_temp=True, fsync=True, cleanup="error", ignore_cleanup_errors=True)

    if target_fmt == "HEIF":
        try:
            if not _register_heif():
                raise ImportError("pillow_heif not available")
            _encode_to(dest_path, "HEIF", img)
            return dest_path, ext, False
        except (ImportError, OSError, RuntimeError, ValueError) as exc:
            _LOGGER.warning("写回 HEIC 失败，改存 JPG：%s", type(exc).__name__)
            jpg_path = dest_path.with_suffix(".jpg")
            rgb = img.convert("RGB") if img.mode != "RGB" else img
            _encode_to(jpg_path, "JPEG", rgb)
            return jpg_path, ".jpg", True

    _encode_to(dest_path, target_fmt, img)
    return dest_path, ext, False


def _verify_image_output(plan: _AssetInspection, out_path: Path, out_ext: str) -> tuple[int, int]:
    from PIL import Image, ImageOps, UnidentifiedImageError

    if out_ext == ".heic":
        _register_heif()
    try:
        with Image.open(out_path) as check:
            check.load()
            upright = ImageOps.exif_transpose(check)
            actual_w, actual_h = upright.size
    except Image.DecompressionBombError as exc:
        raise LocalMendError(422, "image_too_large", IMAGE_TOO_LARGE_WHY) from exc
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as exc:
        _LOGGER.warning("复核修后照片失败 %s：%s", plan.asset_id, _format_log_error(exc))
        raise LocalMendError(422, "output_unreadable", "修出来的照片读不开，先没用") from exc
    if plan.out_width and plan.out_height:
        if actual_w != plan.out_width or actual_h != plan.out_height:
            _LOGGER.warning(
                "修后照片尺寸不对 %s：预期 %sx%s，实际 %sx%s",
                plan.asset_id, plan.out_width, plan.out_height, actual_w, actual_h,
            )
            raise LocalMendError(422, "output_size_mismatch", "修出来的照片尺寸不对，先没用")
    return actual_w, actual_h


def _process_photo(
    plan: _AssetInspection,
    tools_map: Mapping[str, Mapping[str, JsonValue]],
    *,
    work_path: Path,
    temp_dir: Path,
    should_stop: ShouldStopFn | None,
    on_ffmpeg_start: Callable[JsonRecord, None] | None = None,
    on_ffmpeg_end: Callable[[], None] | None = None,
) -> tuple[Path, str, int, int, int | None, bool, PILImage | None]:
    del temp_dir  # stderr uses an anonymous TemporaryFile
    from PIL import Image, ImageOps, UnidentifiedImageError

    assert plan.src_path is not None and plan.out_width and plan.out_height
    ffmpeg_path = _ffmpeg_bin()
    if not ffmpeg_path:
        raise LocalMendError(503, "ffprobe_missing", NO_FFMPEG_WHY)
    if plan.ext == ".heic" and not _register_heif():
        raise LocalMendError(503, "heif_missing", "这台电脑读不了 HEIC 照片")

    try:
        with Image.open(plan.src_path) as raw_img:
            raw_img.load()
            exif_bytes = _prepare_exif_for_upright(raw_img)
            icc_profile = raw_img.info.get("icc_profile")
            if not isinstance(icc_profile, (bytes, bytearray)):
                icc_profile = None
            else:
                icc_profile = bytes(icc_profile)
            pnginfo = None
            if plan.ext == ".png" and getattr(raw_img, "text", None):
                from PIL import PngImagePlugin
                pnginfo = PngImagePlugin.PngInfo()
                for k, v in raw_img.text.items():
                    if isinstance(k, str) and isinstance(v, str):
                        pnginfo.add_text(k, v)
            transposed = ImageOps.exif_transpose(raw_img)
            keep_alpha = plan.ext in (".png", ".tif", ".tiff") and transposed.mode in ("RGBA", "LA")
            if keep_alpha:
                work_img = transposed.convert("RGBA")
                pix_fmt, channels, mode = "rgba", 4, "RGBA"
            else:
                work_img = transposed.convert("RGB")
                pix_fmt, channels, mode = "rgb24", 3, "RGB"
            in_w, in_h = work_img.size
            raw_in = work_img.tobytes()
    except Image.DecompressionBombError as exc:
        raise LocalMendError(422, "image_too_large", IMAGE_TOO_LARGE_WHY) from exc
    except LocalMendError:
        raise
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as exc:
        _LOGGER.warning("读取照片像素失败 %s：%s", plan.asset_id, _format_log_error(exc))
        raise LocalMendError(422, "unreadable", "这张照片读不开，先没修") from exc

    filters = _build_filter_chain(
        tools_map,
        is_video=False,
        out_w=plan.out_width,
        out_h=plan.out_height,
        upscale=plan.upscale,
        vidstab_trf=None,
    )
    if not filters:
        raise LocalMendError(422, "nothing_enabled", "还没有打开任何能做的修复项目")

    raw_out = _run_ffmpeg_rawvideo_filter(
        ffmpeg_path,
        raw_in,
        in_w=in_w,
        in_h=in_h,
        pix_fmt=pix_fmt,
        out_w=plan.out_width,
        out_h=plan.out_height,
        channels=channels,
        vf=",".join(filters),
        should_stop=should_stop,
        on_ffmpeg_start=on_ffmpeg_start,
        on_ffmpeg_end=on_ffmpeg_end,
    )
    out_img = Image.frombytes(mode, (plan.out_width, plan.out_height), raw_out)
    saved_path, actual_ext, needs_relink = _save_image_atomic(
        out_img,
        work_path,
        ext=plan.ext,
        exif_bytes=exif_bytes,
        icc_profile=icc_profile,
        pnginfo=pnginfo,
    )
    out_w, out_h = _verify_image_output(plan, saved_path, actual_ext)
    preview_rgb = out_img.convert("RGB") if out_img.mode != "RGB" else out_img
    return saved_path, actual_ext, out_w, out_h, None, needs_relink, preview_rgb


# ---------------------------------------------------------------------------
# Publishing receipts & direct pairs (reusing returned_media & processing_history)
# ---------------------------------------------------------------------------

def _publish_result(
    app: StudioApplication,
    plan: _AssetInspection,
    *,
    return_id: str,
    staging_path: Path,
    dest_dir: Path,
    out_ext: str,
    out_w: int,
    out_h: int,
    duration_ms: int | None,
    needs_relink: bool,
    preview_rgb: PILImage | None,
    project_id: str | None,
    index: JsonRecord,
    usage_cache: JsonRecord,
) -> tuple[JsonRecord, JsonRecord]:
    assert plan.asset is not None
    filename = Path(plan.filename).with_suffix(out_ext).name
    notes = list(plan.notes)
    if needs_relink and NEEDS_RELINK_NOTE not in notes:
        notes.append(NEEDS_RELINK_NOTE)

    st_before = staging_path.stat()
    sha256_hex = file_sha256(staging_path)
    st_after = staging_path.stat()
    if (
        st_after.st_size != st_before.st_size
        or st_after.st_mtime_ns != st_before.st_mtime_ns
        or st_after.st_ctime_ns != st_before.st_ctime_ns
        or st_after.st_ino != st_before.st_ino
    ):
        raise LocalMendError(
            409,
            "staging_changed",
            "修好的临时文件在收尾前变了，已停下。",
        )
    byte_count = int(st_after.st_size)

    extra: dict[str, Any] = {
        "origAssetId": plan.asset_id,
        "did": plan.did_text,
        "actions": list(plan.active_actions),
        "notes": notes,
        "needsRelink": bool(needs_relink),
    }
    receipt, _ = returned_media._publish_staged_file(
        app,
        return_id=return_id,
        staging_path=staging_path,
        dest_dir=dest_dir,
        filename=filename,
        sha256_hex=sha256_hex,
        byte_count=byte_count,
        source_kind="local",
        project_id=project_id,
        extra=extra,
    )

    frame_rel: str | None = None
    if preview_rgb is not None:
        frame_rel = ph._save_preview_jpeg(app, return_id, preview_rgb)

    assets_by_id = {str(a["asset_id"]): a for a in index.get("assets") or []}
    used_in, used_unreadable = ph._projects_using_asset_detail(
        app,
        plan.asset_id,
        assets_by_id=assets_by_id,
        usage_cache=usage_cache,
    )
    pair_id = ph._pair_id_for_return(return_id)
    pair: dict[str, Any] = {
        "pairId": pair_id,
        "state": "ready",
        "returned": {
            "returnId": return_id,
            "name": receipt["name"],
            "frame": frame_rel,
            "software": LOCAL_SOFTWARE_NAME,
            "action": plan.did_text,
            "did": plan.did_text,
            "notes": notes,
            "width": out_w,
            "height": out_h,
            "durationMs": duration_ms,
            "capturedAt": plan.orig_captured_at,
        },
        "original": ph._original_summary(plan.asset),
        "evidence": ["local"],
        "candidates": [],
        "usedIn": used_in,
        "usedInUnreadable": used_unreadable,
        "swapId": None,
    }
    if needs_relink:
        pair["needsRelink"] = True
        pair["needsRelinkNote"] = NEEDS_RELINK_NOTE
    ph._save_json(ph._pair_path(app, pair_id), pair)
    return receipt, pair


# ---------------------------------------------------------------------------
# Locking, active-state cleanup, and boot recovery
# ---------------------------------------------------------------------------

def _acquire_run_lock(app: StudioApplication) -> int:
    lock_file = _lock_path(app)
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_file, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        os.close(fd)
        raise LocalMendError(409, "in_use", "正在修另一批，等它修完再试") from exc
    except OSError as exc:
        os.close(fd)
        if exc.errno in (errno.EAGAIN, errno.EACCES):
            raise LocalMendError(409, "in_use", "正在修另一批，等它修完再试") from exc
        raise LocalMendError(503, "settings_unreadable", "修复锁打不开，先没动") from exc
    return fd


def _safe_unlink(path: Path | None) -> None:
    if path is None:
        return
    try:
        st = path.lstat()
    except FileNotFoundError:
        return
    except OSError as exc:
        _LOGGER.warning("清理临时文件 stat 失败：%s", type(exc).__name__)
        return
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        _LOGGER.warning("清理临时文件失败：%s", type(exc).__name__)


def _safe_rmtree(path: Path | None) -> None:
    if path is None:
        return
    try:
        if path.is_symlink() or not path.is_dir():
            return
        shutil.rmtree(path, ignore_errors=False)
    except FileNotFoundError:
        return
    except OSError as exc:
        _LOGGER.warning("清理临时目录失败：%s", type(exc).__name__)


def _cleanup_active_artifacts(active: Mapping[str, JsonValue]) -> None:
    raw_temp = active.get("tempDir")
    if isinstance(raw_temp, str) and raw_temp:
        tp = Path(raw_temp)
        if tp.name.startswith("local-mend-"):
            _safe_rmtree(tp)
    for key in ("workPath", "stagingPath"):
        raw = active.get(key)
        if isinstance(raw, str) and raw:
            p = Path(raw)
            if p.name.startswith(".") and (".work" in p.name or p.name.endswith(".staging")):
                _safe_unlink(p)


def _write_active(app: StudioApplication, payload: Mapping[str, JsonValue]) -> None:
    with _ACTIVE_LOCK:
        _save_json(_active_path(app), payload)


def _clear_active(app: StudioApplication) -> None:
    with _ACTIVE_LOCK:
        _safe_unlink(_active_path(app))


def _recover_interrupted(app: StudioApplication) -> JsonRecord:
    """Mark any dead-owner local-mend job interrupted, kill verified orphan ffmpeg, and delete temp files."""
    from studio.desk import jobs

    active = _read_json_optional(_active_path(app))
    cleaned = False
    killed_ffmpeg = False
    if active:
        job_id = active.get("jobId")
        is_alive = False
        if isinstance(job_id, str) and job_id:
            try:
                rec = jobs._read(jobs._path(app, job_id))
            except (jobs.JobError, OSError):
                rec = None
            if rec and jobs._live(rec.get("owner")):
                is_alive = True
            elif rec and rec.get("state") in ("running", "stopping"):
                jobs.show_job(app, job_id)
        if not is_alive:
            ffmpeg_rec = active.get("ffmpeg")
            if isinstance(ffmpeg_rec, Mapping):
                killed_ffmpeg = _kill_verified_ffmpeg_group(ffmpeg_rec)
            _cleanup_active_artifacts(active)
            _clear_active(app)
            cleaned = True
    return {"cleaned": cleaned, "killedFfmpeg": killed_ffmpeg}


def footage_boot(app: StudioApplication) -> None:
    """Clean up leftover temp files from a killed mend job at server startup."""
    try:
        _recover_interrupted(app)
    except (LocalMendError, OSError, ValueError) as exc:
        _LOGGER.warning("本机修复启动清理跳过：%s", type(exc).__name__)


# ---------------------------------------------------------------------------
# Batch runner & Desk job launcher
# ---------------------------------------------------------------------------

def _run_batch(
    app: StudioApplication,
    asset_ids: list[str],
    *,
    tools_snapshot: list[JsonRecord],
    project_id: str | None,
    job_id: str,
    run_key: str,
    report_progress: ProgressFn | None = None,
    should_stop: ShouldStopFn | None = None,
) -> JsonRecord:
    tools_map = _effective_tools(tools_snapshot)
    ffmpeg_path = _ffmpeg_bin()
    vidstab_ok, _ = _probe_vidstab_available(ffmpeg_path)
    index = _load_index_strict(app)
    media_root = _media_root(app)
    dest_dir: Path | None = None
    usage_cache: dict[str, Any] = {}

    total = len(asset_ids)
    done_items: list[dict[str, Any]] = []
    failed_items: list[dict[str, Any]] = []
    consecutive_failures = 0
    stopped = False
    stopped_reason: str | None = None

    for idx, asset_id in enumerate(asset_ids):
        if should_stop is not None and should_stop():
            stopped = True
            break
        step = f"正在修第 {idx + 1} 个，一共 {total} 个"
        if report_progress is not None:
            report_progress(step=step, done=idx, total=total, percent=0)

        try:
            plan = _inspect_asset_plan(
                app, asset_id, index, tools_map,
                verify_hash=True, count_packets=True, vidstab_ok=vidstab_ok,
                should_stop=should_stop,
            )
        except _MendStopped:
            stopped = True
            break
        if not plan.ok:
            # Preflight skips (offline drive, unsupported format, missing file, etc.)
            # do not count toward the consecutive repair failure limit.
            failed_items.append({"assetId": asset_id, "why": plan.why or "没法修"})
            continue

        if dest_dir is None:
            dest_dir = returned_media._ensure_safe_subdir(
                media_root, returned_media.REPAIRED_DIR, returned_media._today_stamp(),
            )

        return_id = hashlib.sha256(
            f"local-mend\x00{run_key}\x00{asset_id}".encode("utf-8")
        ).hexdigest()[:32]
        temp_dir = Path(tempfile.mkdtemp(prefix="local-mend-"))
        work_path = dest_dir / f".{return_id}.{os.getpid()}.work{plan.ext}"
        staging_path = dest_dir / f".{return_id}.{os.getpid()}.{threading.get_ident()}.staging"
        actual_saved_path: Path | None = work_path
        active_state: dict[str, Any] = {
            "jobId": job_id,
            "pid": os.getpid(),
            "tempDir": str(temp_dir),
            "workPath": str(work_path),
            "stagingPath": str(staging_path),
            "done": len(done_items),
            "total": total,
        }
        _write_active(app, active_state)

        def _on_ffmpeg_start(identity: JsonRecord, _state: JsonRecord = active_state) -> None:
            _state["ffmpeg"] = dict(identity)
            _write_active(app, _state)

        def _on_ffmpeg_end(_state: JsonRecord = active_state) -> None:
            if _state.pop("ffmpeg", None) is not None:
                try:
                    _write_active(app, _state)
                except LocalMendError as exc:
                    _LOGGER.warning("更新活动状态失败：%s", exc.code)

        def _on_percent(pct: int, _idx: int = idx, _step: str = step) -> None:
            if report_progress is not None:
                report_progress(step=_step, done=_idx, total=total, percent=pct)

        try:
            if plan.kind == "video":
                saved_path, out_ext, out_w, out_h, duration_ms, needs_relink, preview_rgb = _process_video(
                    plan,
                    tools_map,
                    work_path=work_path,
                    temp_dir=temp_dir,
                    on_percent=_on_percent,
                    should_stop=should_stop,
                    on_ffmpeg_start=_on_ffmpeg_start,
                    on_ffmpeg_end=_on_ffmpeg_end,
                )
            else:
                saved_path, out_ext, out_w, out_h, duration_ms, needs_relink, preview_rgb = _process_photo(
                    plan,
                    tools_map,
                    work_path=work_path,
                    temp_dir=temp_dir,
                    should_stop=should_stop,
                    on_ffmpeg_start=_on_ffmpeg_start,
                    on_ffmpeg_end=_on_ffmpeg_end,
                )
            actual_saved_path = saved_path
            if should_stop is not None and should_stop():
                raise _MendStopped()
            os.replace(saved_path, staging_path)
            actual_saved_path = None
            receipt, pair = _publish_result(
                app,
                plan,
                return_id=return_id,
                staging_path=staging_path,
                dest_dir=dest_dir,
                out_ext=out_ext,
                out_w=out_w,
                out_h=out_h,
                duration_ms=duration_ms,
                needs_relink=needs_relink,
                preview_rgb=preview_rgb,
                project_id=project_id,
                index=index,
                usage_cache=usage_cache,
            )
            done_items.append({
                "assetId": asset_id,
                "returnId": receipt["returnId"],
                "pairId": pair["pairId"],
                "name": receipt["name"],
                "did": plan.did_text,
                "notes": list(pair["returned"].get("notes") or []),
                "needsRelink": bool(needs_relink),
            })
            consecutive_failures = 0
            if report_progress is not None:
                report_progress(step=step, done=idx + 1, total=total, percent=100)
        except _MendStopped:
            stopped = True
            _safe_unlink(actual_saved_path)
            _safe_unlink(staging_path)
            break
        except (LocalMendError, returned_media.ReturnedMediaError, ph.ProcessingHistoryError,
                OSError, subprocess.SubprocessError, ValueError, RuntimeError) as exc:
            _LOGGER.warning("修 %s 失败：%s", asset_id, _format_log_error(exc))
            _safe_unlink(actual_saved_path)
            _safe_unlink(staging_path)
            why = _human_why_from_error(exc)
            failed_items.append({"assetId": asset_id, "why": why})
            consecutive_failures += 1
            if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                stopped_reason = f"连续失败 {MAX_CONSECUTIVE_FAILURES} 个，已停下"
                break
        finally:
            _safe_unlink(actual_saved_path)
            _safe_unlink(staging_path)
            _safe_rmtree(temp_dir)

    return {
        "done": done_items,
        "failed": failed_items,
        "stopped": stopped,
        "stoppedReason": stopped_reason,
    }


def autofix(
    app: StudioApplication,
    asset_ids: Sequence[str],
    *,
    key: str,
    project_id: str | None = None,
) -> JsonRecord:
    """Validate, preflight space, acquire machine lock, and launch background mend job."""
    from studio.desk import jobs

    ids = _validate_asset_ids(asset_ids)
    if not isinstance(key, str) or not key.strip():
        raise LocalMendError(400, "invalid_parameters", "缺少请求编号")
    clean_key = key.strip()
    if project_id is not None and (not isinstance(project_id, str) or not project_id.strip()):
        project_id = None
    elif isinstance(project_id, str):
        project_id = project_id.strip()

    saved_tools = _load_saved_tools(app)
    digest = stable_json_hash({"assetIds": ids, "projectId": project_id, "tools": saved_tools})
    key_path = _key_record_path(app, clean_key)
    existing_key = _read_json_optional(key_path)
    if existing_key is not None and existing_key.get("jobId"):
        if existing_key.get("digest") != digest:
            raise LocalMendError(409, "key_conflict", "这次要修的内容和上次不一样，请重新发起")
        return {"jobId": str(existing_key["jobId"])}

    tools_map = _effective_tools(saved_tools)
    ffmpeg_path = _ffmpeg_bin()
    if not ffmpeg_path:
        raise LocalMendError(503, "ffprobe_missing", NO_FFMPEG_WHY)
    vidstab_ok, _ = _probe_vidstab_available(ffmpeg_path)
    index = _load_index_strict(app)
    plans = [
        _inspect_asset_plan(
            app, aid, index, tools_map,
            verify_hash=False, count_packets=False, vidstab_ok=vidstab_ok,
        )
        for aid in ids
    ]
    need_bytes = _required_bytes_for_plans(plans)
    free_bytes = _free_bytes(app)
    if need_bytes > 0 and free_bytes < need_bytes:
        shortfall = need_bytes - free_bytes
        raise LocalMendError(
            507,
            "no_space",
            f"磁盘空间不够，还差 {returned_media._format_bytes_short(shortfall)}，一个都没修",
        )

    lock_fd = _acquire_run_lock(app)
    execution_id = uuid.uuid4().hex
    job_id = "desk-" + execution_id
    revision = int(index.get("revision") or 0)
    args = dict(kind="desk", inputRevision=revision, key=execution_id, jobId=job_id)
    last_progress: dict[str, Any] = {"done": 0, "total": len(ids), "percent": 0}
    try:
        jobs.start_job(
            app,
            **args,
            owner={"pid": os.getpid()},
            stepReceipt={
                "state": "running",
                "step": f"正在修第 1 个，一共 {len(ids)} 个",
                "canStop": True,
                "progress": dict(last_progress),
            },
        )
        _write_active(app, {
            "jobId": job_id,
            "pid": os.getpid(),
            "done": 0,
            "total": len(ids),
        })
        _save_json(key_path, {"schema": 1, "digest": digest, "jobId": job_id})
    except BaseException:
        _clear_active(app)
        os.close(lock_fd)
        raise

    def report_progress(**progress: JsonValue) -> None:
        step = progress.pop("step", "正在修")
        last_progress.clear()
        last_progress.update(progress)
        jobs.start_job(
            app,
            **args,
            stepReceipt={
                "state": "running",
                "step": step,
                "progress": dict(progress),
                "canStop": True,
            },
        )

    def run() -> None:
        receipt: dict[str, Any] = {
            "state": "failed",
            "step": GENERIC_FAIL_WHY,
            "result": {"code": "mend_failed", "message": GENERIC_FAIL_WHY},
            "progress": dict(last_progress),
        }
        try:
            data = _run_batch(
                app,
                ids,
                tools_snapshot=saved_tools,
                project_id=project_id,
                job_id=job_id,
                run_key=clean_key,
                report_progress=report_progress,
                should_stop=lambda: jobs.is_stopping(app, job_id),
            )
            if data.get("stopped"):
                receipt = {"state": "stopped", "step": "已停下", "result": data, "progress": dict(last_progress)}
            elif data.get("stoppedReason"):
                receipt = {"state": "failed", "step": data["stoppedReason"], "result": data, "progress": dict(last_progress)}
            elif not data.get("done") and data.get("failed"):
                receipt = {"state": "failed", "step": data["failed"][0]["why"], "result": data, "progress": dict(last_progress)}
            else:
                receipt = {"state": "done", "step": "已完成", "result": data, "progress": dict(last_progress)}
        except LocalMendError as exc:
            why = _human_why_from_error(exc)
            receipt = {
                "state": "failed",
                "step": why,
                "result": {"code": exc.code, "message": why},
                "progress": dict(last_progress),
            }
        except Exception as exc:
            _LOGGER.warning("后台修复失败：%s", _format_log_error(exc))
            why = _human_why_from_error(exc)
            receipt = {
                "state": "failed",
                "step": why,
                "result": {"code": "mend_failed", "message": why},
                "progress": dict(last_progress),
            }
        finally:
            _clear_active(app)
            try:
                os.close(lock_fd)
            except OSError as exc:
                _LOGGER.warning("释放修复锁失败：%s", type(exc).__name__)
        try:
            jobs.start_job(app, **args, stepReceipt=receipt)
        except Exception as exc:
            _LOGGER.warning("写入修复任务结果失败：%s", _format_log_error(exc))

    threading.Thread(target=run, name=job_id, daemon=True).start()
    return {"jobId": job_id}


# ---------------------------------------------------------------------------
# Desk bindings (all authorization: "browser")
# ---------------------------------------------------------------------------

def _handle_binding(ctx: RequestContext, op: str, value: JsonRecord) -> tuple[int, JsonRecord]:
    try:
        if op == "footage.mend.tools":
            data = list_tools(ctx.app)
        elif op == "footage.mend.tools.save":
            data = save_tools(ctx.app, value["tools"])
        elif op == "footage.mend.autofix.check":
            data = check_autofix(ctx.app, value["assetIds"])
        elif op == "footage.mend.autofix":
            raw_key = value.get("key") or ctx.headers.get("Idempotency-Key")
            data = autofix(
                ctx.app,
                value["assetIds"],
                key=str(raw_key or ""),
                project_id=value.get("projectId"),
            )
        else:
            return 404, {"ok": False, "error": {"code": "route_not_found", "message": "接口不存在"}}
        return 200, {"ok": True, "data": data}
    except LocalMendError as exc:
        return exc.status, {"ok": False, "error": {"code": exc.code, "message": exc.message}}
    except PermissionError:
        return 403, {"ok": False, "error": {"code": "folder_denied", "message": "没有读写这个文件夹的权限"}}
    except OSError as exc:
        if exc.errno == errno.ENOSPC:
            return 507, {"ok": False, "error": {"code": "no_space", "message": "磁盘空间不够了，先腾出空间再试"}}
        return 503, {"ok": False, "error": {"code": "settings_unreadable", "message": "操作暂时没完成，原片没有动"}}


def footage_bindings():
    """Register the four browser-only local mend operations."""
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
            "footage.mend.tools",
            True,
            False,
            {},
            [],
            ("tools", "running"),
        ),
        (
            "footage.mend.tools.save",
            False,
            False,
            {
                "tools": {
                    "type": "array",
                    "minItems": 1,
                    "items": {
                        "type": "object",
                        "required": ["id", "on", "amount"],
                        "additionalProperties": False,
                        "properties": {
                            "id": {"type": "string", "enum": list(TOOL_ORDER)},
                            "on": {"type": "boolean"},
                            "amount": {"type": ["number", "null"]},
                        },
                    },
                },
            },
            ["tools"],
            ("tools",),
        ),
        (
            "footage.mend.autofix.check",
            True,
            False,
            {"assetIds": {"type": "array", "minItems": 1, "items": text}},
            ["assetIds"],
            ("items", "needBytes", "freeBytes"),
        ),
        (
            "footage.mend.autofix",
            False,
            True,
            {
                "assetIds": {"type": "array", "minItems": 1, "items": text},
                "projectId": nullable_text,
            },
            ["assetIds", "key"],
            ("jobId",),
        ),
    ]
    for op, read_only, stoppable, fields, required, result_fields in definitions:
        spec: dict[str, Any] = {
            "op": op,
            "authorization": "browser",
            "cost": False,
            "stoppable": stoppable,
            "resumable": False,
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
    "ALREADY_LARGE_NOTE",
    "DEFAULT_TOOLS",
    "DOVI_NOTE",
    "EXIF_FAIL_WHY",
    "GENERIC_FAIL_WHY",
    "HDR_GAINMAP_NOTE",
    "IMAGE_TOO_LARGE_WHY",
    "LIVE_PHOTO_NOTE",
    "LocalMendError",
    "NEEDS_RELINK_NOTE",
    "NO_SPACE_WHY",
    "PHOTO_MAX_LONG_EDGE",
    "SPACE_RESERVE_BYTES",
    "SPACE_UNREADABLE_WHY",
    "SPATIAL_AUDIO_NOTE",
    "TOOL_ORDER",
    "UNSUPPORTED_AUDIO_WHY",
    "VIDEO_MAX_LONG_EDGE",
    "autofix",
    "check_autofix",
    "footage_bindings",
    "footage_boot",
    "list_tools",
    "reset_filter_cache",
    "save_tools",
]

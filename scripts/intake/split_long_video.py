#!/usr/bin/env python3
"""Lossless, frame-exact splitting of long videos into <=2-minute segments.

Implements:
- plan_split: validate contiguous <=2-minute ranges (with optional pause snapping)
  against exact per-frame presentation timestamps (never frame / fps).
- split_long_video: stage lossless cuts (macOS avconvert --disableMetadataFilter,
  ffmpeg + MP4 mvhd/tkhd/elst trimming elsewhere), run full readback verification
  (first/last frame MD5, concatenated sequence == source once, A/V start offset < 1 frame,
  codec/color/Dolby Vision/rotation match), publish atomically, optionally update the
  asset index, and move the original to recoverable system trash via media_trash_flow.
- set_split_choice / get_split_choices: persist per-asset cut choices
  ("cut" default, "whole" skip split, "default" withdraw override) with optimistic locking.
- undo_split: restore original from trash, verify bytes, delete published part files
  and remove their index entries.
- footage_bindings: Studio Desk command bindings for F30 orchestration.
"""

from __future__ import annotations
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Protocol
    from scripts.json_types import JsonRecord, JsonValue
    from studio.routes import RequestContext
    from studio.server import StudioApplication


    class DiskUsage(Protocol):
        total: int
        used: int
        free: int


import sys as _sys
from pathlib import Path as _Path

_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT_DIR not in _sys.path:
    _sys.path.insert(0, _SCRIPTS_ROOT_DIR)

import fcntl
import hashlib
import json
import logging
import os
import re
import shutil
import struct
import subprocess
import sys
import uuid
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable, Iterable, Literal, Mapping, Sequence

from atomic_write import write_bytes_atomic, write_json_atomic
from intake import asset_library_index
from media import file_sha256
from media_ops.media_trash_flow import MediaTrashFlowError, TrashBackend, get_system_trash_backend
from runtime_paths import local_media_root

MAX_SEGMENT_SECONDS = Fraction(120, 1)
MAX_SEGMENT_MS = 120_000
MOVIE_TIMESCALE = 120_000
DEFAULT_PAUSE_WINDOW_SECONDS = Fraction(1, 1)
DEFAULT_SILENCE_NOISE_DB = -35.0
DEFAULT_SILENCE_MIN_DURATION = 0.25
VALID_CHOICE_MODES = ("cut", "whole", "default")
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_SILENCE_START_RE = re.compile(r"silence_start:\s*([0-9]+(?:\.[0-9]+)?)")
_SILENCE_END_RE = re.compile(r"silence_end:\s*([0-9]+(?:\.[0-9]+)?)")
_FRAMEMD5_LINE_RE = re.compile(r"^\s*\d+\s*,\s*-?\d+\s*,\s*-?\d+\s*,\s*\d+\s*,\s*\d+\s*,\s*([0-9a-fA-F]{32})\s*$")
_FRAMEMD5_FULL_RE = re.compile(
    r"^\s*\d+\s*,\s*(-?\d+)\s*,\s*(-?\d+)\s*,\s*(-?\d+)\s*,\s*(\d+)\s*,\s*([0-9a-fA-F]{32})\s*$"
)
_FRAMEMD5_TB_RE = re.compile(r"^#tb\s+0:\s*(\d+/\d+|\d+)\s*$")
_VERIFY_METHOD = "packet_md5_plus_edge_decode"
_NEEDS_ATTENTION_MESSAGE = "原片在最近删除里，切好的几段都留着"
_INDEX_ROLLBACK_FAILED_MESSAGE = "原片没动，切好的几段先留着，索引没退干净"
_LOGGER = logging.getLogger(__name__)
_SUBPROCESS_TIMEOUT_SECONDS = 600.0
_STAGING_PREFIX = ".split-staging-"
_TRASH_RETENTION_DAYS = 30
_MEDIA_TIMESCALE_TOLERANCE = 1e-5
_PART_TAG_CATEGORY = "split"


class SplitLongVideoError(Exception):
    """Structured error carrying HTTP status, stable code, and operator-safe Chinese copy."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        *,
        details: JsonRecord | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.error_code = code
        self.message = message
        self.details = dict(details) if details else {}


@dataclass(frozen=True)
class _StreamInfo:
    index: int
    codec_type: str
    codec_name: str
    handler_name: str
    pix_fmt: str
    color_space: str
    color_primaries: str
    color_transfer: str
    color_range: str
    width: int | None
    height: int | None
    rotation: int
    has_dovi: bool
    time_base: Fraction | None
    start_time: Fraction | None
    duration: Fraction | None
    creation_time: datetime | None


@dataclass(frozen=True)
class _FrameInfo:
    index: int
    pts: Fraction  # relative to frame 0
    abs_pts: Fraction  # original stream PTS
    end_pts: Fraction  # relative to frame 0 (exclusive)
    duration: Fraction
    is_keyframe: bool


@dataclass(frozen=True)
class _MediaProbe:
    path: Path
    size_bytes: int
    streams: tuple[_StreamInfo, ...]
    video_stream: _StreamInfo
    audio_streams: tuple[_StreamInfo, ...]
    frames: tuple[_FrameInfo, ...]
    total_duration: Fraction
    creation_time: datetime | None
    has_dovi: bool
    max_gop_seconds: Fraction


# ---------------------------------------------------------------------------
# Generic helpers
# ---------------------------------------------------------------------------


def _floor_us_str(value: Fraction) -> str:
    """Floor a rational duration in seconds to microsecond decimal string."""
    if value <= 0:
        return "0.000000"
    micros = (value.numerator * 1_000_000) // value.denominator
    return f"{micros // 1_000_000}.{micros % 1_000_000:06d}"


def _floor_ms(value: Fraction) -> int:
    if value <= 0:
        return 0
    return (value.numerator * 1000) // value.denominator


def _parse_fraction(raw: object) -> Fraction | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text or text in {"N/A", "none"}:
        return None
    try:
        frac = Fraction(text)
    except (ValueError, ZeroDivisionError):
        return None
    return frac


def _parse_iso_datetime(raw: object) -> datetime | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    if re.fullmatch(r"\d{8}", text):
        text = f"{text[:4]}-{text[4:6]}-{text[6:8]}"
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _format_iso_datetime(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _format_bytes_short(num_bytes: int) -> str:
    if num_bytes >= 1024 ** 3:
        return f"{num_bytes / (1024 ** 3):.1f} GB"
    if num_bytes >= 1024 ** 2:
        return f"{num_bytes / (1024 ** 2):.1f} MB"
    if num_bytes >= 1024:
        return f"{num_bytes / 1024:.0f} KB"
    return f"{max(0, num_bytes)} 字节"


def _validate_safe_id(value: object, label: str) -> str:
    if not isinstance(value, str) or not _SAFE_ID_RE.fullmatch(value):
        raise SplitLongVideoError(422, "invalid_id", f"{label}无效，请重新读取后再试。")
    return value


def _resolve_state_dir(*, state_dir: str | Path | None = None, app: StudioApplication | None = None) -> Path:
    if state_dir is not None:
        return Path(state_dir).expanduser().resolve()
    store = getattr(app, "store", None) if app is not None else None
    store_dir = getattr(store, "state_dir", None) if store is not None else None
    if store_dir is not None:
        return Path(store_dir).expanduser().resolve() / "split-long-video"
    return local_media_root().resolve() / ".inbox" / "split-long-video"


@contextmanager
def _dir_lock(target_path: Path):
    """Advisory lock on the parent directory (safe across atomic os.replace)."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(target_path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _read_json_if_exists(path: Path) -> JsonRecord | None:
    if path.is_symlink():
        raise SplitLongVideoError(503, "state_unreadable", "切分记录无法读取，原片没有动。")
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except PermissionError as exc:
        raise SplitLongVideoError(403, "state_denied", "没有读取切分记录的权限，原片没有动。") from exc
    except OSError as exc:
        raise SplitLongVideoError(503, "state_unreadable", "切分记录无法读取，原片没有动。") from exc
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise SplitLongVideoError(503, "state_unreadable", "切分记录已损坏，原片没有动。") from exc
    if not isinstance(data, dict):
        raise SplitLongVideoError(503, "state_unreadable", "切分记录格式有误，原片没有动。")
    return data


def _run_cmd(cmd: Sequence[str], *, timeout: float = _SUBPROCESS_TIMEOUT_SECONDS) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(
            list(cmd),
            check=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise SplitLongVideoError(503, "tool_unavailable", "本机缺少切分视频所需的工具，原片没有动。") from exc
    except (OSError, subprocess.SubprocessError, TimeoutError) as exc:
        raise SplitLongVideoError(503, "tool_failed", "视频处理工具执行失败，原片没有动。") from exc


def _require_tool(name: str) -> str:
    resolved = shutil.which(name)
    if not resolved:
        raise SplitLongVideoError(503, "tool_unavailable", f"本机缺少所需工具，原片没有动。", details={"tool": name})
    return resolved


# ---------------------------------------------------------------------------
# Split choice persistence (default = cut, whole = skip, default = withdraw)
# ---------------------------------------------------------------------------


def _choices_path(plan_id: str, *, state_dir: str | Path | None = None, app: StudioApplication | None = None) -> Path:
    safe_plan = _validate_safe_id(plan_id, "计划编号")
    return _resolve_state_dir(state_dir=state_dir, app=app) / "choices" / f"{safe_plan}.json"


def _load_choices_unlocked(path: Path, plan_id: str) -> JsonRecord:
    data = _read_json_if_exists(path)
    if data is None:
        return {"schemaVersion": 1, "planId": plan_id, "revision": 0, "choices": {}}
    if data.get("planId") != plan_id or type(data.get("revision")) is not int or not isinstance(data.get("choices"), dict):
        raise SplitLongVideoError(503, "choices_unreadable", "切分选择记录格式有误，原片没有动。")
    choices: dict[str, str] = {}
    for asset_id, mode in data["choices"].items():
        if not isinstance(asset_id, str) or mode not in ("cut", "whole"):
            raise SplitLongVideoError(503, "choices_unreadable", "切分选择记录内容有误，原片没有动。")
        choices[asset_id] = mode
    return {"schemaVersion": 1, "planId": plan_id, "revision": data["revision"], "choices": choices}


def get_split_choices(
    plan_id: str,
    *,
    state_dir: str | Path | None = None,
    app: StudioApplication | None = None,
) -> JsonRecord:
    """Read persisted split choices for a plan. Absent assets default to 'cut'."""
    safe_plan = _validate_safe_id(plan_id, "计划编号")
    path = _choices_path(safe_plan, state_dir=state_dir, app=app)
    try:
        state = _load_choices_unlocked(path, safe_plan)
    except SplitLongVideoError as exc:
        if exc.code == "state_unreadable":
            raise SplitLongVideoError(503, "choices_unreadable", "切分选择没读到，原片没有动。") from exc
        raise
    return {
        "planId": safe_plan,
        "revision": state["revision"],
        "defaultMode": "cut",
        "choices": dict(state["choices"]),
    }


def set_split_choice(
    plan_id: str,
    asset_id: str,
    mode: Literal["cut", "whole", "default"],
    *,
    expected_revision: int | None = None,
    state_dir: str | Path | None = None,
    app: StudioApplication | None = None,
) -> JsonRecord:
    """Persist a user choice for one long video in a plan.

    mode:
      - "cut": explicitly split (same effective behavior as default/unclicked)
      - "whole": do not split, keep whole file
      - "default": withdraw explicit choice so it falls back to default ("cut")
    """
    safe_plan = _validate_safe_id(plan_id, "计划编号")
    safe_asset = _validate_safe_id(asset_id, "素材编号")
    if mode not in VALID_CHOICE_MODES:
        raise SplitLongVideoError(422, "invalid_choice", "请选择切开、不切或撤回选择。")
    path = _choices_path(safe_plan, state_dir=state_dir, app=app)
    with _dir_lock(path):
        state = _load_choices_unlocked(path, safe_plan)
        current_rev = state["revision"]
        if expected_revision is not None:
            if type(expected_revision) is not int or expected_revision != current_rev:
                raise SplitLongVideoError(409, "stale_revision", "这份切分选择已改过，请重新读取后再试。")
        choices = dict(state["choices"])
        if mode == "default":
            choices.pop(safe_asset, None)
        else:
            choices[safe_asset] = mode
        changed = choices != state["choices"]
        new_rev = current_rev + 1 if changed else current_rev
        payload = {
            "schemaVersion": 1,
            "planId": safe_plan,
            "revision": new_rev,
            "choices": choices,
        }
        if changed:
            write_json_atomic(path, payload, random_temp=True, fsync=True, cleanup="error", allow_nan=False)
    effective = "whole" if choices.get(safe_asset) == "whole" else "cut"
    return {
        "planId": safe_plan,
        "assetId": safe_asset,
        "mode": mode,
        "effectiveMode": effective,
        "revision": new_rev,
        "choices": choices,
    }


def _effective_choice(plan_id: str | None, asset_id: str | None, *, state_dir: str | Path | None = None, app: StudioApplication | None = None) -> str:
    if not plan_id or not asset_id:
        return "cut"
    choices = get_split_choices(plan_id, state_dir=state_dir, app=app)["choices"]
    return "whole" if choices.get(asset_id) == "whole" else "cut"


# ---------------------------------------------------------------------------
# Media probing (streams, exact per-frame PTS, Dolby Vision, rotation, pauses)
# ---------------------------------------------------------------------------


def _extract_rotation(stream: Mapping[str, JsonValue]) -> int:
    tags = stream.get("tags") or {}
    if isinstance(tags, Mapping) and "rotate" in tags:
        try:
            return int(round(float(tags["rotate"]))) % 360
        except (TypeError, ValueError):
            pass
    for item in stream.get("side_data_list") or ():
        if isinstance(item, Mapping) and "rotation" in item:
            try:
                return int(round(float(item["rotation"]))) % 360
            except (TypeError, ValueError):
                pass
    return 0


def _extract_dovi(stream: Mapping[str, JsonValue]) -> bool:
    for item in stream.get("side_data_list") or ():
        if not isinstance(item, Mapping):
            continue
        sd_type = str(item.get("side_data_type") or "").lower()
        if "dovi" in sd_type or "dolby" in sd_type or "dv_profile" in item:
            return True
    return False


def _parse_stream_info(raw: Mapping[str, JsonValue]) -> _StreamInfo:
    tags = raw.get("tags") or {}
    handler = ""
    creation = None
    if isinstance(tags, Mapping):
        handler = str(tags.get("handler_name") or "").strip()
        creation = _parse_iso_datetime(tags.get("creation_time"))
    width = raw.get("width")
    height = raw.get("height")
    return _StreamInfo(
        index=int(raw.get("index", 0)),
        codec_type=str(raw.get("codec_type") or "unknown"),
        codec_name=str(raw.get("codec_name") or "unknown"),
        handler_name=handler,
        pix_fmt=str(raw.get("pix_fmt") or ""),
        color_space=str(raw.get("color_space") or ""),
        color_primaries=str(raw.get("color_primaries") or ""),
        color_transfer=str(raw.get("color_transfer") or ""),
        color_range=str(raw.get("color_range") or ""),
        width=int(width) if isinstance(width, int) else None,
        height=int(height) if isinstance(height, int) else None,
        rotation=_extract_rotation(raw),
        has_dovi=_extract_dovi(raw),
        time_base=_parse_fraction(raw.get("time_base")),
        start_time=_parse_fraction(raw.get("start_time")),
        duration=_parse_fraction(raw.get("duration")),
        creation_time=creation,
    )


def _probe_streams(path: Path) -> tuple[tuple[_StreamInfo, ...], datetime | None]:
    ffprobe = _require_tool("ffprobe")
    proc = _run_cmd((ffprobe, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)))
    if proc.returncode != 0:
        raise SplitLongVideoError(422, "cut_mismatch", "无法读取这条视频的轨道信息，原片没有动。")
    try:
        payload = json.loads(proc.stdout.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SplitLongVideoError(422, "cut_mismatch", "视频轨道信息无法解析，原片没有动。") from exc
    streams = tuple(_parse_stream_info(s) for s in payload.get("streams") or ())
    fmt_tags = (payload.get("format") or {}).get("tags") or {}
    creation = _parse_iso_datetime(fmt_tags.get("creation_time")) if isinstance(fmt_tags, Mapping) else None
    if creation is None:
        for stream in streams:
            if stream.creation_time is not None:
                creation = stream.creation_time
                break
    return streams, creation


def _probe_frames(path: Path, video_stream: _StreamInfo) -> tuple[_FrameInfo, ...]:
    """Read exact per-frame presentation timestamps in display order (no frame/fps math)."""
    ffprobe = _require_tool("ffprobe")
    tb = video_stream.time_base
    # Read packets (no pixel decode = fast) and sort by exact rational PTS.
    proc = _run_cmd((
        ffprobe, "-v", "error", "-select_streams", "v:0",
        "-show_entries", "packet=pts,pts_time,duration,duration_time,flags",
        "-of", "json", str(path),
    ))
    if proc.returncode != 0:
        raise SplitLongVideoError(422, "cut_mismatch", "无法读取视频的逐帧时间信息，原片没有动。")
    try:
        packets = json.loads(proc.stdout.decode("utf-8")).get("packets") or []
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SplitLongVideoError(422, "cut_mismatch", "逐帧时间信息无法解析，原片没有动。") from exc
    entries: list[tuple[Fraction, Fraction | None, bool]] = []
    for pkt in packets:
        raw_pts = pkt.get("pts")
        if tb is not None and raw_pts is not None:
            abs_pts = Fraction(int(raw_pts)) * tb
        else:
            parsed = _parse_fraction(pkt.get("pts_time"))
            if parsed is None:
                continue
            abs_pts = parsed
        raw_dur = pkt.get("duration")
        if tb is not None and raw_dur is not None:
            dur = Fraction(int(raw_dur)) * tb
        else:
            dur = _parse_fraction(pkt.get("duration_time"))
        is_key = "K" in str(pkt.get("flags") or "")
        entries.append((abs_pts, dur, is_key))
    if not entries:
        raise SplitLongVideoError(422, "cut_mismatch", "这条视频里没有读到可用画面帧，原片没有动。")
    entries.sort(key=lambda item: item[0])

    # Respect stream start_time if packets before edit-list start exist.
    stream_start = video_stream.start_time
    if stream_start is not None:
        visible = [item for item in entries if item[0] >= stream_start - Fraction(1, 1_000_000)]
        if visible:
            entries = visible

    base_pts = entries[0][0]
    fallback_dur = next((d for _, d, _ in entries if d is not None and d > 0), None)
    if fallback_dur is None and len(entries) >= 2:
        fallback_dur = entries[1][0] - entries[0][0]
    if fallback_dur is None or fallback_dur <= 0:
        fallback_dur = Fraction(1, 30)

    frames: list[_FrameInfo] = []
    for idx, (abs_pts, dur, is_key) in enumerate(entries):
        rel_pts = abs_pts - base_pts
        if idx + 1 < len(entries):
            next_rel = entries[idx + 1][0] - base_pts
            step = next_rel - rel_pts
            if step <= 0:
                step = dur if dur and dur > 0 else fallback_dur
        else:
            step = dur if dur and dur > 0 else fallback_dur
        frames.append(_FrameInfo(
            index=idx,
            pts=rel_pts,
            abs_pts=abs_pts,
            end_pts=rel_pts + step,
            duration=step,
            is_keyframe=is_key,
        ))
    return tuple(frames)


def _probe_media(source: Path) -> _MediaProbe:
    path = Path(source).expanduser().resolve()
    if not path.is_file():
        raise SplitLongVideoError(404, "source_missing", "找不到这条视频文件，原片没有动。")
    streams, creation = _probe_streams(path)
    video_streams = [s for s in streams if s.codec_type == "video"]
    if not video_streams:
        raise SplitLongVideoError(422, "cut_mismatch", "这条文件里没有画面轨，不能切分。")
    video = video_streams[0]
    audio = tuple(s for s in streams if s.codec_type == "audio")
    frames = _probe_frames(path, video)
    total_duration = frames[-1].end_pts
    kf_pts = [f.pts for f in frames if f.is_keyframe]
    max_gop = Fraction(0)
    if len(kf_pts) >= 2:
        max_gop = max(b - a for a, b in zip(kf_pts, kf_pts[1:]))
    elif total_duration > 0:
        max_gop = min(total_duration, Fraction(2, 1))
    return _MediaProbe(
        path=path,
        size_bytes=path.stat().st_size,
        streams=streams,
        video_stream=video,
        audio_streams=audio,
        frames=frames,
        total_duration=total_duration,
        creation_time=creation,
        has_dovi=any(s.has_dovi for s in streams),
        max_gop_seconds=max_gop,
    )


def _detect_pauses(
    source: Path,
    probe: _MediaProbe,
    *,
    noise_db: float = DEFAULT_SILENCE_NOISE_DB,
    min_duration: float = DEFAULT_SILENCE_MIN_DURATION,
) -> list[tuple[Fraction, Fraction]]:
    """Detect audio pause windows via ffmpeg silencedetect."""
    if not probe.audio_streams:
        return []
    ffmpeg = _require_tool("ffmpeg")
    proc = _run_cmd((
        ffmpeg, "-nostats", "-hide_banner", "-loglevel", "info",
        "-i", str(source),
        "-map", "0:a:0",
        "-af", f"silencedetect=noise={noise_db}dB:d={min_duration}",
        "-f", "null", "-",
    ))
    text = proc.stderr.decode("utf-8", errors="replace")
    pauses: list[tuple[Fraction, Fraction]] = []
    pending_start: Fraction | None = None
    for line in text.splitlines():
        m_start = _SILENCE_START_RE.search(line)
        if m_start:
            pending_start = _parse_fraction(m_start.group(1))
            continue
        m_end = _SILENCE_END_RE.search(line)
        if m_end and pending_start is not None:
            end = _parse_fraction(m_end.group(1))
            if end is not None and end > pending_start:
                pauses.append((pending_start, end))
            pending_start = None
    if pending_start is not None and probe.total_duration > pending_start:
        pauses.append((pending_start, probe.total_duration))
    return pauses


def _frame_index_for_pts(frames: Sequence[_FrameInfo], target_pts: Fraction) -> int:
    """Map a rational timestamp to the exact frame index (without frame / fps)."""
    if target_pts <= frames[0].pts:
        return 0
    if target_pts >= frames[-1].end_pts:
        return len(frames)
    lo, hi = 0, len(frames) - 1
    while lo < hi:
        mid = (lo + hi) // 2
        if frames[mid].end_pts <= target_pts:
            lo = mid + 1
        else:
            hi = mid
    return lo


def _normalize_ranges(raw_ranges: Sequence[JsonValue], probe: _MediaProbe) -> list[tuple[int, int, bool]]:
    """Normalize input ranges to (start_frame, end_frame_exclusive, exact_flag)."""
    if not isinstance(raw_ranges, Sequence) or isinstance(raw_ranges, (str, bytes)) or not raw_ranges:
        raise SplitLongVideoError(422, "cut_mismatch", "没有给出有效的切分段，原片没有动。")
    frames = probe.frames
    total = len(frames)
    normalized: list[tuple[int, int, bool]] = []
    for item in raw_ranges:
        exact = False
        if isinstance(item, Mapping):
            exact = bool(item.get("exact") or item.get("locked"))
            if "startFrame" in item and "endFrame" in item:
                sf, ef = item["startFrame"], item["endFrame"]
                if type(sf) is not int or type(ef) is not int:
                    raise SplitLongVideoError(422, "cut_mismatch", "切分帧号必须是整数，原片没有动。")
                start_f, end_f = sf, ef
                exact = True if "exact" not in item else bool(item["exact"])
            elif "startMs" in item and "endMs" in item:
                sm, em = item["startMs"], item["endMs"]
                if isinstance(sm, bool) or isinstance(em, bool) or not isinstance(sm, (int, float)) or not isinstance(em, (int, float)):
                    raise SplitLongVideoError(422, "cut_mismatch", "切分时间格式不对，原片没有动。")
                start_f = _frame_index_for_pts(frames, Fraction(int(round(sm)), 1000))
                end_f = _frame_index_for_pts(frames, Fraction(int(round(em)), 1000))
            else:
                raise SplitLongVideoError(422, "cut_mismatch", "切分段缺少起止帧或起止时间，原片没有动。")
        elif isinstance(item, (tuple, list)) and len(item) == 2:
            sf, ef = item
            if type(sf) is not int or type(ef) is not int:
                raise SplitLongVideoError(422, "cut_mismatch", "切分帧号必须是整数，原片没有动。")
            start_f, end_f = sf, ef
            exact = True
        else:
            raise SplitLongVideoError(422, "cut_mismatch", "切分段格式不对，原片没有动。")
        if start_f < 0 or end_f > total or start_f >= end_f:
            raise SplitLongVideoError(
                422, "cut_mismatch", "切分段超出视频范围或为空，原片没有动。",
                details={"startFrame": start_f, "endFrame": end_f, "totalFrames": total},
            )
        normalized.append((start_f, end_f, exact))
    return normalized


def _validate_contiguous_and_limit(bounds: Sequence[int], probe: _MediaProbe) -> None:
    frames = probe.frames
    total = len(frames)
    if len(bounds) < 2 or bounds[0] != 0 or bounds[-1] != total:
        raise SplitLongVideoError(
            422, "cut_mismatch", "切分段没有完整覆盖整条视频，已退回重分，原片没有动。",
            details={"bounds": list(bounds), "totalFrames": total},
        )
    for idx in range(len(bounds) - 1):
        sf, ef = bounds[idx], bounds[idx + 1]
        if sf >= ef:
            raise SplitLongVideoError(
                422, "cut_mismatch", "切分段顺序有误或有重叠，已退回重分，原片没有动。",
                details={"segment": idx + 1, "startFrame": sf, "endFrame": ef},
            )
        seg_duration = frames[ef - 1].end_pts - frames[sf].pts
        if seg_duration > MAX_SEGMENT_SECONDS:
            raise SplitLongVideoError(
                422, "cut_mismatch", "有一段超过 2 分钟，已退回重分，原片没有动。",
                details={
                    "segment": idx + 1,
                    "durationMs": _floor_ms(seg_duration),
                    "maxMs": MAX_SEGMENT_MS,
                },
            )


def _snap_internal_bounds_to_pauses(
    bounds: list[int],
    exact_flags: Sequence[bool],
    probe: _MediaProbe,
    pauses: Sequence[tuple[Fraction, Fraction]],
    window: Fraction,
) -> tuple[list[int], list[bool]]:
    frames = probe.frames
    snapped_flags = [False] * len(bounds)
    if not pauses or len(bounds) <= 2:
        return bounds, snapped_flags
    result = list(bounds)
    for i in range(1, len(result) - 1):
        # Respect explicit locked/exact boundaries.
        if exact_flags[i - 1] and exact_flags[i]:
            continue
        cur = result[i]
        cur_pts = frames[cur].pts
        lo_frame = result[i - 1] + 1
        hi_frame = result[i + 1] - 1
        if lo_frame > hi_frame:
            continue
        best: tuple[Fraction, int] | None = None
        for p_start, p_end in pauses:
            if p_end < cur_pts - window or p_start > cur_pts + window:
                continue
            mid = (p_start + p_end) / 2
            # Search frames strictly inside this pause.
            cand = _frame_index_for_pts(frames, mid)
            cand = max(lo_frame, min(hi_frame, cand))
            cand_pts = frames[cand].pts
            if not (p_start <= cand_pts <= p_end):
                # Try nearest frame inside pause within [lo_frame, hi_frame].
                inside = [f.index for f in frames[lo_frame : hi_frame + 1] if p_start <= f.pts <= p_end]
                if not inside:
                    continue
                cand = min(inside, key=lambda idx: abs(frames[idx].pts - mid))
                cand_pts = frames[cand].pts
            if abs(cand_pts - cur_pts) > window:
                continue
            left_dur = frames[cand - 1].end_pts - frames[result[i - 1]].pts
            right_dur = frames[result[i + 1] - 1].end_pts - frames[cand].pts
            if left_dur > MAX_SEGMENT_SECONDS or right_dur > MAX_SEGMENT_SECONDS:
                continue
            score = abs(cand_pts - cur_pts)
            if best is None or score < best[0]:
                best = (score, cand)
        if best is not None:
            result[i] = best[1]
            snapped_flags[i] = True
    return result, snapped_flags


def _build_plan_segments(
    bounds: Sequence[int],
    snapped_flags: Sequence[bool],
    probe: _MediaProbe,
    source_asset_id: str,
) -> list[JsonRecord]:
    frames = probe.frames
    kf_indices = [f.index for f in frames if f.is_keyframe]
    segments: list[JsonRecord] = []
    for idx in range(len(bounds) - 1):
        sf = bounds[idx]
        ef = bounds[idx + 1]
        start_pts = frames[sf].pts
        end_pts = frames[ef - 1].end_pts
        preceding_kf = max((k for k in kf_indices if k <= sf), default=0)
        lead_pts = max(Fraction(0), start_pts - frames[preceding_kf].pts)
        captured_at = None
        if probe.creation_time is not None:
            captured_at = _format_iso_datetime(probe.creation_time + timedelta(seconds=float(start_pts)))
        segments.append({
            "no": idx + 1,
            "sourceAssetId": source_asset_id,
            "startFrame": sf,
            "endFrame": ef,
            "lastFrame": ef - 1,
            "frameCount": ef - sf,
            "startMs": _floor_ms(start_pts),
            "endMs": _floor_ms(end_pts),
            "durationMs": _floor_ms(end_pts - start_pts),
            "startSec": _floor_us_str(start_pts),
            "durationSec": _floor_us_str(end_pts - start_pts),
            "leadMs": _floor_ms(lead_pts),
            "snappedToPause": bool(snapped_flags[idx]),
            "capturedAt": captured_at,
        })
    return segments


# ---------------------------------------------------------------------------
# Public: plan_split
# ---------------------------------------------------------------------------


def plan_split(
    source_path: str | Path,
    ranges: Sequence[JsonValue],
    *,
    asset_id: str | None = None,
    plan_id: str | None = None,
    snap_to_pause: bool = True,
    pause_window_seconds: float = float(DEFAULT_PAUSE_WINDOW_SECONDS),
    state_dir: str | Path | None = None,
    app: StudioApplication | None = None,
) -> JsonRecord:
    """Validate and compute exact-frame split plan without modifying any file.

    Returns 422 cut_mismatch if any segment exceeds 2 minutes or ranges do not
    contiguously cover the entire video.
    """
    probe = _probe_media(Path(source_path))
    source_asset_id = asset_id or hashlib.sha256(str(probe.path).encode("utf-8")).hexdigest()[:12]
    normalized = _normalize_ranges(ranges, probe)

    # Check contiguity strictly from input pairs.
    bounds = [normalized[0][0]]
    exact_flags = [normalized[0][2]]
    for idx, (sf, ef, exact) in enumerate(normalized):
        if idx > 0 and sf != bounds[-1]:
            raise SplitLongVideoError(
                422, "cut_mismatch", "切分段之间有空隙或重叠，已退回重分，原片没有动。",
                details={"segment": idx + 1, "expectedStartFrame": bounds[-1], "actualStartFrame": sf},
            )
        bounds.append(ef)
        exact_flags.append(exact)

    _validate_contiguous_and_limit(bounds, probe)

    snapped_flags = [False] * len(bounds)
    pauses: list[tuple[Fraction, Fraction]] = []
    if snap_to_pause and any(not flag for flag in exact_flags[1:-1]):
        pauses = _detect_pauses(probe.path, probe)
        window = _parse_fraction(str(pause_window_seconds)) or DEFAULT_PAUSE_WINDOW_SECONDS
        bounds, snapped_flags = _snap_internal_bounds_to_pauses(bounds, exact_flags, probe, pauses, window)
        _validate_contiguous_and_limit(bounds, probe)

    effective_mode = _effective_choice(plan_id, asset_id, state_dir=state_dir, app=app)
    segments = _build_plan_segments(bounds, snapped_flags, probe, source_asset_id)
    return {
        "assetId": source_asset_id,
        "planId": plan_id,
        "mode": effective_mode,
        "totalFrames": len(probe.frames),
        "totalDurationMs": _floor_ms(probe.total_duration),
        "maxSegmentMs": MAX_SEGMENT_MS,
        "maxGopMs": _floor_ms(probe.max_gop_seconds),
        "segmentCount": len(segments),
        "pausesFound": len(pauses),
        "segments": segments,
        "streams": [
            {
                "index": s.index,
                "codecType": s.codec_type,
                "codecName": s.codec_name,
                "handlerName": s.handler_name,
            }
            for s in probe.streams
        ],
    }


# ---------------------------------------------------------------------------
# MP4/MOV exact play-range trimming (ref-exact-cut/exact.py)
# ---------------------------------------------------------------------------


def _iter_boxes(buf: bytes | bytearray, start: int, end: int):
    pos = start
    while pos + 8 <= end:
        size, box_type = struct.unpack(">I4s", buf[pos : pos + 8])
        hdr = 8
        if size == 1:
            if pos + 16 > end:
                break
            size = struct.unpack(">Q", buf[pos + 8 : pos + 16])[0]
            hdr = 16
        elif size == 0:
            size = end - pos
        if size < hdr or pos + size > end:
            break
        yield box_type, pos + hdr, pos + size
        pos += size


def _find_boxes(buf: bytes | bytearray, start: int, end: int, *path: str):
    target = path[0].encode("ascii")
    for box_type, body_start, body_end in _iter_boxes(buf, start, end):
        if box_type == target:
            if len(path) == 1:
                yield body_start, body_end
            else:
                yield from _find_boxes(buf, body_start, body_end, *path[1:])


def _trim_mp4_play_range(path: Path, duration: Fraction) -> None:
    """Update only mvhd/tkhd/elst durations; sample data stays untouched."""
    buf = bytearray(path.read_bytes())
    movie_scale = MOVIE_TIMESCALE
    mvhd_boxes = list(_find_boxes(buf, 0, len(buf), "moov", "mvhd"))
    if not mvhd_boxes:
        raise SplitLongVideoError(422, "cut_mismatch", "输出视频缺少播放范围信息，原片没有动。")
    for x, _ in mvhd_boxes:
        version = buf[x]
        scale_off = x + (20 if version else 12)
        dur_off = x + (24 if version else 16)
        movie_scale = struct.unpack(">I", buf[scale_off : scale_off + 4])[0]
        if movie_scale <= 0:
            raise SplitLongVideoError(422, "cut_mismatch", "输出视频时间刻度异常，原片没有动。")
        want = int(duration * movie_scale)
        struct.pack_into(">Q" if version else ">I", buf, dur_off, want)

    want = int(duration * movie_scale)
    for tx, ty in list(_find_boxes(buf, 0, len(buf), "moov", "trak")):
        for hx, _ in _find_boxes(buf, tx, ty, "tkhd"):
            version = buf[hx]
            struct.pack_into(">Q" if version else ">I", buf, hx + (28 if version else 20), want)
        for ex, _ in _find_boxes(buf, tx, ty, "edts", "elst"):
            version = buf[ex]
            entry_count = struct.unpack(">I", buf[ex + 4 : ex + 8])[0]
            step = 20 if version else 12
            dur_len = 8 if version else 4
            fmt = ">Q" if version else ">I"
            left = want
            for i in range(entry_count):
                at = ex + 8 + i * step
                cur = struct.unpack(fmt, buf[at : at + dur_len])[0]
                new_dur = left if i == entry_count - 1 else min(cur, left)
                struct.pack_into(fmt, buf, at, max(0, new_dur))
                left = max(0, left - new_dur)

    write_bytes_atomic(path, bytes(buf), random_temp=True, fsync=True, cleanup="error")


# ---------------------------------------------------------------------------
# Cut backends + readback verification
# ---------------------------------------------------------------------------


def _select_backend(backend: str | None) -> str:
    if backend in ("ffmpeg", "avconvert"):
        _require_tool(backend)
        return backend
    if backend not in (None, "auto"):
        raise SplitLongVideoError(422, "invalid_backend", "不支持这种切分方式，原片没有动。")
    if sys.platform == "darwin" and shutil.which("avconvert"):
        return "avconvert"
    _require_tool("ffmpeg")
    return "ffmpeg"


def _cut_with_ffmpeg(
    source: Path,
    dest: Path,
    probe: _MediaProbe,
    start_pts: Fraction,
    duration: Fraction,
    captured_at: str | None,
) -> None:
    ffmpeg = _require_tool("ffmpeg")
    base_args = [
        ffmpeg, "-v", "error", "-y",
        "-ss", _floor_us_str(start_pts),
        "-i", str(source),
    ]
    tail_args = [
        "-c", "copy",
        "-t", _floor_us_str(duration),
        "-map_metadata", "0",
        "-movie_timescale", str(MOVIE_TIMESCALE),
        "-movflags", "+faststart",
    ]
    if probe.has_dovi:
        tail_args.extend(["-strict", "unofficial"])
    if captured_at:
        tail_args.extend(["-metadata", f"creation_time={captured_at}"])
    tail_args.append(str(dest))

    # First keep every track (including camera metadata / data tracks).
    proc = _run_cmd((*base_args, "-map", "0", *tail_args))
    if proc.returncode != 0:
        # Container rejected one or more auxiliary data tracks; keep all video/audio/subtitle.
        dest.unlink(missing_ok=True)
        proc = _run_cmd((*base_args, "-map", "0:v", "-map", "0:a?", "-map", "0:s?", *tail_args))
        if proc.returncode != 0:
            detail = proc.stderr.decode("utf-8", errors="replace").strip()[:200]
            raise SplitLongVideoError(
                422, "cut_mismatch", "无损切分失败，原片没有动。",
                details={"stderr": detail},
            )
    _trim_mp4_play_range(dest, duration)


def _cut_with_avconvert(
    source: Path,
    dest: Path,
    start_pts: Fraction,
    duration: Fraction,
) -> None:
    avconvert = _require_tool("avconvert")
    proc = _run_cmd((
        avconvert,
        "--preset", "PresetPassthrough",
        "--disableMetadataFilter",
        "--source", str(source),
        "--output", str(dest),
        "--start", _floor_us_str(start_pts),
        "--duration", _floor_us_str(duration),
        "--replace",
    ))
    if proc.returncode != 0 or not dest.is_file():
        detail = proc.stderr.decode("utf-8", errors="replace").strip()[:200]
        raise SplitLongVideoError(
            422, "cut_mismatch", "系统无损切分失败，原片没有动。",
            details={"stderr": detail},
        )


@dataclass(frozen=True)
class _PacketSig:
    pts_ticks: int
    dts_ticks: int
    duration_ticks: int
    size: int
    md5: str


def _parse_framemd5_packets(stdout: bytes) -> tuple[Fraction, list[_PacketSig]]:
    tb = Fraction(1, 1)
    packets: list[_PacketSig] = []
    for line in stdout.decode("utf-8", errors="replace").splitlines():
        if not line:
            continue
        if line.startswith("#"):
            m_tb = _FRAMEMD5_TB_RE.match(line.strip())
            if m_tb:
                parsed = _parse_fraction(m_tb.group(1))
                if parsed is not None and parsed > 0:
                    tb = parsed
            continue
        match = _FRAMEMD5_FULL_RE.match(line)
        if match:
            packets.append(_PacketSig(
                pts_ticks=int(match.group(2)),
                dts_ticks=int(match.group(1)),
                duration_ticks=int(match.group(3)),
                size=int(match.group(4)),
                md5=match.group(5).lower(),
            ))
    packets.sort(key=lambda p: (p.pts_ticks, p.dts_ticks))
    return tb, packets


def _packet_md5s(path: Path) -> tuple[Fraction, list[_PacketSig]]:
    """Hash compressed video packets in display order without decoding pixels."""
    ffmpeg = _require_tool("ffmpeg")
    proc = _run_cmd((ffmpeg, "-v", "error", "-i", str(path), "-map", "0:v:0", "-c", "copy", "-f", "framemd5", "-"))
    if proc.returncode != 0:
        raise SplitLongVideoError(422, "cut_mismatch", "切完后无法读取视频数据包，已放弃发布，原片没有动。")
    return _parse_framemd5_packets(proc.stdout)


def _decode_window_md5s(
    path: Path,
    *,
    start_sec: Fraction | None = None,
    max_frames: int | None = None,
) -> list[str]:
    """Decode only the requested edge window and return per-frame MD5 digests."""
    ffmpeg = _require_tool("ffmpeg")
    args = [ffmpeg, "-v", "error"]
    if start_sec is not None and start_sec > 0:
        args.extend(["-ss", _floor_us_str(start_sec)])
    args.extend(["-i", str(path), "-map", "0:v:0", "-fps_mode", "passthrough"])
    if max_frames is not None:
        args.extend(["-frames:v", str(max(1, max_frames))])
    args.extend(["-f", "framemd5", "-"])
    proc = _run_cmd(args)
    if proc.returncode != 0:
        raise SplitLongVideoError(422, "cut_mismatch", "切完后无法读回画面帧，已放弃发布，原片没有动。")
    digests: list[str] = []
    for line in proc.stdout.decode("utf-8", errors="replace").splitlines():
        if not line or line.startswith("#"):
            continue
        match = _FRAMEMD5_LINE_RE.match(line)
        if match:
            digests.append(match.group(1).lower())
    return digests


def _gop_frame_window(probe: _MediaProbe) -> int:
    """Number of frames spanning one keyframe interval (capped for sparse-GOP files)."""
    gop_sec = max(probe.max_gop_seconds, Fraction(1, 1))
    gop_sec = min(gop_sec, Fraction(10, 1))
    # Approximate count from real frame timestamps (never frame / fps).
    avg_dur = probe.total_duration / max(1, len(probe.frames))
    if avg_dur <= 0:
        return 1
    return max(1, int((gop_sec + avg_dur - Fraction(1, 1_000_000)) // avg_dur))


def _visible_part_packets(
    part_pkts: Sequence[_PacketSig],
    part_tb: Fraction,
    part_streams: Sequence[_StreamInfo],
) -> list[_PacketSig]:
    """Return compressed packets at or after the part's displayed start timestamp."""
    part_videos = [s for s in part_streams if s.codec_type == "video"]
    vis_start = (part_videos[0].start_time if part_videos and part_videos[0].start_time is not None else Fraction(0))
    # Convert displayed start time to packet time_base ticks (allow tiny rounding slack).
    start_ticks = vis_start / part_tb if part_tb > 0 else Fraction(0)
    visible = [p for p in part_pkts if Fraction(p.pts_ticks) >= start_ticks - Fraction(1, 100)]
    return visible if visible else list(part_pkts)


def _decode_source_edge_windows(
    source: Path,
    probe: _MediaProbe,
    segments: Sequence[JsonRecord],
    gop_frames: int,
) -> tuple[dict[tuple[int, int], list[str]], int]:
    """Decode each source boundary window at most once and cache exact frame slices."""
    cache: dict[tuple[int, int], list[str]] = {}
    needed_ranges: list[tuple[int, int]] = []
    for seg in segments:
        sf, ef = seg["startFrame"], seg["endFrame"]
        count = ef - sf
        if count <= 2 * gop_frames:
            needed_ranges.append((sf, ef))
        else:
            needed_ranges.append((sf, sf + gop_frames))
            needed_ranges.append((ef - gop_frames, ef))

    # Merge overlapping/adjacent ranges so shared cut boundaries are decoded only once.
    needed_ranges.sort()
    merged: list[tuple[int, int]] = []
    for start_f, end_f in needed_ranges:
        if merged and start_f <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end_f))
        else:
            merged.append((start_f, end_f))

    decoded_count = 0
    window_data: dict[tuple[int, int], list[str]] = {}
    for start_f, end_f in merged:
        length = end_f - start_f
        start_sec = probe.frames[start_f].pts if start_f > 0 else None
        md5s = _decode_window_md5s(source, start_sec=start_sec, max_frames=length)
        decoded_count += len(md5s)
        if len(md5s) != length:
            raise SplitLongVideoError(
                422, "cut_mismatch", "原片切点附近画面帧读回不完整，原片没有动。",
                details={"startFrame": start_f, "endFrame": end_f, "expected": length, "actual": len(md5s)},
            )
        window_data[(start_f, end_f)] = md5s

    def _slice_for(req_start: int, req_end: int) -> list[str]:
        for (ws, we), vals in window_data.items():
            if ws <= req_start and req_end <= we:
                return vals[req_start - ws : req_end - ws]
        raise SplitLongVideoError(422, "cut_mismatch", "原片切点窗口缺失，原片没有动。")

    for seg in segments:
        sf, ef = seg["startFrame"], seg["endFrame"]
        count = ef - sf
        if count <= 2 * gop_frames:
            cache[(sf, ef)] = _slice_for(sf, ef)
        else:
            cache[(sf, sf + gop_frames)] = _slice_for(sf, sf + gop_frames)
            cache[(ef - gop_frames, ef)] = _slice_for(ef - gop_frames, ef)
    return cache, decoded_count


def _verify_cut_part(
    *,
    source_probe: _MediaProbe,
    part_path: Path,
    seg: JsonRecord,
    src_pkts: Sequence[_PacketSig],
    src_edge_cache: Mapping[tuple[int, int], list[str]],
    gop_frames: int,
    verify_full_sequence: bool,
) -> tuple[list[_StreamInfo], list[str], str, str, int]:
    """Shared verification used by BOTH ffmpeg and avconvert backends.

    Verifies:
    1. Codec/color/Dolby Vision/rotation metadata & A/V start offset < 1 frame.
    2. Compressed packet sequence (no decode) matches source packets for the segment.
    3. Decoded head/tail keyframe windows match source frames identically.
    """
    no = seg["no"]
    sf, ef = seg["startFrame"], seg["endFrame"]
    expected_count = ef - sf

    part_streams, _ = _probe_streams(part_path)
    _verify_part_metadata(source_probe, part_streams, part_path)

    # 1. Compressed packet check (fast, zero decode).
    part_tb, part_pkts = _packet_md5s(part_path)
    visible_pkts = _visible_part_packets(part_pkts, part_tb, part_streams)
    if len(visible_pkts) < expected_count:
        raise SplitLongVideoError(
            422, "cut_mismatch", "切出分段的帧数和预期不符，已放弃发布，原片没有动。",
            details={"segment": no, "expectedFrames": expected_count, "actualFrames": len(visible_pkts)},
        )
    part_pkt_slice = visible_pkts[:expected_count]
    part_pkt_md5s = [p.md5 for p in part_pkt_slice]
    if verify_full_sequence:
        expected_pkt_md5s = [p.md5 for p in src_pkts[sf:ef]]
        if part_pkt_md5s != expected_pkt_md5s:
            raise SplitLongVideoError(
                422, "cut_mismatch", "切出分段的数据包和原片不一致，已放弃发布，原片没有动。",
                details={"segment": no, "startFrame": sf, "endFrame": ef},
            )

    # 2. Edge-only pixel decode check (proves edit list cuts at the exact frame!).
    decoded_count = 0
    if expected_count <= 2 * gop_frames:
        part_md5s = _decode_window_md5s(part_path)
        decoded_count += len(part_md5s)
        if len(part_md5s) != expected_count:
            raise SplitLongVideoError(
                422, "cut_mismatch", "切出分段的显示帧数和预期不符，已放弃发布，原片没有动。",
                details={"segment": no, "expectedFrames": expected_count, "actualFrames": len(part_md5s)},
            )
        if verify_full_sequence:
            want_md5s = src_edge_cache[(sf, ef)]
            if part_md5s[0] != want_md5s[0] or part_md5s[-1] != want_md5s[-1]:
                raise SplitLongVideoError(
                    422, "cut_mismatch", "切出分段的首尾帧和原片不一致，已放弃发布，原片没有动。",
                    details={"segment": no, "startFrame": sf, "endFrame": ef},
                )
            if part_md5s != want_md5s:
                raise SplitLongVideoError(
                    422, "cut_mismatch", "切出分段的画面帧和原片不一致，已放弃发布，原片没有动。",
                    details={"segment": no, "startFrame": sf, "endFrame": ef},
                )
        first_md5, last_md5 = part_md5s[0], part_md5s[-1]
    else:
        head_md5s = _decode_window_md5s(part_path, max_frames=gop_frames)
        decoded_count += len(head_md5s)
        if len(head_md5s) != gop_frames:
            raise SplitLongVideoError(
                422, "cut_mismatch", "切出分段开头画面帧读回不完整，已放弃发布，原片没有动。",
                details={"segment": no, "expectedFrames": gop_frames, "actualFrames": len(head_md5s)},
            )
        tail_start_rel = source_probe.frames[ef - gop_frames].pts - source_probe.frames[sf].pts
        tail_md5s = _decode_window_md5s(part_path, start_sec=tail_start_rel)
        decoded_count += len(tail_md5s)
        if len(tail_md5s) != gop_frames:
            raise SplitLongVideoError(
                422, "cut_mismatch", "切出分段结尾画面帧读回不完整，已放弃发布，原片没有动。",
                details={"segment": no, "expectedFrames": gop_frames, "actualFrames": len(tail_md5s)},
            )
        if verify_full_sequence:
            want_head = src_edge_cache[(sf, sf + gop_frames)]
            want_tail = src_edge_cache[(ef - gop_frames, ef)]
            if head_md5s[0] != want_head[0] or head_md5s != want_head:
                raise SplitLongVideoError(
                    422, "cut_mismatch", "切出分段开头关键帧窗口和原片不一致，已放弃发布，原片没有动。",
                    details={"segment": no, "startFrame": sf, "endFrame": sf + gop_frames},
                )
            if tail_md5s[-1] != want_tail[-1] or tail_md5s != want_tail:
                raise SplitLongVideoError(
                    422, "cut_mismatch", "切出分段结尾关键帧窗口和原片不一致，已放弃发布，原片没有动。",
                    details={"segment": no, "startFrame": ef - gop_frames, "endFrame": ef},
                )
        first_md5, last_md5 = head_md5s[0], tail_md5s[-1]

    return part_streams, part_pkt_md5s, first_md5, last_md5, decoded_count


def _frame_md5s(path: Path, *, raw: bool = False) -> list[str]:
    ffmpeg = _require_tool("ffmpeg")
    args = [ffmpeg, "-v", "error"]
    if raw:
        args.extend(["-ignore_editlist", "1"])
    args.extend(["-i", str(path), "-map", "0:v:0", "-fps_mode", "passthrough", "-f", "framemd5", "-"])
    proc = _run_cmd(args)
    if proc.returncode != 0:
        raise SplitLongVideoError(422, "cut_mismatch", "切完后无法读回画面帧，已放弃发布，原片没有动。")
    digests: list[str] = []
    for line in proc.stdout.decode("utf-8", errors="replace").splitlines():
        if not line or line.startswith("#"):
            continue
        match = _FRAMEMD5_LINE_RE.match(line)
        if match:
            digests.append(match.group(1).lower())
    return digests


def _dropped_tracks(source_streams: Sequence[_StreamInfo], part_streams: Sequence[_StreamInfo]) -> list[JsonRecord]:
    remaining: dict[tuple[str, str, str], int] = {}
    remaining_by_type: dict[tuple[str, str], int] = {}
    for s in part_streams:
        key = (s.codec_type, s.codec_name, s.handler_name)
        remaining[key] = remaining.get(key, 0) + 1
        tkey = (s.codec_type, s.codec_name)
        remaining_by_type[tkey] = remaining_by_type.get(tkey, 0) + 1

    dropped: list[JsonRecord] = []
    for s in source_streams:
        key = (s.codec_type, s.codec_name, s.handler_name)
        if remaining.get(key, 0) > 0:
            remaining[key] -= 1
            remaining_by_type[(s.codec_type, s.codec_name)] -= 1
            continue
        tkey = (s.codec_type, s.codec_name)
        if remaining_by_type.get(tkey, 0) > 0:
            remaining_by_type[tkey] -= 1
            continue
        dropped.append({
            "index": s.index,
            "codecType": s.codec_type,
            "codecName": s.codec_name,
            "handlerName": s.handler_name,
            "reason": "container_unsupported",
        })
    return dropped


def _verify_part_metadata(source: _MediaProbe, part_streams: Sequence[_StreamInfo], part_path: Path) -> None:
    part_videos = [s for s in part_streams if s.codec_type == "video"]
    if not part_videos:
        raise SplitLongVideoError(422, "cut_mismatch", "切出的分段缺少画面轨，原片没有动。")
    sv = source.video_stream
    pv = part_videos[0]
    checks = (
        ("codec_name", sv.codec_name, pv.codec_name),
        ("pix_fmt", sv.pix_fmt, pv.pix_fmt),
        ("color_space", sv.color_space, pv.color_space),
        ("color_primaries", sv.color_primaries, pv.color_primaries),
        ("color_transfer", sv.color_transfer, pv.color_transfer),
        ("width", sv.width, pv.width),
        ("height", sv.height, pv.height),
        ("rotation", sv.rotation, pv.rotation),
        ("dovi", sv.has_dovi, pv.has_dovi),
    )
    for field_name, want, got in checks:
        if want != got:
            raise SplitLongVideoError(
                422, "cut_mismatch", "切出分段的编码、色彩或方向和原片不一致，原片没有动。",
                details={"field": field_name, "expected": want, "actual": got, "part": part_path.name},
            )

    # Audio/video start offset must be strictly less than one frame duration.
    part_audios = [s for s in part_streams if s.codec_type == "audio"]
    if part_audios and pv.start_time is not None:
        frame_dur = source.frames[0].duration
        for pa in part_audios:
            if pa.start_time is None:
                continue
            drift = abs(pa.start_time - pv.start_time)
            if drift >= frame_dur + Fraction(1, 100_000):
                raise SplitLongVideoError(
                    422, "cut_mismatch", "切出分段的音画起点相差超过一帧，原片没有动。",
                    details={"driftMs": float(drift * 1000), "frameMs": float(frame_dur * 1000)},
                )


def _measure_lead_ms(part_path: Path, source_frames: Sequence[_FrameInfo], start_frame: int) -> int:
    """Measure extra stored head frames before the displayed startFrame."""
    ffprobe = _require_tool("ffprobe")
    proc = _run_cmd((
        ffprobe, "-v", "error", "-select_streams", "v:0",
        "-show_entries", "packet=pts_time",
        "-read_intervals", "%+#2",
        "-of", "json", str(part_path),
    ))
    if proc.returncode == 0:
        try:
            packets = json.loads(proc.stdout.decode("utf-8")).get("packets") or []
            pts_values = [p for p in (_parse_fraction(pkt.get("pts_time")) for pkt in packets) if p is not None]
            if pts_values:
                min_pts = min(pts_values)
                if min_pts < 0:
                    return _floor_ms(-min_pts)
        except (UnicodeDecodeError, json.JSONDecodeError):
            pass
    # Fallback to theoretical GOP lead from source keyframe table.
    kf_idx = max((f.index for f in source_frames if f.is_keyframe and f.index <= start_frame), default=0)
    return _floor_ms(max(Fraction(0), source_frames[start_frame].pts - source_frames[kf_idx].pts))


# ---------------------------------------------------------------------------
# Pre-flight checks: in-use (409) & disk space (507)
# ---------------------------------------------------------------------------


def _check_not_in_use(
    asset_id: str | None,
    *,
    asset_index_path: Path | None = None,
    in_use_checker: Callable[[str], JsonValue] | None = None,
) -> None:
    if not asset_id:
        return
    if in_use_checker is not None:
        used = in_use_checker(asset_id)
        if used:
            raise SplitLongVideoError(
                409, "in_use", "有作品正在使用这条视频，先不动原片。",
                details={"assetId": asset_id, "usedBy": used if isinstance(used, list) else True},
            )
    if asset_index_path is not None and Path(asset_index_path).is_file():
        index = asset_library_index.load_index(Path(asset_index_path))
        entry = asset_library_index.get_asset(index, asset_id)
        if entry is not None:
            latest = entry["versions"][-1]
            used_by = latest.get("usage", {}).get("used") or []
            if used_by:
                raise SplitLongVideoError(
                    409, "in_use", "有作品正在使用这条视频，先不动原片。",
                    details={"assetId": asset_id, "usedBy": list(used_by)},
                )


def _check_disk_space(
    output_dir: Path,
    probe: _MediaProbe,
    segment_count: int,
    *,
    disk_usage_fn: Callable[[Path], DiskUsage] | None = None,
) -> None:
    avg_bytes_per_sec = Fraction(probe.size_bytes, 1) / max(probe.total_duration, Fraction(1, 1))
    gop_slack = int(avg_bytes_per_sec * probe.max_gop_seconds) if probe.max_gop_seconds > 0 else 0
    required = probe.size_bytes + max(0, segment_count - 1) * gop_slack
    usage_fn = disk_usage_fn or shutil.disk_usage
    probe_target = output_dir
    while not probe_target.exists() and probe_target.parent != probe_target:
        probe_target = probe_target.parent
    try:
        usage = usage_fn(probe_target)
        free = int(usage.free if hasattr(usage, "free") else usage[2])
    except OSError as exc:
        raise SplitLongVideoError(503, "disk_unreadable", "读不到磁盘剩余空间，原片没有动。") from exc
    if free < required:
        shortfall = required - free
        raise SplitLongVideoError(
            507, "no_space",
            f"磁盘空间不够，还差 {_format_bytes_short(shortfall)}，原片没有动。",
            details={"shortfallBytes": shortfall, "requiredBytes": required, "freeBytes": free},
        )


# ---------------------------------------------------------------------------
# Receipt persistence & asset index helpers
# ---------------------------------------------------------------------------


def _receipt_path(receipt_id: str, *, state_dir: str | Path | None = None, app: StudioApplication | None = None) -> Path:
    safe_id = _validate_safe_id(receipt_id, "回执编号")
    return _resolve_state_dir(state_dir=state_dir, app=app) / "receipts" / f"{safe_id}.json"


def _journal_path(asset_id: str, *, state_dir: str | Path | None = None, app: StudioApplication | None = None) -> Path:
    safe_id = _validate_safe_id(asset_id, "素材编号")
    return _resolve_state_dir(state_dir=state_dir, app=app) / "journals" / f"{safe_id}.json"


def _write_journal(path: Path, journal: JsonRecord, phase: Literal["completed", "needs_attention", "published", "rolled_back", "trashing"], **updates: JsonValue) -> JsonRecord:
    journal = dict(journal)
    journal["phase"] = phase
    journal["updatedAt"] = _format_iso_datetime(datetime.now(timezone.utc))
    journal.update(updates)
    write_json_atomic(path, journal, random_temp=True, fsync=True, cleanup="error", allow_nan=False)
    return journal


def _find_in_trash(trash_backend: TrashBackend | None, expected_sha256: str, *, recorded_location_id: str | None = None) -> str | None:
    """Locate a trashed original by recorded receipt id or verified content SHA-256."""
    if trash_backend is None or not callable(getattr(trash_backend, "verify_in_trash", None)):
        return None
    if recorded_location_id:
        try:
            if trash_backend.verify_in_trash(recorded_location_id, expected_sha256) is True:
                return recorded_location_id
        except (MediaTrashFlowError, OSError, RuntimeError, ValueError, TypeError, KeyError) as exc:
            _LOGGER.warning("Failed to verify recorded trash location %s: %s", recorded_location_id, exc)
    finder = getattr(trash_backend, "find_by_sha256", None)
    if callable(finder):
        try:
            loc = finder(expected_sha256)
            if isinstance(loc, str) and loc and trash_backend.verify_in_trash(loc, expected_sha256) is True:
                return loc
        except (MediaTrashFlowError, OSError, RuntimeError, ValueError, TypeError, KeyError) as exc:
            _LOGGER.warning("Trash lookup by sha256 failed: %s", exc)
    for attr in ("locations", "_locations"):
        mapping = getattr(trash_backend, attr, None)
        if not isinstance(mapping, Mapping):
            continue
        for loc_id in list(mapping.keys()):
            if not isinstance(loc_id, str) or not loc_id:
                continue
            try:
                if trash_backend.verify_in_trash(loc_id, expected_sha256) is True:
                    return loc_id
            except (MediaTrashFlowError, OSError, RuntimeError, ValueError, TypeError, KeyError) as exc:
                _LOGGER.warning("Failed to verify candidate trash location %s: %s", loc_id, exc)
                continue
    return None


def _receipt_from_journal(journal: Mapping[str, JsonValue], *, status: Literal["completed", "needs_attention"], trash_location_id: str | None) -> JsonRecord:
    return {
        "schemaVersion": 1,
        "receiptId": journal["receiptId"],
        "status": status,
        "planId": journal.get("planId"),
        "askId": journal.get("askId"),
        "key": journal.get("key"),
        "originalAssetId": journal["originalAssetId"],
        "originalVersion": journal.get("originalVersion", 1),
        "originalPath": journal["originalPath"],
        "originalSha256": journal["originalSha256"],
        "originalBytes": journal.get("originalBytes", 0),
        "outputDir": journal["outputDir"],
        "trashLocationId": trash_location_id,
        "candidateNumber": journal["candidateNumber"],
        "retentionDays": journal.get("retentionDays", _TRASH_RETENTION_DAYS),
        "assetIndexPath": journal.get("assetIndexPath"),
        "addedIndexAssetIds": list(journal.get("addedIndexAssetIds") or []),
        "parts": list(journal.get("parts") or []),
        "createdAt": journal.get("createdAt") or _format_iso_datetime(datetime.now(timezone.utc)),
    }


def _record_needs_attention(
    *,
    journal: JsonRecord | None,
    j_path: Path,
    receipt_id: str,
    state_dir: str | Path | None,
    app: StudioApplication,
    source_asset_id: str,
    source: Path,
    source_sha256: str,
    target_dir: Path,
    candidate_number: str,
    idx_path: Path | None,
    added_index_ids: Sequence[str],
    public_parts: Sequence[JsonRecord],
    trash_location_id: str | None,
) -> None:
    """Persist both receipt and journal in needs_attention state without masking errors."""
    now_iso = _format_iso_datetime(datetime.now(timezone.utc))
    record = journal or {
        "schemaVersion": 1,
        "receiptId": receipt_id,
        "phase": "needs_attention",
        "originalAssetId": source_asset_id,
        "originalVersion": 1,
        "originalPath": str(source),
        "originalSha256": source_sha256,
        "originalBytes": 0,
        "outputDir": str(target_dir),
        "candidateNumber": candidate_number,
        "trashLocationId": trash_location_id,
        "retentionDays": _TRASH_RETENTION_DAYS,
        "assetIndexPath": str(idx_path) if idx_path is not None else None,
        "addedIndexAssetIds": list(added_index_ids),
        "parts": [
            {
                "assetId": p["assetId"],
                "no": p["no"],
                "path": p["path"],
                "relativePath": p["relativePath"],
                "sha256": p["sha256"],
                "bytes": p["bytes"],
            }
            for p in public_parts
        ],
        "droppedTracks": [],
        "createdAt": now_iso,
        "updatedAt": now_iso,
    }
    r_path = _receipt_path(receipt_id, state_dir=state_dir, app=app)
    na_receipt = _receipt_from_journal(record, status="needs_attention", trash_location_id=trash_location_id)
    try:
        write_json_atomic(r_path, na_receipt, random_temp=True, fsync=True, cleanup="error", allow_nan=False)
    except OSError as exc:
        _LOGGER.warning("Failed to write needs_attention receipt %s: %s", receipt_id, exc)
    try:
        _write_journal(j_path, record, "needs_attention", trashLocationId=trash_location_id)
    except OSError as exc:
        _LOGGER.warning("Failed to write needs_attention journal %s: %s", source_asset_id, exc)


def _publish_no_overwrite(
    staged_records: Sequence[JsonRecord],
    published_paths: list[Path] | None = None,
) -> tuple[list[Path], list[tuple[JsonRecord, str]]]:
    """Check every destination first; never overwrite a different existing file.

    Records each newly placed path into ``published_paths`` as it lands so a mid-publish
    error rolls back only files created by this call and preserves pre-existing matches.
    """
    plan: list[tuple[JsonRecord, str]] = []
    for rec in staged_records:
        final_path: Path = rec["finalPath"]
        if final_path.exists() or final_path.is_symlink():
            if not final_path.is_file() or final_path.is_symlink():
                raise SplitLongVideoError(
                    409, "name_taken", "目标位置已有同名文件，已全部跳过，原片没有动。",
                    details={"name": final_path.name},
                )
            existing_sha = file_sha256(final_path)
            if existing_sha == rec["public"]["sha256"]:
                plan.append((rec, "already_same"))
            else:
                raise SplitLongVideoError(
                    409, "name_taken", "目标位置已有同名但内容不同的文件，已全部跳过，原片没有动。",
                    details={"name": final_path.name},
                )
        else:
            plan.append((rec, "place"))

    newly_published: list[Path] = published_paths if published_paths is not None else []
    done_actions: list[tuple[JsonRecord, str]] = []
    for rec, action in plan:
        final_path = rec["finalPath"]
        staged_path = rec["stagedPath"]
        if action == "already_same":
            staged_path.unlink(missing_ok=True)
            done_actions.append((rec, "already_same"))
            continue
        try:
            # Kernel-level non-clobbering link prevents TOCTOU overwrite.
            os.link(staged_path, final_path)
            newly_published.append(final_path)
            staged_path.unlink(missing_ok=True)
            done_actions.append((rec, "placed"))
        except FileExistsError:
            if final_path.is_file() and not final_path.is_symlink() and file_sha256(final_path) == rec["public"]["sha256"]:
                staged_path.unlink(missing_ok=True)
                done_actions.append((rec, "already_same"))
            else:
                raise SplitLongVideoError(
                    409, "name_taken", "目标位置已有同名但内容不同的文件，已全部跳过，原片没有动。",
                    details={"name": final_path.name},
                )
        except OSError:
            # Filesystems without hardlinks: double-check non-existence before replace.
            if final_path.exists() or final_path.is_symlink():
                if final_path.is_file() and not final_path.is_symlink() and file_sha256(final_path) == rec["public"]["sha256"]:
                    staged_path.unlink(missing_ok=True)
                    done_actions.append((rec, "already_same"))
                    continue
                raise SplitLongVideoError(
                    409, "name_taken", "目标位置已有同名但内容不同的文件，已全部跳过，原片没有动。",
                    details={"name": final_path.name},
                )
            os.replace(staged_path, final_path)
            newly_published.append(final_path)
            done_actions.append((rec, "placed"))
    return newly_published, done_actions


def recover_split_journal(
    asset_id: str,
    *,
    state_dir: str | Path | None = None,
    app: StudioApplication | None = None,
    trash_backend: TrashBackend | None = None,
) -> JsonRecord | None:
    """Reconcile a crash-interrupted split journal without ever deleting published segments."""
    if not asset_id or not _SAFE_ID_RE.fullmatch(asset_id):
        return None
    j_path = _journal_path(asset_id, state_dir=state_dir, app=app)
    if not j_path.exists() and not j_path.is_symlink():
        return None
    with _dir_lock(j_path):
        journal = _read_json_if_exists(j_path)
        if journal is None:
            return None
        phase = journal.get("phase")
        if phase in ("completed", "rolled_back", None):
            return None
        if phase == "published":
            # Original wasn't moved yet unless it disappeared externally.
            orig = Path(journal["originalPath"])
            if orig.is_file():
                return None
        if phase == "needs_attention":
            raise SplitLongVideoError(
                503, "needs_attention", _NEEDS_ATTENTION_MESSAGE,
                details={"receiptId": journal.get("receiptId"), "assetId": asset_id,
                         "trashLocationId": journal.get("trashLocationId")},
            )

        # phase == "trashing" (or "published" with original missing): NEVER delete segments.
        resolved_state_dir = _resolve_state_dir(state_dir=state_dir, app=app)
        effective_trash = trash_backend
        if effective_trash is None and app is not None:
            effective_trash = getattr(app, "trash_backend", None)
        if effective_trash is None:
            effective_trash = get_system_trash_backend(registry_path=resolved_state_dir / "trash-registry.json")

        found_loc = _find_in_trash(
            effective_trash,
            journal["originalSha256"],
            recorded_location_id=journal.get("trashLocationId"),
        )
        r_path = _receipt_path(journal["receiptId"], state_dir=state_dir, app=app)
        if found_loc is not None:
            receipt = _receipt_from_journal(journal, status="completed", trash_location_id=found_loc)
            write_json_atomic(r_path, receipt, random_temp=True, fsync=True, cleanup="error", allow_nan=False)
            _write_journal(j_path, journal, "completed", trashLocationId=found_loc)
            return {
                "assetId": journal["originalAssetId"],
                "version": journal.get("originalVersion", 1),
                "receiptId": journal["receiptId"],
                "trashId": journal["receiptId"],
                "trashLocationId": found_loc,
                "retentionDays": journal.get("retentionDays", _TRASH_RETENTION_DAYS),
                "recovered": True,
                "alreadyExisted": True,
                "skipped": False,
                "mode": "cut",
                "parts": list(journal.get("parts") or []),
                "droppedTracks": list(journal.get("droppedTracks") or []),
                "verified": True,
            }

        receipt = _receipt_from_journal(journal, status="needs_attention", trash_location_id=journal.get("trashLocationId"))
        try:
            write_json_atomic(r_path, receipt, random_temp=True, fsync=True, cleanup="error", allow_nan=False)
        except OSError:
            pass
        try:
            _write_journal(j_path, journal, "needs_attention")
        except OSError:
            pass
        raise SplitLongVideoError(
            503, "needs_attention", _NEEDS_ATTENTION_MESSAGE,
            details={"receiptId": journal["receiptId"], "assetId": asset_id,
                     "trashLocationId": journal.get("trashLocationId")},
        )


def _validate_trash_backend(backend: JsonValue) -> None:
    if backend is None or getattr(backend, "available", True) is False or getattr(backend, "recovery_proven", True) is False:
        raise SplitLongVideoError(503, "trash_unavailable", "最近删除功能暂时不可用，原片没有动。")
    for method in ("move_to_trash", "verify_in_trash", "restore_from_trash", "verify_restored"):
        if not callable(getattr(backend, method, None)):
            raise SplitLongVideoError(503, "trash_unavailable", "最近删除功能暂时不可用，原片没有动。")


def _output_suffix(probe: _MediaProbe, backend: str) -> str:
    # Avoid losing Dolby Vision markers when ffmpeg writes to .mov (TASK-F17).
    if backend == "ffmpeg" and probe.has_dovi:
        return ".mp4"
    suffix = probe.path.suffix.lower()
    if suffix in (".mp4", ".mov", ".m4v"):
        return suffix
    return ".mp4"


def _part_filename(stem: str, no: int, total: int, suffix: str) -> str:
    width = max(2, len(str(total)))
    return f"{stem}_part{no:0{width}d}{suffix}"


def _orientation_label(width: object, height: object) -> str | None:
    if type(width) is not int or type(height) is not int or width <= 0 or height <= 0:
        return None
    if width > height:
        return "横屏"
    if height > width:
        return "竖屏"
    return "方形"


def _shifted_rows(rows: JsonValue, start_ms: int, end_ms: int, *, require_text: bool = False) -> list[JsonRecord]:
    if not isinstance(rows, list):
        return []
    shifted: list[JsonRecord] = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        item_start = item.get("startMs")
        item_end = item.get("endMs")
        if type(item_start) is not int or type(item_end) is not int:
            continue
        if item_start >= end_ms or item_end <= start_ms:
            continue
        clipped_start = max(item_start, start_ms) - start_ms
        clipped_end = min(item_end, end_ms) - start_ms
        if clipped_end <= clipped_start:
            continue
        if require_text and not (isinstance(item.get("text"), str) and item["text"].strip()):
            continue
        shifted.append({**deepcopy(item), "startMs": clipped_start, "endMs": clipped_end})
    shifted.sort(key=lambda r: (r["startMs"], r["endMs"]))
    return shifted


def _part_captured_at(source_captured: object, start_ms: int) -> str:
    if not isinstance(source_captured, str) or not source_captured.strip():
        return ""
    text = source_captured.strip()
    has_time = len(text) >= 16 or "T" in text or ":" in text
    has_z = text.endswith("Z")
    norm = f"{text[:4]}-{text[4:6]}-{text[6:8]}" if re.fullmatch(r"\d{8}", text) else text
    if has_z:
        norm = norm[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(norm)
    except ValueError:
        return ""
    if not has_time:
        return dt.strftime("%Y-%m-%d")
    shifted = dt + timedelta(milliseconds=start_ms)
    if has_z:
        return _format_iso_datetime(shifted)
    if dt.tzinfo is not None:
        return shifted.isoformat(timespec="seconds")
    return shifted.strftime("%Y-%m-%dT%H:%M:%S")


def _update_index_for_split(
    index_path: Path,
    source_asset_id: str,
    parts: list[JsonRecord],
) -> tuple[list[str], int | None]:
    """Register published segment entries inside asset_library_index lock."""
    with asset_library_index._locked(index_path):
        index = asset_library_index.load_index(index_path)
        source_entry = asset_library_index.get_asset(index, source_asset_id)
        if source_entry is None:
            return [], None
        source_versions = source_entry.get("versions") if isinstance(source_entry.get("versions"), list) else []
        source_latest = source_versions[-1] if source_versions and isinstance(source_versions[-1], dict) else {}
        source_segments = source_latest.get("segments") if isinstance(source_latest.get("segments"), list) else source_entry.get("segments")
        source_speech = source_latest.get("speech") if isinstance(source_latest.get("speech"), list) else source_entry.get("speech")
        source_facts = source_latest.get("facts") or source_entry.get("facts") or ""
        source_place = source_entry.get("place") or ""
        source_width = source_entry.get("width")
        source_height = source_entry.get("height")
        source_orientation = source_entry.get("orientation") or _orientation_label(source_width, source_height)
        source_captured = source_entry.get("capturedAt") or source_entry.get("captured_at") or ""
        raw_status = source_entry.get("public_status")
        part_status = raw_status if raw_status in ("可以", "先别公开") else "还没定"

        added_ids: list[str] = []
        updated = deepcopy(index)
        source_project = source_entry.get("source_project")
        for part in parts:
            rel_path = part["relativePath"]
            if source_project:
                part["assetId"] = asset_library_index.stable_asset_id(source_project, rel_path)
            card_path = f"cards/{part['assetId']}.asset.md"
            start_ms = int(part["startMs"])
            end_ms = int(part["endMs"])
            duration_ms = part.get("durationMs") if type(part.get("durationMs")) is int and part["durationMs"] >= 0 else max(0, end_ms - start_ms)
            captured_at = part.get("capturedAt") or _part_captured_at(source_captured, start_ms)
            width = part.get("width") if type(part.get("width")) is int and part["width"] > 0 else source_width
            height = part.get("height") if type(part.get("height")) is int and part["height"] > 0 else source_height
            orientation = part.get("orientation") or _orientation_label(width, height) or source_orientation
            part_entry: JsonRecord = {
                "asset_id": part["assetId"],
                "title": f"{source_entry['title']} (第{part['no']}段)",
                "category": source_entry["category"],
                "public_status": part_status,
                "card_path": card_path,
                "icloud_copy": None,
                "source_project": source_project,
                "source": source_entry["source"],
                "source_relative_path": rel_path,
                "source_sha256": part["sha256"],
                "source_size": part["bytes"],
                "notes": f"来自 {source_asset_id} 第 {part['no']} 段",
                "tags": list(source_entry.get("tags") or []),
                "uses": list(source_entry.get("uses") or []),
                "cuts": [],
                "durationMs": duration_ms,
                "place": source_place,
                "facts": source_facts,
                "segments": _shifted_rows(source_segments, start_ms, end_ms),
                "speech": _shifted_rows(source_speech, start_ms, end_ms, require_text=True),
                "originalAssetId": source_asset_id,
                "part": {
                    "no": part["no"],
                    "startMs": start_ms,
                    "endMs": end_ms,
                },
            }
            if captured_at:
                part_entry["capturedAt"] = captured_at
            if type(width) is int and width > 0:
                part_entry["width"] = width
            if type(height) is int and height > 0:
                part_entry["height"] = height
            if orientation:
                part_entry["orientation"] = orientation
            updated, changed = asset_library_index.upsert_asset(updated, part_entry)
            if changed:
                added_ids.append(part["assetId"])
        if added_ids:
            asset_library_index._write(index_path, updated)
        return added_ids, updated["revision"]


def _remove_index_assets(index_path: Path, asset_ids: Sequence[str]) -> list[str]:
    if not asset_ids or not index_path.is_file():
        return []
    targets = set(asset_ids)
    with asset_library_index._locked(index_path):
        index = asset_library_index.load_index(index_path)
        kept = [a for a in index["assets"] if a["asset_id"] not in targets]
        removed = [a["asset_id"] for a in index["assets"] if a["asset_id"] in targets]
        if removed:
            rebuilt = asset_library_index._build_index(index, index["revision"] + 1, kept)
            asset_library_index._write(index_path, rebuilt)
        return removed


# ---------------------------------------------------------------------------
# Public: split_long_video
# ---------------------------------------------------------------------------


def split_long_video(
    source_path: str | Path,
    ranges: Sequence[JsonValue],
    *,
    output_dir: str | Path | None = None,
    asset_id: str | None = None,
    version: int = 1,
    plan_id: str | None = None,
    key: str | None = None,
    ask_id: str | None = None,
    backend: str | None = None,
    snap_to_pause: bool = False,
    verify_full_sequence: bool = True,
    trash_backend: TrashBackend | None = None,
    disk_usage_fn: Callable[[Path], DiskUsage] | None = None,
    in_use_checker: Callable[[str], JsonValue] | None = None,
    asset_index_path: str | Path | None = None,
    state_dir: str | Path | None = None,
    app: StudioApplication | None = None,
    on_before_publish: Callable[[int, Path], None] | None = None,
) -> JsonRecord:
    """Split a long video losslessly at exact frame boundaries.

    Default behavior cuts even if the user did not click confirm. If set_split_choice
    recorded "whole" for (plan_id, asset_id), returns skipped=True without touching disk.
    """
    source = Path(source_path).expanduser().resolve()
    source_asset_id = asset_id or hashlib.sha256(str(source).encode("utf-8")).hexdigest()[:12]

    # Respect persisted "whole" choice (default unclicked = "cut").
    if _effective_choice(plan_id, asset_id, state_dir=state_dir, app=app) == "whole":
        return {
            "assetId": source_asset_id,
            "version": version,
            "skipped": True,
            "reason": "kept_whole",
            "mode": "whole",
            "parts": [],
            "droppedTracks": [],
            "verified": True,
            "trashId": None,
        }

    # Pre-flight 0: reconcile any interrupted journal for this asset before touching disk.
    recovered = recover_split_journal(source_asset_id, state_dir=state_dir, app=app, trash_backend=trash_backend)
    if recovered is not None:
        return recovered

    # Resolve index path from app if not explicitly given.
    idx_path = Path(asset_index_path) if asset_index_path is not None else getattr(app, "asset_index_path", None)
    idx_path = Path(idx_path).expanduser().resolve() if idx_path is not None else None

    # Pre-flight 1: in-use check (409 in_use), zero disk writes.
    _check_not_in_use(source_asset_id, asset_index_path=idx_path, in_use_checker=in_use_checker)

    # Pre-flight 2: validate plan & <=2-minute rule (422 cut_mismatch), zero disk writes.
    plan = plan_split(
        source,
        ranges,
        asset_id=source_asset_id,
        plan_id=plan_id,
        snap_to_pause=snap_to_pause,
        state_dir=state_dir,
        app=app,
    )
    probe = _probe_media(source)
    target_dir = Path(output_dir).expanduser().resolve() if output_dir is not None else source.parent

    # Pre-flight 3: disk space check (507 no_space), zero disk writes.
    _check_disk_space(target_dir, probe, len(plan["segments"]), disk_usage_fn=disk_usage_fn)

    # Pre-flight 4: require recoverable trash backend before modifying anything.
    resolved_state_dir = _resolve_state_dir(state_dir=state_dir, app=app)
    effective_trash = trash_backend
    if effective_trash is None and app is not None:
        effective_trash = getattr(app, "trash_backend", None)
    if effective_trash is None:
        effective_trash = get_system_trash_backend(registry_path=resolved_state_dir / "trash-registry.json")
    _validate_trash_backend(effective_trash)

    used_backend = _select_backend(backend)
    suffix = _output_suffix(probe, used_backend)
    segments = plan["segments"]
    source_sha256 = file_sha256(source)

    # Clean up any leftover staging directory for this asset (crash-recovery invariant).
    target_dir.mkdir(parents=True, exist_ok=True)
    for leftover in target_dir.glob(f"{_STAGING_PREFIX}{source_asset_id}-*"):
        if leftover.is_dir():
            shutil.rmtree(leftover, ignore_errors=True)

    run_token = (hashlib.sha256((key or uuid.uuid4().hex).encode("utf-8")).hexdigest())[:12]
    staging_dir = target_dir / f"{_STAGING_PREFIX}{source_asset_id}-{run_token}"
    staging_dir.mkdir(parents=True, exist_ok=False)

    published_paths: list[Path] = []
    public_parts: list[JsonRecord] = []
    added_index_ids: list[str] = []
    receipt_id = f"split-{uuid.uuid4().hex[:16]}"
    candidate_number = f"SPLIT-{receipt_id}"
    j_path = _journal_path(source_asset_id, state_dir=state_dir, app=app)
    journal: JsonRecord | None = None
    move_attempted = False
    trash_location_id: str | None = None
    try:
        # Fast verification baseline: compressed packet MD5s (no decode) + edge-only pixel decode cache.
        src_pkts: list[_PacketSig] = []
        src_edge_cache: dict[tuple[int, int], list[str]] = {}
        gop_frames = _gop_frame_window(probe)
        source_decoded_frames = 0
        if verify_full_sequence:
            _, src_pkts = _packet_md5s(source)
            if len(src_pkts) != len(probe.frames):
                raise SplitLongVideoError(
                    422, "cut_mismatch", "原片画面帧数和索引不一致，原片没有动。",
                    details={"packetFrames": len(src_pkts), "probeFrames": len(probe.frames)},
                )
            src_edge_cache, source_decoded_frames = _decode_source_edge_windows(source, probe, segments, gop_frames)

        staged_records: list[JsonRecord] = []
        concat_pkt_md5s: list[str] = []
        dropped_seen: dict[tuple[int, str, str, str], JsonRecord] = {}
        part_decoded_frames = 0

        for seg in segments:
            no = seg["no"]
            sf, ef = seg["startFrame"], seg["endFrame"]
            start_pts = probe.frames[sf].pts
            duration = probe.frames[ef - 1].end_pts - start_pts
            final_name = _part_filename(source.stem, no, len(segments), suffix)
            staged_path = staging_dir / final_name
            final_path = target_dir / final_name

            if used_backend == "avconvert":
                _cut_with_avconvert(source, staged_path, start_pts, duration)
            else:
                _cut_with_ffmpeg(source, staged_path, probe, start_pts, duration, seg["capturedAt"])

            # Shared verification across BOTH ffmpeg and avconvert backends.
            part_streams, part_pkt_md5s, first_md5, last_md5, decoded_n = _verify_cut_part(
                source_probe=probe,
                part_path=staged_path,
                seg=seg,
                src_pkts=src_pkts,
                src_edge_cache=src_edge_cache,
                gop_frames=gop_frames,
                verify_full_sequence=verify_full_sequence,
            )
            part_decoded_frames += decoded_n
            if verify_full_sequence:
                concat_pkt_md5s.extend(part_pkt_md5s)

            dropped = _dropped_tracks(probe.streams, part_streams)
            for item in dropped:
                dropped_seen[(item["index"], item["codecType"], item["codecName"], item["handlerName"])] = item

            lead_ms = _measure_lead_ms(staged_path, probe.frames, sf)
            part_sha = file_sha256(staged_path)
            part_bytes = staged_path.stat().st_size
            part_asset_id = hashlib.sha256(f"{source_asset_id}:part:{no}:{part_sha}".encode("utf-8")).hexdigest()[:12]
            rel_path = final_path.relative_to(target_dir).as_posix()
            src_video = next((s for s in probe.streams if s.codec_type == "video"), None)
            part_width = src_video.width if src_video and src_video.width > 0 else None
            part_height = src_video.height if src_video and src_video.height > 0 else None
            if part_width and part_height and src_video and src_video.rotation % 180 == 90:
                part_width, part_height = part_height, part_width
            part_orientation = _orientation_label(part_width, part_height)

            staged_records.append({
                "stagedPath": staged_path,
                "finalPath": final_path,
                "public": {
                    "assetId": part_asset_id,
                    "sourceAssetId": source_asset_id,
                    "no": no,
                    "path": str(final_path),
                    "relativePath": rel_path,
                    "capturedAt": seg["capturedAt"],
                    "startFrame": sf,
                    "endFrame": ef,
                    "lastFrame": ef - 1,
                    "frameCount": ef - sf,
                    "startMs": seg["startMs"],
                    "endMs": seg["endMs"],
                    "durationMs": seg["durationMs"],
                    "width": part_width,
                    "height": part_height,
                    "orientation": part_orientation,
                    "leadMs": lead_ms,
                    "bytes": part_bytes,
                    "sha256": part_sha,
                    "firstFrameMd5": first_md5,
                    "lastFrameMd5": last_md5,
                    "droppedTracks": dropped,
                },
            })

        if verify_full_sequence and concat_pkt_md5s != [p.md5 for p in src_pkts]:
            raise SplitLongVideoError(422, "cut_mismatch", "所有分段接起来和原片不完全一致，已放弃发布，原片没有动。")

        # Publish atomically only after ALL segments passed verification and no target conflicts.
        if on_before_publish is not None:
            on_before_publish(len(staged_records), staging_dir)
        _, publish_actions = _publish_no_overwrite(staged_records, published_paths)
        already_existed = bool(publish_actions) and all(act == "already_same" for _, act in publish_actions)

        public_parts = [rec["public"] for rec in staged_records]
        if idx_path is not None and idx_path.is_file():
            added_index_ids, _ = _update_index_for_split(idx_path, source_asset_id, public_parts)

        dropped_all = list(dropped_seen.values())
        now_iso = _format_iso_datetime(datetime.now(timezone.utc))
        journal = {
            "schemaVersion": 1,
            "receiptId": receipt_id,
            "phase": "published",
            "planId": plan_id,
            "askId": ask_id,
            "key": key,
            "originalAssetId": source_asset_id,
            "originalVersion": version,
            "originalPath": str(source),
            "originalSha256": source_sha256,
            "originalBytes": probe.size_bytes,
            "outputDir": str(target_dir),
            "candidateNumber": candidate_number,
            "trashLocationId": None,
            "retentionDays": _TRASH_RETENTION_DAYS,
            "assetIndexPath": str(idx_path) if idx_path is not None else None,
            "addedIndexAssetIds": added_index_ids,
            "parts": [
                {
                    "assetId": p["assetId"],
                    "no": p["no"],
                    "path": p["path"],
                    "relativePath": p["relativePath"],
                    "sha256": p["sha256"],
                    "bytes": p["bytes"],
                }
                for p in public_parts
            ],
            "droppedTracks": dropped_all,
            "createdAt": now_iso,
            "updatedAt": now_iso,
        }
        journal = _write_journal(j_path, journal, "published")

        # Record phase="trashing" BEFORE moving the original to trash.
        journal = _write_journal(j_path, journal, "trashing")
        move_attempted = True
        try:
            trash_location_id = effective_trash.move_to_trash(source, candidate_number=candidate_number)
            if not isinstance(trash_location_id, str) or not trash_location_id:
                raise SplitLongVideoError(503, "trash_failed", "原片没能移入最近删除，已撤回分段。")
            journal = _write_journal(j_path, journal, "trashing", trashLocationId=trash_location_id)
            if effective_trash.verify_in_trash(trash_location_id, source_sha256) is not True:
                raise SplitLongVideoError(503, "trash_failed", "原片在最近删除里校验未通过，已撤回分段。")
        except SplitLongVideoError:
            raise
        except (MediaTrashFlowError, OSError, RuntimeError, ValueError) as exc:
            raise SplitLongVideoError(503, "trash_failed", "原片没能移入最近删除，已撤回分段。") from exc

        receipt = _receipt_from_journal(journal, status="completed", trash_location_id=trash_location_id)
        r_path = _receipt_path(receipt_id, state_dir=state_dir, app=app)
        write_json_atomic(r_path, receipt, random_temp=True, fsync=True, cleanup="error", allow_nan=False)
        _write_journal(j_path, journal, "completed", trashLocationId=trash_location_id)

        return {
            "assetId": source_asset_id,
            "version": version,
            "receiptId": receipt_id,
            "trashId": receipt_id,
            "trashLocationId": trash_location_id,
            "retentionDays": _TRASH_RETENTION_DAYS,
            "backend": used_backend,
            "skipped": False,
            "alreadyExisted": already_existed,
            "recovered": False,
            "mode": "cut",
            "parts": public_parts,
            "droppedTracks": dropped_all,
            "verified": True,
            "verification": {
                "wholeClipOnce": bool(verify_full_sequence),
                "frameCount": len(probe.frames),
                "packetCount": len(src_pkts) if verify_full_sequence else 0,
                "decodedFrames": source_decoded_frames + part_decoded_frames,
                "sourceDecodedFrames": source_decoded_frames,
                "partDecodedFrames": part_decoded_frames,
                "method": _VERIFY_METHOD,
                "codecColorMatch": True,
                "audioVideoSync": True,
                "maxLeadMs": max((p["leadMs"] for p in public_parts), default=0),
            },
        }
    except BaseException:
        original_moved = bool(trash_location_id) or (move_attempted and not source.exists())
        if original_moved:
            # Original is already in trash (or gone from source): try to restore it FIRST!
            restored_ok = False
            restore_loc = trash_location_id or _find_in_trash(effective_trash, source_sha256)
            if restore_loc and not source.exists():
                try:
                    effective_trash.restore_from_trash(restore_loc, source, candidate_number=candidate_number)
                    if (
                        effective_trash.verify_restored(source, source_sha256) is True
                        and source.is_file()
                        and file_sha256(source) == source_sha256
                    ):
                        restored_ok = True
                except (MediaTrashFlowError, OSError, RuntimeError, ValueError, TypeError, KeyError) as exc:
                    _LOGGER.warning("Failed to restore original %s from trash %s: %s", source_asset_id, restore_loc, exc)
                    restored_ok = False
            elif source.is_file():
                try:
                    restored_ok = file_sha256(source) == source_sha256
                except OSError:
                    restored_ok = False

            if not restored_ok:
                # NEVER delete published segments when original cannot be restored!
                _record_needs_attention(
                    journal=journal,
                    j_path=j_path,
                    receipt_id=receipt_id,
                    state_dir=state_dir,
                    app=app,
                    source_asset_id=source_asset_id,
                    source=source,
                    source_sha256=source_sha256,
                    target_dir=target_dir,
                    candidate_number=candidate_number,
                    idx_path=idx_path,
                    added_index_ids=added_index_ids,
                    public_parts=public_parts,
                    trash_location_id=restore_loc,
                )
                raise SplitLongVideoError(
                    503, "needs_attention", _NEEDS_ATTENTION_MESSAGE,
                    details={"receiptId": receipt_id, "assetId": source_asset_id, "trashLocationId": restore_loc},
                )

        # Safe rollback: original is verified intact at source (or was never moved).
        if added_index_ids and idx_path is not None:
            try:
                _remove_index_assets(idx_path, added_index_ids)
            except (OSError, RuntimeError, ValueError, TypeError, KeyError, asset_library_index.AssetIndexError) as exc:
                _LOGGER.warning("Failed to roll back index entries %s: %s", added_index_ids, exc)
                # Keep published segments so the index never points at missing files.
                _record_needs_attention(
                    journal=journal,
                    j_path=j_path,
                    receipt_id=receipt_id,
                    state_dir=state_dir,
                    app=app,
                    source_asset_id=source_asset_id,
                    source=source,
                    source_sha256=source_sha256,
                    target_dir=target_dir,
                    candidate_number=candidate_number,
                    idx_path=idx_path,
                    added_index_ids=added_index_ids,
                    public_parts=public_parts,
                    trash_location_id=trash_location_id,
                )
                raise SplitLongVideoError(
                    503, "needs_attention", _INDEX_ROLLBACK_FAILED_MESSAGE,
                    details={
                        "receiptId": receipt_id,
                        "assetId": source_asset_id,
                        "addedIndexAssetIds": list(added_index_ids),
                    },
                ) from exc
        for path in published_paths:
            path.unlink(missing_ok=True)
        if journal is not None:
            try:
                _write_journal(j_path, journal, "rolled_back", trashLocationId=None)
            except OSError as exc:
                _LOGGER.warning("Failed to mark rolled_back journal %s: %s", source_asset_id, exc)
        raise
    finally:
        shutil.rmtree(staging_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# Public: undo_split
# ---------------------------------------------------------------------------


def undo_split(
    split_receipt_id: str,
    *,
    app: StudioApplication | None = None,
    state_dir: str | Path | None = None,
    trash_backend: TrashBackend | None = None,
    asset_index_path: str | Path | None = None,
) -> JsonRecord:
    """Restore the original video from trash and delete published segments + index entries."""
    safe_receipt = _validate_safe_id(split_receipt_id, "回执编号")
    r_path = _receipt_path(safe_receipt, state_dir=state_dir, app=app)
    with _dir_lock(r_path):
        receipt = _read_json_if_exists(r_path)
        if receipt is None:
            raise SplitLongVideoError(404, "receipt_missing", "找不到这次切分记录，无法撤回。")
        if receipt.get("status") == "undone":
            return {
                "receiptId": safe_receipt,
                "undone": True,
                "alreadyUndone": True,
                "assetId": receipt.get("originalAssetId"),
                "restoredPath": receipt.get("originalPath"),
                "sha256": receipt.get("originalSha256"),
                "removedParts": [],
                "removedIndexAssetIds": [],
            }
        if receipt.get("status") != "completed":
            raise SplitLongVideoError(409, "receipt_not_undoable", "这次切分记录状态异常，无法撤回。")

        resolved_state_dir = _resolve_state_dir(state_dir=state_dir, app=app)
        effective_trash = trash_backend
        if effective_trash is None and app is not None:
            effective_trash = getattr(app, "trash_backend", None)
        if effective_trash is None:
            effective_trash = get_system_trash_backend(registry_path=resolved_state_dir / "trash-registry.json")
        _validate_trash_backend(effective_trash)

        original_path = Path(receipt["originalPath"]).resolve()
        expected_sha = receipt["originalSha256"]
        trash_loc = receipt["trashLocationId"]
        candidate_number = receipt["candidateNumber"]

        if original_path.exists():
            if not original_path.is_file() or file_sha256(original_path) != expected_sha:
                raise SplitLongVideoError(409, "restore_target_not_empty", "原位置已有其他文件，原片没有覆盖。")
        else:
            try:
                effective_trash.restore_from_trash(trash_loc, original_path, candidate_number=candidate_number)
                if effective_trash.verify_restored(original_path, expected_sha) is not True:
                    raise SplitLongVideoError(503, "restore_failed", "放回原片后校验未通过，请检查最近删除。")
            except SplitLongVideoError:
                raise
            except (MediaTrashFlowError, OSError, RuntimeError, ValueError) as exc:
                raise SplitLongVideoError(503, "restore_failed", "从最近删除放回原片失败。") from exc

        actual_sha = file_sha256(original_path)
        if actual_sha != expected_sha:
            raise SplitLongVideoError(422, "restore_hash_mismatch", "放回的原片内容和切分前不一致。")

        # Delete published part files only inside the recorded output directory.
        out_root = Path(receipt["outputDir"]).resolve()
        removed_parts: list[str] = []
        for part in receipt.get("parts") or ():
            part_path = Path(part["path"]).resolve()
            if not part_path.is_relative_to(out_root):
                continue
            if part_path.is_file():
                part_path.unlink()
                removed_parts.append(str(part_path))

        # Remove segment entries from the asset index if present.
        raw_idx = asset_index_path or receipt.get("assetIndexPath") or (getattr(app, "asset_index_path", None) if app is not None else None)
        removed_index_ids: list[str] = []
        if raw_idx is not None:
            idx_path = Path(raw_idx).expanduser().resolve()
            part_ids = [p["assetId"] for p in receipt.get("parts") or () if isinstance(p.get("assetId"), str)]
            added_ids = list(dict.fromkeys([*(receipt.get("addedIndexAssetIds") or ()), *part_ids]))
            removed_index_ids = _remove_index_assets(idx_path, added_ids)

        updated = dict(receipt)
        updated["status"] = "undone"
        updated["undoneAt"] = _format_iso_datetime(datetime.now(timezone.utc))
        write_json_atomic(r_path, updated, random_temp=True, fsync=True, cleanup="error", allow_nan=False)

    return {
        "receiptId": safe_receipt,
        "undone": True,
        "alreadyUndone": False,
        "assetId": receipt["originalAssetId"],
        "restoredPath": str(original_path),
        "sha256": actual_sha,
        "removedParts": removed_parts,
        "removedIndexAssetIds": removed_index_ids,
    }


# ---------------------------------------------------------------------------
# Studio Desk bindings (F30 footage.desk)
# ---------------------------------------------------------------------------


def _handle_desk(ctx: RequestContext, op: str, value: JsonRecord) -> tuple[int, JsonRecord]:
    app = getattr(ctx, "app", None)
    try:
        if op != "footage.split.choice":
            return 404, {"ok": False, "error": {"code": "route_not_found", "message": "接口不存在"}}
        if "mode" not in value:
            data = get_split_choices(value["planId"], app=app)
        else:
            data = set_split_choice(
                value["planId"],
                value["assetId"],
                value["mode"],
                expected_revision=value.get("expectedRevision"),
                app=app,
            )
        return 200, {"ok": True, "data": data}
    except SplitLongVideoError as exc:
        return exc.status, {
            "ok": False,
            "error": {"code": exc.code, "message": exc.message, **({"details": exc.details} if exc.details else {})},
        }
    except PermissionError:
        return 403, {"ok": False, "error": {"code": "folder_denied", "message": "没有读取视频文件夹的权限，原片没有动。"}}
    except (OSError, ValueError, KeyError, TypeError):
        return 503, {"ok": False, "error": {"code": "split_failed", "message": "长视频切分选择没有保存，原片没有动。"}}


def footage_bindings():
    """Yield Desk Registry (spec, handler) pairs for split choices only.

    split_long_video, undo_split, and recover_split_journal stay internal for F30 so
    external callers cannot pass arbitrary filesystem paths to cut or trash videos.
    """
    text = {"type": "string", "minLength": 1, "maxLength": 1000}
    err = {"type": "object", "required": ["ok", "error"], "properties": {"ok": {"const": False}}}
    choice_ok = {
        "type": "object",
        "required": ["ok", "data"],
        "properties": {
            "ok": {"const": True},
            "data": {"type": "object", "required": ["planId", "revision", "choices"]},
        },
    }
    yield {
        "op": "footage.split.choice",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "required": ["planId"],
            "additionalProperties": False,
            "properties": {
                "planId": text,
                "assetId": text,
                "mode": {"enum": list(VALID_CHOICE_MODES)},
                "expectedRevision": {"type": "integer", "minimum": 0},
                "key": text,
                "revision": {"type": ["integer", "string"]},
            },
            "dependentRequired": {"mode": ["assetId"]},
        },
        "responses": {
            "200": choice_ok,
            **{code: err for code in ("403", "409", "422", "503")},
        },
    }, _handle_desk


__all__ = [
    "MAX_SEGMENT_MS",
    "MAX_SEGMENT_SECONDS",
    "SplitLongVideoError",
    "footage_bindings",
    "get_split_choices",
    "plan_split",
    "recover_split_journal",
    "set_split_choice",
    "split_long_video",
    "undo_split",
]

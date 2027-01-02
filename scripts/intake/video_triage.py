#!/usr/bin/env python3
"""Video segment triage: contact sheets, authorized viewer dispatch, canary checks, resume, and export."""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue


_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
_REPO_ROOT_DIR = str(_Path(__file__).resolve().parents[2])
for _dir in (_REPO_ROOT_DIR, _SCRIPTS_ROOT_DIR):
    if _dir not in _sys.path:
        _sys.path.insert(0, _dir)

import argparse
import hashlib
import io
import json
import math
import os
import random
import re
import stat
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from atomic_write import write_json_atomic
from constants import LONG_VIDEO_SEGMENT_MAX_MS, LONG_VIDEO_UNPARSED_REASON
from intake import archive_batch, photo_viewers, photos_album_pull, photos_viewing
from media import file_sha256, media_id, now_iso, path_inside
from media_ops import rename_media_file
from runtime_paths import local_media_root


BATCH_SCHEMA_VERSION = 1
DEFAULT_PROMPT_VERSION = "v1"
SUPPORTED_PROMPT_VERSIONS = frozenset({"v1", "r4", "r5"})
EXPORT_MARKER_KEY = "exportedBy"
EXPORT_MARKER_VALUE = "video_triage_export_v1"

_open_binary = open

SHORT_VIDEO_THRESHOLD_MS = 10 * 60 * 1000
SHORT_WINDOW_MS = 32_000
LONG_WINDOW_MS = 64_000
SPLIT_VIDEO_DURATION_MS = 24 * 60 * 1000
MAX_SHEETS_PER_CALL = 40
MAX_SEGMENT_MS = LONG_VIDEO_SEGMENT_MAX_MS
MAX_VIDEO_ATTEMPTS = 2
MAX_CONSECUTIVE_FAILURES = 3
DURATION_TOLERANCE_MS = 2_000
PROBE_TIMEOUT_SECONDS = 30.0
UNPARSED_REASON = LONG_VIDEO_UNPARSED_REASON

VALID_TIERS = ("特别好", "可能有用", "建议删")
VALID_FLAWS = ("误拍", "糊", "挡住", "朝地", "无")

_PROMPT_DIR = Path(__file__).resolve().parents[1] / "prompt-templates" / "video-segment-judge"
_BATCH_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_CLOUD_SOURCE_EXACT = frozenset({
    "drive",
    "cloud",
    "cloud_drive",
    "pan",
    "netdisk",
    "aliyun",
    "aliyun_drive",
    "baidu_pan",
    "icloud_drive",
    "网盘",
})

_FATAL_VIEWER_ERRORS = frozenset({
    "viewer_not_authorized",
    "account_disabled",
    "account_crosstalk",
    "not_logged_in",
    "quota_exhausted",
    "cli_unavailable",
    "interrupted",
})

_UNPARSED_ERRORS = frozenset({
    "segment_gap",
    "segment_overlap",
    "segment_too_long",
    "segment_out_of_bounds",
    "segment_invalid_flaw_tier",
    "segment_invalid_best_ms",
    "segment_schema_invalid",
    "output_missing",
    "output_invalid_json",
    "output_schema_invalid",
    "output_count_mismatch",
    "output_id_mismatch",
})

_CLI_PROMPT = (
    "请先阅读当前目录下的 任务.md 和 清单.csv，逐张打开 图/ 里的所有拼图，"
    "严格按 任务.md 的格式把结果写入当前目录下的 结果.json。"
    "只读当前目录，不联网，不改图，只写 结果.json。"
)


def _default_temp_root() -> Path:
    return Path(tempfile.gettempdir()) / f"video-triage-{os.getuid()}"


def _triage_root(media_root: Path) -> Path:
    return media_root / ".desk-state" / "video-triage"


def _validate_batch_id(batch_id: JsonValue) -> str | None:
    if not isinstance(batch_id, str) or not _BATCH_ID_RE.fullmatch(batch_id):
        return None
    if batch_id in (".", "..") or ".." in batch_id:
        return None
    return batch_id


def _is_cloud_drive_source(source: str) -> bool:
    norm = source.strip().lower()
    if norm in _CLOUD_SOURCE_EXACT:
        return True
    return ("网盘" in source) or ("drive" in norm) or ("netdisk" in norm)


def _read_prompt_template(version: str) -> tuple[str | None, str | None, str | None]:
    if not isinstance(version, str):
        return None, None, "invalid_prompt_version"
    try:
        is_rulebook = photos_viewing.is_four_tier_version(version)
    except (OSError, ValueError, ImportError):
        return None, None, "prompt_unreadable"
    if version not in SUPPORTED_PROMPT_VERSIONS and not is_rulebook:
        return None, None, "invalid_prompt_version"
    if is_rulebook:
        try:
            mod = photos_viewing._load_rulebook_module()
            text = mod.build_prompt("video", version=version)
        except (OSError, UnicodeDecodeError, ValueError, KeyError, ImportError):
            return None, None, "prompt_unreadable"
        if not isinstance(text, str) or not text.strip():
            return None, None, "prompt_unreadable"
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        return text, digest, None
    path = _PROMPT_DIR / f"{version}.md"
    if path.is_symlink() or not path.is_file():
        return None, None, "prompt_unreadable"
    try:
        raw = path.read_bytes()
        text = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None, None, "prompt_unreadable"
    if not text.strip():
        return None, None, "prompt_unreadable"
    digest = hashlib.sha256(raw).hexdigest()
    return text, digest, None


def _build_task_prompt(base_prompt: str, *, range_start_ms: int, range_end_ms: int, part_index: int, part_count: int) -> str:
    extra = [
        "",
        "本轮时间范围（必须严格首尾覆盖）：",
        f"- 范围起点：{range_start_ms} 毫秒",
        f"- 范围终点：{range_end_ms} 毫秒",
        f"- 本轮片段：第 {part_index}/{part_count} 部分",
        "- 声音未审（audioReviewed: false），只按画面判断。",
    ]
    return base_prompt.rstrip("\n") + "\n" + "\n".join(extra) + "\n"


def _normalize_rel_path(raw: JsonValue) -> str | None:
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip().replace("\\", "/")
    if not cleaned or "\x00" in cleaned or cleaned.startswith("/"):
        return None
    parts = [p for p in cleaned.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return None
    return "/".join(parts)


def _parse_duration_ms(item: Mapping[str, JsonValue]) -> int | None:
    for key in ("durationMs", "duration_ms"):
        val = item.get(key)
        if val is not None and not isinstance(val, bool) and isinstance(val, (int, float)):
            ms = int(round(float(val)))
            return ms if ms > 0 else None
    for key in ("durationSec", "duration_sec", "duration"):
        val = item.get(key)
        if val is not None and not isinstance(val, bool) and isinstance(val, (int, float)):
            ms = int(round(float(val) * 1000.0))
            return ms if ms > 0 else None
    return None


def _load_video_list(list_path: str | Path) -> tuple[list[JsonRecord] | None, str | None]:
    path = Path(list_path)
    try:
        st = path.lstat()
    except FileNotFoundError:
        return None, "list_not_found"
    except PermissionError:
        return None, "list_unreadable"
    except OSError:
        return None, "list_unreadable"
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return None, "list_unreadable"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return None, "list_unreadable"
    except json.JSONDecodeError:
        return None, "list_invalid"

    if isinstance(raw, list):
        rows = raw
    elif isinstance(raw, Mapping):
        candidate = raw.get("items") if "items" in raw else raw.get("videos")
        if not isinstance(candidate, list):
            return None, "list_invalid"
        rows = candidate
    else:
        return None, "list_invalid"

    if not rows:
        return None, "empty_list"

    normalized: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, row in enumerate(rows, start=1):
        if not isinstance(row, Mapping):
            return None, "list_invalid"
        source = row.get("source")
        if not isinstance(source, str) or not source.strip():
            return None, "list_invalid"
        source_str = source.strip()
        rel_raw = row.get("relativePath") if "relativePath" in row else (
            row.get("relative_path") if "relative_path" in row else row.get("path")
        )
        rel = _normalize_rel_path(rel_raw)
        if rel is None:
            return None, "list_invalid"
        expected_ms = _parse_duration_ms(row)
        if expected_ms is None:
            return None, "list_invalid"
        raw_vid = row.get("videoId") or row.get("id")
        if isinstance(raw_vid, str) and raw_vid.strip():
            vid = raw_vid.strip()
        else:
            vid = f"v-{media_id(f'{source_str}:{rel}')}"
        if vid in seen_ids:
            vid = f"{vid}-{idx}"
        seen_ids.add(vid)
        entry: dict[str, Any] = {
            "videoId": vid,
            "source": source_str,
            "relativePath": rel,
            "expectedDurationMs": expected_ms,
        }
        if "downloaded" in row and isinstance(row["downloaded"], bool):
            entry["downloaded"] = row["downloaded"]
        normalized.append(entry)
    return normalized, None


def _has_symlink_component(root: Path, rel_path: str) -> bool:
    cur = root
    for part in rel_path.split("/"):
        cur = cur / part
        if cur.is_symlink():
            return True
    return False


def _check_readable_first_byte(path: Path) -> tuple[bool, str | None, str]:
    try:
        with _open_binary(path, "rb") as fh:
            chunk = fh.read(1)
    except PermissionError:
        return False, "permission_denied", "视频文件没有读取权限。"
    except FileNotFoundError:
        return False, "file_missing", "视频文件不存在。"
    except OSError:
        return False, "file_unreadable", "视频文件无法读取。"
    if not chunk:
        return False, "empty_file", "视频文件为空。"
    return True, None, ""


def _probe_video_file(path: Path) -> JsonRecord:
    try:
        st = path.lstat()
    except FileNotFoundError:
        return {"ok": False, "errorCode": "file_missing", "reason": "视频文件不存在。"}
    except PermissionError:
        return {"ok": False, "errorCode": "permission_denied", "reason": "视频文件没有读取权限。"}
    except OSError:
        return {"ok": False, "errorCode": "stat_failed", "reason": "视频文件状态无法读取。"}

    if stat.S_ISLNK(st.st_mode):
        return {"ok": False, "errorCode": "symlink_not_allowed", "reason": "拒绝读取符号链接文件。"}
    if not stat.S_ISREG(st.st_mode):
        return {"ok": False, "errorCode": "not_a_file", "reason": "目标路径不是普通文件。"}
    if st.st_size <= 0:
        return {"ok": False, "errorCode": "empty_file", "reason": "视频文件为空。"}

    readable, read_err, read_reason = _check_readable_first_byte(path)
    if not readable:
        return {"ok": False, "errorCode": read_err or "file_unreadable", "reason": read_reason}

    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=PROBE_TIMEOUT_SECONDS,
            check=False,
        )
    except FileNotFoundError:
        return {"ok": False, "errorCode": "ffprobe_unavailable", "reason": "本机缺少 ffprobe，无法核对视频时长。"}
    except PermissionError:
        return {"ok": False, "errorCode": "permission_denied", "reason": "没有权限执行 ffprobe 或读取文件。"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "errorCode": "probe_timeout", "reason": "读取视频信息超时。"}
    except OSError:
        return {"ok": False, "errorCode": "probe_unavailable", "reason": "无法调用 ffprobe。"}

    if proc.returncode != 0:
        return {"ok": False, "errorCode": "invalid_video", "reason": "视频文件损坏或无法解码。"}

    try:
        payload = json.loads(proc.stdout.decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        return {"ok": False, "errorCode": "invalid_probe_json", "reason": "视频信息输出格式损坏。"}

    streams = payload.get("streams") or []
    fmt = payload.get("format") or {}
    video_streams = [s for s in streams if isinstance(s, Mapping) and s.get("codec_type") == "video"]
    if not video_streams:
        return {"ok": False, "errorCode": "no_video_stream", "reason": "文件不含视频流。"}
    vstream = video_streams[0]

    dur_raw = fmt.get("duration") or vstream.get("duration")
    try:
        duration_sec = float(dur_raw) if dur_raw is not None else 0.0
    except (TypeError, ValueError):
        duration_sec = 0.0
    if not math.isfinite(duration_sec) or duration_sec <= 0:
        return {"ok": False, "errorCode": "duration_unreadable", "reason": "无法读取视频时长。"}

    fps = 30.0
    for rate_key in ("avg_frame_rate", "r_frame_rate"):
        raw_rate = vstream.get(rate_key)
        if isinstance(raw_rate, str) and raw_rate and raw_rate != "0/0":
            try:
                parsed_fps = float(Fraction(raw_rate))
                if math.isfinite(parsed_fps) and parsed_fps > 0:
                    fps = parsed_fps
                    break
            except (ValueError, ZeroDivisionError):
                continue

    try:
        digest = file_sha256(path)
    except PermissionError:
        return {"ok": False, "errorCode": "permission_denied", "reason": "视频文件没有读取权限。"}
    except OSError:
        return {"ok": False, "errorCode": "file_unreadable", "reason": "读取视频内容失败。"}

    return {
        "ok": True,
        "durationMs": int(round(duration_sec * 1000.0)),
        "fps": fps,
        "sha256": digest,
        "sizeBytes": st.st_size,
    }


def _verify_video_entry(media_root: Path, item: Mapping[str, JsonValue]) -> JsonRecord:
    source = str(item["source"])
    rel = str(item["relativePath"])
    expected_ms = int(item["expectedDurationMs"])
    target = media_root / rel

    if _has_symlink_component(media_root, rel):
        return {
            "status": "unreadable",
            "errorCode": "symlink_not_allowed",
            "reason": "路径包含符号链接，已拒绝读取。",
        }

    is_cloud = _is_cloud_drive_source(source)
    if is_cloud and (item.get("downloaded") is False or not target.exists()):
        return {
            "status": "not_downloaded",
            "errorCode": "not_downloaded",
            "reason": "网盘素材尚未下载，已跳过，未触发下载。",
        }

    try:
        resolved_root = media_root.resolve()
        resolved_target = target.resolve()
    except OSError:
        return {
            "status": "unreadable",
            "errorCode": "path_unreadable",
            "reason": "无法解析视频路径。",
        }
    if not path_inside(resolved_target, resolved_root):
        return {
            "status": "unreadable",
            "errorCode": "path_outside_media_root",
            "reason": "视频路径越出素材根。",
        }

    # Check macOS/cloud SF_DATALESS placeholder before reading bytes, probing, or hashing.
    if archive_batch._is_dataless_placeholder(target):
        return {
            "status": "not_downloaded",
            "errorCode": "not_downloaded",
            "reason": "云端占位文件尚未下载，已跳过，未触发下载。",
        }

    probe = _probe_video_file(target)
    if not probe["ok"]:
        return {
            "status": "unreadable",
            "errorCode": probe["errorCode"],
            "reason": probe["reason"],
        }

    actual_ms = int(probe["durationMs"])
    if abs(actual_ms - expected_ms) > DURATION_TOLERANCE_MS:
        return {
            "status": "unreadable",
            "errorCode": "duration_mismatch",
            "reason": f"清单时长 {expected_ms}ms 与实际时长 {actual_ms}ms 不一致。",
            "durationMs": actual_ms,
        }

    return {
        "status": "ready",
        "errorCode": None,
        "reason": "",
        "durationMs": actual_ms,
        "fps": float(probe["fps"]),
        "sha256": str(probe["sha256"]),
        "sizeBytes": int(probe["sizeBytes"]),
        "absPath": target,
    }


def _recheck_done_video(media_root: Path, prev: Mapping[str, JsonValue]) -> str:
    """Verify whether a previously completed video is unchanged, changed, or currently unreadable.

    Returns one of: ``"unchanged"``, ``"changed"``, ``"missing"``.
    """
    rel = prev.get("relativePath")
    if not isinstance(rel, str) or not rel:
        return "missing"
    if _has_symlink_component(media_root, rel):
        return "missing"
    target = media_root / rel
    try:
        resolved_root = media_root.resolve()
        resolved_target = target.resolve()
    except OSError:
        return "missing"
    if not path_inside(resolved_target, resolved_root):
        return "missing"

    if archive_batch._is_dataless_placeholder(target):
        return "missing"

    try:
        st = target.lstat()
    except OSError:
        return "missing"
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return "missing"

    readable, read_err, _reason = _check_readable_first_byte(target)
    if not readable:
        return "changed" if read_err == "empty_file" else "missing"

    saved_size = prev.get("sizeBytes")
    saved_sha = prev.get("sha256")
    if isinstance(saved_size, int) and not isinstance(saved_size, bool) and st.st_size != saved_size:
        return "changed"
    try:
        current_sha = file_sha256(target)
    except OSError:
        return "missing"
    if not isinstance(saved_sha, str) or not saved_sha or current_sha != saved_sha:
        return "changed"
    return "unchanged"


def _sheet_windows_for_video(duration_ms: int) -> list[dict[str, int]]:
    window_ms = SHORT_WINDOW_MS if duration_ms <= SHORT_VIDEO_THRESHOLD_MS else LONG_WINDOW_MS
    return [
        {"no": idx, "startMs": start, "endMs": min(start + window_ms, duration_ms)}
        for idx, start in enumerate(range(0, duration_ms, window_ms), start=1)
    ]


def _split_video_parts(
    windows: Sequence[dict[str, int]],
    duration_ms: int,
    *,
    max_sheets: int = MAX_SHEETS_PER_CALL,
) -> list[list[dict[str, int]]]:
    if not windows:
        return []
    if len(windows) <= max_sheets and duration_ms < SPLIT_VIDEO_DURATION_MS:
        return [list(windows)]
    duration_parts = (duration_ms // SPLIT_VIDEO_DURATION_MS) + 1 if duration_ms >= SPLIT_VIDEO_DURATION_MS else 1
    part_count = max(
        math.ceil(len(windows) / max_sheets),
        duration_parts,
    )
    base, rem = divmod(len(windows), part_count)
    parts: list[list[dict[str, int]]] = []
    pos = 0
    for idx in range(part_count):
        size = base + (1 if idx < rem else 0)
        if size > 0:
            parts.append(list(windows[pos:pos + size]))
            pos += size
    return parts


def _draw_canary_sheet(color_rgb: tuple[int, int, int], shape_name: str) -> bytes:
    """Draw a 4x4 synthetic contact sheet containing the chosen color and shape on a light background."""
    cols = 4
    rows = 4
    cell = 192
    img = Image.new("RGB", (cols * cell, rows * cell), (245, 245, 245))
    draw = ImageDraw.Draw(img)
    r = 52
    for pos in range(cols * rows):
        ry, rx = divmod(pos, cols)
        ox, oy = rx * cell, ry * cell
        cx, cy = ox + cell // 2, oy + cell // 2 + 8
        if shape_name == "圆":
            draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=color_rgb)
        elif shape_name == "方":
            draw.rectangle([cx - r, cy - r, cx + r, cy + r], fill=color_rgb)
        elif shape_name == "三角":
            pts = [(cx, cy - r), (cx - r - 6, cy + r - 4), (cx + r + 6, cy + r - 4)]
            draw.polygon(pts, fill=color_rgb)
        elif shape_name == "星":
            pts = []
            for i in range(10):
                angle = -math.pi / 2 + i * (math.pi / 5)
                rad = r + 4 if i % 2 == 0 else r * 0.42
                pts.append((cx + rad * math.cos(angle), cy + rad * math.sin(angle)))
            draw.polygon(pts, fill=color_rgb)
        else:
            raise ValueError(f"unsupported canary shape: {shape_name}")
        draw.text((ox + 4, oy + 4), f"{pos * 2.0:.2f}s", fill=(80, 80, 80))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85, optimize=True, progressive=False)
    return buf.getvalue()


def _generate_canary_sheet(rng: random.Random) -> JsonRecord:
    cname, rgb, cwords = rng.choice(photos_viewing._CANARY_COLORS)
    sname, swords = rng.choice(photos_viewing._CANARY_SHAPES)
    return {
        "kind": "canary_sheet",
        "color": cname,
        "colorWords": cwords,
        "shape": sname,
        "shapeWords": swords,
        "jpeg": _draw_canary_sheet(rgb, sname),
    }


def _strip_jpeg_metadata(raw_jpeg: bytes) -> bytes:
    """Ensure contact sheet JPEG carries no EXIF/GPS/shooting metadata."""
    with Image.open(io.BytesIO(raw_jpeg)) as img:
        img.load()
        rgb = img.convert("RGB")
        clean = Image.frombytes("RGB", rgb.size, rgb.tobytes())
    buf = io.BytesIO()
    clean.save(buf, format="JPEG", quality=88, optimize=True, progressive=False)
    return buf.getvalue()


def _build_part_sheets(
    video_path: Path,
    windows: Sequence[dict[str, int]],
    fps: float,
) -> tuple[list[tuple[dict[str, int], bytes]] | None, str | None]:
    built: list[tuple[dict[str, int], bytes]] = []
    for win in windows:
        try:
            sheet_bytes, _motion_label = rename_media_file._window_sheet(
                video_path, win["startMs"], win["endMs"], fps
            )
            clean_bytes = _strip_jpeg_metadata(sheet_bytes)
        except (ValueError, OSError, subprocess.SubprocessError):
            return None, "sheet_extract_failed"
        built.append((win, clean_bytes))
    return built, None


def _load_video_result_json(run_dir: Path) -> tuple[JsonRecord | None, str | None]:
    result_path = run_dir / "结果.json"
    try:
        st = result_path.lstat()
    except FileNotFoundError:
        return None, "output_missing"
    except OSError:
        return None, "output_schema_invalid"
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode) or st.st_size <= 0:
        return None, "output_schema_invalid"
    try:
        raw = json.loads(result_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None, "output_invalid_json"
    if not isinstance(raw, dict):
        return None, "output_schema_invalid"
    return raw, None


def _valid_video_flaw(tier: str, flaw: JsonValue, *, prompt_version: str = DEFAULT_PROMPT_VERSION) -> bool:
    if photos_viewing.is_four_tier_version(prompt_version):
        mod = photos_viewing._load_rulebook_module()
        return flaw in mod.R4_VIDEO_FLAWS and (flaw == "无" or tier == "删除")
    return flaw in VALID_FLAWS and (tier == "建议删") == (flaw != "无")


def _validate_segments(
    raw_segments: JsonValue,
    range_start: int,
    range_end: int,
    *,
    prompt_version: str = DEFAULT_PROMPT_VERSION,
) -> tuple[list[JsonRecord] | None, str | None]:
    """Strictly validate segment continuity, bounds, <=120s limit, tier/flaw rule, and bestMs."""
    if not isinstance(raw_segments, list) or not raw_segments:
        return None, "segment_schema_invalid"

    four_tier = photos_viewing.is_four_tier_version(prompt_version)
    valid_tiers = photos_viewing.VALID_FOUR_TIERS if four_tier else VALID_TIERS

    prev_end: int | None = None
    for idx, item in enumerate(raw_segments):
        if not isinstance(item, Mapping):
            return None, "segment_schema_invalid"
        start = item.get("startMs")
        end = item.get("endMs")
        if type(start) is not int or type(end) is not int:
            return None, "segment_schema_invalid"
        if start < range_start or end > range_end or start >= end:
            return None, "segment_out_of_bounds"
        if idx == 0:
            if start > range_start:
                return None, "segment_gap"
        else:
            assert prev_end is not None
            if start < prev_end:
                return None, "segment_overlap"
            if start > prev_end:
                return None, "segment_gap"
        if end - start > MAX_SEGMENT_MS:
            return None, "segment_too_long"
        prev_end = end

    if prev_end != range_end:
        return None, "segment_gap"

    # Reuse rename_media_file._parse_model_segments for canonical contiguity/bounds/line verification.
    base_parsed = rename_media_file._parse_model_segments(list(raw_segments), range_start, range_end)
    if base_parsed is None:
        return None, "segment_schema_invalid"

    validated: list[dict[str, Any]] = []
    for raw_item, base_item in zip(raw_segments, base_parsed):
        tier = raw_item.get("tier")
        reason = raw_item.get("reason")
        flaw = raw_item.get("flaw")
        best_ms = raw_item.get("bestMs")
        if tier not in valid_tiers:
            return None, "segment_schema_invalid"
        if not isinstance(reason, str) or not reason.strip():
            return None, "segment_schema_invalid"
        if not _valid_video_flaw(tier, flaw, prompt_version=prompt_version):
            return None, "segment_invalid_flaw_tier"
        start = base_item["startMs"]
        end = base_item["endMs"]
        if type(best_ms) is not int or not (start <= best_ms <= end):
            return None, "segment_invalid_best_ms"
        seg: dict[str, Any] = {
            "startMs": start,
            "endMs": end,
            "line": base_item["line"],
            "tier": tier,
            "reason": reason.strip(),
            "flaw": flaw,
            "bestMs": best_ms,
        }
        if four_tier:
            rule = raw_item.get("rule")
            fix = raw_item.get("fix")
            hit = raw_item.get("hit")
            if not photos_viewing._valid_r4_rule(rule, kind="video", version=prompt_version):
                return None, "segment_schema_invalid"
            if not photos_viewing._valid_r4_fix(tier, fix):
                return None, "segment_invalid_flaw_tier" if (tier == "删除" and isinstance(fix, str) and fix.strip() and fix.strip() != "无") else "segment_schema_invalid"
            if not photos_viewing._valid_r4_hit(tier, hit):
                return None, "segment_schema_invalid"
            seg["rule"] = rule.strip()
            seg["fix"] = fix.strip()
            seg["hit"] = hit.strip() or "无"
            if photos_viewing.requires_info_version(prompt_version):
                clean_info, info_truncated = photos_viewing.validate_and_normalize_info(raw_item.get("info"))
                if clean_info is None:
                    return None, "segment_schema_invalid"
                seg["info"] = clean_info
                if info_truncated or raw_item.get("infoTruncated") is True:
                    seg["infoTruncated"] = True
        validated.append(seg)
    return validated, None


def _parse_call_result(
    payload: Mapping[str, JsonValue],
    *,
    expected_codes: Sequence[str],
    canary_code: str,
    canary_spec: Mapping[str, JsonValue],
    range_start: int,
    range_end: int,
    prompt_version: str = DEFAULT_PROMPT_VERSION,
) -> tuple[list[JsonRecord] | None, str | None]:
    raw_sheets = payload.get("sheets")
    raw_segments = payload.get("segments")
    if not isinstance(raw_sheets, list):
        return None, "output_schema_invalid"
    if len(raw_sheets) != len(expected_codes):
        return None, "output_count_mismatch"

    expected_set = set(expected_codes)
    seen_by_code: dict[str, str] = {}
    for row in raw_sheets:
        if not isinstance(row, Mapping):
            return None, "output_schema_invalid"
        code = row.get("n")
        seen = row.get("seen")
        if not isinstance(code, str) or code not in expected_set or code in seen_by_code:
            return None, "output_id_mismatch"
        if not isinstance(seen, str) or not seen.strip():
            return None, "output_schema_invalid"
        seen_by_code[code] = seen.strip()

    if set(seen_by_code.keys()) != expected_set:
        return None, "output_id_mismatch"

    if not photos_viewing._check_main_canary(seen_by_code[canary_code], canary_spec):
        return None, "canary_failed"

    return _validate_segments(raw_segments, range_start, range_end, prompt_version=prompt_version)


def _merge_part_segments(
    part_segments: Sequence[Sequence[JsonRecord]],
    duration_ms: int,
    *,
    prompt_version: str = DEFAULT_PROMPT_VERSION,
) -> tuple[list[JsonRecord] | None, str | None]:
    if not part_segments:
        return None, "segment_schema_invalid"
    merged: list[dict[str, Any]] = [dict(s) for s in part_segments[0]]
    for part in part_segments[1:]:
        if not part:
            return None, "segment_schema_invalid"
        left = merged[-1]
        right = part[0]
        if (
            left["endMs"] == right["startMs"]
            and left["line"] == right["line"]
            and left["tier"] == right["tier"]
            and left["flaw"] == right["flaw"]
            and left.get("rule") == right.get("rule")
            and left.get("fix") == right.get("fix")
            and left.get("hit") == right.get("hit")
            and (right["endMs"] - left["startMs"]) <= MAX_SEGMENT_MS
        ):
            left_len = left["endMs"] - left["startMs"]
            right_len = right["endMs"] - right["startMs"]
            best_ms = right["bestMs"] if right_len > left_len else left["bestMs"]
            if right_len > left_len and "info" in right:
                left["info"] = right["info"]
            if left.get("infoTruncated") is True or right.get("infoTruncated") is True:
                left["infoTruncated"] = True
            left["endMs"] = right["endMs"]
            left["bestMs"] = best_ms
            merged.extend(dict(s) for s in part[1:])
        else:
            merged.extend(dict(s) for s in part)
    return _validate_segments(merged, 0, duration_ms, prompt_version=prompt_version)


def _run_single_part(
    *,
    part_sheets: Sequence[tuple[dict[str, int], bytes]],
    part_index: int,
    part_count: int,
    base_prompt: str,
    prompt_version: str = DEFAULT_PROMPT_VERSION,
    viewer: photo_viewers.PhotoViewer,
    env: Mapping[str, str],
    temp_root: Path,
    timeout_sec: float,
    cli_command: Sequence[str] | None,
    rng: random.Random,
) -> tuple[list[JsonRecord] | None, str | None]:
    range_start = int(part_sheets[0][0]["startMs"])
    range_end = int(part_sheets[-1][0]["endMs"])
    canary = _generate_canary_sheet(rng)

    entries: list[dict[str, Any]] = []
    for win, jpeg in part_sheets:
        entries.append({
            "kind": "real",
            "startMs": int(win["startMs"]),
            "endMs": int(win["endMs"]),
            "jpeg": jpeg,
        })
    entries.append({
        "kind": "canary",
        "spec": canary,
        "jpeg": canary["jpeg"],
    })
    rng.shuffle(entries)

    total = len(entries)
    expected_codes: list[str] = []
    images: list[tuple[str, bytes]] = []
    csv_rows: list[tuple[Any, ...]] = []
    canary_code = ""
    for idx, entry in enumerate(entries, start=1):
        code = photos_viewing._format_code(idx, total)
        expected_codes.append(code)
        images.append((code, entry["jpeg"]))
        if entry["kind"] == "real":
            csv_rows.append((code, "视频拼图", entry["startMs"], entry["endMs"]))
        else:
            canary_code = code
            csv_rows.append((code, "核对图", "", ""))

    task_prompt = _build_task_prompt(
        base_prompt,
        range_start_ms=range_start,
        range_end_ms=range_end,
        part_index=part_index,
        part_count=part_count,
    )

    run_dir, lock_path, lock_fh = photos_viewing._create_run_dir(temp_root)
    try:
        photos_viewing._write_run_workspace(
            run_dir,
            images=images,
            csv_header=("编号", "用途", "开始毫秒", "结束毫秒"),
            csv_rows=csv_rows,
            task_prompt=task_prompt,
        )
        cli_err = photo_viewers.run_in_dir(
            viewer,
            run_dir,
            prompt=_CLI_PROMPT,
            env=env,
            timeout_sec=timeout_sec,
            cli_command=cli_command,
        )
        if cli_err is not None:
            return None, cli_err
        raw_payload, load_err = _load_video_result_json(run_dir)
        if load_err is not None or raw_payload is None:
            return None, load_err or "output_missing"
        return _parse_call_result(
            raw_payload,
            expected_codes=expected_codes,
            canary_code=canary_code,
            canary_spec=canary,
            range_start=range_start,
            range_end=range_end,
            prompt_version=prompt_version,
        )
    finally:
        photos_viewing._remove_run_dir(run_dir, lock_path, lock_fh)


def _judge_video_with_retry(
    *,
    video_path: Path,
    duration_ms: int,
    fps: float,
    base_prompt: str,
    prompt_version: str = DEFAULT_PROMPT_VERSION,
    viewer: photo_viewers.PhotoViewer,
    env: Mapping[str, str],
    temp_root: Path,
    timeout_sec: float | None,
    cli_command: Sequence[str] | None,
    rng: random.Random,
) -> JsonRecord:
    windows = _sheet_windows_for_video(duration_ms)
    parts = _split_video_parts(windows, duration_ms, max_sheets=MAX_SHEETS_PER_CALL)

    # Extract sheets once per video (deterministic); reuse across retry attempt if needed.
    part_sheets_list: list[list[tuple[dict[str, int], bytes]]] = []
    for part_windows in parts:
        built, err = _build_part_sheets(video_path, part_windows, fps)
        if err is not None or built is None:
            return {
                "status": "unreadable",
                "errorCode": err or "sheet_extract_failed",
                "reason": "抽帧生成拼图失败，视频画面无法读取。",
                "attempts": 0,
                "sheetCount": len(windows),
                "partCount": len(parts),
                "segments": [],
            }
        part_sheets_list.append(built)

    last_err = "cli_failed"
    for attempt in range(1, MAX_VIDEO_ATTEMPTS + 1):
        part_results: list[list[dict[str, Any]]] = []
        attempt_err: str | None = None
        for p_idx, part_sheets in enumerate(part_sheets_list, start=1):
            call_timeout = (
                float(timeout_sec)
                if timeout_sec is not None
                else photos_viewing.compute_timeout_seconds(len(part_sheets) + 1)
            )
            segs, err = _run_single_part(
                part_sheets=part_sheets,
                part_index=p_idx,
                part_count=len(part_sheets_list),
                base_prompt=base_prompt,
                prompt_version=prompt_version,
                viewer=viewer,
                env=env,
                temp_root=temp_root,
                timeout_sec=call_timeout,
                cli_command=cli_command,
                rng=rng,
            )
            if err is not None or segs is None:
                attempt_err = err or "cli_failed"
                break
            part_results.append(segs)

        if attempt_err is None:
            merged, merge_err = _merge_part_segments(part_results, duration_ms, prompt_version=prompt_version)
            if merge_err is None and merged is not None:
                return {
                    "status": "done",
                    "errorCode": None,
                    "reason": "",
                    "attempts": attempt,
                    "sheetCount": len(windows),
                    "partCount": len(parts),
                    "segments": merged,
                }
            attempt_err = merge_err or "segment_schema_invalid"

        last_err = attempt_err
        if last_err in _FATAL_VIEWER_ERRORS:
            return {
                "status": "fatal",
                "errorCode": last_err,
                "reason": f"看图中断或不可用（{last_err}）。",
                "attempts": attempt,
                "sheetCount": len(windows),
                "partCount": len(parts),
                "segments": [],
            }

    if last_err in _UNPARSED_ERRORS:
        return {
            "status": "unparsed",
            "errorCode": last_err,
            "reason": UNPARSED_REASON,
            "attempts": MAX_VIDEO_ATTEMPTS,
            "sheetCount": len(windows),
            "partCount": len(parts),
            "segments": [],
        }

    reason_text = (
        "混入的假图核对未通过，整次作废。"
        if last_err == "canary_failed"
        else f"看图失败（{last_err}）。"
    )
    return {
        "status": "failed",
        "errorCode": last_err,
        "reason": reason_text,
        "attempts": MAX_VIDEO_ATTEMPTS,
        "sheetCount": len(windows),
        "partCount": len(parts),
        "segments": [],
    }


def _compute_counts(videos: Sequence[Mapping[str, JsonValue]]) -> dict[str, int]:
    counts = {
        "total": len(videos),
        "inCurrentList": 0,
        "notInCurrentList": 0,
        "done": 0,
        "pending": 0,
        "unreadable": 0,
        "notDownloaded": 0,
        "unparsed": 0,
        "failed": 0,
        "sourceMissing": 0,
    }
    for v in videos:
        if v.get("inCurrentList", True):
            counts["inCurrentList"] += 1
        else:
            counts["notInCurrentList"] += 1
        if v.get("sourceMissing"):
            counts["sourceMissing"] += 1
        st = v.get("status")
        if st == "done":
            counts["done"] += 1
        elif st == "pending":
            counts["pending"] += 1
        elif st == "unreadable":
            counts["unreadable"] += 1
        elif st == "not_downloaded":
            counts["notDownloaded"] += 1
        elif st == "unparsed":
            counts["unparsed"] += 1
        elif st == "failed":
            counts["failed"] += 1
    return counts


def _collect_failed_videos(videos: Sequence[Mapping[str, JsonValue]]) -> list[JsonRecord]:
    failed: list[dict[str, Any]] = []
    for v in videos:
        if v.get("status") in ("unparsed", "failed"):
            failed.append({
                "videoId": str(v.get("videoId") or ""),
                "errorCode": str(v.get("errorCode") or "unknown"),
                "reason": str(v.get("reason") or ""),
            })
    return failed


def _load_batch_file(batch_dir: Path) -> tuple[JsonRecord | None, str | None]:
    if batch_dir.is_symlink():
        return None, "batch_unreadable"
    if not batch_dir.exists():
        return None, "batch_not_found"
    if not batch_dir.is_dir():
        return None, "batch_unreadable"
    batch_file = batch_dir / "batch.json"
    try:
        st = batch_file.lstat()
    except FileNotFoundError:
        return None, "batch_not_found"
    except OSError:
        return None, "batch_unreadable"
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return None, "batch_unreadable"
    try:
        doc = json.loads(batch_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None, "batch_unreadable"
    if (
        not isinstance(doc, dict)
        or doc.get("schemaVersion") != BATCH_SCHEMA_VERSION
        or not isinstance(doc.get("batchId"), str)
        or not isinstance(doc.get("videos"), list)
    ):
        return None, "batch_unreadable"
    return doc, None


def _save_batch_file(batch_dir: Path, doc: Mapping[str, JsonValue]) -> None:
    photos_viewing._ensure_private_dir(batch_dir.parent.parent)
    photos_viewing._ensure_private_dir(batch_dir.parent)
    photos_viewing._ensure_private_dir(batch_dir)
    write_json_atomic(
        batch_dir / "batch.json",
        doc,
        random_temp=True,
        temp_prefix=".batch.",
        temp_suffix=".tmp",
        mode=0o600,
        cleanup="error",
        create_parent=False,
    )


def _check_media_root(media_root: str | Path | None) -> tuple[Path | None, str | None]:
    root = local_media_root(media_root)
    if root.is_symlink():
        return None, "media_root_unreadable"
    if not root.exists():
        return None, "media_root_missing"
    if not root.is_dir():
        return None, "media_root_unreadable"
    desk_state = root / ".desk-state"
    if desk_state.is_symlink() or (desk_state.exists() and not desk_state.is_dir()):
        return None, "batch_unreadable"
    triage_dir = _triage_root(root)
    if triage_dir.is_symlink() or (triage_dir.exists() and not triage_dir.is_dir()):
        return None, "batch_unreadable"
    return root, None


def _contains_local_abs_path(value: JsonValue, forbidden_roots: Sequence[str]) -> bool:
    if isinstance(value, str):
        for prefix in forbidden_roots:
            if prefix and prefix in value:
                return True
        if re.search(r"(^|[\s\"'(=])/(Users|home|root|Volumes|private|tmp|var)/", value):
            return True
        return False
    if isinstance(value, Mapping):
        return any(
            _contains_local_abs_path(k, forbidden_roots) or _contains_local_abs_path(v, forbidden_roots)
            for k, v in value.items()
        )
    if isinstance(value, (list, tuple)):
        return any(_contains_local_abs_path(item, forbidden_roots) for item in value)
    return False


def _format_summary_message(doc: Mapping[str, JsonValue], *, code: str | None = None) -> str:
    counts = doc.get("counts") or {}
    base = (
        f"批次 {doc.get('batchId')}：共 {counts.get('total', 0)} 个视频，"
        f"完成 {counts.get('done', 0)}，待看 {counts.get('pending', 0)}，"
        f"读不到 {counts.get('unreadable', 0)}，未下载 {counts.get('notDownloaded', 0)}，"
        f"没看懂 {counts.get('unparsed', 0)}，失败 {counts.get('failed', 0)}。"
    )
    if code == "consecutive_failures":
        failed = doc.get("failedVideos") or []
        detail = "、".join(f"{f['videoId']}({f['errorCode']})" for f in failed)
        return f"连续 {MAX_CONSECUTIVE_FAILURES} 个视频失败已停止：{detail}。{base}"
    if code:
        return f"批次暂停（{code}）。{base}"
    return base


def _archive_batch_file(batch_dir: Path) -> str | None:
    batch_file = batch_dir / "batch.json"
    if not batch_file.exists() or batch_file.is_symlink():
        return None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    candidate = batch_dir / f"batch.{stamp}.json"
    idx = 1
    while candidate.exists() or candidate.is_symlink():
        candidate = batch_dir / f"batch.{stamp}.{idx}.json"
        idx += 1
    os.replace(batch_file, candidate)
    return candidate.name


def _resolve_target_path(path: Path) -> Path:
    unresolved: list[str] = []
    cur = path
    while not cur.exists() and not cur.is_symlink():
        parent = cur.parent
        if parent == cur:
            break
        unresolved.append(cur.name)
        cur = parent
    resolved = cur.resolve()
    for part in reversed(unresolved):
        resolved = resolved / part
    return resolved


def _is_own_export_file(path: Path) -> bool:
    try:
        st = path.lstat()
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return False
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False
    return isinstance(raw, dict) and raw.get(EXPORT_MARKER_KEY) == EXPORT_MARKER_VALUE


def _validate_export_destination(dest: Path, root: Path, batch_dir: Path) -> str | None:
    if dest.is_symlink():
        return "export_path_unwritable"
    if dest.name == "batch.json":
        return "export_path_forbidden"
    try:
        root_resolved = root.resolve()
        batch_dir_resolved = batch_dir.resolve()
        dest_resolved = _resolve_target_path(dest)
    except OSError:
        return "export_path_unwritable"
    if dest_resolved.name == "batch.json":
        return "export_path_forbidden"
    if path_inside(dest_resolved, root_resolved):
        is_allowed_name = dest_resolved.name.startswith("export") and dest_resolved.name.endswith(".json")
        if dest_resolved.parent != batch_dir_resolved or not is_allowed_name:
            return "export_path_forbidden"
    if dest.exists():
        if dest.is_dir():
            return "export_path_exists"
        if not _is_own_export_file(dest):
            return "export_path_exists"
    return None


def _run_batch_locked(
    *,
    items: Sequence[JsonRecord],
    valid_batch_id: str,
    root: Path,
    batch_dir: Path,
    viewer: photo_viewers.PhotoViewer,
    prompt_version: str,
    prompt_sha: str,
    base_prompt: str,
    timeout_sec: float | None,
    rerun: bool,
    retry_failed: bool,
    cli_command: Sequence[str] | None,
    real_home: Path | None,
    temp_root: Path | None,
    rng_seed: int | None,
    use_agent_proxy: bool,
) -> JsonRecord:
    existing_doc: dict[str, Any] | None = None
    if batch_dir.exists() or batch_dir.is_symlink():
        existing_doc, b_err = _load_batch_file(batch_dir)
        if b_err == "batch_unreadable":
            return {"ok": False, "code": "batch_unreadable", "message": "已有批次文件损坏或不可读，未覆盖。"}
        if b_err == "batch_not_found" and any(batch_dir.iterdir()):
            return {"ok": False, "code": "batch_unreadable", "message": "已有批次目录缺少 batch.json，已停止。"}

    existing_by_id: dict[str, dict[str, Any]] = {}
    existing_order: list[str] = []
    if existing_doc is not None and not rerun:
        if (
            existing_doc.get("viewerId") != viewer.viewer_id
            or existing_doc.get("tool") != viewer.tool
            or existing_doc.get("model") != viewer.model
            or existing_doc.get("promptVersion") != prompt_version
            or existing_doc.get("promptSha256") != prompt_sha
        ):
            return {
                "ok": False,
                "code": "resume_config_mismatch",
                "message": "续跑的看图人、模型、说明版本或说明内容与原批次不一致，已停止。",
            }
        for v in existing_doc.get("videos") or ():
            if isinstance(v, Mapping) and isinstance(v.get("videoId"), str):
                vid = v["videoId"]
                existing_by_id[vid] = dict(v)
                existing_order.append(vid)

    archived_batch_file: str | None = None
    if existing_doc is not None and rerun:
        archived_batch_file = _archive_batch_file(batch_dir)

    # Prepare video records for this run (preserving completed/failed videos & dropped-list history when resuming).
    now_str = now_iso()
    videos: list[dict[str, Any]] = []
    ready_paths: dict[str, tuple[Path, int, float]] = {}
    current_ids: set[str] = set()
    invalidated_count = 0

    for item in items:
        vid = item["videoId"]
        current_ids.add(vid)
        prev = existing_by_id.get(vid)

        if prev is not None and prev.get("status") == "done":
            recheck = _recheck_done_video(root, prev)
            if recheck == "unchanged":
                kept = dict(prev)
                kept["inCurrentList"] = True
                kept["sourceMissing"] = False
                videos.append(kept)
                continue
            if recheck == "missing":
                kept = dict(prev)
                kept["inCurrentList"] = True
                kept["sourceMissing"] = True
                kept["updatedAt"] = now_str
                videos.append(kept)
                continue
            # Content changed on disk: invalidate old result and re-verify for viewing.
            invalidated_count += 1

        if prev is not None and prev.get("status") in ("unparsed", "failed") and not retry_failed:
            kept = dict(prev)
            kept["inCurrentList"] = True
            videos.append(kept)
            continue

        verified = _verify_video_entry(root, item)
        if verified["status"] == "ready":
            ready_paths[vid] = (verified["absPath"], int(verified["durationMs"]), float(verified["fps"]))
            videos.append({
                "videoId": vid,
                "source": item["source"],
                "relativePath": item["relativePath"],
                "expectedDurationMs": item["expectedDurationMs"],
                "durationMs": int(verified["durationMs"]),
                "fps": float(verified["fps"]),
                "sha256": verified["sha256"],
                "sizeBytes": int(verified["sizeBytes"]),
                "status": "pending",
                "errorCode": None,
                "reason": "",
                "attempts": 0,
                "sheetCount": 0,
                "partCount": 0,
                "audioReviewed": False,
                "inCurrentList": True,
                "sourceMissing": False,
                "segments": [],
                "updatedAt": now_str,
            })
        else:
            videos.append({
                "videoId": vid,
                "source": item["source"],
                "relativePath": item["relativePath"],
                "expectedDurationMs": item["expectedDurationMs"],
                "durationMs": verified.get("durationMs"),
                "fps": None,
                "sha256": None,
                "sizeBytes": None,
                "status": verified["status"],
                "errorCode": verified["errorCode"],
                "reason": verified["reason"],
                "attempts": 0,
                "sheetCount": 0,
                "partCount": 0,
                "audioReviewed": False,
                "inCurrentList": True,
                "sourceMissing": False,
                "segments": [],
                "updatedAt": now_str,
            })

    # Keep videos from previous list that are absent from the resumed list (never drop results).
    if existing_doc is not None and not rerun:
        for prev_vid in existing_order:
            if prev_vid in current_ids:
                continue
            kept = dict(existing_by_id[prev_vid])
            kept["inCurrentList"] = False
            videos.append(kept)

    batch_doc: dict[str, Any] = {
        "schemaVersion": BATCH_SCHEMA_VERSION,
        "batchId": valid_batch_id,
        "status": "running",
        "promptVersion": prompt_version,
        "promptSha256": prompt_sha,
        "viewerId": viewer.viewer_id,
        "tool": viewer.tool,
        "account": viewer.account,
        "model": viewer.model,
        "audioReviewed": False,
        "createdAt": (existing_doc.get("createdAt") if existing_doc and not rerun else now_str),
        "updatedAt": now_str,
        "counts": _compute_counts(videos),
        "consecutiveFailures": 0,
        "invalidatedCount": invalidated_count,
        "archivedBatchFile": archived_batch_file,
        "stopReason": None,
        "failedVideos": _collect_failed_videos(videos),
        "videos": videos,
    }
    _save_batch_file(batch_dir, batch_doc)

    # Only prepare viewer environment if there are in-list pending videos to view.
    pending_videos = [v for v in videos if v.get("inCurrentList", True) and v["status"] == "pending"]
    if not pending_videos:
        batch_doc["status"] = "done"
        batch_doc["updatedAt"] = now_iso()
        batch_doc["counts"] = _compute_counts(videos)
        batch_doc["failedVideos"] = _collect_failed_videos(videos)
        _save_batch_file(batch_dir, batch_doc)
        return {
            "ok": True,
            "code": None,
            "message": _format_summary_message(batch_doc),
            **batch_doc,
        }

    home_dir = real_home if real_home is not None else photos_viewing._default_real_home()
    env, env_err = photo_viewers.prepare_env(viewer, home_dir, use_agent_proxy=use_agent_proxy)
    if env_err is not None or env is None:
        batch_doc["status"] = "interrupted"
        batch_doc["stopReason"] = env_err or "not_logged_in"
        batch_doc["updatedAt"] = now_iso()
        _save_batch_file(batch_dir, batch_doc)
        return {
            "ok": False,
            "code": env_err or "not_logged_in",
            "message": _format_summary_message(batch_doc, code=env_err or "not_logged_in"),
            **batch_doc,
        }

    work_temp_root = temp_root if temp_root is not None else _default_temp_root()
    rng = random.Random(rng_seed) if rng_seed is not None else random.SystemRandom()
    consecutive_failures = 0

    for video in videos:
        if not video.get("inCurrentList", True) or video["status"] != "pending":
            continue
        vid = video["videoId"]
        video_path, duration_ms, fps = ready_paths[vid]
        outcome = _judge_video_with_retry(
            video_path=video_path,
            duration_ms=duration_ms,
            fps=fps,
            base_prompt=base_prompt,
            prompt_version=prompt_version,
            viewer=viewer,
            env=env,
            temp_root=work_temp_root,
            timeout_sec=timeout_sec,
            cli_command=cli_command,
            rng=rng,
        )

        if outcome["status"] == "fatal":
            # Keep video pending so resume picks it up directly.
            video["attempts"] = outcome["attempts"]
            video["errorCode"] = outcome["errorCode"]
            video["reason"] = outcome["reason"]
            video["updatedAt"] = now_iso()
            batch_doc["status"] = "interrupted"
            batch_doc["stopReason"] = outcome["errorCode"]
            batch_doc["updatedAt"] = now_iso()
            batch_doc["counts"] = _compute_counts(videos)
            batch_doc["consecutiveFailures"] = consecutive_failures
            batch_doc["failedVideos"] = _collect_failed_videos(videos)
            _save_batch_file(batch_dir, batch_doc)
            return {
                "ok": False,
                "code": outcome["errorCode"],
                "message": _format_summary_message(batch_doc, code=outcome["errorCode"]),
                **batch_doc,
            }

        video["status"] = outcome["status"]
        video["errorCode"] = outcome["errorCode"]
        video["reason"] = outcome["reason"]
        video["attempts"] = outcome["attempts"]
        video["sheetCount"] = outcome["sheetCount"]
        video["partCount"] = outcome["partCount"]
        video["segments"] = outcome["segments"]
        video["audioReviewed"] = False
        video["updatedAt"] = now_iso()

        if outcome["status"] == "done":
            consecutive_failures = 0
        elif outcome["status"] in ("unparsed", "failed"):
            consecutive_failures += 1

        batch_doc["updatedAt"] = now_iso()
        batch_doc["counts"] = _compute_counts(videos)
        batch_doc["consecutiveFailures"] = consecutive_failures
        batch_doc["failedVideos"] = _collect_failed_videos(videos)

        if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
            batch_doc["status"] = "stopped_consecutive_failures"
            batch_doc["stopReason"] = "consecutive_failures"
            _save_batch_file(batch_dir, batch_doc)
            return {
                "ok": False,
                "code": "consecutive_failures",
                "message": _format_summary_message(batch_doc, code="consecutive_failures"),
                **batch_doc,
            }

        _save_batch_file(batch_dir, batch_doc)

    batch_doc["status"] = "done"
    batch_doc["stopReason"] = None
    batch_doc["updatedAt"] = now_iso()
    batch_doc["counts"] = _compute_counts(videos)
    batch_doc["failedVideos"] = _collect_failed_videos(videos)
    _save_batch_file(batch_dir, batch_doc)
    return {
        "ok": True,
        "code": None,
        "message": _format_summary_message(batch_doc),
        **batch_doc,
    }


def run_batch(
    list_path: str | Path,
    batch_id: str,
    *,
    media_root: str | Path | None = None,
    viewer_id: str | None = None,
    prompt_version: str = DEFAULT_PROMPT_VERSION,
    timeout_sec: float | None = None,
    rerun: bool = False,
    retry_failed: bool = False,
    cli_command: Sequence[str] | None = None,
    real_home: Path | None = None,
    temp_root: Path | None = None,
    rng_seed: int | None = None,
    use_agent_proxy: bool = True,
) -> JsonRecord:
    """Run or resume a video segment triage batch under <media_root>/.desk-state/video-triage/<batch_id>/."""
    # 1. Fail-closed viewer authorization before touching files, temp dirs, locks, or batch state.
    viewer, v_err = photo_viewers.resolve_viewer(viewer_id)
    if v_err is not None or viewer is None:
        return {
            "ok": False,
            "code": v_err or "viewer_not_authorized",
            "message": "该看图人未开放，已停止且未换用其他账号或模型。",
        }

    valid_batch_id = _validate_batch_id(batch_id)
    if valid_batch_id is None:
        return {"ok": False, "code": "invalid_argument", "message": "批次名无效。"}

    if timeout_sec is not None and (isinstance(timeout_sec, bool) or not isinstance(timeout_sec, (int, float)) or timeout_sec <= 0):
        return {"ok": False, "code": "invalid_argument", "message": "超时参数无效。"}

    base_prompt, prompt_sha, p_err = _read_prompt_template(prompt_version)
    if p_err is not None or base_prompt is None or prompt_sha is None:
        return {"ok": False, "code": p_err or "prompt_unreadable", "message": "视频分段说明版本无效或读不到。"}

    root, root_err = _check_media_root(media_root)
    if root_err is not None or root is None:
        return {"ok": False, "code": root_err or "media_root_unreadable", "message": "素材根目录不可读或不存在。"}

    items, list_err = _load_video_list(list_path)
    if list_err is not None or items is None:
        return {"ok": False, "code": list_err or "list_invalid", "message": f"视频清单无法使用（{list_err}）。"}

    triage_root = _triage_root(root)
    batch_dir = triage_root / valid_batch_id
    lock_path = triage_root / f".{valid_batch_id}.lock"
    if lock_path.is_symlink():
        return {"ok": False, "code": "batch_unreadable", "message": "批次锁路径异常，已停止。"}

    photos_viewing._ensure_private_dir(root / ".desk-state")
    photos_viewing._ensure_private_dir(triage_root)
    with photos_album_pull.acquire_file_lock(lock_path) as acquired:
        if not acquired:
            return {
                "ok": False,
                "code": "busy",
                "message": "该批次正在运行中，已停止且未写入任何文件。",
            }
        return _run_batch_locked(
            items=items,
            valid_batch_id=valid_batch_id,
            root=root,
            batch_dir=batch_dir,
            viewer=viewer,
            prompt_version=prompt_version,
            prompt_sha=prompt_sha,
            base_prompt=base_prompt,
            timeout_sec=timeout_sec,
            rerun=rerun,
            retry_failed=retry_failed,
            cli_command=cli_command,
            real_home=real_home,
            temp_root=temp_root,
            rng_seed=rng_seed,
            use_agent_proxy=use_agent_proxy,
        )


def batch_status(
    batch_id: str,
    *,
    media_root: str | Path | None = None,
) -> JsonRecord:
    """Read status and counts of a video triage batch without modifying disk."""
    valid_batch_id = _validate_batch_id(batch_id)
    if valid_batch_id is None:
        return {"ok": False, "code": "invalid_argument", "message": "批次名无效。"}
    root, root_err = _check_media_root(media_root)
    if root_err is not None or root is None:
        return {"ok": False, "code": root_err or "media_root_unreadable", "message": "素材根目录不可读或不存在。"}

    batch_dir = _triage_root(root) / valid_batch_id
    doc, b_err = _load_batch_file(batch_dir)
    if b_err is not None or doc is None:
        msg = "找不到该视频初筛批次。" if b_err == "batch_not_found" else "批次文件损坏或不可读。"
        return {"ok": False, "code": b_err or "batch_unreadable", "message": msg}

    counts = _compute_counts(doc.get("videos") or ())
    failed_videos = _collect_failed_videos(doc.get("videos") or ())
    out = {
        "ok": True,
        "code": None,
        "batchId": doc["batchId"],
        "status": doc.get("status"),
        "promptVersion": doc.get("promptVersion"),
        "viewerId": doc.get("viewerId"),
        "model": doc.get("model"),
        "audioReviewed": bool(doc.get("audioReviewed", False)),
        "stopReason": doc.get("stopReason"),
        "counts": counts,
        "failedVideos": failed_videos,
        "updatedAt": doc.get("updatedAt"),
    }
    out["message"] = _format_summary_message(out, code=doc.get("stopReason"))
    return out


def export_batch(
    batch_id: str,
    *,
    media_root: str | Path | None = None,
    output_path: str | Path | None = None,
) -> JsonRecord:
    """Export a review-ready JSON for human grading without any local absolute paths."""
    valid_batch_id = _validate_batch_id(batch_id)
    if valid_batch_id is None:
        return {"ok": False, "code": "invalid_argument", "message": "批次名无效。"}
    root, root_err = _check_media_root(media_root)
    if root_err is not None or root is None:
        return {"ok": False, "code": root_err or "media_root_unreadable", "message": "素材根目录不可读或不存在。"}

    batch_dir = _triage_root(root) / valid_batch_id
    doc, b_err = _load_batch_file(batch_dir)
    if b_err is not None or doc is None:
        msg = "找不到该视频初筛批次。" if b_err == "batch_not_found" else "批次文件损坏或不可读。"
        return {"ok": False, "code": b_err or "batch_unreadable", "message": msg}

    export_videos: list[dict[str, Any]] = []
    for v in doc.get("videos") or ():
        if not isinstance(v, Mapping):
            continue
        export_videos.append({
            "videoId": v.get("videoId"),
            "source": v.get("source"),
            "relativePath": v.get("relativePath"),
            "expectedDurationMs": v.get("expectedDurationMs"),
            "durationMs": v.get("durationMs"),
            "status": v.get("status"),
            "errorCode": v.get("errorCode"),
            "reason": v.get("reason") or "",
            "attempts": v.get("attempts", 0),
            "audioReviewed": False,
            "inCurrentList": bool(v.get("inCurrentList", True)),
            "sourceMissing": bool(v.get("sourceMissing", False)),
            "segments": list(v.get("segments") or ()),
        })

    payload: dict[str, Any] = {
        EXPORT_MARKER_KEY: EXPORT_MARKER_VALUE,
        "schemaVersion": BATCH_SCHEMA_VERSION,
        "batchId": doc["batchId"],
        "promptVersion": doc.get("promptVersion"),
        "promptSha256": doc.get("promptSha256"),
        "viewerId": doc.get("viewerId"),
        "model": doc.get("model"),
        "audioReviewed": False,
        "exportedAt": now_iso(),
        "status": doc.get("status"),
        "stopReason": doc.get("stopReason"),
        "counts": _compute_counts(export_videos),
        "failedVideos": _collect_failed_videos(export_videos),
        "videos": export_videos,
    }

    forbidden = [str(root), str(root.resolve()), str(Path.home())]
    if _contains_local_abs_path(payload, forbidden):
        return {
            "ok": False,
            "code": "export_contains_absolute_path",
            "message": "导出内容包含本机绝对路径，已拦截。",
        }

    dest = Path(output_path) if output_path is not None else (batch_dir / "export.json")
    dest_err = _validate_export_destination(dest, root, batch_dir)
    if dest_err is not None:
        msg = (
            "目标文件已存在且不是本工具导出文件，未覆盖。"
            if dest_err == "export_path_exists"
            else "不允许导出到该目标路径（禁止覆盖原片、batch.json 或非本批次 export*.json）。"
        )
        return {"ok": False, "code": dest_err, "message": msg}
    try:
        write_json_atomic(
            dest,
            payload,
            random_temp=True,
            temp_prefix=".export.",
            temp_suffix=".tmp",
            mode=0o600,
            cleanup="error",
            create_parent=True,
        )
    except OSError:
        return {"ok": False, "code": "export_write_failed", "message": "写入导出文件失败。"}

    rel_export = f".desk-state/video-triage/{valid_batch_id}/export.json" if output_path is None else None
    return {
        "ok": True,
        "code": None,
        "batchId": doc["batchId"],
        "promptVersion": doc.get("promptVersion"),
        "exportRelPath": rel_export,
        "export": payload,
        "message": f"已导出批次 {doc['batchId']}（说明 {doc.get('promptVersion')}，共 {len(export_videos)} 个视频）。",
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="视频按时间切段并逐段打三档（初筛批次工具）。")
    parser.add_argument("--media-root", dest="top_media_root", default=None, help="可选素材根路径")
    parser.add_argument("--json", dest="top_json", action="store_true", help="输出结构化 JSON")
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="执行或续跑一个视频初筛批次")
    p_run.add_argument("--list", dest="list_path", required=True, help="输入视频清单 JSON 路径")
    p_run.add_argument("--batch", dest="batch_id", required=True, help="批次名")
    p_run.add_argument("--viewer", dest="viewer_id", default=None, help="看图人编号（默认 ags-4）")
    p_run.add_argument("--prompt-version", dest="prompt_version", default=DEFAULT_PROMPT_VERSION, help="说明版本")
    p_run.add_argument("--timeout", type=float, default=None, help="单次看图超时秒数")
    p_run.add_argument("--rerun", action="store_true", help="留档旧 batch.json 后从头重跑")
    p_run.add_argument("--retry-failed", dest="retry_failed", action="store_true", help="续跑时重看此前 unparsed/failed 的视频")
    p_run.add_argument("--media-root", default=None, help="可选素材根路径")
    p_run.add_argument("--json", action="store_true", help="输出结构化 JSON")

    p_status = sub.add_parser("status", help="查看视频初筛批次进度")
    p_status.add_argument("--batch", dest="batch_id", required=True, help="批次名")
    p_status.add_argument("--media-root", default=None, help="可选素材根路径")
    p_status.add_argument("--json", action="store_true", help="输出结构化 JSON")

    p_export = sub.add_parser("export", help="导出不含本机绝对路径的批卷 JSON")
    p_export.add_argument("--batch", dest="batch_id", required=True, help="批次名")
    p_export.add_argument("--output", dest="output_path", default=None, help="可选导出目标路径")
    p_export.add_argument("--media-root", default=None, help="可选素材根路径")
    p_export.add_argument("--json", action="store_true", help="输出结构化 JSON")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    media_root = getattr(args, "media_root", None) or getattr(args, "top_media_root", None)
    as_json = bool(getattr(args, "json", False) or getattr(args, "top_json", False))

    if args.command == "run":
        result = run_batch(
            args.list_path,
            args.batch_id,
            media_root=media_root,
            viewer_id=args.viewer_id,
            prompt_version=args.prompt_version,
            timeout_sec=args.timeout,
            rerun=bool(args.rerun),
            retry_failed=bool(args.retry_failed),
        )
    elif args.command == "status":
        result = batch_status(args.batch_id, media_root=media_root)
    elif args.command == "export":
        result = export_batch(args.batch_id, media_root=media_root, output_path=args.output_path)
    else:
        result = {"ok": False, "code": "invalid_argument", "message": "未知子命令。"}

    if as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        msg = str(result.get("message") or ("完成。" if result.get("ok") else "失败。"))
        print(" ".join(msg.splitlines()))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())

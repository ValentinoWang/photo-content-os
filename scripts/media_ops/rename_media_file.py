#!/usr/bin/env python3
"""Draft inbox names without touching media, or explicitly rename one file via the CLI."""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT_DIR not in _sys.path:
    _sys.path.insert(0, _SCRIPTS_ROOT_DIR)
import argparse
import base64
import io
import math
import subprocess
from collections import Counter
from collections.abc import Mapping
from fractions import Fraction
from atomic_write import atomic_write_text, write_json_atomic
import json
import re
from dataclasses import dataclass, replace
from pathlib import Path

from media import (
    ANALYSIS_DIR,
    RAW360_SUFFIXES,
    file_sha256,
    stable_json_hash,
    MEDIA_EXTS,
    RENAME_PREVIEW_SAMPLING,
    VIDEO_EXTS,
    build_frame_contact_sheet,
    extract_still_frame_preview,
    extract_video_keyframes,
    ffprobe_json,
    media_id,
    now_iso,
    path_inside as inside,
    project_path,
    relative_posix,
)
from intake.project_bootstrap import run_project_analysis as run_analysis


if __package__ and "." in __package__:
    from ..constants import (
        LIVE_EXTS,
        RAW_ASSOCIATED_EXTS,
        IMAGE_EXTS_FOR_PREVIEW,
        RENAME_MEDIA_FILE_GENERIC_NAME_RE as GENERIC_NAME_RE,
        RAW_STATUS_TOKENS,
        LIVE_SUFFIX_RE,
        LONG_VIDEO_SEGMENT_MAX_MS,
        LONG_VIDEO_SHEET_WINDOW_MS,
        LONG_VIDEO_SHEET_CELLS,
        LONG_VIDEO_SHEET_COLS,
        LONG_VIDEO_SHEET_MAX_EDGE,
        LONG_VIDEO_PAUSE_SNAP_MS,
        LONG_VIDEO_TINY_SEGMENT_MS,
        LONG_VIDEO_MAX_FRAMES_PER_CALL,
        LONG_VIDEO_MAX_REASKS_PER_VIDEO,
        LONG_VIDEO_TIME_SPLIT_TARGET_MS,
        LONG_VIDEO_UNPARSED_REASON,
        LONG_VIDEO_PENDING_SPLIT_REASON,
        LONG_VIDEO_TIME_SPLIT_REASON,
    )
else:
    import sys as _sys
    from pathlib import Path as _Path
    _sdir = str(_Path(__file__).resolve().parents[1])
    if _sdir not in _sys.path:
        _sys.path.insert(0, _sdir)
    from constants import (
        LIVE_EXTS,
        RAW_ASSOCIATED_EXTS,
        IMAGE_EXTS_FOR_PREVIEW,
        RENAME_MEDIA_FILE_GENERIC_NAME_RE as GENERIC_NAME_RE,
        RAW_STATUS_TOKENS,
        LIVE_SUFFIX_RE,
        LONG_VIDEO_SEGMENT_MAX_MS,
        LONG_VIDEO_SHEET_WINDOW_MS,
        LONG_VIDEO_SHEET_CELLS,
        LONG_VIDEO_SHEET_COLS,
        LONG_VIDEO_SHEET_MAX_EDGE,
        LONG_VIDEO_PAUSE_SNAP_MS,
        LONG_VIDEO_TINY_SEGMENT_MS,
        LONG_VIDEO_MAX_FRAMES_PER_CALL,
        LONG_VIDEO_MAX_REASKS_PER_VIDEO,
        LONG_VIDEO_TIME_SPLIT_TARGET_MS,
        LONG_VIDEO_UNPARSED_REASON,
        LONG_VIDEO_PENDING_SPLIT_REASON,
        LONG_VIDEO_TIME_SPLIT_REASON,
    )


@dataclass(frozen=True)
class ContentDecision:
    stem: str | None
    key: str | None
    reason: str
    confidence: str
    frames: list[Path]
    contact_sheet: Path | None
    flags: list[str]


def resolve_source(project: Path, source_value: str) -> Path:
    source = Path(source_value).expanduser()
    if not source.is_absolute():
        source = project / source
    source = source.resolve()
    if not inside(source, project):
        raise RuntimeError(f"source escapes project_dir: {source}")
    if not source.exists():
        raise FileNotFoundError(f"source file not found: {source}")
    if not source.is_file():
        raise IsADirectoryError(f"source is not a file: {source}")
    if source.suffix.lower() not in MEDIA_EXTS:
        raise RuntimeError(f"source is not a supported media/metadata file: {source.name}")
    return source


def live_group_for(source: Path) -> list[Path]:
    if source.suffix.lower() not in LIVE_EXTS:
        return [source]
    siblings = [
        path
        for path in source.parent.iterdir()
        if path.is_file() and path.stem == source.stem and path.suffix.lower() in LIVE_EXTS
    ]
    has_still = any(path.suffix.lower() in {".heic", ".heif", ".jpg", ".jpeg"} for path in siblings)
    has_motion = any(path.suffix.lower() == ".mov" for path in siblings)
    if has_still and has_motion:
        return sorted(siblings, key=lambda p: (p.suffix.lower(), p.name))
    return [source]


def raw_associated_group_for(source: Path) -> list[Path]:
    if source.suffix.lower() not in RAW_ASSOCIATED_EXTS:
        return [source]
    siblings = [
        path
        for path in source.parent.iterdir()
        if path.is_file() and path.stem == source.stem and path.suffix.lower() in RAW_ASSOCIATED_EXTS
    ]
    return sorted(siblings, key=lambda p: (p.stem, p.suffix.lower(), p.name)) or [source]


def media_group_for(source: Path) -> list[Path]:
    live_group = live_group_for(source)
    if len(live_group) > 1:
        return live_group
    raw_group = raw_associated_group_for(source)
    if len(raw_group) > 1:
        return raw_group
    return [source]


def representative_media(group: list[Path]) -> Path:
    videos = [path for path in group if path.suffix.lower() in VIDEO_EXTS]
    if videos:
        return videos[0]
    images = [path for path in group if path.suffix.lower() in IMAGE_EXTS_FOR_PREVIEW]
    if images:
        return images[0]
    return group[0]


def video_duration(path: Path) -> float:
    info = ffprobe_json(path)
    duration = info.get("format", {}).get("duration")
    if not duration:
        return 0.0
    return float(duration)


def analysis_output_dir(project: Path, source: Path) -> Path:
    rel = relative_posix(source, project)
    output = project / ANALYSIS_DIR / "rename-keyframes" / media_id(rel)
    output.mkdir(parents=True, exist_ok=True)
    for old in output.glob("frame_*.jpg"):
        old.unlink()
    for old in output.glob("contact_sheet.jpg"):
        old.unlink()
    return output


def extract_content_frames(project: Path, source: Path) -> list[Path]:
    if source.suffix.lower() in VIDEO_EXTS:
        output_dir = analysis_output_dir(project, source)
        return extract_video_keyframes(source, output_dir, video_duration(source), RENAME_PREVIEW_SAMPLING)
    if source.suffix.lower() in IMAGE_EXTS_FOR_PREVIEW:
        output_dir = analysis_output_dir(project, source)
        return extract_still_frame_preview(source, output_dir)
    return []


def contact_sheet(project: Path, source: Path, frames: list[Path]) -> Path | None:
    path = project / ANALYSIS_DIR / "rename-keyframes" / media_id(relative_posix(source, project)) / "contact_sheet.jpg"
    return build_frame_contact_sheet(frames, path)


def is_generic_or_status_name(stem: str) -> bool:
    lower = stem.lower()
    return bool(GENERIC_NAME_RE.match(stem)) or any(token in lower or token in stem for token in RAW_STATUS_TOKENS)


def _single_file_decision(project: Path, source: Path, group: list[Path]) -> ContentDecision:
    representative = representative_media(group)
    frames = extract_content_frames(project, representative)
    sheet = contact_sheet(project, representative, frames)

    current_stem = source.stem
    if not is_generic_or_status_name(current_stem):
        return ContentDecision(
            current_stem,
            "existing_descriptive_name",
            "已生成关键帧/联系表；当前文件名不是相机泛名或状态名，保留为描述性命名",
            "existing",
            frames,
            sheet,
            ["evidence_generated"],
        )

    return ContentDecision(
        None,
        None,
        "已生成关键帧/联系表；语义命名需要 LLM 结合项目 prompt 和画面证据判读，请使用 --override-stem 执行",
        "low",
        frames,
        sheet,
        ["needs_llm_judgement"],
    )


def same_existing_file(left: Path, right: Path) -> bool:
    if not left.exists() or not right.exists():
        return False
    try:
        return left.samefile(right)
    except OSError:
        return False


def build_operations(project: Path, group: list[Path], new_stem: str) -> list[tuple[Path, Path]]:
    operations = [(source, source.with_name(f"{new_stem}{source.suffix}")) for source in group]
    target_paths = [target for _, target in operations]
    if len({str(path) for path in target_paths}) != len(target_paths):
        raise RuntimeError("rename plan contains duplicate target paths")

    source_paths = {str(source) for source, _ in operations}
    for source, target in operations:
        if not inside(target, project):
            raise RuntimeError(f"target escapes project_dir: {target}")
        if target.exists() and str(target) not in source_paths and not same_existing_file(source, target):
            raise FileExistsError(f"target already exists: {target}")
    return [(source, target) for source, target in operations if source.name != target.name]


def group_kind(group: list[Path]) -> str:
    if len(group) <= 1:
        return "single"
    suffixes = {path.suffix.lower() for path in group}
    if suffixes & RAW_ASSOCIATED_EXTS:
        return "raw_associated"
    return "live_photo"


def group_scope_label(group: list[Path]) -> str:
    kind = group_kind(group)
    if kind == "raw_associated":
        return "原始关联组"
    if kind == "live_photo":
        return "Live Photo 整组"
    return "单文件"


def safe_stem_for_group(group: list[Path], base_stem: str) -> str:
    if len(group) <= 1:
        return base_stem

    kind = group_kind(group)
    stems = {path.stem for path in group}
    if kind == "live_photo" and len(stems) == 1:
        current_stem = next(iter(stems))
        match = LIVE_SUFFIX_RE.match(current_stem)
        if match and match.group("base") == base_stem:
            return current_stem

    directory = group[0].parent
    group_paths = {path.resolve() for path in group}
    candidate_exts = {path.suffix for path in group}
    if kind == "raw_associated":
        candidates = [base_stem, *(f"{base_stem}_原始组{number:02d}" for number in range(1, 100))]
    else:
        candidates = [f"{base_stem}_LIVE{number:02d}" for number in range(1, 100)]

    for candidate in candidates:
        blocked = False
        for ext in candidate_exts:
            target = (directory / f"{candidate}{ext}").resolve()
            if target.exists() and target not in group_paths:
                blocked = True
                break
        if not blocked:
            return candidate

    suffix = "_原始组" if kind == "raw_associated" else "_LIVE"
    return f"{base_stem}{suffix}_{media_id(base_stem)}"


def unique_single_stem(source: Path, base_stem: str) -> str:
    if source.stem == base_stem:
        return base_stem
    first = source.with_name(f"{base_stem}{source.suffix}")
    if not first.exists():
        return base_stem
    for number in range(1, 100):
        candidate = f"{base_stem}_补充{number:02d}"
        target = source.with_name(f"{candidate}{source.suffix}")
        if not target.exists():
            return candidate
    return f"{base_stem}_{media_id(source.name)}"


def apply_operations(operations: list[tuple[Path, Path]]) -> None:
    for source, target in operations:
        if target.exists() and same_existing_file(source, target):
            temp = source.with_name(f".rename_tmp_{media_id(source.name)}_{source.name}")
            source.rename(temp)
            temp.rename(target)
        else:
            source.rename(target)


def append_rename_log(project: Path, operations: list[tuple[Path, Path]], decision: ContentDecision, group_mode: bool) -> None:
    log_path = project / "material-organization.md"
    lines: list[str] = []
    if log_path.exists():
        lines.append(log_path.read_text(encoding="utf-8").rstrip())
        lines.append("")
    else:
        lines.extend(["# 素材整理记录", ""])
    lines.extend(
        [
            f"## 自动重命名记录 {now_iso()}",
            "",
            "| 原位置 | 新位置 | 范围 | 依据 |",
            "| --- | --- | --- | --- |",
        ]
    )
    scope = group_scope_label([source for source, _ in operations]) if group_mode else "单文件"
    for source, target in operations:
        lines.append(f"| {relative_posix(source, project)} | {relative_posix(target, project)} | {scope} | {decision.reason} |")
    atomic_write_text(log_path, "\n".join(lines) + "\n", encoding="utf-8")


def write_rename_plan(project: Path, source: Path, group: list[Path], decision: ContentDecision, operations: list[tuple[Path, Path]]) -> Path:
    output_dir = project / ANALYSIS_DIR / "rename-plans"
    output_dir.mkdir(parents=True, exist_ok=True)
    plan_path = output_dir / f"{media_id(relative_posix(source, project))}_rename_plan.json"
    payload = {
        "generated_at": now_iso(),
        "source": relative_posix(source, project),
        "group": [relative_posix(path, project) for path in group],
        "recommended_stem": decision.stem,
        "classification_key": decision.key,
        "reason": decision.reason,
        "confidence": decision.confidence,
        "flags": decision.flags,
        "frames": [relative_posix(frame, project) for frame in decision.frames],
        "contact_sheet": relative_posix(decision.contact_sheet, project) if decision.contact_sheet else None,
        "operations": [
            {"from": relative_posix(source_path, project), "to": relative_posix(target_path, project)}
            for source_path, target_path in operations
        ],
    }
    atomic_write_text(plan_path, json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return plan_path


def print_plan(project: Path, decision: ContentDecision, operations: list[tuple[Path, Path]], group_mode: bool, plan_path: Path) -> None:
    print("自动重命名拆解结果：")
    print(f"范围：{group_scope_label([source for source, _ in operations]) if group_mode and operations else ('整组' if group_mode else '单文件')}")
    print(f"推荐基名：{decision.stem or '无法可靠生成'}")
    print(f"识别类型：{decision.key or 'unknown'}")
    print(f"置信度：{decision.confidence}")
    print(f"依据：{decision.reason}")
    if decision.contact_sheet:
        print(f"联系表：{decision.contact_sheet}")
    print(f"计划文件：{plan_path}")
    if operations:
        for source, target in operations:
            print(f"{relative_posix(source, project)} -> {relative_posix(target, project)}")
    else:
        print("无需重命名：当前文件名已经等于推荐名称。")



# Studio only drafts metadata. The single-file command below retains its own explicit apply step.
def _video_duration_ms(row):
    return max(0, round((row.get("duration_sec") or 0) * 1000))


def _break_annotations(row):
    return [a for a in row.get("annotations", []) if isinstance(a, dict)
            and a.get("kind") in ("place", "topic", "pause") and type(a.get("startMs")) is int]


def _nearest_pause(breaks, target_ms, low_ms, high_ms, max_distance=None):
    candidates = [a for a in breaks if low_ms <= a["startMs"] <= high_ms
                  and (max_distance is None or abs(a["startMs"] - target_ms) <= max_distance)]
    if not candidates:
        return None
    return min(candidates, key=lambda a: (abs(a["startMs"] - target_ms), a.get("kind") != "pause"))


def _transcript_for_window(row, start_ms, end_ms):
    raw = row.get("transcript")
    if not raw:
        return None
    if isinstance(raw, str):
        text = raw.strip()
        return text or None
    entries = raw.get("segments") if isinstance(raw, dict) else raw
    if not isinstance(entries, list):
        return None
    matched = []
    for item in entries:
        if not isinstance(item, dict):
            continue
        text = item.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        if type(item.get("startMs")) is int and type(item.get("endMs")) is int:
            s, e = item["startMs"], item["endMs"]
        elif isinstance(item.get("start_sec"), (int, float)) and isinstance(item.get("end_sec"), (int, float)):
            s, e = round(item["start_sec"] * 1000), round(item["end_sec"] * 1000)
        else:
            continue
        if e > start_ms and s < end_ms:
            matched.append(dict(startMs=s, endMs=e, text=text.strip()))
    return matched or None


def _sheet_windows(row):
    """Build 2-minute contact-sheet windows covering the whole clip."""
    duration = _video_duration_ms(row)
    if duration <= LONG_VIDEO_SHEET_WINDOW_MS:
        ranges = [(0, duration)]
    else:
        ranges = [(s, min(s + LONG_VIDEO_SHEET_WINDOW_MS, duration))
                  for s in range(0, duration, LONG_VIDEO_SHEET_WINDOW_MS)]
    windows = []
    for index, (start, end) in enumerate(ranges, 1):
        window = dict(no=index, startMs=start, endMs=end)
        transcript = _transcript_for_window(row, start, end)
        if transcript is not None:
            window["transcript"] = transcript
        windows.append(window)
    return windows


def _time_segments(row):
    """Even time-based split only when the user skips vision and explicitly asks to split."""
    duration = _video_duration_ms(row)
    if duration <= LONG_VIDEO_SEGMENT_MAX_MS:
        return []
    breaks = _break_annotations(row)
    count = max(math.ceil(duration / LONG_VIDEO_SEGMENT_MAX_MS),
                round(duration / LONG_VIDEO_TIME_SPLIT_TARGET_MS))
    sections = []
    start = 0
    for remaining in range(count - 1, -1, -1):
        if remaining == 0:
            end = duration
            cut = None
        else:
            target = start + round((duration - start) / (remaining + 1))
            low = max(start + 1, duration - remaining * LONG_VIDEO_SEGMENT_MAX_MS)
            high = min(start + LONG_VIDEO_SEGMENT_MAX_MS, duration - remaining)
            cut = _nearest_pause(breaks, target, low, high, max_distance=LONG_VIDEO_PAUSE_SNAP_MS)
            end = cut["startMs"] if cut is not None else min(target, high)
        segment = dict(no=len(sections) + 1, startMs=start, endMs=end, splitMode="time")
        if cut is not None and "startFrame" in cut:
            segment["endFrame"] = cut["startFrame"]
        if sections and "endFrame" in sections[-1]:
            segment["startFrame"] = sections[-1]["endFrame"]
        sections.append(segment)
        start = end
    return sections


def _segments(row, *, split_by_time=False):
    """Only split >2 min clips: by time only when explicitly requested, otherwise wait for vision."""
    if _video_duration_ms(row) <= LONG_VIDEO_SEGMENT_MAX_MS:
        return []
    if split_by_time:
        return _time_segments(row)
    return []


def _parse_model_segments(raw_segments, range_start, range_end):
    """Validate contiguity, non-overlap, non-gap, bounds and non-empty line text."""
    if not isinstance(raw_segments, list) or not raw_segments:
        return None
    parsed = []
    for item in raw_segments:
        if not isinstance(item, dict):
            return None
        start, end = item.get("startMs"), item.get("endMs")
        line = item.get("line")
        if type(start) is not int or type(end) is not int:
            return None
        if not isinstance(line, str) or not line.strip():
            return None
        if start < range_start or end > range_end or start >= end:
            return None
        if parsed and start != parsed[-1]["endMs"]:
            return None
        parsed.append(dict(startMs=start, endMs=end, line=line.strip()))
    if parsed[0]["startMs"] != range_start or parsed[-1]["endMs"] != range_end:
        return None
    return parsed


def _merge_tiny_same_topic(segments):
    """Only fold back a few-second segment when adjacent text describes the exact same thing."""
    if len(segments) <= 1:
        return segments
    merged = [dict(segments[0])]
    for seg in segments[1:]:
        prev = merged[-1]
        short = (seg["endMs"] - seg["startMs"] < LONG_VIDEO_TINY_SEGMENT_MS
                 or prev["endMs"] - prev["startMs"] < LONG_VIDEO_TINY_SEGMENT_MS)
        if short and seg["line"] == prev["line"] and seg["endMs"] - prev["startMs"] <= LONG_VIDEO_SEGMENT_MAX_MS:
            prev["endMs"] = seg["endMs"]
        else:
            merged.append(dict(seg))
    return merged


def _snap_segment_cuts(segments, breaks):
    """Snap interior cuts to a pause within 2s without creating >120s segments or losing frames."""
    if not breaks or len(segments) <= 1:
        return segments
    snapped = [dict(s) for s in segments]
    for i in range(len(snapped) - 1):
        left, right = snapped[i], snapped[i + 1]
        target = left["endMs"]
        low = max(left["startMs"] + 1, right["endMs"] - LONG_VIDEO_SEGMENT_MAX_MS)
        high = min(right["endMs"] - 1, left["startMs"] + LONG_VIDEO_SEGMENT_MAX_MS)
        cut = _nearest_pause(breaks, target, low, high, max_distance=LONG_VIDEO_PAUSE_SNAP_MS)
        if cut is not None:
            left["endMs"] = right["startMs"] = cut["startMs"]
            if "startFrame" in cut:
                left["endFrame"] = right["startFrame"] = cut["startFrame"]
    return snapped


def _fallback_split_segment(seg, breaks):
    """After a re-ask still exceeds 120s, split at nearest pause or midpoint."""
    pieces = [dict(seg)]
    output = []
    while pieces:
        current = pieces.pop(0)
        start, end = current["startMs"], current["endMs"]
        if end - start <= LONG_VIDEO_SEGMENT_MAX_MS:
            output.append(current)
            continue
        mid = (start + end) // 2
        low = max(start + 1, end - LONG_VIDEO_SEGMENT_MAX_MS)
        high = min(end - 1, start + LONG_VIDEO_SEGMENT_MAX_MS)
        if low <= high:
            cut = _nearest_pause(breaks, mid, low, high)
        else:
            cut = _nearest_pause(breaks, mid, start + 1, end - 1)
        split_at = cut["startMs"] if cut is not None else mid
        mode = "pause" if cut is not None else "midpoint"
        left = dict(current, endMs=split_at, splitMode=mode)
        right = dict(current, startMs=split_at, splitMode=mode)
        if cut is not None and "startFrame" in cut:
            left["endFrame"] = right["startFrame"] = cut["startFrame"]
        else:
            left.pop("endFrame", None)
            right.pop("startFrame", None)
        pieces = [left, right] + pieces
    return output


def _resolve_video_segments(unit, raw_segments, reask_fn, *, max_reasks=LONG_VIDEO_MAX_REASKS_PER_VIDEO):
    """Validate model segments, snap pauses, re-ask within budget for >120s, and never fake equal splits."""
    row = unit["row"]
    duration = _video_duration_ms(row)
    if duration <= LONG_VIDEO_SEGMENT_MAX_MS:
        return [], None, ""
    parsed = _parse_model_segments(raw_segments, 0, duration)
    if parsed is None:
        return [], "unparsed", LONG_VIDEO_UNPARSED_REASON
    breaks = _break_annotations(row)
    parsed = _snap_segment_cuts(_merge_tiny_same_topic(parsed), breaks)
    resolved = []
    used_fallback = False
    reasks_used = 0
    for seg in parsed:
        if seg["endMs"] - seg["startMs"] <= LONG_VIDEO_SEGMENT_MAX_MS:
            resolved.append(seg)
            continue
        if reasks_used >= max_reasks:
            used_fallback = True
            resolved.extend(_fallback_split_segment(seg, breaks))
            continue
        reasks_used += 1
        retry_raw = reask_fn(seg)
        retry = _parse_model_segments(retry_raw, seg["startMs"], seg["endMs"])
        if retry is not None:
            retry = _snap_segment_cuts(_merge_tiny_same_topic(retry), breaks)
            # Preserve boundary frames from parent segment.
            if "startFrame" in seg:
                retry[0]["startFrame"] = seg["startFrame"]
            if "endFrame" in seg:
                retry[-1]["endFrame"] = seg["endFrame"]
            for sub in retry:
                if sub["endMs"] - sub["startMs"] <= LONG_VIDEO_SEGMENT_MAX_MS:
                    resolved.append(sub)
                else:
                    used_fallback = True
                    resolved.extend(_fallback_split_segment(sub, breaks))
        else:
            used_fallback = True
            resolved.extend(_fallback_split_segment(seg, breaks))
    final = []
    for index, seg in enumerate(resolved, 1):
        item = dict(no=index, startMs=seg["startMs"], endMs=seg["endMs"], description=seg["line"])
        if "startFrame" in seg:
            item["startFrame"] = seg["startFrame"]
        if "endFrame" in seg:
            item["endFrame"] = seg["endFrame"]
        if "splitMode" in seg:
            item["splitMode"] = seg["splitMode"]
        final.append(item)
    return final, ("fallback" if used_fallback else "semantic"), ""


def _motion(frames, fps):
    import cv2
    import numpy as np
    from pipeline.shot_quality import motion_metrics

    metrics = motion_metrics(frames, fps, {"shake_window": 3, "min_tracking_fraction": .5})
    flow = sum(s["flow"] for s in metrics["samples"]) / 2
    if flow < .001:
        return "固定"
    # shot_quality exposes displacement magnitude only. Use the radial component
    # of the same adjacent pairs to distinguish zoom from lateral movement.
    height, width = frames[0].shape[:2]
    y, x = np.mgrid[:height, :width]
    x, y = x - width / 2, y - height / 2
    gray = [cv2.cvtColor(f, cv2.COLOR_BGR2GRAY) for f in frames]
    vectors = np.mean([cv2.calcOpticalFlowFarneback(a, b, None, .5, 3, 15, 3, 5, 1.2, 0)
                       for a, b in zip(gray, gray[1:])], axis=0)
    zoom = np.sum(vectors[:,:,0]*x + vectors[:,:,1]*y) / np.sum(x*x + y*y)
    if abs(zoom) > .003:
        return "推" if zoom > 0 else "拉"
    coherence = np.linalg.norm(vectors.mean(axis=(0, 1))) / (width * flow)
    return "摇" if coherence > .8 else "移" if coherence > .2 else "未知"


def _window_sample_times(start_ms, end_ms, fps):
    """Return 16 timestamps inside the window, including 3 adjacent frames for motion."""
    start_sec = max(0.0, start_ms / 1000.0)
    end_sec = max(start_sec, end_ms / 1000.0)
    span = max(0.0, end_sec - start_sec)
    step_frame = 1.0 / fps if fps > 0 else 1.0 / 30.0
    middle = (start_sec + end_sec) / 2.0
    last_safe = max(start_sec, end_sec - step_frame)
    adj_times = [min(max(start_sec, middle + (pos - 1) * step_frame), last_safe) for pos in range(3)]
    uniform_count = LONG_VIDEO_SHEET_CELLS - 3
    if span > 0:
        uniform = [min(start_sec + (i + 0.5) * (span / uniform_count), last_safe) for i in range(uniform_count)]
    else:
        uniform = [start_sec] * uniform_count
    tagged = [(t, False) for t in uniform] + [(t, True) for t in adj_times]
    tagged.sort(key=lambda pair: pair[0])
    return tagged


def _window_sheet(path, start_ms, end_ms, fps):
    import cv2
    from PIL import Image, ImageDraw
    from pipeline.shot_quality import read_frame

    columns = LONG_VIDEO_SHEET_COLS
    side = LONG_VIDEO_SHEET_MAX_EDGE // columns
    tagged = _window_sample_times(start_ms, end_ms, fps)
    rows = math.ceil(len(tagged) / columns)
    sheet = Image.new("RGB", (columns * side, rows * side))
    draw = ImageDraw.Draw(sheet)
    adj_frames = []
    for pos, (second, is_adj) in enumerate(tagged):
        frame = read_frame(path, second, {"measurement_max_edge": min(side, 512)})
        if frame is None:
            raise ValueError("画面读不到")
        if is_adj:
            adj_frames.append(frame)
        y, x = divmod(pos, columns)
        origin = x * side, y * side
        sheet.paste(Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)), origin)
        draw.text((origin[0] + 4, origin[1] + 4), f"{second:.2f}s",
                  fill="white", stroke_width=2, stroke_fill="black")
    output = io.BytesIO()
    sheet.save(output, "JPEG", quality=88)
    return output.getvalue(), _motion(adj_frames, fps)


def _preview_sheet(row, sections):
    import cv2
    from PIL import Image
    from pipeline.shot_quality import read_photo

    path = Path(row["absolute_path"])
    if row["media_type"] == "image":
        photo = read_photo(path)
        if photo is None:
            raise ValueError("照片读不到")
        sheet = Image.fromarray(cv2.cvtColor(photo, cv2.COLOR_BGR2RGB))
        sheet.thumbnail((LONG_VIDEO_SHEET_MAX_EDGE, LONG_VIDEO_SHEET_MAX_EDGE))
        output = io.BytesIO()
        sheet.save(output, "JPEG", quality=88)
        return [output.getvalue()], []
    fps = float(Fraction(row.get("avg_frame_rate") or "30")) or 30
    windows = sections or _sheet_windows(row)
    sheets, motion = [], []
    for window in windows:
        image_bytes, label = _window_sheet(path, window["startMs"], window["endMs"], fps)
        sheets.append(image_bytes)
        motion.append(label)
    return sheets, motion


def _verify_source_sha256(row):
    from studio.desk.sessions import DeskError

    try:
        digest = file_sha256(Path(row["absolute_path"]))
    except OSError as exc:
        raise DeskError(409, "stale_batch", "原片有变化，请重新读取。") from exc
    if digest != row["sha256"]:
        raise DeskError(409, "stale_batch", "原片有变化，请重新读取。")


def _review_payload(unit, note, *, window_slice=None, is_partial=False, part_index=0, part_count=1, tier_locked=False):
    row = unit["row"]
    _verify_source_sha256(row)
    if row["media_type"] == "image":
        sheets, motion = _preview_sheet(row, None)
        item = dict(assetId=row["assetId"], image=sheets[0], images=sheets, note=note,
                    annotations=row.get("annotations", []), segments=[], motion=motion)
        if tier_locked:
            item["tierLocked"] = True
        return item
    windows = window_slice if window_slice is not None else _sheet_windows(row)
    sheets, motion = _preview_sheet(row, windows)
    item = dict(assetId=row["assetId"], image=sheets[0], images=sheets, note=note,
                annotations=row.get("annotations", []), durationMs=_video_duration_ms(row),
                sheetWindows=windows, segments=windows, motion=motion)
    if tier_locked:
        item["tierLocked"] = True
    if is_partial:
        item["rangeMs"] = [windows[0]["startMs"], windows[-1]["endMs"]]
        item["partIndex"] = part_index
        item["partCount"] = part_count
    return item


def _plan_call_chunks(units, unit_windows, limit=LONG_VIDEO_MAX_FRAMES_PER_CALL):
    """Pack assets into vision calls of at most `limit` images/sheets.

    Keep a video's sheets together whenever they fit in one call; only split a
    single video when its own sheet count exceeds `limit`, preserving time order.
    """
    chunks = []
    current = []
    current_count = 0
    for unit in units:
        asset_id = unit["row"]["assetId"]
        windows = unit_windows[asset_id]
        if windows is None:
            if current and current_count + 1 > limit:
                chunks.append(current)
                current = []
                current_count = 0
            current.append((asset_id, None))
            current_count += 1
            continue
        count = len(windows)
        if count <= limit:
            if current and current_count + count > limit:
                chunks.append(current)
                current = []
                current_count = 0
            current.append((asset_id, windows))
            current_count += count
        else:
            if current:
                chunks.append(current)
                current = []
                current_count = 0
            for start in range(0, count, limit):
                piece = windows[start:start + limit]
                if start + limit < count:
                    chunks.append([(asset_id, piece)])
                else:
                    current = [(asset_id, piece)]
                    current_count = len(piece)
    if current:
        chunks.append(current)
    return chunks


def _merge_chunk_decisions(parts):
    """Stitch decisions returned across split calls for the same asset in time order."""
    if len(parts) == 1:
        decision, motion = parts[0]
        merged = dict(decision)
        merged["motion"] = list(motion)
        return merged
    merged = {}
    all_motion = []
    for _, motion in parts:
        all_motion.extend(motion)
    for key in ("picture", "facts", "story", "fit", "scene", "reason", "tierReason", "place", "event"):
        values = [d.get(key) for d, _ in parts if isinstance(d.get(key), str)]
        merged[key] = next((v for v in values if v.strip()), values[0] if values else "")
    merged["tier"] = next((d.get("tier") for d, _ in parts if d.get("tier")), None)
    tags = []
    for d, _ in parts:
        raw_tags = d.get("tags")
        if isinstance(raw_tags, list):
            for tag in raw_tags:
                if isinstance(tag, str) and tag not in tags:
                    tags.append(tag)
    merged["tags"] = tags
    confidences = [d.get("confidence") for d, _ in parts]
    merged["confidence"] = "high" if all(c == "high" for c in confidences) else next(
        (c for c in confidences if c != "high"), "low")
    seg_lists = [d.get("segments") for d, _ in parts]
    if all(isinstance(s, list) for s in seg_lists):
        merged["segments"] = [s for segs in seg_lists for s in segs]
    else:
        merged["segments"] = None
    merged["motion"] = all_motion
    return merged


REVIEW_CHARGE_UNKNOWN_MESSAGE = "上次断了，不知道扣没扣费，接着看可能多花一次"
REVIEW_PROGRESS_CORRUPTED_MESSAGE = "上次断了，看到哪也读不出来，要从头看，可能多花一次"


def _progress_error(message=REVIEW_PROGRESS_CORRUPTED_MESSAGE, *, is_symlink=False):
    from studio.desk.sessions import DeskError

    err = DeskError(409, "progress_unreadable", message)
    err.is_symlink = is_symlink
    return err


def _validate_saved_call_chunks(data):
    has_any = any(k in data for k in ("callChunks", "targets", "totalFrames"))
    if not has_any:
        return None
    raw_chunks = data.get("callChunks")
    targets = data.get("targets")
    total_frames = data.get("totalFrames")
    if (not isinstance(raw_chunks, list) or not raw_chunks
            or not isinstance(targets, list) or not targets
            or not all(isinstance(t, str) and t for t in targets)
            or type(total_frames) is not int or total_frames < 0):
        raise _progress_error()
    target_set = set(targets)
    normalized = []
    counted = 0
    for chunk in raw_chunks:
        if not isinstance(chunk, list) or not chunk:
            raise _progress_error()
        norm_chunk = []
        for entry in chunk:
            if not isinstance(entry, (list, tuple)) or len(entry) != 2:
                raise _progress_error()
            asset_id, window_slice = entry
            if not isinstance(asset_id, str) or asset_id not in target_set:
                raise _progress_error()
            if window_slice is not None and (
                not isinstance(window_slice, list)
                or not all(isinstance(w, dict) for w in window_slice)
            ):
                raise _progress_error()
            counted += 1 if window_slice is None else len(window_slice)
            norm_chunk.append((asset_id, window_slice))
        normalized.append(norm_chunk)
    if counted != total_frames:
        raise _progress_error()
    if any(int(k) >= len(normalized) for k in data["completedCalls"]):
        raise _progress_error()
    return normalized


def _read_review_progress(path, ask_id):
    import errno
    import os

    if path.is_symlink():
        raise _progress_error(is_symlink=True)
    try:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags)
    except FileNotFoundError:
        return None
    except OSError as exc:
        is_symlink = exc.errno == errno.ELOOP or path.is_symlink()
        raise _progress_error(is_symlink=is_symlink) from exc
    with os.fdopen(fd, "r", encoding="utf-8") as handle:
        try:
            raw = handle.read()
        except (OSError, UnicodeError) as exc:
            raise _progress_error() from exc
    try:
        data = json.loads(raw)
    except (ValueError, TypeError) as exc:
        raise _progress_error() from exc
    if (not isinstance(data, dict) or data.get("askId") != ask_id
            or not isinstance(data.get("completedCalls"), dict)
            or not isinstance(data.get("completedMotions"), dict)
            or not all(isinstance(k, str) and k.isdigit() for k in data["completedCalls"])
            or not set(data["completedCalls"]).issubset(data["completedMotions"])):
        raise _progress_error()
    normalized = _validate_saved_call_chunks(data)
    if normalized is not None:
        data = dict(data, callChunks=normalized)
    return data


NO_CHARGE_ERROR_CODES = frozenset({"cli_missing", "not_logged_in", "quota_exhausted", "rate_limited"})
KNOWN_VISION_ERROR_CODES = NO_CHARGE_ERROR_CODES | frozenset({"timeout", "invalid_output"})


def _unreadable_recovery(ask_id, total_calls, total_frames):
    return {
        "state": "charge_unknown",
        "askId": ask_id,
        "completedCalls": 0,
        "totalCalls": total_calls,
        "completedFrames": 0,
        "totalFrames": total_frames,
        "mayDoubleCharge": True,
        "progressError": "progress_unreadable",
        "message": REVIEW_PROGRESS_CORRUPTED_MESSAGE,
    }


def _quarantine_bad_progress(path):
    import os

    if path.is_symlink():
        raise _progress_error(is_symlink=True)
    bad_path = path.with_name(path.name + ".bad")
    if bad_path.exists() or bad_path.is_symlink():
        idx = 1
        while True:
            candidate = path.with_name(f"{path.name}.bad.{idx}")
            if not candidate.exists() and not candidate.is_symlink():
                bad_path = candidate
                break
            idx += 1
    os.rename(path, bad_path)


def _review_recovery(ask_id, progress_path, call_chunks, total_frames):
    saved_progress = _read_review_progress(progress_path, ask_id)
    if saved_progress is not None and "callChunks" in saved_progress:
        effective_chunks = saved_progress["callChunks"]
        effective_total_frames = saved_progress["totalFrames"]
    else:
        effective_chunks = call_chunks
        effective_total_frames = total_frames
    total_calls = len(effective_chunks)
    completed_calls = 0
    completed_frames = 0
    if saved_progress is not None:
        raw_keys = saved_progress["completedCalls"]
        if any(int(k) >= total_calls for k in raw_keys):
            raise _progress_error()
        completed_keys = set(raw_keys)
        completed_calls = len(completed_keys)
        completed_frames = sum(
            1 if window_slice is None else len(window_slice)
            for idx, chunk in enumerate(effective_chunks)
            if str(idx) in completed_keys
            for _, window_slice in chunk
        )
    may_double_charge = True
    message = REVIEW_CHARGE_UNKNOWN_MESSAGE
    error_code = None
    last_error = saved_progress.get("lastError") if saved_progress else None
    if isinstance(last_error, dict):
        raw_code = last_error.get("code")
        raw_msg = last_error.get("message")
        if isinstance(raw_code, str) and raw_code:
            error_code = raw_code
        if isinstance(raw_msg, str) and raw_msg.strip():
            message = raw_msg.strip()
        if raw_code in NO_CHARGE_ERROR_CODES and last_error.get("mayDoubleCharge") is False:
            may_double_charge = False
    recovery = {
        "state": "charge_unknown",
        "askId": ask_id,
        "completedCalls": completed_calls,
        "totalCalls": total_calls,
        "completedFrames": completed_frames,
        "totalFrames": effective_total_frames,
        "mayDoubleCharge": may_double_charge,
        "message": message,
    }
    if error_code is not None and error_code != "unknown":
        recovery["errorCode"] = error_code
    return recovery, saved_progress


def _can_resume_without_ack(state_dir, ask_id):
    progress_path = Path(state_dir) / "asks" / f"{ask_id}.progress.json"
    try:
        saved = _read_review_progress(progress_path, ask_id)
    except DeskError:
        return False
    if not isinstance(saved, dict):
        return False
    last_error = saved.get("lastError")
    return (
        isinstance(last_error, dict)
        and last_error.get("code") in NO_CHARGE_ERROR_CODES
        and last_error.get("mayDoubleCharge") is False
    )


def _charge_unknown_error(recovery, message=None):
    from studio.desk.sessions import DeskError

    err = DeskError(409, "charge_unknown", message or recovery["message"])
    err.review_recovery = recovery
    return err


def _build_review_plan(units, note, plan_id, revision, service):
    unit_windows = {u["row"]["assetId"]: (None if u["row"]["media_type"] == "image" else _sheet_windows(u["row"]))
                    for u in units}
    frames = sum(1 if unit_windows[u["row"]["assetId"]] is None else len(unit_windows[u["row"]["assetId"]])
                 for u in units)
    call_chunks = _plan_call_chunks(units, unit_windows, LONG_VIDEO_MAX_FRAMES_PER_CALL)
    total_calls = len(call_chunks)
    long_video_count = sum(
        1 for u in units
        if u["row"]["media_type"] != "image" and _video_duration_ms(u["row"]) > LONG_VIDEO_SEGMENT_MAX_MS
    )
    reserved_reasks = long_video_count * LONG_VIDEO_MAX_REASKS_PER_VIDEO
    targets = [u["row"]["assetId"] for u in units]
    digest = stable_json_hash([plan_id, note, frames, [
        [u["row"]["sha256"], unit_windows[u["row"]["assetId"]], u["row"].get("annotations")] for u in units]])
    cap = service.price(frames + reserved_reasks)
    current = dict(actor="browser", op="footage.draft", targets=targets, digest=digest,
                   revision=revision, key=stable_json_hash([digest, revision, cap, total_calls]),
                   calls=total_calls, cap=cap)
    return dict(frames=frames, call_chunks=call_chunks, total_calls=total_calls,
                targets=targets, cap=cap, digest=digest, current=current)


def _vision_via(service):
    for attr in ("via", "provider_label", "label"):
        val = getattr(service, attr, None)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return "看图模型"


def _find_interrupted_desk_job(state_dir, plan_id):
    import logging
    from studio.desk import jobs

    folder = Path(state_dir) / "desk-jobs"
    if not folder.is_dir():
        return None
    for path in sorted(folder.glob("*.json")):
        try:
            record = jobs._read(path)
        except (jobs.JobError, OSError):
            logging.getLogger(__name__).warning("无法读取任务记录 %s", path.stem, exc_info=True)
            continue
        if not record or record.get("state") != "failed" or record.get("charged") is not None:
            continue
        progress = record.get("progress")
        if (isinstance(progress, dict) and progress.get("planId") == plan_id
                and isinstance(progress.get("askId"), str)):
            return progress["askId"], record["jobId"]
    return None


def _find_running_desk_job(state_dir, plan_id, *, exclude_job_id=None):
    import logging
    from studio.desk import jobs

    folder = Path(state_dir) / "desk-jobs"
    if not folder.is_dir():
        return None
    for path in sorted(folder.glob("*.json")):
        if exclude_job_id and path.stem == exclude_job_id:
            continue
        try:
            record = jobs._read(path)
        except (jobs.JobError, OSError):
            logging.getLogger(__name__).warning("无法读取任务记录 %s", path.stem, exc_info=True)
            continue
        if not record or record.get("state") not in ("queued", "running", "stopping"):
            continue
        progress = record.get("progress")
        if not (isinstance(progress, dict) and progress.get("planId") == plan_id):
            continue
        if jobs._live(record.get("owner")):
            return record["jobId"]
    return None


def _plan_id_for_value(value):
    from studio.desk.sessions import DeskError
    from studio.inbox_manifest import load_scan

    scan_id = value["scanId"]
    batch_id = value.get("batchId")
    scan = load_scan(scan_id)
    if scan is None:
        raise DeskError(404, "scan_missing", "请先重新读取这一批。")
    rows = _batch_rows(scan, batch_id)
    return stable_json_hash([scan_id, batch_id, sorted((r["assetId"], r["sha256"]) for r in rows)])


def _read_review_recovery(units, note, plan_id, revision, ctx):
    from studio.desk.approvals import ask_identity, read_ask
    from studio.desk.sessions import DeskError

    desk = ctx.approval_session() if ctx else None
    service = getattr(getattr(ctx, "app", None), "footage_vision", None)
    if desk is None or service is None:
        return None
    target_ask_id = None
    plan = None
    if units:
        plan = _build_review_plan(units, note, plan_id, revision, service)
        ask_id = ask_identity(plan["current"]["actor"], plan["current"]["key"])
        ask = read_ask(desk.state_dir, ask_id, creating=True)
        if ask is not None and ask["state"] == "charge_unknown":
            target_ask_id = ask["askId"]
    if target_ask_id is None:
        found = _find_interrupted_desk_job(desk.state_dir, plan_id)
        if found is not None:
            target_ask_id = found[0]
    if target_ask_id is None:
        return None
    progress_path = desk.state_dir / "asks" / f"{target_ask_id}.progress.json"
    fallback_chunks = plan["call_chunks"] if plan is not None else []
    fallback_frames = plan["frames"] if plan is not None else 0
    try:
        recovery, _ = _review_recovery(target_ask_id, progress_path, fallback_chunks, fallback_frames)
    except DeskError as exc:
        if exc.code != "progress_unreadable":
            raise
        return _unreadable_recovery(target_ask_id, plan["total_calls"] if plan is not None else 0, fallback_frames)
    return recovery


def _save_review_progress(
    path, ask_id, execution_id, completed_calls, completed_motions, *,
    plan_id=None, call_chunks=None, targets=None, total_frames=None, last_error=None,
):
    import os
    windows = _sys.platform == "win32"
    payload = dict(askId=ask_id, executionId=execution_id,
                   completedCalls=completed_calls, completedMotions=completed_motions)
    if plan_id is not None:
        payload["planId"] = plan_id
    if call_chunks is not None:
        payload["callChunks"] = call_chunks
        payload["targets"] = list(targets) if targets is not None else []
        payload["totalFrames"] = total_frames
    if isinstance(last_error, dict):
        payload["lastError"] = dict(last_error)
    write_json_atomic(path, payload, allow_nan=False, mode=None if windows else 0o600,
                      fsync=True, random_temp=True, cleanup="always")
    if windows:
        return
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def _chunk_part_meta(call_chunks, by_asset):
    part_counts = Counter(asset_id for chunk in call_chunks for asset_id, _ in chunk)
    part_indices = {}
    meta_all = []
    for chunk in call_chunks:
        meta = []
        for asset_id, _ in chunk:
            p_idx = part_indices.get(asset_id, 0)
            part_indices[asset_id] = p_idx + 1
            meta.append((asset_id, p_idx, part_counts[asset_id]))
        meta_all.append(meta)
    return meta_all


def _chunk_frame_count(call_chunks, completed_keys):
    return sum(
        1 if window_slice is None else len(window_slice)
        for idx, chunk in enumerate(call_chunks)
        if str(idx) in completed_keys
        for _, window_slice in chunk
    )


def _merge_completed_chunks(call_chunks, targets, completed_calls, completed_motions, *, complete_only=False):
    parts_by_asset = {asset_id: [] for asset_id in targets}
    for idx, chunk in enumerate(call_chunks):
        key = str(idx)
        if key not in completed_calls:
            continue
        chunk_result = completed_calls[key]
        chunk_motion = completed_motions[key]
        for asset_id, _ in chunk:
            if asset_id in parts_by_asset:
                parts_by_asset[asset_id].append((chunk_result[asset_id], chunk_motion.get(asset_id, [])))
    if complete_only:
        expected = Counter(asset_id for chunk in call_chunks for asset_id, _ in chunk)
        return {
            asset_id: _merge_chunk_decisions(parts)
            for asset_id, parts in parts_by_asset.items()
            if len(parts) == expected[asset_id] and parts
        }
    return {asset_id: _merge_chunk_decisions(parts_by_asset[asset_id]) for asset_id in targets}


def _resolve_asset_decision(unit, decision, note, service, execution_id):
    row = unit["row"]
    if row["media_type"] != "image" and _video_duration_ms(row) > LONG_VIDEO_SEGMENT_MAX_MS:
        import logging
        from studio.desk.sessions import DeskError

        fps = float(Fraction(row.get("avg_frame_rate") or "30")) or 30
        reask_failed = []

        def reask(seg, _row=row, _fps=fps, _note=note, _failed=reask_failed):
            win = dict(no=1, startMs=seg["startMs"], endMs=seg["endMs"])
            transcript = _transcript_for_window(_row, seg["startMs"], seg["endMs"])
            if transcript is not None:
                win["transcript"] = transcript
            sheet_bytes, motion = _window_sheet(Path(_row["absolute_path"]),
                                                seg["startMs"], seg["endMs"], _fps)
            reask_item = dict(
                assetId=_row["assetId"], image=sheet_bytes, images=[sheet_bytes],
                note=_note, annotations=_row.get("annotations", []),
                durationMs=_video_duration_ms(_row),
                sheetWindows=[win], segments=[win], motion=[motion],
                resplit=True, rangeMs=[seg["startMs"], seg["endMs"]],
            )
            try:
                retry_res = service.analyze(
                    [reask_item],
                    execution_id=f"{execution_id}-seg-{seg['startMs']}-{seg['endMs']}",
                )
            except (DeskError, OSError, ValueError, TypeError, RuntimeError) as exc:
                logging.getLogger(__name__).warning(
                    "long_video.reask_failed error=%s startMs=%s endMs=%s",
                    type(exc).__name__,
                    seg["startMs"],
                    seg["endMs"],
                )
                _failed.append(True)
                return None
            entry = retry_res.get(_row["assetId"]) if isinstance(retry_res, dict) else None
            return entry.get("segments") if isinstance(entry, dict) else None

        resolved, mode, reason = _resolve_video_segments(
            unit, decision.get("segments"), reask,
            max_reasks=LONG_VIDEO_MAX_REASKS_PER_VIDEO,
        )
        decision["segments"] = resolved
        decision["segmentMode"] = mode
        decision["segmentReason"] = reason or ("有一段没能再切细，先整段留着" if reask_failed else "")
    elif row["media_type"] != "image":
        decision["segments"] = []
        decision["segmentMode"] = None
        decision["segmentReason"] = ""
    return decision


def _execute_review_chunks(
    units, call_chunks, chunk_meta, targets, note, service,
    ask_id, execution_id, progress_path, total_frames, *,
    plan_id=None, save_every_chunk=False, report_progress=None, should_stop=None,
    on_chunk_complete=None, plan_metadata=None, tier_locked_ids=None,
):
    by_asset = {u["row"]["assetId"]: u for u in units}
    locked_ids = set(tier_locked_ids or ())
    total_calls = len(call_chunks)
    progress = _read_review_progress(progress_path, ask_id)
    completed_calls = dict(progress["completedCalls"]) if progress else {}
    completed_motions = dict(progress["completedMotions"]) if progress else {}
    expected_counts = Counter(asset_id for chunk in call_chunks for asset_id, _ in chunk)
    completed_asset_counts = Counter(
        asset_id
        for idx, chunk in enumerate(call_chunks)
        if str(idx) in completed_calls
        for asset_id, _ in chunk
    )
    resolved_decisions = {}
    already_merged = set()
    save_plan_kwargs = {}
    if plan_metadata is not None:
        meta_chunks, meta_targets, meta_total_frames = plan_metadata
        save_plan_kwargs = dict(
            call_chunks=meta_chunks,
            targets=meta_targets,
            total_frames=meta_total_frames,
        )

    def emit(step="正在看图"):
        if report_progress is None:
            return
        done_frames = _chunk_frame_count(call_chunks, set(completed_calls))
        extra = dict(
            done=done_frames, total=total_frames,
            completedCalls=len(completed_calls), totalCalls=total_calls,
            askId=ask_id, step=step,
        )
        if plan_id is not None:
            extra["planId"] = plan_id
        report_progress(**extra)

    emit()
    for idx, chunk in enumerate(call_chunks):
        key = str(idx)
        if key in completed_calls:
            continue
        if should_stop is not None and should_stop():
            partial = _merge_completed_chunks(call_chunks, targets, completed_calls, completed_motions,
                                              complete_only=True)
            for asset_id, decision in partial.items():
                if asset_id in resolved_decisions:
                    partial[asset_id] = resolved_decisions[asset_id]
                elif by_asset[asset_id]["row"]["media_type"] != "image":
                    decision.setdefault("segments", [])
                    decision.setdefault("segmentMode", None)
                    decision.setdefault("segmentReason", "")
            done_frames = _chunk_frame_count(call_chunks, set(completed_calls))
            return "stopped", dict(analysis=partial, done=done_frames,
                                   completedCalls=len(completed_calls))
        chunk_payload = []
        chunk_targets = []
        for (asset_id, window_slice), (_, p_idx, p_count) in zip(chunk, chunk_meta[idx]):
            item = _review_payload(
                by_asset[asset_id], note,
                window_slice=window_slice,
                is_partial=p_count > 1,
                part_index=p_idx,
                part_count=p_count,
                tier_locked=(asset_id in locked_ids),
            )
            chunk_payload.append(item)
            chunk_targets.append(asset_id)
        call_exec_id = f"{execution_id}-call-{idx}" if total_calls > 1 else execution_id
        try:
            chunk_result = service.analyze(chunk_payload, execution_id=call_exec_id)
        except Exception as exc:
            err_code = getattr(exc, "code", None)
            if err_code in KNOWN_VISION_ERROR_CODES:
                may_double_charge = err_code not in NO_CHARGE_ERROR_CODES
                err_payload = {
                    "code": err_code,
                    "message": str(exc),
                    "mayDoubleCharge": may_double_charge,
                }
                if save_every_chunk or total_calls > 1:
                    _save_review_progress(
                        progress_path, ask_id, execution_id,
                        completed_calls, completed_motions,
                        plan_id=plan_id, last_error=err_payload, **save_plan_kwargs,
                    )
                return "charge_unknown", {
                    "errorCode": err_code,
                    "errorMessage": str(exc),
                    "mayDoubleCharge": may_double_charge,
                }
            if save_every_chunk or total_calls > 1:
                _save_review_progress(
                    progress_path, ask_id, execution_id,
                    completed_calls, completed_motions,
                    plan_id=plan_id,
                    last_error={"code": "unknown", "message": REVIEW_CHARGE_UNKNOWN_MESSAGE, "mayDoubleCharge": True},
                    **save_plan_kwargs,
                )
            return "charge_unknown", None
        if not isinstance(chunk_result, dict) or set(chunk_result) != set(chunk_targets):
            if save_every_chunk or total_calls > 1:
                _save_review_progress(
                    progress_path, ask_id, execution_id,
                    completed_calls, completed_motions,
                    plan_id=plan_id,
                    last_error={"code": "unknown", "message": REVIEW_CHARGE_UNKNOWN_MESSAGE, "mayDoubleCharge": True},
                    **save_plan_kwargs,
                )
            return "charge_unknown", None
        for asset_id in chunk_targets:
            decision = chunk_result[asset_id]
            if not isinstance(decision, dict) or not isinstance(decision.get("picture"), str):
                if save_every_chunk or total_calls > 1:
                    _save_review_progress(
                        progress_path, ask_id, execution_id,
                        completed_calls, completed_motions,
                        plan_id=plan_id,
                        last_error={"code": "unknown", "message": REVIEW_CHARGE_UNKNOWN_MESSAGE, "mayDoubleCharge": True},
                        **save_plan_kwargs,
                    )
                return "charge_unknown", None
        completed_calls[key] = chunk_result
        completed_motions[key] = {item["assetId"]: item["motion"] for item in chunk_payload}
        for asset_id in chunk_targets:
            completed_asset_counts[asset_id] += 1
        if save_every_chunk or total_calls > 1:
            _save_review_progress(progress_path, ask_id, execution_id,
                                  completed_calls, completed_motions,
                                  plan_id=plan_id, last_error=None, **save_plan_kwargs)
        if on_chunk_complete is not None:
            newly_complete = [
                asset_id for asset_id in dict.fromkeys(chunk_targets)
                if asset_id not in already_merged
                and completed_asset_counts[asset_id] == expected_counts[asset_id]
            ]
            if newly_complete:
                ready_merged = _merge_completed_chunks(
                    call_chunks, newly_complete, completed_calls, completed_motions,
                )
                ready_updates = {}
                for asset_id in newly_complete:
                    resolved = _resolve_asset_decision(
                        by_asset[asset_id], ready_merged[asset_id], note, service, execution_id,
                    )
                    resolved_decisions[asset_id] = resolved
                    already_merged.add(asset_id)
                    ready_updates[asset_id] = resolved
                on_chunk_complete(ready_updates)
        emit()

    merged = _merge_completed_chunks(call_chunks, targets, completed_calls, completed_motions)
    result = {}
    for asset_id in targets:
        if asset_id in resolved_decisions:
            result[asset_id] = resolved_decisions[asset_id]
        else:
            result[asset_id] = _resolve_asset_decision(
                by_asset[asset_id], merged[asset_id], note, service, execution_id,
            )
    return "done", result


def _review(units, quote, note, plan_id, revision, ctx, *, tier_locked_ids=None):
    from studio.desk.approvals import request_ask, decide_once
    from studio.desk.sessions import DeskError

    if not units:
        return {}, None
    if not isinstance(quote, dict) or quote.get("action") not in ("request", "approve", "resume"):
        raise DeskError(428, "approval_required", "请先确认看图费用。")
    desk = ctx.approval_session() if ctx else None
    if desk is None:
        raise DeskError(428, "approval_required", "请在制作台确认看图费用。")
    actor = desk.browser(ctx.headers)
    service = getattr(ctx.app, "footage_vision", None)
    if service is None:
        raise DeskError(503, "vision_unavailable", "还没配好看图用的模型")
    review_plan = _build_review_plan(units, note, plan_id, revision, service)
    frames = review_plan["frames"]
    call_chunks = review_plan["call_chunks"]
    total_calls = review_plan["total_calls"]
    targets = review_plan["targets"]
    cap = review_plan["cap"]
    current = review_plan["current"]
    ask = request_ask(desk.state_dir, **current)
    if quote["action"] == "request":
        return {}, dict(askId=ask["askId"], frames=frames, calls=total_calls, cap=cap, via=_vision_via(service))
    if quote.get("askId") != ask["askId"] or ask["state"] == "rejected":
        raise DeskError(428, "approval_required", "看图范围或费用变了，请重新确认。")

    if ask["state"] == "completed":
        return ask["receipt"]["analysis"], None
    progress_path = desk.state_dir / "asks" / f"{ask['askId']}.progress.json"
    saved_progress = None
    if ask["state"] == "charge_unknown":
        ack_resume = quote["action"] == "resume" and quote.get("ackDoubleCharge") is True
        try:
            recovery, saved_progress = _review_recovery(ask["askId"], progress_path, call_chunks, frames)
        except DeskError as exc:
            if exc.code != "progress_unreadable":
                raise
            recovery = _unreadable_recovery(ask["askId"], total_calls, frames)
            if not ack_resume or getattr(exc, "is_symlink", False) or progress_path.is_symlink():
                err = DeskError(409, "progress_unreadable", recovery["message"])
                err.review_recovery = recovery
                raise err from exc
            _quarantine_bad_progress(progress_path)
            saved_progress = None
        else:
            if not ack_resume:
                raise _charge_unknown_error(recovery)
    elif ask["state"] != "pending":
        raise DeskError(409, "charge_unknown", "上一次看图还没有结果，请先核对。")
    elif quote["action"] == "resume":
        raise DeskError(409, "ask_changed", "当前看图还没开始，请直接确认费用。")

    by_asset = {u["row"]["assetId"]: u for u in units}
    completed_seed = dict(saved_progress["completedCalls"]) if saved_progress else {}
    checked_assets = set()
    for idx, chunk in enumerate(call_chunks):
        if str(idx) in completed_seed:
            continue
        for asset_id, _ in chunk:
            if asset_id in checked_assets:
                continue
            checked_assets.add(asset_id)
            row = by_asset[asset_id]["row"]
            _verify_source_sha256(row)

    chunk_meta = _chunk_part_meta(call_chunks, by_asset)

    def run_pending(execution_id):
        state, payload = _execute_review_chunks(
            units, call_chunks, chunk_meta, targets, note, service,
            ask["askId"], execution_id, progress_path, frames,
            plan_id=plan_id, save_every_chunk=(total_calls > 1),
            tier_locked_ids=tier_locked_ids,
        )
        if state == "charge_unknown":
            return {"state": "charge_unknown"}
        return {"analysis": payload}

    if ask["state"] == "charge_unknown":
        saved = decide_once(desk, ask["askId"], actor=actor, decision="approve",
                            current=lambda: current, reconcile=run_pending)
    else:
        saved = decide_once(desk, ask["askId"], actor=actor, decision="approve",
                            current=lambda: current, execute=run_pending)
    if saved["state"] != "completed":
        recovery, _ = _review_recovery(ask["askId"], progress_path, call_chunks, frames)
        raise _charge_unknown_error(recovery, message="上一次看图还没有结果，请先核对。")
    progress_path.unlink(missing_ok=True)
    return saved["receipt"]["analysis"], None


def _photo_key(thumbnail):
    if not thumbnail:
        return None
    from PIL import Image
    with Image.open(io.BytesIO(base64.b64decode(thumbnail.split(",")[1]))) as image:
        return image.convert("L").resize((12, 12)).tobytes()


def _units(items, *, split_by_time=False):
    """Do not show a live pair twice or send copies and near-identical bursts twice."""
    from intake.plan_inbox_batches import item_captured_at, local_clock
    from studio.inbox_manifest import _thumbnail

    groups = {}
    for row in items:
        group = row.get("group_id") or row["assetId"]
        if group.startswith("recording:"):
            group += ":" + str(row["part"])
        groups.setdefault(group, []).append(row)
    units = []
    seen = {}
    previous = None
    for rows in groups.values():
        row = min(rows, key=lambda r: (r["media_type"] == "metadata", r.get("live_photo_role") != "still"))
        stamp = next((item_captured_at(r) for r in rows if item_captured_at(r)), None)
        raw = any(r["extension"] in RAW360_SUFFIXES for r in rows)
        thumb = _thumbnail(row, False)
        unit = dict(row=row, files=rows, stamp=stamp, raw=raw, thumbnail=thumb,
                    sections=[] if raw else _segments(row, split_by_time=split_by_time),
                    burst=row.get("burstId"))
        leader = seen.setdefault(row.get("nearDuplicateId") or row["sha256"], row["assetId"])
        if row["media_type"] == "image" and stamp and row.get("timeSource") != "manual":
            key = _photo_key(thumb)
            if previous:
                older, prior_key = previous
                gap = abs((local_clock(stamp) - local_clock(older["stamp"])).total_seconds())
                if gap <= 2 and key and prior_key and sum(abs(a-b) for a,b in zip(key, prior_key)) < 6*len(key):
                    leader = older["leader"]
                    unit["burst"] = older["burst"] = older["burst"] or leader
            previous = unit, key
        unit["leader"] = leader
        units.append(unit)
    return units


def _part(text):
    # Preserve spaces within a description, but never allow a path component.
    cleaned = re.sub(r"[^\w .-]+", "_", text).strip(" ._")
    return cleaned[:28].rstrip(" ._")


_PORTABLE_ITEM = (
    r"(?:包装|餐盒|餐盘|盘边|盘子|托盘|餐具|桌贴|碗|杯|筷|纸袋|袋子|打包|礼盒|"
    r"衣服|T恤|队服|票据|小票|发票|收据|手机屏|电脑屏)"
)
_SITE_EVIDENCE = (
    r"(?:门头|招牌|站牌|路牌|建筑名|外墙|外立面|墙面|墙上|景石|导视|检票口|"
    r"讲台|场馆|站台|黑板|清单|定位)"
)


def _photo_place(info, location=None):
    """Prefer location data. Reject a model place only for portable-only evidence."""
    from intake.photos_viewing import _clean_place_name

    located = _clean_place_name(location)
    if located:
        return located
    place = _clean_place_name(info.get("place"))
    why = info.get("place_why")
    if not place or not isinstance(why, str) or not re.search(_PORTABLE_ITEM, why):
        return place

    # Exclude denied landmarks and signs printed on an object, keeping independent clues.
    evidence = re.sub(
        rf"(?:不是|并非|没有|没|未|无)(?:拍到|看到|见到|见|出现|显示)?(?:现场的?)?"
        rf"{_SITE_EVIDENCE}(?:[、或和]{_SITE_EVIDENCE})*",
        "", why,
    )
    evidence = re.sub(rf"{_PORTABLE_ITEM}上的?{_SITE_EVIDENCE}", "", evidence)
    return place if re.search(_SITE_EVIDENCE, evidence) else ""


def _event_part(value):
    from intake.photos_viewing import _clean_place_name

    event = _part(_clean_place_name(value))
    return "" if event in ("日常", "资料留存", "随拍", "记录", "打卡", "留档") else event


def _numbering(existing):
    # Sequence is shared across extensions and all archive/project destinations.
    counts = Counter()
    for name in existing:
        match = re.fullmatch(r"(?:(.+)_)?(G?)(\d+)(?:-\d+)?(?:_已修)?", Path(name).stem.casefold(), re.I)
        if match:
            key = (match[1] or "", bool(match[2]))
            counts[key] = max(counts[key], int(match[3]))
    return counts


def _occupied_numbers(existing):
    occupied = {}
    for name in existing:
        match = re.fullmatch(r"(?:(.+)_)?(G?)(\d+)(?:-\d+)?(?:_已修)?", Path(name).stem.casefold(), re.I)
        if match:
            key = (match[1] or "", bool(match[2]))
            occupied.setdefault(key, set()).add(int(match[3]))
    return occupied


def _allocate(counts, base, burst=None, group_numbers=None, *, reserved=None):
    key = (base.casefold(), bool(burst))
    if burst:
        burst = (burst, key)
        if burst not in group_numbers:
            counts[key] += 1
            group_numbers[burst] = [counts[key], 0]
        group_numbers[burst][1] += 1
        group, index = group_numbers[burst]
        number = f"G{group:02d}-{index:02d}"
    else:
        taken = (reserved or {}).get(key, ())
        counts[key] += 1
        while counts[key] in taken:
            counts[key] += 1
        number = f"{counts[key]:02d}"
    return "_".join(filter(None, (base, number)))


def _normalize_date_digits(raw):
    if not isinstance(raw, str) or not raw.strip():
        return ""
    digits = re.sub(r"[^0-9]", "", raw.strip())
    if len(digits) == 8:
        return digits
    return ""


def _normalize_time_str(raw):
    if not isinstance(raw, str) or not raw.strip():
        return ""
    m = re.fullmatch(r"([0-9]{1,2}):([0-9]{2})", raw.strip())
    if not m:
        return ""
    hh, mm = int(m.group(1)), int(m.group(2))
    if 0 <= hh <= 23 and 0 <= mm <= 59:
        return f"{hh:02d}:{mm:02d}"
    return ""


def _normalize_seq_int(raw):
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if 1 <= raw <= 999 else None
    if isinstance(raw, str) and raw.strip().isdigit():
        val = int(raw.strip())
        return val if 1 <= val <= 999 else None
    return None


def _load_judgments_for_rows(rows):
    from intake.photo_judgment import load_judgments

    shas = [
        r["sha256"].strip().lower()
        for r in rows
        if isinstance(r, Mapping) and isinstance(r.get("sha256"), str) and r["sha256"].strip()
    ]
    bundle = load_judgments(sha256s=shas)
    return bundle["bySha256"], int(bundle["unreadableCount"])


def _unit_judgment(unit, judgments_by_sha):
    if not judgments_by_sha:
        return None
    row = unit["row"]
    sha = row.get("sha256")
    if isinstance(sha, str) and sha.strip():
        hit = judgments_by_sha.get(sha.strip().lower())
        if hit is not None:
            return hit
    for member in unit.get("files") or ():
        m_sha = member.get("sha256") if isinstance(member, Mapping) else None
        if isinstance(m_sha, str) and m_sha.strip():
            hit = judgments_by_sha.get(m_sha.strip().lower())
            if hit is not None:
                return hit
    return None


def _unit_has_judgment_picture(unit, judgments_by_sha):
    judge = _unit_judgment(unit, judgments_by_sha)
    if not isinstance(judge, Mapping):
        return False
    raw = judge.get("picture")
    return isinstance(raw, str) and bool(raw.strip())


def _propagate_burst_pictures(units, records, edits, judgments_by_sha):
    pictures = {}
    for unit, record in zip(units, records):
        if unit["burst"] and record["picture"]:
            pictures.setdefault(unit["burst"], record["picture"])
    for unit, record in zip(units, records):
        if (
            unit["burst"] in pictures
            and not edits.get(record["assetId"], {}).get("picture")
            and not _unit_has_judgment_picture(unit, judgments_by_sha)
        ):
            record["picture"] = pictures[unit["burst"]]


def _locked_tier_asset_ids(units, edits, judgments_by_sha):
    valid_tiers = ("特别好", "可能有用", "建议删")
    locked = set()
    for unit in units:
        aid = unit["row"]["assetId"]
        if edits.get(aid, {}).get("tier") in valid_tiers or edits.get(unit["leader"], {}).get("tier") in valid_tiers:
            locked.add(aid)
            continue
        judge = _unit_judgment(unit, judgments_by_sha)
        if judge is not None and judge.get("tier") in valid_tiers:
            locked.add(aid)
    return locked


def content_decision(unit, manual, analysis, place, scene, judgment=None):
    """Merge a representative’s visual evidence and per-field corrections.

    Precedence per field (place, event, picture, date, time, seq, tier, tierReason):
      1. desk manual edit (manual)
      2. phone human override (judgment.humanNaming / judgment with decidedBy == 'human')
      3. photo judge (judgment)
      4. retagging vision model (analysis)
    """
    valid_tiers = ("特别好", "可能有用", "建议删")
    row = unit["row"]
    auto = analysis.get(unit["leader"], {})
    user = manual.get(row["assetId"], {})
    judge = judgment if isinstance(judgment, Mapping) else None
    human_naming = judge.get("humanNaming") if (judge and isinstance(judge.get("humanNaming"), Mapping)) else {}
    judge_picture = judge.get("picture", "") if judge else ""
    if not isinstance(judge_picture, str):
        judge_picture = ""

    hn_picture = human_naming.get("picture") if isinstance(human_naming.get("picture"), str) else ""
    hn_place = human_naming.get("place") if isinstance(human_naming.get("place"), str) else ""
    hn_event = human_naming.get("event") if isinstance(human_naming.get("event"), str) else ""

    if "picture" in user and user["picture"] is not None:
        picture = user["picture"]
    elif hn_picture.strip():
        picture = hn_picture.strip()
    elif judge_picture.strip():
        picture = judge_picture.strip()
    else:
        picture = auto.get("picture", "")

    if "place" in user and user["place"] is not None:
        location = user["place"]
        place_by = "manual"
    elif hn_place.strip():
        location = hn_place.strip()
        place_by = "human"
    else:
        location = (
            row.get("place") or place
            or (_photo_place(judge) if judge and "place" in judge else _photo_place(auto))
        )
        place_by = "batch"

    if "event" in user and user["event"] is not None:
        event = _event_part(user["event"])
    elif hn_event.strip():
        event = _event_part(hn_event.strip())
    else:
        event = _event_part(_event_part((judge or {}).get("event")) or auto.get("event"))

    auto_day = unit["stamp"].strftime("%Y%m%d") if unit["stamp"] else ""
    if not auto_day:
        for date_key in ("capturedDate", "captured_date", "date"):
            auto_day = _normalize_date_digits(row.get(date_key))
            if auto_day:
                break
    day = auto_day
    if "date" in user:
        norm_u_date = _normalize_date_digits(user.get("date"))
        if norm_u_date:
            day = norm_u_date
    elif "date" in human_naming:
        norm_h_date = _normalize_date_digits(human_naming.get("date"))
        if norm_h_date:
            day = norm_h_date

    time_val = ""
    if "time" in user:
        time_val = _normalize_time_str(user.get("time"))
    elif "time" in human_naming:
        time_val = _normalize_time_str(human_naming.get("time"))

    manual_seq = None
    if "seq" in user:
        manual_seq = _normalize_seq_int(user.get("seq"))
    elif "seq" in human_naming:
        manual_seq = _normalize_seq_int(human_naming.get("seq"))

    tags = user.get("tags", auto.get("tags", []))
    if not isinstance(picture, str) or not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
        raise ValueError("标签读不到")
    tags = list(dict.fromkeys(t.strip() for t in tags if t.strip() not in ("", "缺地点", "缺事件")))
    for token in ("未修", "待修复", "待修", "待防抖", "待截取", "待降噪", "待转码", "待重构", "太暗", "模糊待选"):
        if picture.endswith(token) or token in row["filename"]:
            if token not in tags:
                tags.append(token)
            picture = picture.removesuffix(token).rstrip("_ ")
    picture = re.sub(r"^第[零〇一二两三四五六七八九十百0-9]+期[_ ]*", "", picture).strip()
    if not day:
        tags.append("缺日期")
    if isinstance(location, str) and not _part(location):
        tags.append("缺地点")
    if not event:
        tags.append("缺事件")
    if not picture and not unit["raw"]:
        tags.append("缺画面")
    confidence = (
        "high"
        if user.get("picture") or user.get("confirmed") or bool(hn_picture.strip())
        else auto.get("confidence", "low")
    )
    uncertain = not unit["raw"] and (not picture or confidence != "high")
    fields = {k: user.get(k, auto.get(k, "")) for k in ("facts", "story", "fit")}
    auto_tier_reason = auto.get("tierReason", "")
    if auto_tier_reason is None:
        auto_tier_reason = ""
    user_tier_reason = user.get("tierReason", "")
    if user_tier_reason is None:
        user_tier_reason = ""
    if not all(isinstance(v, str) for v in (*fields.values(), picture, location, auto.get("scene", ""),
                                           auto.get("reason", ""), auto_tier_reason, user_tier_reason)):
        raise ValueError("画面信息读不到")

    user_tier = user.get("tier")
    judge_tier = judge.get("tier") if judge else None
    judge_reason = str(judge.get("tierReason") or "") if judge else ""
    auto_tier = auto.get("tier")

    if user_tier in valid_tiers:
        tier_val = user_tier
        tier_by = "human"
    elif judge_tier in valid_tiers:
        tier_val = judge_tier
        tier_by = "human" if judge.get("decidedBy") == "human" else "photo_judge"
    else:
        tier_val = auto_tier
        tier_by = "model" if auto else "metadata"

    if user_tier_reason.strip():
        tier_reason = user_tier_reason.strip()
    elif user_tier in valid_tiers:
        if judge_tier == user_tier and judge_reason:
            tier_reason = judge_reason
        elif auto_tier == user_tier and auto_tier_reason:
            tier_reason = auto_tier_reason
        else:
            tier_reason = ""
    elif judge_tier in valid_tiers:
        tier_reason = judge_reason
    else:
        tier_reason = auto.get("tierReason")

    result = dict(
        assetId=row["assetId"], original=row["filename"], picture=picture, date=day, autoDate=auto_day,
        time=time_val, manualSeq=manual_seq, place=location, event=event,
        placeBy=place_by,
        scene=user.get("scene", scene or auto.get("scene", "")), tags=list(dict.fromkeys(tags)),
        confidence=confidence, uncertain=uncertain, reason=auto.get("reason") or "还没说画面是什么",
        tier=tier_val, tierReason=tier_reason, tierBy=tier_by, motion=auto.get("motion", []),
        changedBy="manual" if user else "model" if auto else "metadata",
        tagSource="manual" if "tags" in user else "model" if auto else "metadata",
        **fields,
    )
    if "facts" in user:
        result["factsBy"] = "human"
    elif auto and auto.get("facts"):
        result["factsBy"] = "model"
    if judge is not None:
        result["flaw"] = str(judge.get("flaw") or "")
        result["judgePromptVersion"] = str(judge.get("promptVersion") or "")
        result["judgeSourceKind"] = str(judge.get("sourceKind") or "")
        result["judgeDecidedBy"] = str(judge.get("decidedBy") or "")
    return result


def _render_names(units, records, analysis, existing, *, show_missing=False):
    from studio.desk.sessions import DeskError
    from intake.select_repeat_photo_groups import assign_tiers

    missing_mark = "？"
    if show_missing:
        try:
            from intake import desk_naming
            missing_mark = str(desk_naming.get_rules().file_name.get("missing") or "？")
        except Exception:
            missing_mark = "？"

    counts = _numbering(existing)
    auto_counts = _numbering(existing)
    occupied = _occupied_numbers(existing)
    reserved_manual = {}
    numbers, auto_numbers, used = {}, {}, set()
    names = []
    assign_tiers(records)

    unit_bases = []
    for unit, record in zip(units, records):
        day = record["date"]
        location = _part(record["place"])
        event = record["event"]
        if show_missing:
            folder_parts = [p for p in (day, location or missing_mark, event or missing_mark) if p]
            folder = "_".join(folder_parts)
        else:
            folder = "_".join(filter(None, (day, location, event)))
        directory = "/".join(filter(None, (day[:4], folder)))
        picture = record["picture"]
        base = "_".join(filter(None, (folder, _part(picture))))
        unit_bases.append((folder, directory, base))

    # First pass: reserve and allocate all human-specified sequence numbers (two-digit, non-burst).
    manual_assigned = {}
    for idx, (unit, record) in enumerate(zip(units, records)):
        req = _normalize_seq_int(record.get("manualSeq"))
        if req is None:
            continue
        _, _, base = unit_bases[idx]
        key = (base.casefold(), False)
        taken = occupied.setdefault(key, set())
        chosen = req
        while chosen in taken:
            chosen += 1
        taken.add(chosen)
        reserved_manual.setdefault(key, set()).add(chosen)
        notice = f"{req:02d} 已经有了，排到 {chosen:02d}" if chosen != req else ""
        manual_assigned[idx] = (chosen, notice)

    # Second pass: compute final names and automatic baseline sequence numbers.
    for idx, (unit, record) in enumerate(zip(units, records)):
        folder, directory, base = unit_bases[idx]
        burst = unit["burst"]
        picture = record["picture"]
        auto_stem = _allocate(auto_counts, base, burst, auto_numbers)
        auto_seq_match = re.search(r"(?:^|_)(G\d+-\d+|\d+)$", auto_stem)
        auto_seq_str = auto_seq_match.group(1) if auto_seq_match else "01"

        if idx in manual_assigned:
            chosen, seq_notice = manual_assigned[idx]
            seq_str = f"{chosen:02d}"
            stem = "_".join(filter(None, (base, seq_str)))
        else:
            stem = _allocate(counts, base, burst, numbers, reserved=reserved_manual)
            seq_match = re.search(r"(?:^|_)(G\d+-\d+|\d+)$", stem)
            seq_str = seq_match.group(1) if seq_match else "01"
            seq_notice = ""

        if unit["raw"]:
            directory = "/".join(filter(None, (directory, stem)))
        auto = analysis.get(unit["leader"], {})
        is_long = (not unit["raw"] and unit["row"]["media_type"] != "image"
                   and _video_duration_ms(unit["row"]) > LONG_VIDEO_SEGMENT_MAX_MS)
        segments = []
        segment_reason = ""
        split_mode = None
        if is_long:
            if unit["leader"] in analysis:
                mode = auto.get("segmentMode")
                if mode in ("semantic", "fallback", "unparsed"):
                    raw_segs = auto.get("segments", [])
                    segment_reason = auto.get("segmentReason", "")
                    split_mode = mode
                else:
                    raw_segs, split_mode, segment_reason = _resolve_video_segments(
                        unit, auto.get("segments"), lambda _s: None)
                if not isinstance(raw_segs, list):
                    raise ValueError("分段目录读不到")
            elif unit["sections"]:
                raw_segs = unit["sections"]
                segment_reason = LONG_VIDEO_TIME_SPLIT_REASON
                split_mode = "time"
            else:
                raw_segs = []
                segment_reason = LONG_VIDEO_PENDING_SPLIT_REASON
            for index, section in enumerate(raw_segs):
                desc = section.get("description") or section.get("line") or picture or f"第 {index+1} 段，画面待核对"
                seg_base = "_".join(filter(None, (folder, _part(desc))))
                seg_name = _allocate(counts, seg_base, reserved=reserved_manual) + unit["row"]["extension"]
                seg_out = dict(no=index + 1, startMs=section["startMs"], endMs=section["endMs"],
                               description=desc, name=seg_name)
                if "startFrame" in section:
                    seg_out["startFrame"] = section["startFrame"]
                if "endFrame" in section:
                    seg_out["endFrame"] = section["endFrame"]
                if "splitMode" in section:
                    seg_out["splitMode"] = section["splitMode"]
                segments.append(seg_out)
        for row in unit["files"]:
            name = row["filename"] if unit["raw"] else stem + row["extension"]
            key = (directory.casefold(), name.casefold())
            if key in used:
                raise DeskError(409, "name_collision", "有两个名字相同，请核对这一组。")
            used.add(key)
            item_out = dict(
                record, assetId=row["assetId"], sha256=row["sha256"], original=row["filename"],
                name=name, directory=directory, directoryOnly=unit["raw"], segments=segments,
                segmentReason=segment_reason, splitMode=split_mode,
                seq=seq_str, autoSeq=auto_seq_str,
                representative=record["assetId"], analysisRef=unit["leader"],
            )
            if seq_notice:
                item_out["seqNotice"] = seq_notice
            names.append(item_out)
    return names


def preview_names(scanId, *, place=None, scene=None, manual=(), batchId=None,
                  splitByTime=False, ctx=None, existing=(), show_missing=True):
    """Read-only in-memory preview sharing content_decision + _render_names. Zero disk writes."""
    from studio.desk.sessions import DeskError
    from studio.inbox_manifest import load_scan

    scan = load_scan(scanId)
    if scan is None:
        raise DeskError(404, "scan_missing", "请先重新读取这一批。")
    rows = _batch_rows(scan, batchId)
    plan_id = stable_json_hash([scanId, batchId, sorted((r["assetId"], r["sha256"]) for r in rows)])
    old = load_name_plan(plan_id) or dict(revision=0, manual={}, analysis={}, scene="")
    units = _units(rows, split_by_time=bool(splitByTime))
    eff_place = place if place is not None else old.get("place", next((r["place"] for r in rows if r.get("place")), ""))
    eff_scene = scene if scene is not None else old.get("scene", "")
    edits = {k: dict(v) for k, v in (old.get("manual") or {}).items()}
    analysis = dict(old.get("analysis") or {})
    if not int(old.get("revision") or 0):
        _carry_forward(scanId, rows, edits, analysis)
    owners = {r["assetId"]: u["row"]["assetId"] for u in units for r in u["files"]}
    for edit in manual:
        aid = edit.get("assetId")
        if aid not in owners:
            continue
        owner = owners[aid]
        target = edits.setdefault(owner, {})
        for k, v in edit.items():
            if k == "assetId":
                continue
            if v is None:
                target.pop(k, None)
            else:
                target[k] = v
        if not target:
            edits.pop(owner, None)
    by_id = {u["row"]["assetId"]: u for u in units}
    judgments_by_sha, _ = _load_judgments_for_rows(rows)
    effective = {k: {**edits.get(u["leader"], {}), **edits.get(k, {})} for k, u in by_id.items()}
    records = [
        content_decision(u, effective, analysis, eff_place, eff_scene, judgment=_unit_judgment(u, judgments_by_sha))
        for u in units
    ]
    _propagate_burst_pictures(units, records, edits, judgments_by_sha)
    names = _render_names(
        units, records, analysis, [*existing, *_existing_names(ctx)], show_missing=show_missing
    )
    seq_notices = [
        {"assetId": n["assetId"], "message": n["seqNotice"]}
        for n in names
        if n.get("seqNotice")
    ]
    return {"names": names, "seqNotices": seq_notices}


def _existing_names(ctx):
    from intake.asset_library_index import load_index
    path = getattr(getattr(ctx, "app", None), "asset_index_path", None)
    if path is not None:
        for asset in load_index(path)["assets"]:
            yield asset["source_relative_path"]
            for version in asset["versions"]:
                for location in version["locations"]:
                    yield location["path"]


def _batch_rows(scan, batch_id):
    from intake.plan_inbox_batches import plan_batches
    items = scan["items"]
    if not batch_id:
        return items
    groups = plan_batches(scan, manifest_sha256=stable_json_hash(scan))
    lookup = {r["media_id"]:r for r in items}
    for group in groups["batches"] + groups["pending_items"]:
        rows = [lookup[k] for k in group["media_ids"]]
        if stable_json_hash(sorted(r["assetId"] for r in rows)) == batch_id:
            return rows
    from studio.desk.sessions import DeskError
    raise DeskError(409, "stale_batch", "这一批有变化，请重新分批。")


def load_name_plan(plan_id):
    """Read a draft for archive or sentence edits without exposing source paths."""
    from studio.inbox_manifest import _read
    if not re.fullmatch("[a-f0-9]{64}", plan_id):
        raise ValueError("改名计划编号无效")
    return _read("names-" + plan_id + ".json")


def _carry_forward(scan_id, rows, edits, analysis, *, save=False):
    """A resumed scan may grow or regroup a batch. Reuse only exact members."""
    from studio.desk.sessions import _locked
    from studio.inbox_manifest import _cache, _read

    name = "name-members-" + scan_id + ".json"
    path = _cache(name)
    with _locked(path):
        saved = _read(name)
        if saved is None:
            saved = {}
        for row in rows:
            key = row["assetId"]
            if save:
                if key in edits or key in analysis:
                    saved[key] = dict(sha256=row["sha256"], manual=edits.get(key), analysis=analysis.get(key))
                elif key in saved:
                    saved[key] = dict(sha256=row["sha256"], manual=None, analysis=None)
                continue
            entry = saved.get(key)
            if entry is not None and entry["sha256"] == row["sha256"]:
                if entry["manual"]:
                    edits.setdefault(key, entry["manual"])
                if entry["analysis"]:
                    analysis.setdefault(key, entry["analysis"])
        if save and saved:
            write_json_atomic(path, saved, random_temp=True, allow_nan=False)


def _is_stale_revision(old, plan_revision):
    if plan_revision is None:
        return False
    revision = old["revision"]
    if plan_revision == revision:
        return False
    if plan_revision < 0 or plan_revision > revision:
        return True
    manual_rev = old.get("manualRevision", revision)
    return plan_revision < manual_rev


def _plan_revision_meta(old, *, changed, author, has_user_edit):
    revision = old["revision"]
    if not changed:
        return revision, old.get("manualRevision", revision), old["changedBy"]
    new_rev = revision + 1
    if author == "model" and not has_user_edit:
        prev_manual_rev = old.get("manualRevision", revision if old.get("changedBy") != "metadata" else 0)
        return new_rev, prev_manual_rev, "model"
    return new_rev, new_rev, author


def _public_plan(plan, names, units):
    public = {k: v for k, v in plan.items() if k not in ("analysis", "manual", "manualRevision")}
    thumbs = {u["row"]["assetId"]: u["thumbnail"] for u in units}
    public["names"] = [dict(n, thumbnail=thumbs.get(n["assetId"])) for n in names]
    return public


def draft_names(scanId, place=None, note=None, scene=None, manual=(), quote=None, *,
                batchId=None, planRevision=None, splitByTime=False, ctx=None, existing=()):
    """Preview only. Persist revisions and reviewed facts independently of the media."""
    from studio.desk.sessions import DeskError, _locked
    from studio.inbox_manifest import load_scan, _cache

    scan = load_scan(scanId)
    if scan is None:
        raise DeskError(404, "scan_missing", "请先重新读取这一批。")
    rows = _batch_rows(scan, batchId)
    plan_id = stable_json_hash([scanId, batchId, sorted((r["assetId"], r["sha256"]) for r in rows)])
    path = _cache("names-" + plan_id + ".json")
    offer = None
    reviewed = None
    requesting = isinstance(quote, dict) and quote.get("action") == "request"
    if quote is not None and not requesting:
        with _locked(path):
            old = load_name_plan(plan_id)
            if old is None:
                old = dict(revision=0, manual={}, analysis={}, scene="")
            revision = old["revision"]
            if _is_stale_revision(old, planRevision):
                raise DeskError(409, "stale_revision", "名字已改过，请重新核对。")
            units = _units(rows, split_by_time=bool(splitByTime))
            prep_note = note if note is not None else old.get("note", next((r["note"] for r in rows if r.get("note")), ""))
            prep_edits = {k:dict(v) for k,v in old["manual"].items()}
            prep_analysis = dict(old["analysis"])
            if not revision:
                _carry_forward(scanId, rows, prep_edits, prep_analysis)
            owners = {r["assetId"]:u["row"]["assetId"] for u in units for r in u["files"]}
            for edit in manual:
                if edit["assetId"] not in owners:
                    raise DeskError(409, "stale_batch", "这份素材不在当前这批里。")
                owner = owners[edit["assetId"]]
                target = prep_edits.setdefault(owner, {})
                for k, v in edit.items():
                    if k == "assetId":
                        continue
                    if v is None:
                        target.pop(k, None)
                    else:
                        target[k] = v
                if not target:
                    prep_edits.pop(owner, None)
            pending = {}
            for unit in units:
                row = unit["row"]
                if (not unit["raw"] and row["media_type"] != "metadata" and unit["leader"] not in prep_analysis
                        and not prep_edits.get(row["assetId"], {}).get("picture")):
                    pending.setdefault(unit["leader"], unit)
            by_id = {u["row"]["assetId"]:u for u in units}
            pending = [by_id[k] for k in pending if not prep_edits.get(k, {}).get("picture")]
            prep_judgments, _ = _load_judgments_for_rows(rows)
            prep_locked_ids = _locked_tier_asset_ids(units, prep_edits, prep_judgments)
        # Run _review outside path's lock so file_sha256 and model calls never block edits.
        reviewed, offer = _review(
            pending, quote, prep_note, plan_id, revision, ctx,
            tier_locked_ids=prep_locked_ids,
        )
    with _locked(path):
        old = load_name_plan(plan_id)
        if old is None:
            old = dict(revision=0, manual={}, analysis={}, scene="")
        revision = old["revision"]
        if reviewed is None and _is_stale_revision(old, planRevision):
            raise DeskError(409, "stale_revision", "名字已改过，请重新核对。")
        units = _units(rows, split_by_time=bool(splitByTime))
        place = place if place is not None else old.get("place", next((r["place"] for r in rows if r.get("place")), ""))
        note = note if note is not None else old.get("note", next((r["note"] for r in rows if r.get("note")), ""))
        scene = scene if scene is not None else old["scene"]
        edits = {k:dict(v) for k,v in old["manual"].items()}
        analysis = dict(old["analysis"])
        if not revision:
            _carry_forward(scanId, rows, edits, analysis)
        owners = {r["assetId"]:u["row"]["assetId"] for u in units for r in u["files"]}
        for edit in manual:
            if edit["assetId"] not in owners:
                raise DeskError(409, "stale_batch", "这份素材不在当前这批里。")
            owner = owners[edit["assetId"]]
            target = edits.setdefault(owner, {})
            for k, v in edit.items():
                if k == "assetId":
                    continue
                if v is None:
                    target.pop(k, None)
                else:
                    target[k] = v
            if not target:
                edits.pop(owner, None)
        pending = {}
        for unit in units:
            row = unit["row"]
            if (not unit["raw"] and row["media_type"] != "metadata" and unit["leader"] not in analysis
                    and not edits.get(row["assetId"], {}).get("picture")):
                pending.setdefault(unit["leader"], unit)
        # If a representative was filled manually, its copies inherit the human description.
        by_id = {u["row"]["assetId"]:u for u in units}
        pending = [by_id[k] for k in pending if not edits.get(k, {}).get("picture")]
        if reviewed is not None:
            analysis.update(reviewed)
        judgments_by_sha, judgment_unreadable_count = _load_judgments_for_rows(rows)
        effective = {k:{**edits.get(u["leader"], {}), **edits.get(k, {})} for k,u in by_id.items()}
        records = [
            content_decision(u, effective, analysis, place, scene, judgment=_unit_judgment(u, judgments_by_sha))
            for u in units
        ]
        _propagate_burst_pictures(units, records, edits, judgments_by_sha)
        names = _render_names(units, records, analysis, [*existing, *_existing_names(ctx)])
        plan = dict(planId=plan_id, scanId=scanId, batchId=batchId, members=list(owners),
                    place=place, note=note, scene=scene, names=names, manual=edits, analysis=analysis,
                    incomplete=bool(scan.get("incomplete")), uncertain=[r["assetId"] for r in records if r["uncertain"]],
                    tags=list(dict.fromkeys(t for r in records for t in r["tags"])))
        if judgment_unreadable_count > 0:
            plan["judgmentUnreadableCount"] = judgment_unreadable_count
        for key in ("facts", "story", "fit"):
            plan[key] = {r["assetId"]:r[key] for r in records}
        changed = any(plan[k] != old.get(k) for k in plan)
        has_user_edit = bool(
            manual
            or place != old.get("place", "")
            or note != old.get("note", "")
            or scene != old.get("scene", "")
        )
        author = "model" if analysis != old["analysis"] else "manual" if (
            manual or place or note or scene or revision) else "metadata"
        new_rev, new_manual_rev, new_author = _plan_revision_meta(
            old, changed=changed, author=author, has_user_edit=has_user_edit,
        )
        plan.update(revision=new_rev, manualRevision=new_manual_rev, changedBy=new_author)
        if changed and (manual or edits != old.get("manual") or analysis != old["analysis"]):
            _carry_forward(scanId, rows, edits, analysis, save=True)
        if changed:
            write_json_atomic(path, plan, random_temp=True, allow_nan=False)
        recovery = None
        if requesting:
            locked_ids = _locked_tier_asset_ids(units, edits, judgments_by_sha)
            _, offer = _review(pending, quote, note, plan_id, plan["revision"], ctx, tier_locked_ids=locked_ids)
        elif quote is None:
            recovery = _read_review_recovery(pending, note, plan_id, plan["revision"], ctx)
        public = _public_plan(plan, names, units)
        public.update(quote=offer, reviewRecovery=recovery,
                      canReview=bool(pending and not offer and any(u["leader"] not in analysis for u in pending))
                      and getattr(getattr(ctx, "app", None), "footage_vision", None) is not None)
        return public


def _compute_draft_state(scan_id, batch_id, place=None, note=None, scene=None, manual=(),
                         plan_revision=None, split_by_time=False):
    from studio.desk.sessions import DeskError
    from studio.inbox_manifest import load_scan, _cache

    scan = load_scan(scan_id)
    if scan is None:
        raise DeskError(404, "scan_missing", "请先重新读取这一批。")
    rows = _batch_rows(scan, batch_id)
    plan_id = stable_json_hash([scan_id, batch_id, sorted((r["assetId"], r["sha256"]) for r in rows)])
    path = _cache("names-" + plan_id + ".json")
    old = load_name_plan(plan_id)
    if old is None:
        old = dict(revision=0, manual={}, analysis={}, scene="")
    revision = old["revision"]
    if _is_stale_revision(old, plan_revision):
        raise DeskError(409, "stale_revision", "名字已改过，请重新核对。")
    units = _units(rows, split_by_time=bool(split_by_time))
    place = place if place is not None else old.get("place", next((r["place"] for r in rows if r.get("place")), ""))
    note = note if note is not None else old.get("note", next((r["note"] for r in rows if r.get("note")), ""))
    scene = scene if scene is not None else old["scene"]
    edits = {k: dict(v) for k, v in old["manual"].items()}
    analysis = dict(old["analysis"])
    if not revision:
        _carry_forward(scan_id, rows, edits, analysis)
    owners = {r["assetId"]: u["row"]["assetId"] for u in units for r in u["files"]}
    for edit in manual:
        if edit["assetId"] not in owners:
            raise DeskError(409, "stale_batch", "这份素材不在当前这批里。")
        owner = owners[edit["assetId"]]
        target = edits.setdefault(owner, {})
        for k, v in edit.items():
            if k == "assetId":
                continue
            if v is None:
                target.pop(k, None)
            else:
                target[k] = v
        if not target:
            edits.pop(owner, None)
    pending = {}
    for unit in units:
        row = unit["row"]
        if (not unit["raw"] and row["media_type"] != "metadata" and unit["leader"] not in analysis
                and not edits.get(row["assetId"], {}).get("picture")):
            pending.setdefault(unit["leader"], unit)
    by_id = {u["row"]["assetId"]: u for u in units}
    pending = [by_id[k] for k in pending if not edits.get(k, {}).get("picture")]
    judgments_by_sha, judgment_unreadable_count = _load_judgments_for_rows(rows)
    return dict(
        scan=scan, rows=rows, plan_id=plan_id, path=path, old=old, revision=revision,
        units=units, by_id=by_id, owners=owners, place=place, note=note, scene=scene,
        edits=edits, analysis=analysis, pending=pending,
        judgments=judgments_by_sha, judgment_unreadable_count=judgment_unreadable_count,
    )


def _persist_draft_plan(state, analysis_updates, *, manual, place, note, scene, existing, ctx, model_only=False):
    analysis = dict(state["analysis"])
    analysis.update(analysis_updates)
    units, by_id, edits = state["units"], state["by_id"], state["edits"]
    old, revision = state["old"], state["revision"]
    judgments_by_sha = state.get("judgments") or {}
    judgment_unreadable_count = int(state.get("judgment_unreadable_count") or 0)
    effective = {k: {**edits.get(u["leader"], {}), **edits.get(k, {})} for k, u in by_id.items()}
    records = [
        content_decision(u, effective, analysis, place, scene, judgment=_unit_judgment(u, judgments_by_sha))
        for u in units
    ]
    _propagate_burst_pictures(units, records, edits, judgments_by_sha)
    names = _render_names(units, records, analysis, [*existing, *_existing_names(ctx)])
    plan = dict(
        planId=state["plan_id"], scanId=state["old"].get("scanId", ""), batchId=state["old"].get("batchId"),
        members=list(state["owners"]), place=place, note=note, scene=scene, names=names, manual=edits,
        analysis=analysis, incomplete=bool(state["scan"].get("incomplete")),
        uncertain=[r["assetId"] for r in records if r["uncertain"]],
        tags=list(dict.fromkeys(t for r in records for t in r["tags"])),
    )
    if judgment_unreadable_count > 0:
        plan["judgmentUnreadableCount"] = judgment_unreadable_count
    for key in ("facts", "story", "fit"):
        plan[key] = {r["assetId"]: r[key] for r in records}
    changed = any(plan[k] != old.get(k) for k in plan)
    if model_only:
        author = "model"
        has_user_edit = False
    else:
        has_user_edit = bool(
            manual
            or place != old.get("place", "")
            or note != old.get("note", "")
            or scene != old.get("scene", "")
        )
        author = "model" if analysis != old["analysis"] else "manual" if (
            manual or place or note or scene or revision) else "metadata"
    new_rev, new_manual_rev, new_author = _plan_revision_meta(
        old, changed=changed, author=author, has_user_edit=has_user_edit,
    )
    plan.update(revision=new_rev, manualRevision=new_manual_rev, changedBy=new_author)
    if changed and (manual or analysis != old["analysis"]):
        _carry_forward(plan["scanId"], state["rows"], edits, analysis, save=True)
    if changed:
        write_json_atomic(state["path"], plan, random_temp=True, allow_nan=False)
    return plan, names


def _quote_draft(app, value):
    from studio.desk.sessions import DeskError

    if not value.get("look"):
        return None
    plan_id = _plan_id_for_value(value)
    if _find_running_desk_job(app.store.state_dir, plan_id) is not None:
        return None
    state = _compute_draft_state(
        value["scanId"], value.get("batchId"),
        place=value.get("place"), note=value.get("note"), scene=value.get("scene"),
        manual=value.get("manual", ()), plan_revision=value.get("planRevision"),
        split_by_time=bool(value.get("splitByTime")),
    )
    pending = state["pending"]
    note, revision = state["note"], state["revision"]
    service = getattr(app, "footage_vision", None)
    interrupted = _find_interrupted_desk_job(app.store.state_dir, plan_id)
    if interrupted is not None:
        if service is None:
            raise DeskError(503, "vision_unavailable", "还没配好看图用的模型")
        ask_id, _ = interrupted
        if pending:
            review_plan = _build_review_plan(pending, note, plan_id, revision, service)
            fallback_chunks, fallback_frames, fallback_calls = (
                review_plan["call_chunks"], review_plan["frames"], review_plan["total_calls"],
            )
        else:
            fallback_chunks, fallback_frames, fallback_calls = [], 0, 0
        progress_path = Path(app.store.state_dir) / "asks" / f"{ask_id}.progress.json"
        ack_resume = value.get("resume") is True and value.get("ackDoubleCharge") is True
        try:
            recovery, _ = _review_recovery(ask_id, progress_path, fallback_chunks, fallback_frames)
        except DeskError as exc:
            if exc.code != "progress_unreadable":
                raise
            recovery = _unreadable_recovery(ask_id, fallback_calls, fallback_frames)
            if not ack_resume or getattr(exc, "is_symlink", False) or progress_path.is_symlink():
                err = DeskError(409, "progress_unreadable", recovery["message"])
                err.review_recovery = recovery
                raise err from exc
            return None
        if ack_resume:
            return None
        if value.get("resume") is True and recovery.get("mayDoubleCharge") is False:
            return None
        raise _charge_unknown_error(recovery)
    if not pending:
        return None
    if service is None:
        raise DeskError(503, "vision_unavailable", "还没配好看图用的模型")
    review_plan = _build_review_plan(pending, note, plan_id, revision, service)
    return {
        "calls": review_plan["total_calls"],
        "cap": review_plan["cap"],
        "frames": review_plan["frames"],
        "via": _vision_via(service),
        "targets": review_plan["targets"],
        "digest": review_plan["digest"],
        "revision": revision,
    }


def _run_look_draft(ctx, value, desk_exec):
    from studio.desk import jobs
    from studio.desk.sessions import DeskError, _locked
    from studio.inbox_manifest import _cache

    app = ctx.app
    state_dir = Path(app.store.state_dir)
    scan_id = value["scanId"]
    batch_id = value.get("batchId")
    manual = value.get("manual", ())
    split_by_time = bool(value.get("splitByTime"))
    plan_id = _plan_id_for_value(value)
    plan_path = _cache("names-" + plan_id + ".json")
    ask_id = desk_exec["ask_id"]
    execution_id = desk_exec["execution_id"]
    job_id = desk_exec["job_id"]
    progress_path = state_dir / "asks" / f"{ask_id}.progress.json"

    with _locked(plan_path):
        running = _find_running_desk_job(state_dir, plan_id, exclude_job_id=job_id)
        if running is not None:
            return 200, {"ok": True, "data": {"jobId": running}}
        state = _compute_draft_state(
            scan_id, batch_id,
            place=value.get("place"), note=value.get("note"), scene=value.get("scene"),
            manual=manual, plan_revision=value.get("planRevision"),
            split_by_time=split_by_time,
        )
        state["old"].setdefault("scanId", scan_id)
        state["old"]["batchId"] = batch_id
        existing_job = jobs._read(jobs._path(app, job_id))
        job_input_revision = existing_job["inputRevision"] if existing_job else state["revision"]
        saved_progress = _read_review_progress(progress_path, ask_id)
        has_saved_plan = saved_progress is not None and "callChunks" in saved_progress
        has_request_edit = bool(
            manual
            or value.get("place") is not None
            or value.get("note") is not None
            or value.get("scene") is not None
        )
        if not state["pending"] and not has_saved_plan:
            plan, names = _persist_draft_plan(
                state, {}, manual=manual, place=state["place"], note=state["note"],
                scene=state["scene"], existing=(), ctx=ctx,
            )
            public = _public_plan(plan, names, state["units"])
            public.update(quote=None, reviewRecovery=None, canReview=False)
            return 200, {"ok": True, "data": public}
        service = getattr(app, "footage_vision", None)
        if service is None:
            raise DeskError(503, "vision_unavailable", "还没配好看图用的模型")
        if has_request_edit:
            _persist_draft_plan(
                state, {}, manual=manual, place=state["place"], note=state["note"],
                scene=state["scene"], existing=(), ctx=ctx,
            )
            state = _compute_draft_state(
                scan_id, batch_id,
                place=None, note=None, scene=None, manual=(),
                plan_revision=None, split_by_time=split_by_time,
            )
        note = state["note"]
        all_by_asset = {u["row"]["assetId"]: u for u in state["units"]}
        if has_saved_plan:
            call_chunks = saved_progress["callChunks"]
            targets = list(saved_progress["targets"])
            frames = saved_progress["totalFrames"]
            if any(aid not in all_by_asset for aid in targets):
                raise _progress_error()
        else:
            review_plan = _build_review_plan(state["pending"], note, plan_id, state["revision"], service)
            call_chunks = review_plan["call_chunks"]
            targets = review_plan["targets"]
            frames = review_plan["frames"]
            if saved_progress is not None and any(int(k) >= len(call_chunks) for k in saved_progress["completedCalls"]):
                raise _progress_error()
        total_calls = len(call_chunks)
        completed_seed = dict(saved_progress["completedCalls"]) if saved_progress else {}
        chunk_units = [all_by_asset[aid] for aid in targets]
        chunk_meta = _chunk_part_meta(call_chunks, all_by_asset)
        plan_metadata = (call_chunks, targets, frames) if (saved_progress is None or has_saved_plan) else None

    checked_assets = set()
    for idx, chunk in enumerate(call_chunks):
        if str(idx) in completed_seed:
            continue
        for asset_id, _ in chunk:
            if asset_id in checked_assets:
                continue
            checked_assets.add(asset_id)
            _verify_source_sha256(all_by_asset[asset_id]["row"])
    if saved_progress is None:
        _save_review_progress(
            progress_path, ask_id, execution_id, {}, {},
            plan_id=plan_id, call_chunks=call_chunks, targets=targets, total_frames=frames,
        )
    done_seed = _chunk_frame_count(call_chunks, set(completed_seed))
    desk_exec["report_progress"](
        done=done_seed, total=frames,
        completedCalls=len(completed_seed), totalCalls=total_calls,
        askId=ask_id, planId=plan_id, step="正在看图",
    )

    def merge_updates(updates):
        if not updates:
            return
        with _locked(plan_path):
            latest = _compute_draft_state(
                scan_id, batch_id,
                place=None, note=None, scene=None, manual=(),
                plan_revision=None, split_by_time=split_by_time,
            )
            latest["old"].setdefault("scanId", scan_id)
            latest["old"]["batchId"] = batch_id
            _persist_draft_plan(
                latest, updates, manual=(), place=latest["place"], note=latest["note"],
                scene=latest["scene"], existing=(), ctx=ctx, model_only=True,
            )

    bg_locked_ids = _locked_tier_asset_ids(state["units"], state["edits"], state.get("judgments") or {})
    outcome, payload = _execute_review_chunks(
        chunk_units, call_chunks, chunk_meta, targets, note, service,
        ask_id, execution_id, progress_path, frames,
        plan_id=plan_id, save_every_chunk=True,
        report_progress=desk_exec["report_progress"],
        should_stop=desk_exec["should_stop"],
        on_chunk_complete=merge_updates,
        plan_metadata=plan_metadata,
        tier_locked_ids=bg_locked_ids,
    )
    if outcome == "stopped":
        partial = payload["analysis"]
        if partial:
            merge_updates(partial)
        progress_path.unlink(missing_ok=True)
        jobs.start_job(
            app, kind="desk", inputRevision=job_input_revision, key=execution_id, jobId=job_id,
            stepReceipt={
                "state": "stopped",
                "step": "已停下",
                "charged": bool(partial),
                "progress": {
                    "done": payload["done"],
                    "total": frames,
                    "completedCalls": payload["completedCalls"],
                    "totalCalls": total_calls,
                    "askId": ask_id,
                    "planId": plan_id,
                },
            },
        )
        return 200, {"ok": True, "data": {"jobId": job_id, "stopped": True}}
    if outcome == "charge_unknown":
        recovery, _ = _review_recovery(ask_id, progress_path, call_chunks, frames)
        err_msg = payload.get("errorMessage") if isinstance(payload, dict) else None
        if isinstance(err_msg, str) and err_msg.strip():
            recovery["message"] = err_msg.strip()
            recovery["errorCode"] = payload.get("errorCode")
            if isinstance(payload.get("mayDoubleCharge"), bool):
                recovery["mayDoubleCharge"] = payload["mayDoubleCharge"]
            raise _charge_unknown_error(recovery, message=err_msg.strip())
        raise _charge_unknown_error(recovery)
    with _locked(plan_path):
        latest = _compute_draft_state(
            scan_id, batch_id,
            place=None, note=None, scene=None, manual=(),
            plan_revision=None, split_by_time=split_by_time,
        )
        latest["old"].setdefault("scanId", scan_id)
        latest["old"]["batchId"] = batch_id
        plan, names = _persist_draft_plan(
            latest, payload, manual=(), place=latest["place"], note=latest["note"],
            scene=latest["scene"], existing=(), ctx=ctx, model_only=True,
        )
        progress_path.unlink(missing_ok=True)
        public = _public_plan(plan, names, latest["units"])
        public.update(quote=None, reviewRecovery=None, canReview=False)
    return 200, {"ok": True, "data": public}


def _resume_look_background(ctx, value):
    import os
    import threading
    import uuid
    from dataclasses import replace
    from studio.desk import jobs
    from studio.desk.policy import browser
    from studio.desk.runtime import _EXECUTION
    from studio.desk.sessions import DeskError, _locked
    from studio.inbox_manifest import _cache

    browser(ctx)
    app = ctx.app
    state_dir = Path(app.store.state_dir)
    plan_id = _plan_id_for_value(value)
    plan_path = _cache("names-" + plan_id + ".json")

    with _locked(plan_path):
        running = _find_running_desk_job(state_dir, plan_id)
        if running is not None:
            return 200, {"ok": True, "data": {"jobId": running}}
        state = _compute_draft_state(
            value["scanId"], value.get("batchId"),
            place=value.get("place"), note=value.get("note"), scene=value.get("scene"),
            manual=value.get("manual", ()), plan_revision=value.get("planRevision"),
            split_by_time=bool(value.get("splitByTime")),
        )
        note, revision, pending = state["note"], state["revision"], state["pending"]
        service = getattr(app, "footage_vision", None)
        if service is None:
            raise DeskError(503, "vision_unavailable", "还没配好看图用的模型")
        found = _find_interrupted_desk_job(state_dir, plan_id)
        if found is None:
            raise DeskError(409, "ask_changed", "没有需要接着看的看图任务。")
        ask_id, _ = found
        progress_path = state_dir / "asks" / f"{ask_id}.progress.json"
        if pending:
            review_plan = _build_review_plan(pending, note, plan_id, revision, service)
            fallback_chunks, fallback_frames, fallback_calls = (
                review_plan["call_chunks"], review_plan["frames"], review_plan["total_calls"],
            )
        else:
            fallback_chunks, fallback_frames, fallback_calls = [], 0, 0
        try:
            _review_recovery(ask_id, progress_path, fallback_chunks, fallback_frames)
        except DeskError as exc:
            if exc.code != "progress_unreadable":
                raise
            if getattr(exc, "is_symlink", False) or progress_path.is_symlink():
                err = DeskError(409, "progress_unreadable", "上次断了，看到哪也读不出来，要从头看，可能多花一次")
                err.review_recovery = _unreadable_recovery(ask_id, fallback_calls, fallback_frames)
                raise err from exc
            _quarantine_bad_progress(progress_path)

        execution_id = uuid.uuid4().hex
        job_id = "desk-" + execution_id
        args = dict(kind="desk", inputRevision=revision, key=execution_id, jobId=job_id)
        jobs.start_job(app, **args, owner={"pid": os.getpid()}, stepReceipt={
            "state": "running", "step": "正在接着看图", "canStop": True,
            "progress": {"planId": plan_id, "askId": ask_id},
        })
    request = replace(ctx, headers={}, path=getattr(ctx, "path", "/api/desk/run/footage.draft"),
                      params={"op": "footage.draft"}, query="")
    last_progress = {"planId": plan_id, "askId": ask_id}

    def report_progress(**progress):
        step = progress.pop("step", "正在看图")
        last_progress.clear()
        last_progress.update(progress)
        jobs.start_job(app, **args, stepReceipt={
            "state": "running", "step": step, "progress": dict(progress), "canStop": True,
        })

    def run():
        token = _EXECUTION.set({
            "job_id": job_id,
            "ask_id": ask_id,
            "execution_id": execution_id,
            "report_progress": report_progress,
            "should_stop": lambda: jobs.is_stopping(app, job_id),
        })
        try:
            status, body = _run_look_draft(request, value, _EXECUTION.get())
            if status >= 400:
                err = body.get("error") or {}
                exc = DeskError(status, err.get("code", "operation_failed"), err.get("message") or "操作没有完成。")
                if "reviewRecovery" in err:
                    exc.review_recovery = err["reviewRecovery"]
                raise exc
            data = body.get("data", {})
            if isinstance(data, dict) and data.get("stopped"):
                return
            if jobs.is_stopping(app, job_id):
                return
            receipt = dict(state="done", step="已完成", charged=True, result=data)
            if last_progress:
                receipt["progress"] = dict(last_progress)
        except Exception as exc:
            code = getattr(exc, "code", "operation_failed")
            step_msg = str(exc) if isinstance(exc, DeskError) and code == "charge_unknown" else "操作没有完成，请核对记录。"
            receipt = dict(state="failed", step=step_msg, charged=None, result={"code": code})
            recovery = getattr(exc, "review_recovery", None)
            if last_progress or recovery is not None:
                merged = dict(last_progress)
                if recovery is not None:
                    merged["reviewRecovery"] = recovery
                receipt["progress"] = merged
        finally:
            _EXECUTION.reset(token)
        jobs.start_job(app, **args, stepReceipt=receipt)

    threading.Thread(target=run, name=job_id, daemon=True).start()
    return 200, {"ok": True, "data": {"jobId": job_id}}


def _draft(ctx, op, value):
    from studio.desk.runtime import current_execution
    from studio.desk.sessions import DeskError
    try:
        params = {k: v for k, v in value.items() if k not in ("key", "revision", "look", "resume", "ackDoubleCharge")}
        desk_exec = current_execution()
        if value.get("look"):
            if desk_exec is not None:
                return _run_look_draft(ctx, value, desk_exec)
            plan_id = _plan_id_for_value(value)
            running_job = _find_running_desk_job(ctx.app.store.state_dir, plan_id)
            if running_job is not None:
                return 200, {"ok": True, "data": {"jobId": running_job}}
            if value.get("resume") is True:
                if value.get("ackDoubleCharge") is True:
                    return _resume_look_background(ctx, value)
                interrupted = _find_interrupted_desk_job(ctx.app.store.state_dir, plan_id)
                if interrupted is not None and _can_resume_without_ack(ctx.app.store.state_dir, interrupted[0]):
                    return _resume_look_background(ctx, value)
        return 200, {"ok": True, "data": draft_names(ctx=ctx, **params)}
    except DeskError as exc:
        status, code, message = exc.status, exc.code, str(exc)
        error = {"code": code, "message": message}
        recovery = getattr(exc, "review_recovery", None)
        if recovery is not None:
            error["reviewRecovery"] = recovery
        return status, {"ok": False, "error": error}
    except (ValueError, OSError, KeyError, TypeError, AttributeError, ArithmeticError, subprocess.SubprocessError) as exc:
        import logging
        logging.getLogger(__name__).exception("footage.draft failed")
        if isinstance(exc, PermissionError) or isinstance(exc.__cause__, PermissionError):
            status, code, message = 403, "folder_denied", "没有读取文件夹的权限。"
        else:
            status, code, message = 503, "names_unreadable", "名字没读到，原来的文件没有动。"
    return status, {"ok": False, "error": {"code": code, "message": message}}


_draft.quote = _quote_draft


def footage_bindings():
    text = {"type": "string", "maxLength": 1000}
    nullable_text = {"type": ["string", "null"], "maxLength": 1000}
    manual = {"type": "object", "additionalProperties": False, "required": ["assetId"], "properties": {
        **dict.fromkeys(("assetId", "place", "event", "picture", "scene", "facts", "story", "fit"), text),
        "date": nullable_text, "time": nullable_text,
        "seq": {"type": ["integer", "null"], "minimum": 1, "maximum": 999},
        "tags": {"type": "array", "items": text}, "confirmed": {"type": "boolean"}}}
    quote = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["request", "approve", "resume"]},
            "askId": text,
            "ackDoubleCharge": {"type": "boolean"},
        },
    }
    properties = {**dict.fromkeys(("scanId", "batchId", "key", "place", "note", "scene"), text),
                  "manual": {"type": "array", "items": manual}, "quote": quote,
                  "revision": {"type": ["string", "integer"]}, "planRevision": {"type": "integer"},
                  "splitByTime": {"type": "boolean"},
                  "look": {"type": "boolean"},
                  "resume": {"type": "boolean"},
                  "ackDoubleCharge": {"type": "boolean"}}
    error = {"type": "object", "required": ["ok", "error"], "properties": {"ok": {"const": False}}}
    plan_data = {"type": "object", "required": ["planId", "names", "facts", "story", "fit",
                                                "tags", "uncertain", "revision", "changedBy"]}
    job_data = {"type": "object", "required": ["jobId"], "properties": {"jobId": {"type": "string"}}}
    success = {"type": "object", "required": ["ok", "data"], "properties": {"ok": {"const": True},
               "data": {"anyOf": [plan_data, job_data]}}}
    yield {
        "op": "footage.draft", "authorization": "agent", "cost": True, "stoppable": True, "resumable": False,
        "parameters": {"type": "object", "required": ["scanId"], "additionalProperties": False,
                       "properties": properties},
        "responses": {"200": success, **dict.fromkeys(("403", "404", "409", "410", "422", "428", "503"), error)},
    }, _draft


def main() -> None:
    parser = argparse.ArgumentParser(description="为单个素材生成命名证据，并按 LLM/人工给出的基名在项目内安全重命名")
    parser.add_argument("project_dir", help="正式项目目录")
    parser.add_argument("source_path", help="要自动重命名的文件路径，可用项目相对路径或绝对路径")
    parser.add_argument("--single", action="store_true", help="即使命中 Live Photo 同名组，也只改当前文件")
    parser.add_argument("--plan", action="store_true", help="只生成自动重命名计划，不移动文件")
    parser.add_argument("--allow-low-confidence", action="store_true", help="允许低置信度结果执行；默认低置信度会停止")
    parser.add_argument("--override-stem", help="使用 LLM/人工判读给出的推荐基名；脚本只负责整组保护、冲突避让和执行改名")
    parser.add_argument("--override-key", default="llm_override", help="配合 --override-stem 写入计划的分类 key")
    parser.add_argument("--override-reason", default="LLM/人工基于关键帧判读指定名称", help="配合 --override-stem 写入整理记录的依据")
    parser.add_argument("--skip-analysis", action="store_true", help="重命名后不自动重跑 run_analyze_project.sh")
    args = parser.parse_args()

    project = project_path(args.project_dir)
    source = resolve_source(project, args.source_path)
    group = media_group_for(source) if not args.single else [source]
    decision = _single_file_decision(project, source, group)
    if args.override_stem:
        decision = replace(
            decision,
            stem=args.override_stem,
            key=args.override_key,
            reason=args.override_reason,
            confidence="llm",
            flags=sorted(set([*decision.flags, "llm_override"])),
        )
    if decision.stem:
        safe_stem = safe_stem_for_group(group, decision.stem) if len(group) > 1 else unique_single_stem(source, decision.stem)
        decision = replace(decision, stem=safe_stem)
    operations = build_operations(project, group, decision.stem) if decision.stem else []
    plan_path = write_rename_plan(project, source, group, decision, operations)
    print_plan(project, decision, operations, len(group) > 1, plan_path)

    if decision.confidence == "low" and not args.allow_low_confidence:
        raise RuntimeError("low confidence auto-rename blocked; inspect the contact sheet or rename with a stronger content signal")
    if args.plan:
        print("已生成计划；未执行重命名。")
        return
    if not operations:
        print("没有需要执行的重命名。")
        return

    apply_operations(operations)
    append_rename_log(project, operations, decision, len(group) > 1)
    print(f"已自动重命名：{len(operations)} 个文件")
    if not args.skip_analysis:
        run_analysis(project)


if __name__ == "__main__":
    main()

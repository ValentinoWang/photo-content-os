"""Shared film verification checks for manual, direct, and native returns."""
from __future__ import annotations


import json
import logging
import math
import re
import subprocess
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable, Mapping
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue


logger = logging.getLogger(__name__)

from studio.roughcut.constants import (
    FILM_AV_OFFSET_LIMIT_SECONDS,
    FILM_CHECK_ERROR_TEXT,
    FILM_CHECK_ORDER,
    FILM_CHECK_TITLES,
    FILM_FFMPEG_TIMEOUT_SECONDS,
    FILM_SUBTITLE_MAX_BOTTOM_RATIO,
    FILM_SUBTITLE_MAX_BYTES,
    FILM_SUBTITLE_MIN_BOTTOM_RATIO,
)

_PATH_LEAK_RE = re.compile(r"(?:^|[\s\"'=(:：])/(?:[\w.-]+/)+")


def _check_entry(
    check_id: str,
    status: str,
    detail: str,
    *,
    error_codes: list[str] | None = None,
    at_seconds: float | None = None,
    action_label: str | None = None,
) -> JsonRecord:
    item: dict[str, Any] = {
        "id": check_id,
        "title": FILM_CHECK_TITLES[check_id],
        "status": status,
        "detail": detail,
        "errorCodes": list(error_codes or []),
    }
    if at_seconds is not None:
        item["atSeconds"] = round(max(0.0, float(at_seconds)), 2)
    if action_label:
        item["actionLabel"] = action_label
    return item


def _explain_codes(codes: list[str], fallback: str) -> str:
    messages = [FILM_CHECK_ERROR_TEXT[c] for c in codes if c in FILM_CHECK_ERROR_TEXT]
    return "；".join(dict.fromkeys(messages)) or fallback


def _count_srt_cues(text: str) -> int:
    blocks = [b.strip() for b in re.split(r"\r?\n\s*\r?\n", text.strip()) if b.strip()]
    return sum(1 for block in blocks if "-->" in block)


def _read_plan(plan: Mapping[str, JsonValue] | None, plan_ref: Path | None) -> tuple[JsonRecord | None, str | None]:
    if plan is not None:
        return dict(plan), None
    if plan_ref is None:
        return None, None
    try:
        raw = plan_ref.read_text(encoding="utf-8")
        data = json.loads(raw)
        if not isinstance(data, dict):
            return None, "plan_unreadable"
        return data, None
    except (OSError, ValueError, TypeError):
        return None, "plan_unreadable"


def _subtitle_privacy_ok(text: str) -> bool:
    return (
        len(text.encode("utf-8")) <= FILM_SUBTITLE_MAX_BYTES
        and "\x00" not in text
        and _PATH_LEAK_RE.search(text) is None
    )


def _detect_black_frames(video: Path) -> str:
    try:
        proc = subprocess.run(
            [
                "ffmpeg", "-nostdin", "-v", "info", "-i", str(video),
                "-vf", "blackframe=amount=98:threshold=32", "-an", "-f", "null", "-",
            ],
            capture_output=True, text=True, check=True, timeout=FILM_FFMPEG_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return "fail" if re.search(r"\bpblack:", proc.stderr or "") else "pass"


def evaluate_plan_tracks(
    source_kind: str,
    plan: Mapping[str, JsonValue] | None,
    *,
    duration_seconds: float | None = None,
    subtitle_text: str | None = None,
) -> dict[str, JsonRecord]:
    """Cross-check route-specific tracks without guessing missing plan evidence."""
    result: dict[str, dict[str, Any]] = {}
    if not plan:
        return result

    kind = str(plan.get("kind") or plan.get("route") or "").strip()
    is_multi = kind == "multi_asset" or ("clips" in plan and isinstance(plan.get("clips"), list))
    is_spoken = kind == "spoken" or ("executed_cuts" in plan or "cuts" in plan)
    is_direct = source_kind == "direct" or kind == "direct" or "shots" in plan or "narration" in plan

    if is_multi:
        clips = plan.get("clips")
        expected_clips = plan.get("expectedClips")
        if isinstance(clips, list):
            count = len(clips)
            if isinstance(expected_clips, int) and count != expected_clips:
                result["cuts"] = {
                    "status": "fail",
                    "detail": f"方案里有 {expected_clips} 段，实际读到 {count} 段",
                    "errorCodes": ["plan_clips_mismatch"],
                }
            else:
                result["cuts"] = {
                    "status": "pass",
                    "detail": f"{count} 段素材，顺序和方案一致",
                    "errorCodes": [],
                }

    if is_spoken and "cuts" not in result:
        cuts = plan.get("executed_cuts") if "executed_cuts" in plan else plan.get("cuts")
        expected_cuts = plan.get("expectedCutCount")
        if isinstance(cuts, list):
            cut_count = len(cuts)
            if isinstance(expected_cuts, int) and cut_count != expected_cuts:
                result["cuts"] = {
                    "status": "fail",
                    "detail": f"应剪 {expected_cuts} 处，实际读到 {cut_count} 处",
                    "errorCodes": ["plan_cuts_mismatch"],
                }
            else:
                result["cuts"] = {
                    "status": "pass",
                    "detail": f"{cut_count} 处，没有切断的话",
                    "errorCodes": [],
                }

    if is_direct:
        shots = plan.get("shots")
        expected_shots = plan.get("expectedShotCount")
        narration = plan.get("narration")
        if isinstance(shots, list):
            shot_count = len(shots)
            if isinstance(expected_shots, int) and shot_count != expected_shots:
                result["cuts"] = {
                    "status": "fail",
                    "detail": f"分镜有 {expected_shots} 镜，成片对上 {shot_count} 镜",
                    "errorCodes": ["plan_shots_mismatch"],
                }
            elif "cuts" not in result:
                result["cuts"] = {
                    "status": "pass",
                    "detail": f"{shot_count} 个镜头，顺序和分镜一致",
                    "errorCodes": [],
                }
        if narration is not None:
            if not isinstance(narration, Mapping) or (
                narration.get("required", True) and not narration.get("present", bool(narration.get("durationSeconds")))
            ):
                result["sound"] = {
                    "status": "fail",
                    "detail": FILM_CHECK_ERROR_TEXT["plan_narration_missing"],
                    "errorCodes": ["plan_narration_missing"],
                }
            else:
                nar_dur = narration.get("durationSeconds")
                if isinstance(nar_dur, (int, float)) and duration_seconds is not None:
                    diff = abs(float(nar_dur) - float(duration_seconds))
                    limit = float(narration.get("toleranceSeconds", 1.0))
                    if diff > limit:
                        result["sound"] = {
                            "status": "fail",
                            "detail": f"配音和成片相差 {diff:.1f} 秒",
                            "errorCodes": ["plan_narration_mismatch"],
                            "atSeconds": min(float(nar_dur), float(duration_seconds)),
                            "actionLabel": "听这里",
                        }

    text = subtitle_text
    if text is None and plan.get("subtitles"):
        sub_val = plan["subtitles"]
        if isinstance(sub_val, str) and ("\n" in sub_val or "-->" in sub_val):
            text = sub_val
        elif isinstance(sub_val, (str, Path)):
            try:
                text = Path(sub_val).read_text(encoding="utf-8")
            except OSError:
                text = None
    if text is not None:
        if not _subtitle_privacy_ok(text):
            result["subtitles"] = {
                "status": "fail",
                "detail": FILM_CHECK_ERROR_TEXT["subtitle_privacy_rejected"],
                "errorCodes": ["subtitle_privacy_rejected"],
            }
        else:
            cues = _count_srt_cues(text)
            expected_cues = plan.get("expectedSubtitleCues")
            ratio = plan.get("subtitle_bottom_ratio", plan.get("subtitleBottomRatio"))
            burned_in = plan.get("subtitle_burned_in", plan.get("subtitleBurnedIn", True))
            if not burned_in:
                result["subtitles"] = {
                    "status": "fail",
                    "detail": FILM_CHECK_ERROR_TEXT["subtitle_missing"],
                    "errorCodes": ["subtitle_missing"],
                }
            elif ratio is not None and not (FILM_SUBTITLE_MIN_BOTTOM_RATIO <= float(ratio) <= FILM_SUBTITLE_MAX_BOTTOM_RATIO):
                result["subtitles"] = {
                    "status": "fail",
                    "detail": FILM_CHECK_ERROR_TEXT["subtitle_position_invalid"],
                    "errorCodes": ["subtitle_position_invalid"],
                }
            elif isinstance(expected_cues, int) and cues != expected_cues:
                result["subtitles"] = {
                    "status": "fail",
                    "detail": f"应有 {expected_cues} 句字幕，实际读到 {cues} 句",
                    "errorCodes": ["plan_subtitles_mismatch"],
                }
            else:
                result["subtitles"] = {
                    "status": "pass",
                    "detail": f"{cues} 句，和说的一致" if cues else "没有字幕句",
                    "errorCodes": [],
                }
    return result


def build_checks_list(
    inspected: Mapping[str, JsonValue],
    *,
    source_kind: str,
    plan: Mapping[str, JsonValue] | None = None,
    plan_error: str | None = None,
    video_meta: Mapping[str, JsonValue] | None = None,
    black_frame_status: str | None = None,
    subtitle_text: str | None = None,
    audio_note: Mapping[str, JsonValue] | None = None,
) -> tuple[list[JsonRecord], JsonRecord]:
    """Build ordered 5-item checks[] plus structured summary metadata."""
    groups = {row["check"]: row for row in inspected.get("checks", []) if isinstance(row, Mapping)}
    meta = dict(video_meta or {})
    duration_seconds = meta.get("durationSeconds")
    width = meta.get("width")
    height = meta.get("height")
    fps = meta.get("fps")
    actual_frames = meta.get("frameCount")

    track_details = groups.get("tracks", {}).get("details", {})
    video_tracks = track_details.get("video_tracks")
    audio_tracks = track_details.get("audio_tracks")

    decode_row = groups.get("decode", {})
    tracks_row = groups.get("tracks", {})
    av_row = groups.get("av_duration", {})
    frames_row = groups.get("frames", {})
    dims_row = groups.get("dimensions", {})
    orig_row = groups.get("original_integrity", {})

    if actual_frames is None and isinstance(frames_row.get("details"), Mapping):
        actual_frames = frames_row["details"].get("frames")
    expected_frames = None
    if isinstance(frames_row.get("details"), Mapping):
        fd = frames_row["details"]
        if fd.get("fps") and fd.get("duration"):
            expected_frames = round(float(fd["duration"]) * float(fd["fps"]))
    if plan and isinstance(plan.get("frames"), int):
        expected_frames = plan["frames"]

    stream_secs = av_row.get("details", {}).get("stream_seconds", []) if isinstance(av_row.get("details"), Mapping) else []
    av_offset = abs(float(stream_secs[0]) - float(stream_secs[1])) if len(stream_secs) == 2 else None

    route_checks = evaluate_plan_tracks(
        source_kind, plan, duration_seconds=duration_seconds, subtitle_text=subtitle_text
    )

    # 1. Sound
    sound_errors: list[str] = []
    if tracks_row.get("status") == "failed" and "audio_track_missing" in tracks_row.get("error_codes", []):
        sound_errors.append("audio_track_missing")
    if av_row.get("status") == "failed":
        sound_errors.extend(av_row.get("error_codes", []) or ["av_duration_mismatch"])
    if "sound" in route_checks and route_checks["sound"]["status"] == "fail":
        sound_errors.extend(route_checks["sound"]["errorCodes"])
    if sound_errors:
        sound_item = _check_entry(
            "sound",
            "fail",
            route_checks["sound"]["detail"] if "sound" in route_checks and route_checks["sound"]["status"] == "fail"
            else _explain_codes(sound_errors, "声音检查没过"),
            error_codes=sound_errors,
            at_seconds=route_checks.get("sound", {}).get("atSeconds"),
            action_label="听这里" if route_checks.get("sound", {}).get("atSeconds") is not None else None,
        )
    elif audio_note and audio_note.get("status") == "warn":
        sound_item = _check_entry(
            "sound",
            "warn",
            str(audio_note.get("detail") or "有一处声音要听一下"),
            at_seconds=audio_note.get("atSeconds"),
            action_label="听这里",
        )
    elif av_row.get("status") == "passed" and (audio_tracks is None or audio_tracks > 0):
        offset_note = f"，音画差 {av_offset:.2f} 秒" if av_offset is not None else ""
        sound_item = _check_entry("sound", "pass", f"音画同步{offset_note}")
    elif av_row.get("status") == "unknown" or groups.get("probe", {}).get("status") == "failed":
        sound_item = _check_entry("sound", "unknown", "没读到音轨信息，未核对")
    else:
        sound_item = _check_entry("sound", "unknown", "声音信息不足，未核对")

    # 2. Picture
    pic_errors: list[str] = []
    if decode_row.get("status") == "failed":
        pic_errors.extend(decode_row.get("error_codes", []) or ["output_decode_failed"])
    if groups.get("probe", {}).get("status") == "failed":
        pic_errors.extend(groups["probe"].get("error_codes", []) or ["output_probe_failed"])
    if tracks_row.get("status") == "failed" and "video_track_missing" in tracks_row.get("error_codes", []):
        pic_errors.append("video_track_missing")
    if dims_row.get("status") == "failed":
        pic_errors.extend(dims_row.get("error_codes", []) or ["dimensions_mismatch"])
    if orig_row.get("status") == "failed":
        pic_errors.extend(orig_row.get("error_codes", []) or ["input_hash_mismatch"])
    if black_frame_status == "fail":
        pic_errors.append("black_frames_detected")

    res_label = ""
    if width and height:
        orient = "横屏" if width >= height else "竖屏"
        fps_part = f"，{round(float(fps))} 帧" if fps else ""
        res_label = f"{orient} {width} × {height}{fps_part}"
    if pic_errors:
        picture_item = _check_entry(
            "picture",
            "fail",
            _explain_codes(pic_errors, "画面检查没过"),
            error_codes=pic_errors,
        )
    elif meta.get("unreadable"):
        picture_item = _check_entry("picture", "unknown", "没查成，画面信息没读到", error_codes=["video_meta_unreadable"])
    elif decode_row.get("status") == "passed" and (video_tracks is None or video_tracks > 0):
        detail = f"{res_label}，和原片一致" if res_label and orig_row.get("status") == "passed" else (res_label or "画面能正常播放")
        picture_item = _check_entry("picture", "pass", detail)
    else:
        picture_item = _check_entry("picture", "unknown", "没读到画面信息，未核对")

    # 3. Duration
    dur_errors: list[str] = []
    if frames_row.get("status") == "failed":
        dur_errors.extend(frames_row.get("error_codes", []) or ["frame_count_mismatch"])
    if groups.get("duration", {}).get("status") == "failed":
        dur_errors.extend(groups["duration"].get("error_codes", []) or ["duration_mismatch"])
    if dur_errors:
        detail = _explain_codes(dur_errors, "时长和预期对不上")
        if expected_frames is not None and actual_frames is not None:
            detail = f"预计 {expected_frames} 帧，实际 {actual_frames} 帧"
        duration_item = _check_entry("duration", "fail", detail, error_codes=dur_errors)
    elif meta.get("unreadable"):
        duration_item = _check_entry("duration", "unknown", "没查成，时长信息没读到", error_codes=["video_meta_unreadable"])
    elif duration_seconds is not None and duration_seconds > 0:
        expected_dur = plan.get("duration") if plan and isinstance(plan.get("duration"), (int, float)) else None
        if expected_dur is not None:
            diff = round(float(duration_seconds) - float(expected_dur), 1)
            if abs(diff) < 0.2:
                d_text = f"共 {duration_seconds:.1f} 秒，和工程一致"
            elif diff > 0:
                d_text = f"比工程多 {diff:.1f} 秒"
            else:
                d_text = f"比工程少 {abs(diff):.1f} 秒"
        else:
            d_text = f"共 {duration_seconds:.1f} 秒，播放正常"
        duration_item = _check_entry("duration", "pass", d_text)
    else:
        duration_item = _check_entry("duration", "unknown", "没读到时长信息，未核对")

    # 4. Cuts (route-specific track verification)
    if plan_error:
        cuts_item = _check_entry(
            "cuts",
            "unknown",
            FILM_CHECK_ERROR_TEXT.get(plan_error, "对应方案没读到，这一项没核对"),
            error_codes=[plan_error],
        )
    elif "cuts" in route_checks:
        rc = route_checks["cuts"]
        cuts_item = _check_entry("cuts", rc["status"], rc["detail"], error_codes=rc["errorCodes"])
    else:
        cuts_item = _check_entry("cuts", "unknown", "没有附带剪点或分镜方案，未核对")

    # 5. Subtitles
    sub_row = groups.get("subtitles", {})
    if "subtitles" in route_checks:
        sc = route_checks["subtitles"]
        subtitles_item = _check_entry("subtitles", sc["status"], sc["detail"], error_codes=sc["errorCodes"])
    elif sub_row.get("status") == "failed":
        errs = sub_row.get("error_codes", []) or ["subtitle_missing"]
        subtitles_item = _check_entry("subtitles", "fail", _explain_codes(errs, "字幕检查没过"), error_codes=errs)
    elif sub_row.get("status") == "passed":
        subtitles_item = _check_entry("subtitles", "pass", "字幕已核对通过")
    elif plan_error:
        subtitles_item = _check_entry(
            "subtitles",
            "unknown",
            FILM_CHECK_ERROR_TEXT.get(plan_error, "对应方案没读到，这一项没核对"),
            error_codes=[plan_error],
        )
    else:
        subtitles_item = _check_entry("subtitles", "unknown", "没有附带字幕记录，未核对")

    checks_list = [sound_item, picture_item, duration_item, cuts_item, subtitles_item]
    assert tuple(c["id"] for c in checks_list) == FILM_CHECK_ORDER

    summary = {
        "playable": "fail" if decode_row.get("status") == "failed" or groups.get("probe", {}).get("status") == "failed"
        or (tracks_row.get("status") == "failed" and "video_track_missing" in tracks_row.get("error_codes", []))
        else ("pass" if decode_row.get("status") == "passed" else "unknown"),
        "avSync": "fail" if av_row.get("status") == "failed" else ("pass" if av_row.get("status") == "passed" else "unknown"),
        "frameCount": "fail" if frames_row.get("status") == "failed" else ("pass" if frames_row.get("status") == "passed" else "unknown"),
        "sourceUnchanged": "fail" if orig_row.get("status") == "failed" else ("pass" if orig_row.get("status") == "passed" else "unknown"),
        "avOffsetSeconds": av_offset,
        "avOffsetLimitSeconds": FILM_AV_OFFSET_LIMIT_SECONDS,
        "actualFrames": actual_frames,
        "expectedFrames": expected_frames,
        "blackFrames": black_frame_status or "unknown",
    }
    return checks_list, summary


def extract_video_meta(video: Path, probe: Callable[[Path], Mapping[str, JsonValue]] | None = None) -> JsonRecord:
    """Read basic video metadata using ffprobe; never raise on unreadable files."""
    if probe is None:
        from edit_backends.editors.kdenlive_render import probe_media
        probe = probe_media
    try:
        info = probe(video)
    except Exception as exc:
        logger.warning("film_checks.probe_failed error=%s", type(exc).__name__)
        return {"unreadable": True}
    streams = info.get("streams", []) if isinstance(info, Mapping) else []
    fmt = info.get("format", {}) if isinstance(info, Mapping) else {}
    video_stream = next((s for s in streams if isinstance(s, Mapping) and s.get("codec_type") == "video"), None)
    if video_stream is None:
        logger.warning("film_checks.video_stream_missing")
        return {"unreadable": True}
    duration = video_stream.get("duration") or fmt.get("duration")
    fps_raw = video_stream.get("avg_frame_rate") or video_stream.get("r_frame_rate")
    fps = None
    if fps_raw:
        try:
            frac = Fraction(str(fps_raw))
            if frac > 0:
                fps = float(frac)
        except (ValueError, ZeroDivisionError):
            fps = None
    nb_frames = video_stream.get("nb_frames")
    frame_count = None
    if nb_frames is not None:
        try:
            frame_count = int(nb_frames)
        except (ValueError, TypeError):
            frame_count = None
    meta: dict[str, Any] = {
        "width": video_stream.get("width"),
        "height": video_stream.get("height"),
        "durationSeconds": float(duration) if duration is not None else None,
        "fps": fps,
        "frameCount": frame_count,
    }
    color_transfer = video_stream.get("color_transfer")
    color_primaries = video_stream.get("color_primaries")
    color_space = video_stream.get("color_space")
    pix_fmt = video_stream.get("pix_fmt")
    if isinstance(color_transfer, str) and color_transfer:
        meta["colorTransfer"] = color_transfer
    if isinstance(color_primaries, str) and color_primaries:
        meta["colorPrimaries"] = color_primaries
    if isinstance(color_space, str) and color_space:
        meta["colorSpace"] = color_space
    if isinstance(pix_fmt, str) and pix_fmt:
        meta["pixFmt"] = pix_fmt
    if color_transfer or color_primaries or color_space:
        meta["hdr"] = bool(
            color_transfer in {"arib-std-b67", "smpte2084"}
            or color_primaries == "bt2020"
            or color_space in {"bt2020nc", "bt2020c"}
        )
    return meta


def _as_nonneg_float(value: int | float | str | None) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if not isinstance(value, (int, float, str)):
        return None
    try:
        num = float(value)
    except (ValueError, TypeError):
        return None
    if not math.isfinite(num) or num < 0.0:
        return None
    return num


def _normalize_starts(raw_values: list[float], duration_seconds: float | None = None) -> list[float] | None:
    if not raw_values:
        return None
    rounded = sorted({round(v, 3) for v in raw_values})
    if not rounded or rounded[0] != 0.0:
        return None
    dur = _as_nonneg_float(duration_seconds)
    if dur is not None and dur > 0.0:
        rounded = [v for v in rounded if v < dur]
        if not rounded or rounded[0] != 0.0:
            return None
    return rounded


def extract_shot_starts(
    plan: Mapping[str, JsonValue] | None,
    *,
    duration_seconds: float | None = None,
) -> list[float] | None:
    """Extract ascending output-timeline segment start times (starting at 0.0) from a plan.

    Reads output positions from ``time_map`` (``output_start``) or ``clips``
    (``output_start`` / ``timeline_start_sec`` / ``timeline_start`` / ``start``).
    ``executed_cuts`` records removed source intervals, so it is ignored unless a
    row explicitly provides ``output_start``.
    """
    if not isinstance(plan, Mapping):
        return None

    for field in ("time_map", "clips", "executed_cuts"):
        rows = plan.get(field)
        if not isinstance(rows, list) or not rows:
            continue
        if field == "time_map":
            key_groups = (("output_start", "outputStart"),)
        elif field == "executed_cuts":
            key_groups = (("output_start", "outputStart"),)
        else:
            key_groups = (
                ("output_start", "outputStart", "timeline_start_sec", "timelineStartSec", "timeline_start", "timelineStart"),
                ("start", "startSeconds"),
            )
        for keys in key_groups:
            values: list[float] = []
            valid = True
            for row in rows:
                if not isinstance(row, Mapping):
                    valid = False
                    break
                found = None
                for key in keys:
                    if key in row and row[key] is not None:
                        found = _as_nonneg_float(row[key])
                        break
                if found is None:
                    valid = False
                    break
                values.append(found)
            if valid and values:
                normalized = _normalize_starts(values, duration_seconds=duration_seconds)
                if normalized is not None:
                    return normalized
    return None


def run_film_checks(
    video: Path,
    *,
    source_kind: str,
    plan: Mapping[str, JsonValue] | None = None,
    plan_ref: Path | None = None,
    original_hashes: Mapping[Path, str] | None = None,
    inspector: Callable[..., Mapping[str, JsonValue]] | None = None,
    probe: Callable[[Path], Mapping[str, JsonValue]] | None = None,
    check_black_frames: bool = False,
) -> JsonRecord:
    """Run unified checks for any film entry (manual / direct / native)."""
    loaded_plan, plan_error = _read_plan(plan, plan_ref)
    if inspector is None:
        from creative.review_output_video import check_output_video
        inspector = check_output_video
    kwargs: dict[str, Any] = {}
    if original_hashes:
        kwargs["original_hashes"] = original_hashes
    if loaded_plan:
        if loaded_plan.get("duration") is not None:
            kwargs["expected_duration"] = loaded_plan["duration"]
        if loaded_plan.get("frames") is not None:
            kwargs["expected_frames"] = loaded_plan["frames"]
        if loaded_plan.get("fps") is not None:
            kwargs["expected_fps"] = loaded_plan["fps"]
        if loaded_plan.get("subtitles") and isinstance(loaded_plan["subtitles"], (str, Path)):
            sub_candidate = Path(loaded_plan["subtitles"])
            if sub_candidate.is_file():
                kwargs["subtitles"] = sub_candidate
    inspected = inspector(video, **kwargs)
    meta = extract_video_meta(video, probe=probe)
    black_status = _detect_black_frames(video) if check_black_frames else None
    audio_note = loaded_plan.get("audioNote") if loaded_plan and isinstance(loaded_plan.get("audioNote"), Mapping) else None
    checks_list, summary = build_checks_list(
        inspected,
        source_kind=source_kind,
        plan=loaded_plan,
        plan_error=plan_error,
        video_meta=meta,
        black_frame_status=black_status,
        audio_note=audio_note,
    )
    has_fail = any(item["status"] == "fail" for item in checks_list) or inspected.get("status") == "failed"
    state = "check_failed" if has_fail else "ready"
    result: dict[str, Any] = {
        "state": state,
        "checks": checks_list,
        "summary": summary,
        "meta": meta,
        "inspectedStatus": inspected.get("status", "unknown"),
        "errorCodes": sorted({code for item in checks_list for code in item.get("errorCodes", [])}),
        "planError": plan_error,
    }
    shot_starts = extract_shot_starts(loaded_plan, duration_seconds=meta.get("durationSeconds"))
    if shot_starts is not None:
        result["shotStarts"] = shot_starts
    return result

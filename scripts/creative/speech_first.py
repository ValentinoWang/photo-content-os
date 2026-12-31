"""Build the first spoken cut: EDL, Concat project, SDR preview, mono sound, bars, and listen list."""
from __future__ import annotations

from fractions import Fraction
import hashlib
import json
import math
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
from typing import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.creative.schemas import TranscriptDocument
    from scripts.json_types import JsonRecord
    from typing import TypedDict

    from scripts.creative.speech_job import Take
    from scripts.creative.spoken_batch_roughcut import TakeEntry, TimedClip, BatchMetadata


    class Bar(TypedDict):
        h: float
        cut: bool


    class FirstCut(TypedDict):
        projectDir: str
        edlPath: str
        previewPath: str
        soundPath: str
        seconds: float
        sourceSeconds: float
        removed: dict[str, int]
        handledCount: int
        bars: list[Bar]
        listen: list[JsonRecord]
        cuts: list[JsonRecord]
        effectiveDecisions: dict[str, str]
        retakeBindings: dict[str, JsonRecord]
        checks: JsonRecord


_SCRIPTS = str(Path(__file__).resolve().parents[1])
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

from atomic_write import write_json_atomic
from creative import spoken_batch_roughcut as batch
from creative import spoken_edit as spoken
from creative.review_output_video import check_spoken_output
from edit_backends.editors import concat_adapter
import media as _media
from edit_backends.editors.kdenlive_render import probe_media
from runtime_paths import local_media_root
from video_tools.video_candidate import waveform_peaks
from video_tools.video_subtitles import _caption_encoding, _requires_hdr

DEFAULT_PAUSES = {"thresholdDb": -35, "minSeconds": 0.4, "keepSeconds": 0.12}
_BAR_COUNT = 170
_FAST_CHARS_PER_SEC = 7.5
_FIRST_MANIFEST = "first.json"
_PREVIEW_NAME = "first.mp4"
_SOUND_NAME = "sound.m4a"
_STALE_ARTIFACTS = (
    "concat-project",
    "spoken-edl.json",
    "render-result.json",
    "concat-mcp.jsonl",
    "annotations.json",
)


def _check_stop(should_stop: Callable[[], bool] | None) -> None:
    if should_stop is not None and should_stop():
        raise batch.BatchError("stopped")


def _notify_step(on_step: Callable[[str], None] | None, step: str) -> None:
    if on_step is not None:
        on_step(step)


def _cleanup_output_dir(output_dir: Path) -> None:
    """Remove any incomplete or previous build artifacts so retries start clean."""
    output_dir.mkdir(parents=True, exist_ok=True)
    for name in (*_STALE_ARTIFACTS, _FIRST_MANIFEST):
        target = output_dir / name
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target)
        elif target.exists() or target.is_symlink():
            target.unlink()


def _parse_takes(takes: list[Take], media_root: Path) -> tuple[list[Path], list[tuple[float, float] | None], list[str], list[str]]:
    if not isinstance(takes, list) or not takes:
        raise batch.BatchError("spoken_sources_invalid")
    paths: list[Path] = []
    ranges: list[tuple[float, float] | None] = []
    hashes: list[str] = []
    keys: list[str] = []
    for item in takes:
        if not isinstance(item, dict) or not item.get("path"):
            raise batch.BatchError("spoken_sources_invalid")
        resolved = (media_root / Path(item["path"]).expanduser()).resolve(strict=True)
        if not resolved.is_file():
            raise batch.BatchError("spoken_sources_invalid")
        start_ms = item.get("startMs")
        end_ms = item.get("endMs")
        if start_ms is not None and (isinstance(start_ms, bool) or not isinstance(start_ms, (int, float)) or start_ms < 0):
            raise batch.BatchError("take_range_invalid")
        if end_ms is not None and (isinstance(end_ms, bool) or not isinstance(end_ms, (int, float)) or end_ms <= 0):
            raise batch.BatchError("take_range_invalid")
        if start_ms is None and end_ms is None:
            span: tuple[float, float] | None = None
        else:
            s_val = 0.0 if start_ms is None else float(start_ms) / 1000.0
            e_val = float(end_ms) / 1000.0 if end_ms is not None else float(item.get("seconds") or 0.0)
            if e_val <= s_val:
                raise batch.BatchError("take_range_invalid")
            span = (s_val, e_val)
        digest = item.get("sha256")
        if not isinstance(digest, str) or len(digest) != 64:
            digest = spoken.source_sha256(resolved)
        tkey = batch.compute_take_key(digest, None if start_ms is None else int(round(start_ms)),
                                      None if end_ms is None else int(round(end_ms)))
        paths.append(resolved)
        ranges.append(span)
        hashes.append(digest)
        keys.append(tkey)
    return paths, ranges, hashes, keys


def _preview_dimensions(width: int, height: int, short_edge: int = 480) -> tuple[int, int]:
    if width <= height:
        out_w = short_edge
        out_h = max(2, int(round(height * short_edge / width / 2)) * 2)
    else:
        out_h = short_edge
        out_w = max(2, int(round(width * short_edge / height / 2)) * 2)
    return out_w, out_h


def _temp_media_path(target: Path) -> Path:
    return target.with_name(f".{target.stem}.{secrets.token_hex(8)}.tmp{target.suffix}")


def _render_preview(
    clips: list[TimedClip],
    output: Path,
    *,
    fps_rate: Fraction,
    should_stop: Callable[[], bool] | None = None,
    timeout: float | None = None,
) -> tuple[int, int]:
    """Concat retained clips into a 480-short-edge H.264 SDR BT.709 preview with audio."""
    _check_stop(should_stop)
    output.parent.mkdir(parents=True, exist_ok=True)
    tmp = _temp_media_path(output)
    unique_paths: list[str] = []
    path_to_idx: dict[str, int] = {}
    uses_per_idx: dict[int, list[int]] = {}
    streams_by_idx: dict[int, dict] = {}
    audio_channels = 1

    for clip_pos, clip in enumerate(clips):
        _check_stop(should_stop)
        src = clip["source_file"]
        if src not in path_to_idx:
            idx = len(unique_paths)
            unique_paths.append(src)
            path_to_idx[src] = idx
            uses_per_idx[idx] = []
            info = probe_media(Path(src))
            v_stream = next((s for s in info["streams"] if s.get("codec_type") == "video"), None)
            a_stream = next((s for s in info["streams"] if s.get("codec_type") == "audio"), None)
            if v_stream is None or a_stream is None:
                raise batch.BatchError("spoken_audio_video_required")
            streams_by_idx[idx] = v_stream
            if int(a_stream.get("channels") or 1) >= 2:
                audio_channels = 2
        uses_per_idx[path_to_idx[src]].append(clip_pos)

    first_w, first_h = concat_adapter._display_dimensions(streams_by_idx[0])
    out_w, out_h = _preview_dimensions(first_w, first_h, 480)
    fps_str = f"{fps_rate.numerator}/{fps_rate.denominator}" if fps_rate.denominator != 1 else str(fps_rate.numerator)
    layout = "stereo" if audio_channels >= 2 else "mono"
    scale = f"scale={out_w}:{out_h}:force_original_aspect_ratio=decrease,pad={out_w}:{out_h}:(ow-iw)/2:(oh-ih)/2,setsar=1"
    sdr_tags = "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709"

    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y"]
    for src in unique_paths:
        cmd.extend(["-i", src])

    # Normalize every unique input video stream to the uniform output frame grid
    # BEFORE splitting/trimming so mixed-fps and VFR sources cut at the exact
    # same timestamps as the audio track.
    filters: list[str] = []
    v_labels: dict[int, str] = {}
    a_labels: dict[int, str] = {}
    for idx, positions in uses_per_idx.items():
        norm_v = f"vnorm{idx}"
        # Use round=up (ceil timestamp to next grid tick) so each output tick
        # shows the last frame whose presentation time is <= that tick.
        filters.append(f"[{idx}:v]fps=fps={fps_str}:start_time=0:round=up[{norm_v}]")
        if len(positions) == 1:
            pos = positions[0]
            v_labels[pos] = norm_v
            a_labels[pos] = f"{idx}:a"
        else:
            v_outs = "".join(f"[vs{idx}_{k}]" for k in range(len(positions)))
            a_outs = "".join(f"[as{idx}_{k}]" for k in range(len(positions)))
            filters.append(f"[{norm_v}]split={len(positions)}{v_outs}")
            filters.append(f"[{idx}:a]asplit={len(positions)}{a_outs}")
            for k, pos in enumerate(positions):
                v_labels[pos] = f"vs{idx}_{k}"
                a_labels[pos] = f"as{idx}_{k}"

    concat_inputs: list[str] = []
    cum_frames = 0
    cum_samples = 0
    for pos, clip in enumerate(clips):
        start_frame = clip.get("_start_frame")
        end_frame = clip.get("_end_frame")
        if start_frame is None or end_frame is None:
            start_frame = round(clip["source_start_sec"] * fps_rate)
            end_frame = max(start_frame + 1, round(clip["source_end_sec"] * fps_rate))
        seg_frames = end_frame - start_frame
        src_start_sample = round(start_frame * 48000 / fps_rate)
        target_end_sample = round((cum_frames + seg_frames) * 48000 / fps_rate)
        seg_samples = target_end_sample - cum_samples
        src_end_sample = src_start_sample + seg_samples
        cum_frames += seg_frames
        cum_samples = target_end_sample

        # Video is already resampled onto the uniform output frame grid, so
        # trim by output frame indices and cut audio by the identical sample span.
        v_stream = streams_by_idx[path_to_idx[clip["source_file"]]]
        v_chain = [
            f"trim=start_frame={start_frame}:end_frame={end_frame}",
            "setpts=PTS-STARTPTS",
            "tpad=stop_mode=clone:stop_duration=0.2",
            f"trim=end_frame={seg_frames}",
        ]
        if _requires_hdr(v_stream):
            hdr_filters, _, _ = _caption_encoding(v_stream, sdr=True)
            v_chain.extend(hdr_filters)
            v_chain.extend([scale, "format=yuv420p", sdr_tags])
        else:
            v_chain.extend([scale, "format=yuv420p", sdr_tags])
        filters.append(f"[{v_labels[pos]}]{','.join(v_chain)}[v{pos}]")
        filters.append(
            f"[{a_labels[pos]}]aresample=48000:first_pts=0,"
            f"aformat=sample_rates=48000:channel_layouts={layout},"
            f"atrim=start_sample={src_start_sample}:end_sample={src_end_sample},"
            f"asetpts=PTS-STARTPTS,"
            f"apad,atrim=end_sample={seg_samples}[a{pos}]"
        )
        concat_inputs.append(f"[v{pos}][a{pos}]")

    filters.append(f"{''.join(concat_inputs)}concat=n={len(clips)}:v=1:a=1[vout][aout]")
    cmd.extend([
        "-filter_complex", ";".join(filters),
        "-map", "[vout]", "-map", "[aout]",
        "-fps_mode", "cfr", "-r", fps_str,
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
        "-pix_fmt", "yuv420p",
        "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
        "-x264-params", "colorprim=bt709:transfer=bt709:colormatrix=bt709",
        "-c:a", "aac", "-ar", "48000", "-b:a", "128k",
        "-movflags", "+faststart",
        str(tmp),
    ])
    total_sec = sum(max(0.0, float(c["source_end_sec"]) - float(c["source_start_sec"])) for c in clips)
    eff_timeout = float(timeout) if timeout is not None else max(600.0, total_sec * 4.0)
    try:
        _check_stop(should_stop)
        _media.run_until_stopped(cmd, timeout=eff_timeout, should_stop=should_stop)
        _check_stop(should_stop)
        os.replace(tmp, output)
    except _media.ProcessStoppedError as exc:
        tmp.unlink(missing_ok=True)
        raise batch.BatchError("stopped") from exc
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return out_w, out_h


def _render_sound(
    take_entries: list[TakeEntry],
    output: Path,
    *,
    should_stop: Callable[[], bool] | None = None,
    timeout: float | None = None,
) -> None:
    """Concat all ordered take spans into a single mono AAC audio track."""
    _check_stop(should_stop)
    output.parent.mkdir(parents=True, exist_ok=True)
    tmp = _temp_media_path(output)
    unique_paths: list[str] = []
    path_to_idx: dict[str, int] = {}
    uses_per_idx: dict[int, list[int]] = {}

    for pos, entry in enumerate(take_entries):
        src = entry["path"]
        if src not in path_to_idx:
            idx = len(unique_paths)
            unique_paths.append(src)
            path_to_idx[src] = idx
            uses_per_idx[idx] = []
        uses_per_idx[path_to_idx[src]].append(pos)

    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y"]
    for src in unique_paths:
        cmd.extend(["-i", src])

    filters: list[str] = []
    a_labels: dict[int, str] = {}
    for idx, positions in uses_per_idx.items():
        if len(positions) == 1:
            a_labels[positions[0]] = f"{idx}:a"
        else:
            outs = "".join(f"[as{idx}_{k}]" for k in range(len(positions)))
            filters.append(f"[{idx}:a]asplit={len(positions)}{outs}")
            for k, pos in enumerate(positions):
                a_labels[pos] = f"as{idx}_{k}"

    concat_inputs: list[str] = []
    for pos, entry in enumerate(take_entries):
        s_start = entry["range_start"]
        s_end = entry["range_end"]
        filters.append(
            f"[{a_labels[pos]}]atrim=start={s_start:.6f}:end={s_end:.6f},"
            f"asetpts=PTS-STARTPTS,aresample=48000:first_pts=0,"
            f"aformat=sample_rates=48000:channel_layouts=mono[a{pos}]"
        )
        concat_inputs.append(f"[a{pos}]")

    filters.append(f"{''.join(concat_inputs)}concat=n={len(take_entries)}:v=0:a=1[aout]")
    cmd.extend([
        "-filter_complex", ";".join(filters),
        "-map", "[aout]",
        "-c:a", "aac", "-ac", "1", "-ar", "48000", "-b:a", "96k",
        "-movflags", "+faststart",
        str(tmp),
    ])
    total_sec = sum(max(0.0, float(e["range_end"]) - float(e["range_start"])) for e in take_entries)
    eff_timeout = float(timeout) if timeout is not None else max(600.0, total_sec * 4.0)
    try:
        _check_stop(should_stop)
        _media.run_until_stopped(cmd, timeout=eff_timeout, should_stop=should_stop)
        _check_stop(should_stop)
        os.replace(tmp, output)
    except _media.ProcessStoppedError as exc:
        tmp.unlink(missing_ok=True)
        raise batch.BatchError("stopped") from exc
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _build_bars(sound_path: Path, source_seconds: float, kept_spans: list[tuple[float, float]]) -> list[Bar]:
    peaks = waveform_peaks(sound_path, count=_BAR_COUNT)
    if len(peaks) < _BAR_COUNT:
        peaks = [*peaks, *([0.0] * (_BAR_COUNT - len(peaks)))]
    else:
        peaks = peaks[:_BAR_COUNT]

    merged: list[tuple[float, float]] = []
    for left, right in sorted(kept_spans):
        if right <= left:
            continue
        if merged and left <= merged[-1][1] + 1e-6:
            merged[-1] = (merged[-1][0], max(merged[-1][1], right))
        else:
            merged.append((left, right))

    bars: list[dict] = []
    for i, peak in enumerate(peaks):
        bar_start = i * source_seconds / _BAR_COUNT
        bar_end = (i + 1) * source_seconds / _BAR_COUNT
        width = max(bar_end - bar_start, 1e-9)
        kept_len = 0.0
        for left, right in merged:
            overlap = min(bar_end, right) - max(bar_start, left)
            if overlap > 0:
                kept_len += overlap
        h = round(max(0.0, min(1.0, float(peak))), 4)
        bars.append({"h": h, "cut": kept_len < width * 0.5})
    return bars


def _source_to_first_at(take_no: int, src_time: float, clips: list[TimedClip]) -> float:
    same_take = [c for c in clips if c.get("take_no") == take_no]
    for clip in same_take:
        if clip["source_start_sec"] <= src_time <= clip["source_end_sec"]:
            return round(clip["timeline_start_sec"] + (src_time - clip["source_start_sec"]), 3)
        if src_time < clip["source_start_sec"]:
            return round(clip["timeline_start_sec"], 3)
    if same_take:
        return round(same_take[-1]["timeline_end_sec"], 3)
    # No clip from this take survived; find the nearest surviving clip boundary.
    before = [c for c in clips if c.get("take_no", 0) < take_no]
    if before:
        return round(before[-1]["timeline_end_sec"], 3)
    return 0.0


def _source_to_at(take_entry: TakeEntry, src_time: float) -> float:
    clamped = max(take_entry["range_start"], min(take_entry["range_end"], src_time))
    return round(take_entry["source_offset"] + (clamped - take_entry["range_start"]), 3)


def _hash_id(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()[:12]


def _actions_for_item(
    kind: str,
    *,
    can_choose_first: bool = False,
    has_again: bool = False,
    can_extend: bool = False,
) -> list[str]:
    if kind == "pause":
        return ["cut", "keep", "longer"]
    if kind == "filler":
        return ["cut", "keep"]
    if kind == "retake":
        if can_choose_first and has_again:
            return ["first", "cut", "twice"]
        return ["keep", "cut", "twice"] if has_again else ["keep", "cut"]
    if kind == "tail":
        return ["keep", "longer"] if can_extend else ["keep"]
    return []


def _build_cuts_and_listen(
    meta: BatchMetadata,
    report: JsonRecord,
    decisions: dict[str, str] | None,
) -> tuple[list[JsonRecord], list[JsonRecord], int, dict[str, int]]:
    entries_by_no = {e["take_no"]: e for e in meta["takes"]}
    clips = meta["clips"]
    alignment = meta["alignment"]
    applied_decisions = decisions or {}

    cuts: list[dict] = []
    listen_candidates: list[dict] = []
    removed_pauses = 0
    removed_retakes = 0

    for item in meta["cuts"]:
        entry = entries_by_no[item["take_no"]]
        at = _source_to_at(entry, item["raw_start"])
        again = None
        if item["kind"] == "retake" and item.get("repeated_at"):
            rep = item["repeated_at"]
            rep_entry = entries_by_no.get(rep.get("take_no"))
            rep_at = _source_to_at(rep_entry, rep["start"]) if rep_entry else 0.0
            again = {
                "takeNo": rep.get("take_no"),
                "start": round(float(rep["start"]), 3),
                "end": round(float(rep["end"]), 3),
                "at": rep_at,
            }
        chosen = applied_decisions.get(item["id"])
        actions = _actions_for_item(
            item["kind"],
            can_choose_first=bool(item.get("can_choose_first")),
            has_again=again is not None,
        )
        if item["kind"] == "retake":
            if chosen in ("first", "keep"):
                first_at = _source_to_first_at(item["take_no"], item["raw_start"], clips)
            elif item.get("repeated_at"):
                rep = item["repeated_at"]
                rep_take_no = rep.get("take_no", item["take_no"])
                first_at = _source_to_first_at(rep_take_no, float(rep["start"]), clips)
            else:
                anchor = item["cut_start"] if item["state"] == "cut" else item["raw_start"]
                first_at = _source_to_first_at(item["take_no"], anchor, clips)
        else:
            anchor = item["cut_start"] if item["state"] == "cut" else item["raw_start"]
            first_at = _source_to_first_at(item["take_no"], anchor, clips)

        cut_row = {
            "id": item["id"],
            "kind": item["kind"],
            "takeNo": item["take_no"],
            "start": round(float(item["raw_start"]), 3),
            "end": round(float(item["raw_end"]), 3),
            "at": at,
            "firstAt": first_at,
            "text": item["text"],
            "state": item["state"],
            "again": again,
            "actions": actions,
            "chosen": chosen,
        }
        cuts.append(cut_row)
        if item["state"] == "cut":
            if item["kind"] == "pause":
                removed_pauses += 1
            elif item["kind"] == "retake":
                removed_retakes += 1

        if item["kind"] == "filler":
            listen_candidates.append({
                **cut_row,
                "actions": list(actions),
                "why": "像口水词，也可能是你的语气",
            })
        elif item["kind"] == "retake" and (
            item.get("reason") == "script_repeated_sentence"
            or item.get("_stale_first_cleared")
        ):
            listen_candidates.append({
                **cut_row,
                "actions": list(actions),
                "why": "两遍都清楚，默认留后一遍",
            })

    # Inspect QA checks for word_tail_cut, dense_cuts, and short_clip.
    warned_tail_indices: set[int] = set()
    for chk in report.get("checks", []):
        warnings = chk.get("warning_codes") or []
        details = chk.get("details") or {}
        idx = details.get("clip_index")
        if idx is None or not (0 <= idx < len(clips)):
            continue
        clip = clips[idx]
        entry = entries_by_no[clip["take_no"]]
        if chk.get("check") == "word_tail" and "word_tail_cut" in warnings:
            warned_tail_indices.add(idx)
        elif chk.get("check") == "timing" and any(code in warnings for code in ("dense_cuts", "short_clip")):
            has_dense = "dense_cuts" in warnings
            has_short = "short_clip" in warnings
            if has_dense and has_short:
                why = "这里切得太碎，且这一段留得太短"
            elif has_dense:
                why = "这里切得太碎"
            else:
                why = "这一段留得太短"
            s_start = round(float(clip["source_start_sec"]), 3)
            s_end = round(float(clip["source_end_sec"]), 3)
            listen_candidates.append({
                "id": _hash_id(f"{entry['take_key']}:choppy:{s_start:.2f}:{s_end:.2f}"),
                "kind": "choppy",
                "takeNo": clip["take_no"],
                "start": s_start,
                "end": s_end,
                "at": _source_to_at(entry, s_start),
                "firstAt": round(float(clip["timeline_start_sec"]), 3),
                "text": clip.get("caption", ""),
                "state": "kept",
                "again": None,
                "why": why,
                "actions": [],
                "chosen": None,
            })

    # Emit tail listen rows for warned clips and any previously chosen tail so users can revert.
    for idx, clip in enumerate(clips):
        entry = entries_by_no[clip["take_no"]]
        end_s = round(float(clip["source_end_sec"]), 3)
        tail_id = clip.get("_tail_id") or batch.compute_tail_id(entry["take_key"], end_s)
        chosen = applied_decisions.get(tail_id)
        if idx not in warned_tail_indices and chosen is None:
            continue
        can_extend = bool(clip.get("_tail_can_extend", False))
        tail_why = "最后一个字像被切掉了" if can_extend else "后面没有画面可以放长了"
        tail_actions = _actions_for_item("tail", can_extend=can_extend)
        listen_candidates.append({
            "id": tail_id,
            "kind": "tail",
            "takeNo": clip["take_no"],
            "start": end_s,
            "end": end_s,
            "at": _source_to_at(entry, end_s),
            "firstAt": round(float(clip["timeline_end_sec"]), 3),
            "text": clip.get("caption", ""),
            "state": "kept",
            "again": None,
            "why": tail_why,
            "actions": tail_actions,
            "chosen": chosen,
        })

    # Fast speech rate: > 7.5 chars/sec in any retained segment / sentence.
    for entry in meta["takes"]:
        take_no = entry["take_no"]
        for seg in entry["document"]["segments"]:
            s_start = float(seg["start_sec"])
            s_end = float(seg["end_sec"])
            if s_end <= s_start:
                continue
            words = seg.get("words") or []
            if words:
                # Split fast check on sentence-level punctuation or use segment bounds.
                kept_words = [
                    w for w in words
                    if any(
                        c["take_no"] == take_no and c["source_start_sec"] <= w["start"] and w["end"] <= c["source_end_sec"]
                        for c in clips
                    )
                ]
                if not kept_words:
                    continue
                chunk: list[dict] = []
                for w in kept_words:
                    chunk.append(w)
                    if w["text"].rstrip().endswith(("。", "！", "？", ".", "!", "?")):
                        c_start, c_end = float(chunk[0]["start"]), float(chunk[-1]["end"])
                        text = "".join(x["text"] for x in chunk)
                        chars = len(spoken.text_key(text))
                        if c_end > c_start and chars / (c_end - c_start) > _FAST_CHARS_PER_SEC:
                            listen_candidates.append({
                                "id": _hash_id(f"{entry['take_key']}:fast:{c_start:.2f}:{c_end:.2f}"),
                                "kind": "fast",
                                "takeNo": take_no,
                                "start": round(c_start, 3),
                                "end": round(c_end, 3),
                                "at": _source_to_at(entry, c_start),
                                "firstAt": _source_to_first_at(take_no, c_start, clips),
                                "text": text,
                                "state": "kept",
                                "again": None,
                                "why": f"这一句语速较快（每秒 {chars / (c_end - c_start):.1f} 个字）",
                                "actions": [],
                                "chosen": None,
                            })
                        chunk = []
                if chunk:
                    c_start, c_end = float(chunk[0]["start"]), float(chunk[-1]["end"])
                    text = "".join(x["text"] for x in chunk)
                    chars = len(spoken.text_key(text))
                    if c_end > c_start and chars / (c_end - c_start) > _FAST_CHARS_PER_SEC:
                        listen_candidates.append({
                            "id": _hash_id(f"{entry['take_key']}:fast:{c_start:.2f}:{c_end:.2f}"),
                            "kind": "fast",
                            "takeNo": take_no,
                            "start": round(c_start, 3),
                            "end": round(c_end, 3),
                            "at": _source_to_at(entry, c_start),
                            "firstAt": _source_to_first_at(take_no, c_start, clips),
                            "text": text,
                            "state": "kept",
                            "again": None,
                            "why": f"这一句语速较快（每秒 {chars / (c_end - c_start):.1f} 个字）",
                            "actions": [],
                            "chosen": None,
                        })

    # Alignment: unaligned notice goes first; otherwise list missed script sentences.
    unaligned_item = None
    if alignment["mode"] != "script":
        unaligned_item = {
            "id": _hash_id(f"alignment:{alignment.get('reason', 'unaligned')}"),
            "kind": "missed",
            "takeNo": 1 if meta["takes"] else None,
            "start": 0.0,
            "end": 0.0,
            "at": 0.0,
            "firstAt": 0.0,
            "text": "",
            "state": "kept",
            "again": None,
            "why": "稿子和说的对不上，只剪了停顿，没有剪重说",
            "actions": [],
            "chosen": None,
        }
    else:
        for missing in alignment.get("missing_sentences", []):
            listen_candidates.append({
                "id": _hash_id(f"missed:{missing['sentence_index']}:{missing['text']}"),
                "kind": "missed",
                "takeNo": None,
                "start": 0.0,
                "end": 0.0,
                "at": 0.0,
                "firstAt": 0.0,
                "text": missing["text"],
                "state": "kept",
                "again": None,
                "why": "稿子里有这一句，但没说到",
                "actions": [],
                "chosen": None,
            })

    priority = {kind: rank for rank, kind in enumerate(
        ("tail", "choppy", "retake", "missed", "fast", "filler")
    )}
    listen_candidates.sort(key=lambda row: (priority[row["kind"]], row["firstAt"], row["id"]))
    if unaligned_item is not None:
        listen_candidates.insert(0, unaligned_item)

    handled_count = len({row["id"] for row in cuts if row["state"] == "cut"})
    return cuts, listen_candidates, handled_count, {"pauses": removed_pauses, "retakes": removed_retakes}


def build_first(
    takes: list[Take],
    transcripts: list[TranscriptDocument],
    script: str,
    delivery_spec: JsonRecord,
    *,
    output_dir: Path,
    media_dir: Path,
    project_id: str,
    project_revision: int,
    decisions: dict[str, str] | None = None,
    retake_bindings: dict[str, JsonRecord] | None = None,
    media_root: Path | None = None,
    should_stop: Callable[[], bool] | None = None,
    on_step: Callable[[str], None] | None = None,
) -> FirstCut:
    """Build EDL, Concat project, preview video, mono sound, waveform bars, and listen list.

    Order: EDL -> Concat project -> preview -> sound, checking ``should_stop``
    between steps. Writes ``first.json`` last; any directory without it is
    treated as incomplete and cleaned before rebuilding.
    """
    root = local_media_root(media_root)
    out = Path(output_dir).expanduser().resolve()
    mdir = Path(media_dir).expanduser().resolve()
    _cleanup_output_dir(out)
    mdir.mkdir(parents=True, exist_ok=True)

    paths, ranges, hashes, keys = _parse_takes(takes, root)
    output_fps_rate = batch.resolve_output_fps_rate(delivery_spec, paths[0])
    _notify_step(on_step, "edl")
    edl, meta = batch.build_batch_plan(
        paths, script, delivery_spec,
        project_id=project_id, project_revision=project_revision,
        transcripts=transcripts, ranges=ranges, pauses=DEFAULT_PAUSES,
        decisions=decisions, media_root=root,
        take_hashes=hashes, take_keys=keys,
        output_fps_rate=output_fps_rate,
        split_captions=True,
        retake_bindings=retake_bindings,
        drop_invalid_first=True,
    )
    edl_path = out / "spoken-edl.json"
    write_json_atomic(edl_path, edl, allow_nan=False, random_temp=True, cleanup="error")
    _check_stop(should_stop)

    _notify_step(on_step, "project")
    receipt = concat_adapter.Backend().generate_from_edl(
        edl_path=edl_path, output_dir=out, media_root=root,
        project_id=project_id, project_revision=project_revision,
    )
    project_dir = Path(receipt["project_dir"])
    _check_stop(should_stop)

    _notify_step(on_step, "preview")
    preview_path = mdir / _PREVIEW_NAME
    preview_w, preview_h = _render_preview(
        meta["clips"],
        preview_path,
        fps_rate=output_fps_rate,
        should_stop=should_stop,
        timeout=max(600.0, float(meta["duration"]) * 4.0),
    )
    _check_stop(should_stop)

    _notify_step(on_step, "sound")
    sound_path = mdir / _SOUND_NAME
    _render_sound(
        meta["takes"],
        sound_path,
        should_stop=should_stop,
        timeout=max(600.0, float(meta["source_seconds"]) * 4.0),
    )
    entries_by_no = {e["take_no"]: e for e in meta["takes"]}
    kept_spans = []
    for c in meta["clips"]:
        e = entries_by_no[c["take_no"]]
        span_min = e["source_offset"]
        span_max = e["source_offset"] + (e["range_end"] - e["range_start"])
        k_left = max(span_min, min(span_max, e["source_offset"] + (c["source_start_sec"] - e["range_start"])))
        k_right = max(span_min, min(span_max, e["source_offset"] + (c["source_end_sec"] - e["range_start"])))
        if k_right > k_left:
            kept_spans.append((k_left, k_right))
    bars = _build_bars(sound_path, meta["source_seconds"], kept_spans)
    _check_stop(should_stop)

    check_spec = {
        **delivery_spec,
        "fps": float(output_fps_rate),
        "hdr": False,
        "bit_depth": 8,
        "color_transfer": "bt709",
        "width": preview_w,
        "height": preview_h,
    }
    report = check_spoken_output(preview_path, edl, check_spec)
    effective_decisions = dict(meta.get("effective_decisions") or {})
    active_retake_bindings = dict(meta.get("retake_bindings") or {})
    cuts, listen, handled_count, removed = _build_cuts_and_listen(meta, report, effective_decisions)
    codes = sorted(set(report.get("error_codes") or []) | set(report.get("warning_codes") or []))

    result = {
        "projectDir": str(project_dir),
        "edlPath": str(edl_path),
        "previewPath": str(preview_path),
        "soundPath": str(sound_path),
        "seconds": round(float(meta["duration"]), 3),
        "sourceSeconds": round(float(meta["source_seconds"]), 3),
        "removed": removed,
        "handledCount": handled_count,
        "bars": bars,
        "listen": listen,
        "cuts": cuts,
        "effectiveDecisions": effective_decisions,
        "retakeBindings": active_retake_bindings,
        "checks": {"status": report["status"], "codes": codes},
    }
    write_json_atomic(
        out / _FIRST_MANIFEST, result,
        allow_nan=False, random_temp=True, cleanup="error", mode=0o600,
    )
    return result

"""Plan a non-destructive spoken edit and hand its EDL to Concat.

Inputs are ordered takes. Transcripts, filler hints and retakes use source seconds.
Captions and top-bar annotations use the final timeline, including across splices.
"""
from __future__ import annotations

import argparse
from fractions import Fraction
import hashlib
import json
import math
import re
import sys
from pathlib import Path
from typing import TypedDict
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.creative.schemas import EDLClip, EDLDocument, SpokenHandoff, TranscriptDocument, WordTiming
    from scripts.json_types import JsonRecord

    class TakeEntry(TypedDict):
        path: str
        take_no: int
        range_start: float
        range_end: float
        source_offset: float
        sha256: str
        take_key: str
        file_duration: float
        document: TranscriptDocument


    class TimedClip(EDLClip, total=False):
        source_end_sec: float
        timeline_start_sec: float
        timeline_end_sec: float
        take_no: int
        _start_frame: int
        _end_frame: int


    class BatchMetadata(TypedDict):
        duration: float
        source_seconds: float
        takes: list[TakeEntry]
        clips: list[TimedClip]
        captions: list[JsonRecord]
        alignment: JsonRecord
        cuts: list[JsonRecord]
        output_fps_rate: float
        effective_decisions: dict[str, str]
        retake_bindings: dict[str, JsonRecord]


_SCRIPTS = str(Path(__file__).resolve().parents[1])
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

from atomic_write import write_json_atomic
from creative import spoken_edit as spoken
from edit_backends.editors import concat_adapter
from edit_backends.editors.kdenlive_render import ContractError, probe_media
from edit_backends.interface import BackendError
from edit_backends.precut import executable_cuts
from edl_contract import canonical_time_range, normalise_edl
from pipeline.transcribe_audio import FunASRProvider
from pipeline.transcript_to_srt import split_words_to_caption_cues
from runtime_paths import local_media_root

_VALID_DECISIONS = frozenset({"cut", "keep", "longer", "first"})
_LONGER_SHIFT_SEC = 0.2
_TYPE_TO_KIND = {"silence": "pause", "repetition": "retake", "filler": "filler"}


class Annotation(TypedDict):
    """Editable top-bar yellow text in output seconds, independent of dialogue."""
    start: float
    end: float
    text: str


class BatchError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _check_spec(spec):
    if not isinstance(spec, dict):
        raise BatchError("delivery_spec_invalid")
    spoken.positive_number(spec.get("fps"), "fps")
    spoken.positive_number(spec.get("target_duration_sec"), "target_duration_sec")
    hdr, depth, transfer = spec.get("hdr"), spec.get("bit_depth"), spec.get("color_transfer")
    if (type(hdr) is not bool or type(depth) is not int or not isinstance(transfer, str)
            or (hdr and (transfer not in ("arib-std-b67", "smpte2084") or depth != 10))
            or (not hdr and (transfer not in ("bt709", "smpte170m", "iec61966-2-1") or depth not in (8, 10)))):
        raise BatchError("delivery_color_unsupported")
    if spec.get("subtitle_mode") not in ("editable", "track", "sidecar", "off", "none"):
        raise BatchError("subtitle_mode_unsupported")


def _annotation_track(rows, duration):
    if rows is None:
        return []
    if not isinstance(rows, list):
        raise BatchError("annotation_track_invalid")
    track = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("text"), str) or not row["text"].strip():
            raise BatchError("annotation_text_invalid")
        start = spoken.positive_number(row.get("start"), "annotation start", allow_zero=True)
        end = spoken.positive_number(row.get("end"), "annotation end")
        if not start < end <= duration:
            raise BatchError("annotation_range_invalid")
        track.append(Annotation(start=start, end=end, text=row["text"]))
    return sorted(track, key=lambda cue: cue["start"])


def _transcribe(sources):
    # Instantiate just the local provider, once. A broken installation or failed
    # inference must not be reported as an absent Python package.
    try:
        provider = FunASRProvider("")
    except Exception as exc:
        cause = exc.__cause__ or exc
        if isinstance(cause, ModuleNotFoundError) and cause.name == "funasr":
            raise BatchError("asr_runtime_missing") from exc
        raise BatchError("asr_transcription_failed") from exc
    try:
        return [provider.transcribe(path, language="zh") for path in sources]
    except Exception as exc:
        raise BatchError("asr_transcription_failed") from exc


def _read_take(path, transcript):
    info = probe_media(path)
    streams = {s["codec_type"]: s for s in reversed(info["streams"])}
    if "video" not in streams or "audio" not in streams:
        raise BatchError("spoken_audio_video_required")
    video = streams["video"]
    duration = spoken.positive_number(float(video.get("duration") or info["format"]["duration"]), "duration")
    audio_duration = streams["audio"].get("duration")
    limit = min(duration, float(audio_duration)) if audio_duration else duration
    if isinstance(transcript, dict) and transcript.get("status", "ok") != "ok":
        if transcript["status"] == "pending":
            raise BatchError("asr_pending")
        raise BatchError("asr_transcription_failed")
    try:
        document = spoken.validate_transcript(transcript, duration=limit)
    except (ValueError, RuntimeError) as exc:
        raise BatchError("asr_transcription_failed") from exc
    if not document["segments"]:
        raise BatchError("asr_transcription_failed")
    if not document["words"] or document["precision"] != "word":
        raise BatchError("asr_word_timing_required")
    if document["words"][-1]["end"] > round(duration, 3):
        raise BatchError("asr_transcription_failed")
    return document, round(duration, 3)


def compute_take_key(sha256: str, start_ms: int | None, end_ms: int | None) -> str:
    start_tok = "0" if start_ms is None else str(int(start_ms))
    end_tok = "end" if end_ms is None else str(int(end_ms))
    return hashlib.sha256(f"{sha256}:{start_tok}:{end_tok}".encode("utf-8")).hexdigest()[:32]


def compute_cut_id(take_key: str, kind: str, start: float, end: float) -> str:
    return hashlib.sha256(f"{take_key}:{kind}:{start:.2f}:{end:.2f}".encode("utf-8")).hexdigest()[:12]


def compute_tail_id(take_key: str, end_sec: float) -> str:
    return hashlib.sha256(f"{take_key}:tail:{end_sec:.2f}".encode("utf-8")).hexdigest()[:12]


def _normalize_ranges(paths: list[Path], durations: list[float],
                      ranges: list[tuple[float, float] | None] | None) -> list[tuple[float, float]]:
    if ranges is None:
        return [(0.0, d) for d in durations]
    if not isinstance(ranges, list) or len(ranges) != len(paths):
        raise BatchError("take_ranges_invalid")
    normalized: list[tuple[float, float]] = []
    by_path: dict[str, list[tuple[float, float]]] = {}
    for path, duration, raw in zip(paths, durations, ranges):
        if raw is None:
            start, end = 0.0, duration
        else:
            if not isinstance(raw, (list, tuple)) or len(raw) != 2:
                raise BatchError("take_range_invalid")
            s_raw, e_raw = raw
            start = 0.0 if s_raw is None else float(s_raw)
            end = duration if e_raw is None else float(e_raw)
            if (not math.isfinite(start) or not math.isfinite(end)
                    or start < -1e-6 or end <= start + 1e-9 or end > duration + 0.002):
                raise BatchError("take_range_invalid")
            start = max(0.0, start)
            end = min(duration, end)
        key = str(path)
        for prev_start, prev_end in by_path.get(key, []):
            if min(end, prev_end) - max(start, prev_start) > 1e-6:
                raise BatchError("take_ranges_overlap")
        by_path.setdefault(key, []).append((start, end))
        normalized.append((start, end))
    return normalized


def _slice_document(document: TranscriptDocument, start: float, end: float) -> TranscriptDocument:
    """Restrict segments and words to a take's source range without shifting clocks."""
    sliced_segments = []
    sliced_words = []
    for seg in document["segments"]:
        kept = [w for w in seg["words"] if start - 1e-6 <= w["start"] and w["end"] <= end + 1e-6]
        if not kept:
            continue
        text = seg["text"] if kept == seg["words"] else "".join(w["text"] for w in kept)
        sliced_segments.append({
            **seg,
            "start_sec": kept[0]["start"],
            "end_sec": kept[-1]["end"],
            "words": kept,
            "text": text,
        })
        sliced_words.extend(kept)
    return {**document, "segments": sliced_segments, "words": sliced_words}


def _spans_overlap(take_a: int, start_a: float, end_a: float,
                   take_b: int, start_b: float, end_b: float) -> bool:
    return take_a == take_b and min(end_a, end_b) > max(start_a, start_b) + 1e-6


def _retakes_takes(take_entries: list[TakeEntry], handoff: SpokenHandoff, threshold: float,
                   *, include_take_no: bool) -> tuple[JsonRecord, list[JsonRecord]]:
    # Compare all takes in recording order without translating their source clocks.
    # Use a per-take key so two non-adjacent ranges from the same file never mix.
    key_to_entry = {f"{e['take_no']}:{e['path']}": e for e in take_entries}
    segments = [
        {**s, "source_file": f"{e['take_no']}:{e['path']}"}
        for e in take_entries
        for s in e["document"]["segments"]
    ]
    alignment, units, owners, tape, chosen = spoken._align_script(
        {"segments": segments}, handoff, threshold=threshold)
    for row in alignment.get("sentences", []):
        if row.get("source_file") in key_to_entry:
            entry = key_to_entry[row["source_file"]]
            row["source_file"] = entry["path"]
            if include_take_no:
                row["take_no"] = entry["take_no"]
    if alignment["mode"] != "script":
        return alignment, []

    script_key_counts: dict[str, int] = {}
    for row in alignment["sentences"]:
        skey = spoken.text_key(row["text"])
        if skey:
            script_key_counts[skey] = script_key_counts.get(skey, 0) + 1

    units_by_src: dict[str, list[tuple[int, dict]]] = {}
    for u_idx, unit in enumerate(units):
        units_by_src.setdefault(unit["source_file"], []).append((u_idx, unit))

    def _unit_span_isolated(src_key: str, u_start: int, u_end: int,
                            span_start: float, span_end: float) -> bool:
        for u_idx, unit in units_by_src.get(src_key, ()):
            if u_start <= u_idx <= u_end:
                continue
            if min(float(unit["end"]), span_end) > max(float(unit["start"]), span_start) + 1e-6:
                return False
        return True

    def _has_other_exact_occurrence(needle: str, sentence_index: int,
                                    first_span: tuple[int, int], kept_span: tuple[int, int]) -> bool:
        other_chosen = [
            m for idx, m in enumerate(chosen)
            if idx != sentence_index and m is not None
        ]
        pos = 0
        while (idx := tape.find(needle, pos)) >= 0:
            pos = idx + 1
            stop = idx + len(needle)
            u0, u1 = units[owners[idx]], units[owners[stop - 1]]
            if u0["source_file"] != u1["source_file"] or u0["left"] != idx or u1["right"] != stop:
                continue
            if (idx, stop) == first_span or (idx, stop) == kept_span:
                continue
            if any(c_left <= idx and stop <= c_right for c_left, c_right in other_chosen):
                continue
            return True
        return False

    protected = set()
    for match in chosen:
        if match:
            protected.update(range(*match))
    suggestions: list[dict] = []
    candidate_meta: list[dict] = []
    for row, match in zip(alignment["sentences"], chosen):
        if not match:
            continue
        left, right = match
        key = tape[left:right]
        kept_u_start, kept_u_end = owners[left], owners[right - 1]
        kept = units[kept_u_start:kept_u_end + 1]
        rep_src_key = kept[0]["source_file"]
        rep_entry = key_to_entry[rep_src_key]
        rep_start = float(kept[0]["start"])
        rep_end = float(kept[-1]["end"])
        s_idx = row["sentence_index"]
        prev_chosen_end = max((m[1] for m in chosen[:s_idx] if m is not None), default=0)
        next_chosen_start = min((m[0] for m in chosen[s_idx + 1:] if m is not None), default=len(tape))

        cursor = 0
        while (start := tape.find(key[:4], cursor, left)) >= 0:
            cursor = start + 1
            end = start
            while end < left and end - start < len(key) and tape[end] == key[end - start]:
                end += 1
            first_u_start, first_u_end = owners[start], owners[end - 1]
            first, last = units[first_u_start], units[first_u_end]
            if (first["source_file"] != last["source_file"] or first["left"] != start or last["right"] != end
                    or not protected.isdisjoint(range(start, end))):
                continue
            take = units[first_u_start:first_u_end + 1]
            speakers = {w["speaker"] for w in take + kept if w["speaker"] is not None}
            clean_end = (end == left or units[owners[end]]["source_file"] != last["source_file"]
                         or re.search(r"[，,。.!！?？;；:：]\s*$", last["text"]))
            complete = end - start == len(key)
            exact = len(key) >= 4 and len(speakers) <= 1 and bool(clean_end)
            src_entry = key_to_entry[first["source_file"]]
            first_start = float(first["start"])
            first_end = float(last["end"])
            repeated_at: dict = {
                "source_file": rep_entry["path"],
                "start": rep_start,
                "end": rep_end,
            }
            if include_take_no:
                repeated_at["take_no"] = rep_entry["take_no"]
            if "take_key" in rep_entry:
                repeated_at["take_key"] = rep_entry["take_key"]
            extra: dict = {"source_file": src_entry["path"]}
            if include_take_no:
                extra["take_no"] = src_entry["take_no"]
            if "take_key" in src_entry:
                extra["take_key"] = src_entry["take_key"]

            take_speakers = {w["speaker"] for w in take}
            kept_speakers = {w["speaker"] for w in kept}
            single_speaker_safe = exact and take_speakers == kept_speakers and len(take_speakers) == 1
            same_file_overlap = (
                src_entry["path"] == rep_entry["path"]
                and min(first_end, rep_end) > max(first_start, rep_start) + 1e-6
            )
            same_take_order_ok = (
                src_entry["take_no"] != rep_entry["take_no"]
                or first_end <= rep_start + 1e-6
            )
            non_overlapping = (
                first_end > first_start + 1e-9
                and rep_end > rep_start + 1e-9
                and end <= left
                and not same_file_overlap
                and same_take_order_ok
                and _unit_span_isolated(first["source_file"], first_u_start, first_u_end, first_start, first_end)
                and _unit_span_isolated(rep_src_key, kept_u_start, kept_u_end, rep_start, rep_end)
            )
            preserves_order = prev_chosen_end <= start and end <= next_chosen_start
            word_exact = all(u["exact"] for u in take + kept)
            script_unique = script_key_counts.get(key, 0) == 1
            tape_unique = not _has_other_exact_occurrence(key, s_idx, (start, end), (left, right))
            base_eligible = (
                complete
                and single_speaker_safe
                and word_exact
                and non_overlapping
                and preserves_order
                and script_unique
                and tape_unique
            )

            suggestions.append(spoken.candidate(
                "repetition", first_start, first_end, tape[start:end],
                (end - start) / len(key),
                precision="word", basis="script",
                sentence_index=s_idx,
                reason="script_repeated_sentence" if complete else "script_interrupted_restart",
                auto_cut_allowed=exact, repeated_at=repeated_at,
                can_choose_first=base_eligible, **extra,
            ))
            candidate_meta.append({
                "sentence_index": s_idx,
                "first_take_no": src_entry["take_no"],
                "first_start": first_start,
                "first_end": first_end,
                "rep_take_no": rep_entry["take_no"],
                "rep_start": rep_start,
                "rep_end": rep_end,
            })
            protected.update(range(start, end))

    sentence_counts: dict[int, int] = {}
    for meta in candidate_meta:
        si = meta["sentence_index"]
        sentence_counts[si] = sentence_counts.get(si, 0) + 1
    for i, (item, meta_i) in enumerate(zip(suggestions, candidate_meta)):
        if not item["can_choose_first"]:
            continue
        if sentence_counts[meta_i["sentence_index"]] != 1:
            item["can_choose_first"] = False
            continue
        spans_i = (
            (meta_i["first_take_no"], meta_i["first_start"], meta_i["first_end"]),
            (meta_i["rep_take_no"], meta_i["rep_start"], meta_i["rep_end"]),
        )
        for j, meta_j in enumerate(candidate_meta):
            if i == j:
                continue
            spans_j = (
                (meta_j["first_take_no"], meta_j["first_start"], meta_j["first_end"]),
                (meta_j["rep_take_no"], meta_j["rep_start"], meta_j["rep_end"]),
            )
            if any(_spans_overlap(*sa, *sb) for sa in spans_i for sb in spans_j):
                item["can_choose_first"] = False
                break

    return alignment, suggestions


def _retakes(documents, handoff, threshold):
    take_entries = [
        {"take_no": idx, "path": path, "document": doc}
        for idx, (path, doc) in enumerate(documents.items(), 1)
    ]
    return _retakes_takes(take_entries, handoff, threshold, include_take_no=False)


def _retained(document, cuts, duration, *, range_start: float = 0.0, range_end: float | None = None):
    """Keep unselected speech, including ad libs. Drop only verified earlier readings."""
    limit = duration if range_end is None else range_end
    cursor = range_start
    words = document["words"]
    for cut in sorted(cuts, key=lambda c: c["start"]):
        if cut["end"] <= cursor:
            continue
        start = max(cursor, cut["start"])
        if start > cursor:
            kept = [w for w in words if cursor <= w["start"] and w["end"] <= start]
            if kept:
                yield cursor, start, kept
        cursor = max(cursor, min(limit, cut["end"]))
        if cursor >= limit:
            return
    if cursor < limit:
        kept = [w for w in words if cursor <= w["start"] and w["end"] <= limit]
        if kept:
            yield cursor, limit, kept


_KNOWN_NTSC_RATES = (
    Fraction(24000, 1001),
    Fraction(30000, 1001),
    Fraction(60000, 1001),
)


def resolve_output_fps_rate(delivery_spec: JsonRecord, first_path: Path | None = None) -> Fraction:
    """Resolve the single rational frame rate used as the output timeline grid.

    Prefers an exact NTSC fraction when matching ``delivery_spec["fps"]``,
    otherwise uses the first source's rate only when it agrees with
    ``delivery_spec["fps"]`` (protecting against VFR avg_frame_rate skew).
    """
    spec_fps = float(delivery_spec["fps"])
    for ntsc in _KNOWN_NTSC_RATES:
        if abs(float(ntsc) - spec_fps) <= 0.01:
            return ntsc
    if first_path is not None:
        try:
            v_stream = concat_adapter._video_stream(first_path)
            cand = concat_adapter._video_rate(v_stream)
        except (ContractError, BackendError, OSError, ValueError, TypeError, KeyError) as exc:
            raise BatchError("frame_rate_unreadable") from exc
        if cand is None or not math.isfinite(float(cand)) or not (1.0 <= float(cand) <= 120.0):
            raise BatchError("frame_rate_unreadable")
        if abs(float(cand) - spec_fps) <= 0.05:
            return cand
    if abs(spec_fps - round(spec_fps)) <= 1e-6:
        return Fraction(round(spec_fps), 1)
    return Fraction(spec_fps).limit_denominator(1001)


def _floor_ms(value: float) -> float:
    return math.floor(value * 1000.0 + 1e-9) / 1000.0


def _ceil_ms(value: float) -> float:
    return math.ceil(value * 1000.0 - 1e-9) / 1000.0


def _exact_ms_frame_step(fps_rate: Fraction) -> int:
    """Smallest frame step whose duration is an exact number of milliseconds (<= 50 ms).

    60 fps -> 3 frames (0.050 s), 50 fps -> 1 frame (0.020 s), 25 fps -> 1 frame
    (0.040 s). Rates whose exact-ms step exceeds 50 ms (30, 24, 29.97, 59.94,
    23.976) use 1 frame per step with floored millisecond timestamps so both
    source and preview seek consistently to the same frame.
    """
    step = fps_rate.numerator // math.gcd(fps_rate.numerator, 1000 * fps_rate.denominator)
    if 1 <= step <= 5 and (step * 1000) / fps_rate <= 50:
        return step
    return 1


def _snap_span_to_frames(left: float, right: float, words: list[WordTiming], fps_rate: Fraction, *,
                         prev_end_frame: int, max_frame: int, range_end_frame: int,
                         min_start_frame: int = 0, max_end_frame: int | None = None) -> tuple[int, int] | None:
    """Snap a retained clip span to output frame-grid boundaries without cutting any word
    or leaking across a deleted retake's boundaries."""
    step = _exact_ms_frame_step(fps_rate)
    start_frame = round(left * fps_rate / step) * step
    end_frame = round(right * fps_rate / step) * step
    if words:
        first_w = min(float(w["start"]) for w in words)
        last_w = max(float(w["end"]) for w in words)
        if start_frame / fps_rate > first_w + 1e-9:
            start_frame = (math.floor(first_w * fps_rate) // step) * step
        if end_frame / fps_rate < last_w - 1e-9:
            end_frame = math.ceil(math.ceil(last_w * fps_rate) / step) * step
        start_frame = max(prev_end_frame, min_start_frame, 0, start_frame)
        if end_frame > range_end_frame and range_end_frame / fps_rate >= last_w - 1e-9:
            end_frame = range_end_frame
        else:
            end_frame = min(end_frame, max_frame)
    else:
        start_frame = max(prev_end_frame, min_start_frame, 0, start_frame)
        end_frame = min(end_frame, range_end_frame, max_frame)
    if max_end_frame is not None:
        end_frame = min(end_frame, max_end_frame)
    if end_frame <= start_frame:
        return None
    return start_frame, end_frame


def _clip_captions(
    document: TranscriptDocument,
    *,
    left: float,
    right: float,
    start: float,
    tl_start: float,
    finish: float,
    split_captions: bool,
) -> tuple[str, list[JsonRecord]]:
    lines: list[str] = []
    clip_caps: list[dict] = []
    prev_end = round(float(tl_start), 3)
    tl_min = prev_end
    tl_max = round(float(finish), 3)
    for segment in document["segments"]:
        kept = [w for w in segment["words"] if left <= w["start"] and w["end"] <= right]
        if not kept:
            continue
        text = segment["text"] if kept == segment["words"] else "".join(w["text"] for w in kept)
        lines.append(text)
        if not split_captions:
            clip_caps.append({
                "start": round(tl_start + kept[0]["start"] - start, 3),
                "end": round(tl_start + kept[-1]["end"] - start, 3),
                "text": text,
            })
            continue
        cues = split_words_to_caption_cues(
            kept,
            source_text=text,
            max_width=14.0,
            min_duration=0.3,
            strip_trailing_punct=True,
        )
        for cue_start, cue_end, cue_text in cues:
            mapped_start = round(tl_start + cue_start - start, 3)
            mapped_end = round(tl_start + cue_end - start, 3)
            c_start = max(prev_end, min(tl_max, mapped_start))
            c_end = max(tl_min, min(tl_max, mapped_end))
            if round(c_end * 1000) > round(c_start * 1000):
                clip_caps.append({"start": round(c_start, 3), "end": round(c_end, 3), "text": cue_text})
                prev_end = round(c_end, 3)
    return "".join(lines), clip_caps


def _timeline_takes(take_entries: list[TakeEntry], cuts: list[JsonRecord], *, include_take_no: bool,
                    snap_to_frames: bool = False,
                    output_fps_rate: Fraction | None = None,
                    decisions: dict[str, str] | None = None,
                    split_captions: bool = False):
    clips, captions = [], []
    meta_clips = []
    offset = 0.0
    cum_frames = 0
    fps_rate: Fraction | None = output_fps_rate if snap_to_frames else None
    if fps_rate is None:
        for entry in take_entries:
            take_no = entry["take_no"]
            path = entry["path"]
            document = entry["document"]
            local = [
                c for c in cuts
                if (c["take_no"] == take_no if "take_no" in c else c["source_file"] == path)
            ]
            for left, right, words in _retained(
                document, local, entry["file_duration"],
                range_start=entry["range_start"], range_end=entry["range_end"],
            ):
                start, end = round(left, 3), round(right, 3)
                if end <= start:
                    continue
                tl_start = offset
                finish = round(offset + end - start, 3)
                caption_text, clip_caps = _clip_captions(
                    document,
                    left=left,
                    right=right,
                    start=start,
                    tl_start=tl_start,
                    finish=finish,
                    split_captions=split_captions,
                )
                captions.extend(clip_caps)
                clip = {"slot": len(clips) + 1, "source_file": path,
                        "source_start_sec": start, "source_end_sec": end,
                        "timeline_start_sec": tl_start, "timeline_end_sec": finish,
                        "time_range": canonical_time_range(tl_start, finish), "words": words,
                        "purpose": "口播", "visual_need": "原片画面", "caption": caption_text,
                        "edit_note": "保留原声，字幕与批注独立编辑"}
                if include_take_no:
                    clip["take_no"] = take_no
                clips.append(clip)
                meta_clips.append(dict(clip))
                offset = finish
        return clips, captions, offset

    clean_decisions = decisions or {}
    step = _exact_ms_frame_step(fps_rate)
    delta_frames = max(step, round(_LONGER_SHIFT_SEC * fps_rate / step) * step)

    # Pass 1: compute baseline snapped clips before any tail extensions so tail
    # IDs always derive from the un-extended clip end and stay stable on re-edit.
    planned: list[dict] = []
    clips_by_take: dict[int, list[dict]] = {}
    max_frame_by_take: dict[int, int] = {}
    retake_cuts_by_take: dict[int, list[dict]] = {}
    base_cum_frames = 0
    for entry in take_entries:
        take_no = entry["take_no"]
        path = entry["path"]
        document = entry["document"]
        local = [
            c for c in cuts
            if (c["take_no"] == take_no if "take_no" in c else c["source_file"] == path)
        ]
        retake_cuts_by_take[take_no] = [c for c in local if c.get("type") == "repetition"]
        prev_end_frame = 0
        max_frame = math.floor(entry["file_duration"] * fps_rate + 1e-9)
        range_end_frame = min(max_frame, round(entry["range_end"] * fps_rate))
        if max_frame == 0:
            max_frame = 1
            range_end_frame = 1
        max_frame_by_take[take_no] = max_frame
        file_limit = _floor_ms(entry["file_duration"])
        take_planned: list[dict] = []
        take_retakes = retake_cuts_by_take[take_no]
        for left, right, words in _retained(
            document, local, entry["file_duration"],
            range_start=entry["range_start"], range_end=entry["range_end"],
        ):
            earlier_retakes = [
                float(c["end"]) for c in take_retakes
                if float(c["end"]) <= left + 1e-6
            ]
            later_retakes = [
                float(c["start"]) for c in take_retakes
                if float(c["start"]) >= right - 1e-6
            ]
            min_start_frame = (
                math.ceil(max(earlier_retakes) * fps_rate - 1e-9)
                if earlier_retakes
                else 0
            )
            next_retake_sec = min(later_retakes) if later_retakes else None
            max_end_frame = (
                math.floor(next_retake_sec * fps_rate + 1e-9)
                if next_retake_sec is not None
                else None
            )
            snapped = _snap_span_to_frames(
                left, right, words, fps_rate,
                prev_end_frame=prev_end_frame,
                max_frame=max_frame,
                range_end_frame=range_end_frame,
                min_start_frame=min_start_frame,
                max_end_frame=max_end_frame,
            )
            if snapped is None:
                continue
            start_frame, end_frame = snapped
            start = _ceil_ms(float(start_frame / fps_rate))
            tl_start = _ceil_ms(float(base_cum_frames / fps_rate))
            seg_frames = end_frame - start_frame
            finish = _ceil_ms(float((base_cum_frames + seg_frames) / fps_rate))
            tl_dur = round(finish - tl_start, 3)
            end = round(start + tl_dur, 3)
            retake_end_limit = _floor_ms(next_retake_sec) if next_retake_sec is not None else None
            last_w = max((float(w["end"]) for w in words), default=0.0)
            while end_frame - 1 > start_frame and (
                (retake_end_limit is not None and end > retake_end_limit + 1e-9)
                or (end > file_limit and (end_frame - 1) / fps_rate >= last_w - 1e-9)
            ):
                end_frame -= 1
                seg_frames = end_frame - start_frame
                finish = _ceil_ms(float((base_cum_frames + seg_frames) / fps_rate))
                tl_dur = round(finish - tl_start, 3)
                end = round(start + tl_dur, 3)
            prev_end_frame = end_frame
            base_cum_frames += seg_frames
            base_end_sec = round(float(end), 3)
            take_key = entry.get("take_key", "")
            tail_id = compute_tail_id(take_key, base_end_sec)
            if clean_decisions and tail_id not in clean_decisions:
                # Guard against 1ms cum_frames rounding drift at non-integer fps (e.g. 29.97)
                # when an earlier clip was edited in the same pass.
                raw_frame_end = round(_ceil_ms(float(end_frame / fps_rate)), 3)
                for cand_sec in (raw_frame_end, round(base_end_sec - 0.001, 3), round(base_end_sec + 0.001, 3)):
                    alt_id = compute_tail_id(take_key, cand_sec)
                    if alt_id in clean_decisions:
                        tail_id = alt_id
                        break
            item = {
                "entry": entry,
                "take_no": take_no,
                "path": path,
                "document": document,
                "left": left,
                "right": right,
                "words": words,
                "start_frame": start_frame,
                "base_end_frame": end_frame,
                "base_end_sec": base_end_sec,
                "tail_id": tail_id,
                "take_pos": len(take_planned),
            }
            planned.append(item)
            take_planned.append(item)
        clips_by_take[take_no] = take_planned

    # Ceiling from the next non-overlapping range on the same source file.
    next_range_frame_by_take: dict[int, int | None] = {}
    for entry in take_entries:
        take_no = entry["take_no"]
        later = [
            other for other in take_entries
            if other["take_no"] != take_no
            and other["path"] == entry["path"]
            and other["range_start"] >= entry["range_end"] - 1e-6
        ]
        if not later:
            next_range_frame_by_take[take_no] = None
            continue
        next_take = min(later, key=lambda o: o["range_start"])
        nr_frame = min(max_frame_by_take[take_no], round(next_take["range_start"] * fps_rate))
        next_take_clips = clips_by_take.get(next_take["take_no"]) or []
        if next_take_clips:
            nr_frame = min(nr_frame, next_take_clips[0]["start_frame"])
        next_range_frame_by_take[take_no] = nr_frame

    # Pass 2: evaluate tail extendability, apply tail "longer" decisions, and build final timeline.
    for pc in planned:
        entry = pc["entry"]
        take_no = pc["take_no"]
        path = pc["path"]
        document = pc["document"]
        left = pc["left"]
        right = pc["right"]
        words = pc["words"]
        start_frame = pc["start_frame"]
        base_end_frame = pc["base_end_frame"]
        take_clips = clips_by_take[take_no]
        max_frame = max_frame_by_take[take_no]
        file_limit = _floor_ms(entry["file_duration"])

        limit_frame = max_frame
        bound_sec = file_limit
        if pc["take_pos"] + 1 < len(take_clips):
            next_start_frame = take_clips[pc["take_pos"] + 1]["start_frame"]
            limit_frame = min(limit_frame, next_start_frame)
            bound_sec = min(bound_sec, _ceil_ms(float(next_start_frame / fps_rate)))
        nr_frame = next_range_frame_by_take[take_no]
        if nr_frame is not None:
            limit_frame = min(limit_frame, nr_frame)
            bound_sec = min(bound_sec, _ceil_ms(float(nr_frame / fps_rate)))
        later_retakes = [
            float(c["start"]) for c in retake_cuts_by_take[take_no]
            if float(c["start"]) >= right - 1e-6
        ]
        if later_retakes:
            next_retake_sec = min(later_retakes)
            retake_frame = math.floor(next_retake_sec * fps_rate + 1e-9)
            limit_frame = min(limit_frame, retake_frame)
            bound_sec = min(bound_sec, _floor_ms(next_retake_sec))
        limit_frame = max(base_end_frame, limit_frame)

        # Ceil to milliseconds so the written timestamp is never earlier than its
        # actual frame PTS (matching round=up last-frame-<=t sampling).
        start = _ceil_ms(float(start_frame / fps_rate))
        tl_start = _ceil_ms(float(cum_frames / fps_rate))

        cand_end_frame = min(base_end_frame + delta_frames, limit_frame)
        while cand_end_frame > base_end_frame:
            cand_seg = cand_end_frame - start_frame
            cand_finish = _ceil_ms(float((cum_frames + cand_seg) / fps_rate))
            cand_end_sec = round(start + round(cand_finish - tl_start, 3), 3)
            if cand_end_sec <= bound_sec + 1e-9:
                break
            cand_end_frame -= 1

        can_extend = cand_end_frame > base_end_frame
        tail_action = clean_decisions.get(pc["tail_id"])
        if tail_action == "first":
            raise BatchError("decision_invalid")
        tail_extended = tail_action == "longer" and can_extend
        end_frame = cand_end_frame if tail_extended else base_end_frame

        seg_frames = end_frame - start_frame
        finish = _ceil_ms(float((cum_frames + seg_frames) / fps_rate))
        # Keep source duration strictly equal to timeline duration at
        # millisecond precision so speed is always exactly 1.0 (avoiding
        # spurious atempo resampling delays in downstream QA).
        tl_dur = round(finish - tl_start, 3)
        end = round(start + tl_dur, 3)
        retake_end_limit = _floor_ms(min(later_retakes)) if later_retakes else None
        if not tail_extended:
            last_w = max((float(w["end"]) for w in words), default=0.0)
            while end_frame - 1 > start_frame and (
                (retake_end_limit is not None and end > retake_end_limit + 1e-9)
                or (end > file_limit and (end_frame - 1) / fps_rate >= last_w - 1e-9)
            ):
                # Shrink end_frame rather than shifting start earlier, so
                # start >= source frame PTS always holds under round=up.
                end_frame -= 1
                seg_frames = end_frame - start_frame
                finish = _ceil_ms(float((cum_frames + seg_frames) / fps_rate))
                tl_dur = round(finish - tl_start, 3)
                end = round(start + tl_dur, 3)
        cum_frames += seg_frames

        caption_text, clip_caps = _clip_captions(
            document,
            left=left,
            right=right,
            start=start,
            tl_start=tl_start,
            finish=finish,
            split_captions=split_captions,
        )
        captions.extend(clip_caps)
        clip = {"slot": len(clips) + 1, "source_file": path,
                "source_start_sec": start, "source_end_sec": end,
                "timeline_start_sec": tl_start, "timeline_end_sec": finish,
                "time_range": canonical_time_range(tl_start, finish), "words": words,
                "purpose": "口播", "visual_need": "原片画面", "caption": caption_text,
                "edit_note": "保留原声，字幕与批注独立编辑"}
        if include_take_no:
            clip["take_no"] = take_no
        clips.append(clip)
        meta_clips.append({
            **clip,
            "_start_frame": start_frame,
            "_end_frame": end_frame,
            "_tail_id": pc["tail_id"],
            "_tail_base_end_sec": pc["base_end_sec"],
            "_tail_can_extend": can_extend,
            "_tail_extended": tail_extended,
        })
        offset = finish
    return clips, captions, round(offset, 3), meta_clips


def _timeline(documents, durations, cuts):
    take_entries = [
        {"take_no": idx, "path": path, "document": doc,
         "file_duration": durations[path], "range_start": 0.0, "range_end": durations[path]}
        for idx, (path, doc) in enumerate(documents.items(), 1)
    ]
    return _timeline_takes(take_entries, cuts, include_take_no=False)


def _validate_decisions(decisions: JsonRecord | None) -> dict[str, str]:
    if decisions is None:
        return {}
    if not isinstance(decisions, dict):
        raise BatchError("decisions_invalid")
    cleaned: dict[str, str] = {}
    for key, value in decisions.items():
        if not isinstance(key, str) or value not in _VALID_DECISIONS:
            raise BatchError("decision_invalid")
        cleaned[key] = value
    return cleaned


def _finite_rounded(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return round(float(value), 3)


def _retake_binding(take_key: str, raw_start: float, raw_end: float, rep: JsonRecord | None) -> JsonRecord | None:
    if not isinstance(take_key, str) or not take_key or not isinstance(rep, dict):
        return None
    rep_key = rep.get("take_key")
    if not isinstance(rep_key, str) or not rep_key:
        return None
    first_start = _finite_rounded(raw_start)
    first_end = _finite_rounded(raw_end)
    rep_start = _finite_rounded(rep.get("start"))
    rep_end = _finite_rounded(rep.get("end"))
    if None in (first_start, first_end, rep_start, rep_end):
        return None
    return {
        "take_key": take_key,
        "start": first_start,
        "end": first_end,
        "repeated_at": {
            "take_key": rep_key,
            "start": rep_start,
            "end": rep_end,
        },
    }


def _binding_matches(saved: object, current: JsonRecord | None) -> bool:
    if not isinstance(saved, dict) or current is None:
        return False
    saved_rep = saved.get("repeated_at")
    if not isinstance(saved_rep, dict):
        return False
    cur_rep = current["repeated_at"]
    return (
        saved.get("take_key") == current["take_key"]
        and _finite_rounded(saved.get("start")) == current["start"]
        and _finite_rounded(saved.get("end")) == current["end"]
        and saved_rep.get("take_key") == cur_rep["take_key"]
        and _finite_rounded(saved_rep.get("start")) == cur_rep["start"]
        and _finite_rounded(saved_rep.get("end")) == cur_rep["end"]
    )


def _apply_cut_decisions(
    candidates: list[JsonRecord],
    entry_by_no: dict[int, TakeEntry],
    *,
    alignment_mode: str,
    pauses_enabled: bool,
    decisions: dict[str, str],
    retake_bindings: dict[str, JsonRecord] | None = None,
    drop_invalid_first: bool = False,
) -> tuple[list[JsonRecord], list[JsonRecord], dict[str, str], dict[str, JsonRecord], set[str]]:
    """Resolve final executable cuts and stable cut metadata for each candidate."""
    executable: list[dict] = []
    cut_records: list[dict] = []
    effective_decisions: dict[str, str] = dict(decisions)
    retake_bindings_out: dict[str, dict] = {}
    matched_first_ids: set[str] = set()

    for hit in candidates:
        raw_type = hit.get("type")
        kind = _TYPE_TO_KIND.get(raw_type)
        if kind is None:
            continue
        take_no = hit["take_no"]
        entry = entry_by_no[take_no]
        raw_start = float(hit["start"])
        raw_end = float(hit["end"])
        cid = compute_cut_id(entry["take_key"], kind, raw_start, raw_end)
        if kind == "pause":
            default_cut = pauses_enabled and hit.get("auto_cut_allowed") is True
        elif kind == "retake":
            default_cut = alignment_mode == "script" and hit.get("auto_cut_allowed") is True
        else:
            # Fillers are kept by default unless the user chooses "cut".
            default_cut = False

        rep = hit.get("repeated_at") if kind == "retake" else None
        rep_entry = entry_by_no.get(rep.get("take_no")) if isinstance(rep, dict) else None
        rep_start = _finite_rounded(rep.get("start")) if isinstance(rep, dict) else None
        rep_end = _finite_rounded(rep.get("end")) if isinstance(rep, dict) else None
        rep_valid = (
            isinstance(rep, dict)
            and rep_entry is not None
            and ("take_key" not in rep or rep["take_key"] == rep_entry["take_key"])
            and rep_start is not None
            and rep_end is not None
            and float(rep["end"]) > float(rep["start"]) + 1e-9
        )
        cur_binding = (
            _retake_binding(entry["take_key"], raw_start, raw_end, rep)
            if kind == "retake" and rep_valid
            else None
        )
        can_first = (
            kind == "retake"
            and alignment_mode == "script"
            and hit.get("can_choose_first") is True
            and rep_valid
            and cur_binding is not None
        )
        if can_first and cur_binding is not None:
            retake_bindings_out[cid] = cur_binding

        action = decisions.get(cid)
        cut_take_no = take_no
        cut_take_key = entry["take_key"]
        cut_source_file = entry["path"]
        cut_start, cut_end = raw_start, raw_end
        stale_first_cleared = False
        if action == "keep":
            do_cut = False
        elif action == "first":
            if kind != "retake":
                raise BatchError("decision_invalid")
            if drop_invalid_first:
                binding_ok = (
                    isinstance(retake_bindings, dict)
                    and cid in retake_bindings
                    and _binding_matches(retake_bindings[cid], cur_binding)
                )
            else:
                binding_ok = (
                    True
                    if (retake_bindings is None or cid not in retake_bindings)
                    else _binding_matches(retake_bindings[cid], cur_binding)
                )
            if can_first and binding_ok:
                assert isinstance(rep, dict) and rep_entry is not None
                cut_take_no = rep["take_no"]
                cut_take_key = rep_entry["take_key"]
                cut_source_file = rep_entry["path"]
                cut_start, cut_end = float(rep["start"]), float(rep["end"])
                do_cut = True
                matched_first_ids.add(cid)
            elif drop_invalid_first:
                effective_decisions.pop(cid, None)
                stale_first_cleared = True
                do_cut = default_cut
            else:
                raise BatchError("decision_invalid")
        elif action == "longer":
            shifted = raw_start + _LONGER_SHIFT_SEC
            if shifted < raw_end - 1e-9:
                do_cut = True
                cut_start = shifted
            else:
                do_cut = False
        elif action == "cut":
            do_cut = raw_end > raw_start + 1e-9
        else:
            do_cut = default_cut

        if do_cut:
            executable.append({
                **hit,
                "source_file": cut_source_file,
                "take_no": cut_take_no,
                "take_key": cut_take_key,
                "start": cut_start,
                "end": cut_end,
                "cut": {"start": cut_start, "end": cut_end},
            })
        cut_records.append({
            "id": cid,
            "kind": kind,
            "take_no": take_no,
            "take_key": entry["take_key"],
            "raw_start": raw_start,
            "raw_end": raw_end,
            "cut_take_no": cut_take_no,
            "cut_take_key": cut_take_key,
            "cut_source_file": cut_source_file,
            "cut_start": cut_start,
            "cut_end": cut_end,
            "text": hit.get("evidence_text", ""),
            "state": "cut" if do_cut else "kept",
            "reason": hit.get("reason", ""),
            "repeated_at": hit.get("repeated_at"),
            "auto_cut_allowed": bool(hit.get("auto_cut_allowed")),
            "can_choose_first": bool(can_first),
            "_stale_first_cleared": stale_first_cleared,
        })
    return executable, cut_records, effective_decisions, retake_bindings_out, matched_first_ids


def build_batch_plan(sources: list[Path], script: str, delivery_spec: JsonRecord, *,
                     project_id: str, project_revision: int,
                     transcripts: list[TranscriptDocument] | None = None,
                     annotations: list[Annotation] | None = None,
                     filler_words: list[str] | None = None,
                     min_script_alignment: float = 0.8,
                     media_root: Path | None = None,
                     ranges: list[tuple[float, float] | None] | None = None,
                     pauses: JsonRecord | None = None,
                     decisions: dict[str, str] | None = None,
                     take_hashes: list[str] | None = None,
                     take_keys: list[str] | None = None,
                     output_fps_rate: Fraction | None = None,
                     split_captions: bool = False,
                     retake_bindings: dict[str, JsonRecord] | None = None,
                     drop_invalid_first: bool = False) -> tuple[EDLDocument, BatchMetadata]:
    """Compute the normalized spoken EDL and per-take metadata without touching the editor."""
    _check_spec(delivery_spec)
    if not isinstance(script, str) or not spoken.text_key(script):
        raise BatchError("spoken_script_required")
    root = local_media_root(media_root)
    paths = [(root / Path(p).expanduser()).resolve(strict=True) for p in sources]
    if not paths or not all(p.is_file() for p in paths):
        raise BatchError("spoken_sources_invalid")
    legacy_mode = ranges is None and pauses is None and decisions is None
    if legacy_mode and len(set(paths)) != len(paths):
        raise BatchError("spoken_sources_invalid")
    clean_decisions = _validate_decisions(decisions)
    if retake_bindings is not None and not isinstance(retake_bindings, dict):
        raise BatchError("decisions_invalid")
    if transcripts is None:
        transcripts = _transcribe(paths)
    if not isinstance(transcripts, list) or len(transcripts) != len(paths):
        raise BatchError("transcript_count_mismatch")

    full_docs: list[dict] = []
    file_durations: list[float] = []
    for path, transcript in zip(paths, transcripts):
        doc, duration = _read_take(path, transcript)
        full_docs.append(doc)
        file_durations.append(duration)
    norm_ranges = _normalize_ranges(paths, file_durations, ranges)

    pauses_cfg = None
    if pauses is not None:
        if not isinstance(pauses, dict):
            raise BatchError("pauses_invalid")
        pauses_cfg = {
            "threshold_db": float(pauses.get("thresholdDb", -35)),
            "min_silence": float(pauses.get("minSeconds", 0.4)),
            "keep_seconds": float(pauses.get("keepSeconds", 0.12)),
        }

    take_entries: list[dict] = []
    candidates: list[dict] = []
    source_offset = 0.0
    for idx, (path, full_doc, file_dur, span) in enumerate(zip(paths, full_docs, file_durations, norm_ranges), 1):
        r_start, r_end = span
        sub_doc = full_doc if legacy_mode else _slice_document(full_doc, r_start, r_end)
        if take_hashes is not None and idx - 1 < len(take_hashes):
            digest = take_hashes[idx - 1]
        else:
            digest = spoken.source_sha256(path)
        if take_keys is not None and idx - 1 < len(take_keys):
            tkey = take_keys[idx - 1]
        else:
            raw_span = ranges[idx - 1] if ranges is not None else None
            s_ms = None if raw_span is None or raw_span[0] is None else round(raw_span[0] * 1000)
            e_ms = None if raw_span is None or raw_span[1] is None else round(raw_span[1] * 1000)
            tkey = compute_take_key(digest, s_ms, e_ms)
        take_entries.append({
            "take_no": idx,
            "path": str(path),
            "sha256": digest,
            "take_key": tkey,
            "file_duration": file_dur,
            "range_start": r_start,
            "range_end": r_end,
            "source_offset": round(source_offset, 6),
            "document": sub_doc,
        })
        source_offset += r_end - r_start
        for hit in spoken.detect_filler_candidates(sub_doc, filler_words):
            item = {**hit, "source_file": str(path)}
            if not legacy_mode:
                item["take_no"] = idx
            candidates.append(item)
        if pauses_cfg is not None:
            sil_hits = spoken.silence_candidates(
                path, full_doc, duration=file_dur,
                threshold_db=pauses_cfg["threshold_db"],
                min_silence=pauses_cfg["min_silence"],
                keep_seconds=pauses_cfg["keep_seconds"],
            )
            for hit in sil_hits:
                s = max(float(hit["start"]), r_start)
                e = min(float(hit["end"]), r_end)
                if e - s <= 1e-6:
                    continue
                item = {
                    **hit,
                    "start": s,
                    "end": e,
                    "duration": e - s,
                    "cut": {"start": s, "end": e} if hit.get("auto_cut_allowed") else None,
                    "source_file": str(path),
                    "take_no": idx,
                }
                candidates.append(item)

    handoff = {"identity": {"work_id": project_id, "work_revision": project_revision}, "script": script}
    alignment, repeats = _retakes_takes(
        take_entries, handoff, min_script_alignment, include_take_no=not legacy_mode,
    )
    candidates.extend(repeats)
    plan = {"precision": "word", "auto_cut_allowed": alignment["mode"] == "script",
            "script_alignment": alignment, "suggestions": candidates}

    entry_by_no = {e["take_no"]: e for e in take_entries}
    if legacy_mode:
        chosen_cuts = executable_cuts(plan)
        cut_records: list[dict] = []
        effective_decisions: dict[str, str] = {}
        active_retake_bindings: dict[str, dict] = {}
        matched_first_ids: set[str] = set()
    else:
        (
            chosen_cuts,
            cut_records,
            effective_decisions,
            active_retake_bindings,
            matched_first_ids,
        ) = _apply_cut_decisions(
            candidates, entry_by_no,
            alignment_mode=alignment["mode"],
            pauses_enabled=pauses_cfg is not None,
            decisions=clean_decisions,
            retake_bindings=retake_bindings,
            drop_invalid_first=drop_invalid_first,
        )

    resolved_fps = None if legacy_mode else (output_fps_rate or resolve_output_fps_rate(delivery_spec, paths[0]))
    if legacy_mode:
        clips, captions, duration = _timeline_takes(
            take_entries, chosen_cuts, include_take_no=False, snap_to_frames=False,
            split_captions=split_captions,
        )
        meta_clips = clips
    else:
        clips, captions, duration, meta_clips = _timeline_takes(
            take_entries, chosen_cuts, include_take_no=True, snap_to_frames=True,
            output_fps_rate=resolved_fps, decisions=effective_decisions,
            split_captions=split_captions,
        )
        if drop_invalid_first:
            for cid, act in list(effective_decisions.items()):
                if act == "first" and cid not in matched_first_ids:
                    effective_decisions.pop(cid, None)
        take_meta_clips: dict[int, list[dict]] = {}
        for mc in meta_clips:
            take_meta_clips.setdefault(mc["take_no"], []).append(mc)
        half_frame = 0.5 / float(resolved_fps) + 0.002
        for take_no, t_clips in take_meta_clips.items():
            for pos, mc in enumerate(t_clips):
                if not mc.get("_tail_extended"):
                    continue
                base_end = float(mc["_tail_base_end_sec"])
                new_end = float(mc["source_end_sec"])
                if new_end <= base_end + 1e-6:
                    continue
                next_start = float(t_clips[pos + 1]["source_start_sec"]) if pos + 1 < len(t_clips) else None
                touches_next = next_start is not None and new_end >= next_start - 1e-6
                for rec in cut_records:
                    if rec.get("cut_take_no", rec["take_no"]) != take_no or rec["state"] != "cut":
                        continue
                    if rec["kind"] == "retake":
                        continue
                    if rec["cut_start"] < new_end - 1e-6 and rec["cut_end"] > base_end - 1e-6:
                        if rec["cut_end"] <= new_end + 1e-6 or (
                            touches_next and rec["cut_end"] <= next_start + half_frame
                        ):
                            rec["cut_start"] = rec["cut_end"]
                            rec["state"] = "kept"
                        else:
                            rec["cut_start"] = new_end
    if not legacy_mode and not clips:
        raise BatchError("nothing_left")

    edl = normalise_edl({"project_id": project_id, "project_revision": project_revision,
                         "generation_model": "spoken_edit", "generation_reasoning": alignment["notice"],
                         "source_script_used": True, "clips": clips})
    # Preserve the source and timeline fields beyond the legacy EDL vocabulary.
    for clip, original in zip(edl["clips"], clips):
        clip.update(original)
    edl.update(plan, delivery_spec=delivery_spec, duration_sec=duration,
               target_delta_sec=round(duration - delivery_spec["target_duration_sec"], 3),
               captions=[] if delivery_spec["subtitle_mode"] in ("none", "off") else captions,
               annotations=_annotation_track(annotations, duration))
    meta = {
        "takes": take_entries,
        "clips": meta_clips,
        "captions": captions,
        "duration": duration,
        "source_seconds": source_offset,
        "alignment": alignment,
        "cuts": cut_records,
        "output_fps_rate": resolved_fps,
        "effective_decisions": effective_decisions,
        "retake_bindings": active_retake_bindings,
    }
    return edl, meta


def spoken_batch_roughcut(sources: list[Path], script: str, delivery_spec: JsonRecord, *,
                          output_dir: Path, project_id: str, project_revision: int,
                          transcripts: list[TranscriptDocument] | None = None, annotations: list[Annotation] | None = None,
                          filler_words: list[str] | None = None, min_script_alignment: float = 0.8,
                          media_root: Path | None = None,
                          ranges: list[tuple[float, float] | None] | None = None,
                          pauses: JsonRecord | None = None,
                          decisions: dict[str, str] | None = None) -> JsonRecord:
    """Use one transcript per source, or local FunASR when transcripts are omitted.

    The duration target is advisory. Never truncate speech to satisfy a budget.
    """
    legacy_mode = ranges is None and pauses is None and decisions is None
    root = local_media_root(media_root)
    paths = [(root / Path(p).expanduser()).resolve(strict=True) for p in sources]
    if not paths or (legacy_mode and len(set(paths)) != len(paths)) or not all(p.is_file() for p in paths):
        raise BatchError("spoken_sources_invalid")
    out = Path(output_dir).expanduser().resolve()
    edl_path = out / "spoken-edl.json"
    if edl_path.exists():
        raise BatchError("spoken_edl_already_exists")
    edl, _ = build_batch_plan(
        paths, script, delivery_spec,
        project_id=project_id, project_revision=project_revision,
        transcripts=transcripts, annotations=annotations,
        filler_words=filler_words, min_script_alignment=min_script_alignment,
        media_root=root, ranges=ranges, pauses=pauses, decisions=decisions,
    )
    write_json_atomic(edl_path, edl, allow_nan=False, random_temp=True, cleanup="error")
    receipt = concat_adapter.Backend().generate_from_edl(
        edl_path=edl_path, output_dir=out, media_root=root,
        project_id=project_id, project_revision=project_revision)
    return {"status": receipt["status"], "edl_path": str(edl_path), "edl": edl, "receipt": receipt}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request", type=Path, help="JSON object of spoken_batch_roughcut arguments")
    args = parser.parse_args()
    try:
        result = spoken_batch_roughcut(**json.loads(args.request.read_text(encoding="utf-8")))
    except (ValueError, OSError, TypeError) as exc:
        parser.error(str(exc))
    summary = {"status": result["status"], "edl_path": result["edl_path"]}
    if "annotations" in result["receipt"]:
        summary["annotations"] = result["receipt"]["annotations"]
    print(json.dumps(summary, ensure_ascii=False))
    raise SystemExit(0 if result["status"] == "candidate" else 1)

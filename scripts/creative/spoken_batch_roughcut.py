"""Plan a non-destructive spoken edit and hand its EDL to Concat.

Inputs are ordered takes. Transcripts, filler hints and retakes use source seconds.
Captions and top-bar annotations use the final timeline, including across splices.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import TypedDict

_SCRIPTS = str(Path(__file__).resolve().parents[1])
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

from creative import spoken_edit as spoken
from edit_backends.editors import concat_adapter
from edit_backends.editors.kdenlive_render import probe_media
from edit_backends.precut import executable_cuts
from edl_contract import canonical_time_range, normalise_edl
from media import write_json_atomic
from pipeline.transcribe_audio import FunASRProvider
from runtime_paths import local_media_root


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


def _retakes(documents, handoff, threshold):
    # Compare all files in recording order without translating their source clocks.
    segments = [{**s, "source_file": path} for path, doc in documents.items() for s in doc["segments"]]
    alignment, units, owners, tape, chosen = spoken._align_script(
        {"segments": segments}, handoff, threshold=threshold)
    if alignment["mode"] != "script":
        return alignment, []
    # Protect every selected occurrence, including intentional script repeats.
    # Earlier takes may cover several sentences before a full retake starts.
    protected = set()
    for match in chosen:
        if match:
            protected.update(range(*match))
    suggestions = []
    for row, match in zip(alignment["sentences"], chosen):
        if not match:
            continue
        left, right = match
        key = tape[left:right]
        kept = units[owners[left]:owners[right - 1] + 1]
        cursor = 0
        # An interrupted prefix is safe only at a clean restart, never in a
        # divergent sentence that happens to begin with the same words.
        while (start := tape.find(key[:4], cursor, left)) >= 0:
            cursor = start + 1
            end = start
            while end < left and end - start < len(key) and tape[end] == key[end - start]:
                end += 1
            first, last = units[owners[start]], units[owners[end - 1]]
            if (first["source_file"] != last["source_file"] or first["left"] != start or last["right"] != end
                    or not protected.isdisjoint(range(start, end))):
                continue
            take = units[owners[start]:owners[end - 1] + 1]
            speakers = {w["speaker"] for w in take + kept if w["speaker"] is not None}
            clean_end = (end == left or units[owners[end]]["source_file"] != last["source_file"]
                         or re.search(r"[，,。.!！?？;；:：]\s*$", last["text"]))
            complete = end - start == len(key)
            exact = len(key) >= 4 and len(speakers) <= 1 and bool(clean_end)
            suggestions.append(spoken.candidate("repetition", first["start"], last["end"], tape[start:end],
                (end - start) / len(key),
                source_file=first["source_file"], precision="word", basis="script",
                sentence_index=row["sentence_index"],
                reason="script_repeated_sentence" if complete else "script_interrupted_restart",
                auto_cut_allowed=exact, repeated_at={"source_file": row["source_file"],
                                                     "start": row["start"], "end": row["end"]}))
            protected.update(range(start, end))
    return alignment, suggestions


def _retained(document, cuts, duration):
    """Keep unselected speech, including ad libs. Drop only verified earlier readings."""
    cursor = 0.0
    words = document["words"]
    for cut in sorted(cuts, key=lambda c: c["start"]) + [{"start": duration, "end": duration}]:
        end = cut["start"]
        kept = [w for w in words if cursor <= w["start"] and w["end"] <= end]
        if kept:
            yield cursor, end, kept
        cursor = cut["end"]


def _timeline(documents, durations, cuts):
    clips, captions = [], []
    offset = 0.0
    for path, document in documents.items():
        local = [c for c in cuts if c["source_file"] == path]
        for left, right, words in _retained(document, local, durations[path]):
            start, end = round(left, 3), round(right, 3)
            finish = round(offset + end - start, 3)
            lines = []
            for segment in document["segments"]:
                kept = [w for w in segment["words"] if left <= w["start"] and w["end"] <= right]
                if not kept:
                    continue
                text = segment["text"] if kept == segment["words"] else "".join(w["text"] for w in kept)
                lines.append(text)
                captions.append({"start": round(offset + kept[0]["start"] - start, 3),
                                 "end": round(offset + kept[-1]["end"] - start, 3), "text": text})
            clips.append({"slot": len(clips) + 1, "source_file": path,
                          "source_start_sec": start, "source_end_sec": end,
                          "timeline_start_sec": offset, "timeline_end_sec": finish,
                          "time_range": canonical_time_range(offset, finish), "words": words,
                          "purpose": "口播", "visual_need": "原片画面", "caption": "".join(lines),
                          "edit_note": "保留原声，字幕与批注独立编辑"})
            offset = finish
    return clips, captions, offset


def spoken_batch_roughcut(sources: list[Path], script: str, delivery_spec: dict, *,
                          output_dir: Path, project_id: str, project_revision: int,
                          transcripts: list[dict] | None = None, annotations: list[Annotation] | None = None,
                          filler_words: list[str] | None = None, min_script_alignment: float = 0.8,
                          media_root: Path | None = None) -> dict:
    """Use one transcript per source, or local FunASR when transcripts are omitted.

    The duration target is advisory. Never truncate speech to satisfy a budget.
    """
    _check_spec(delivery_spec)
    if not isinstance(script, str) or not spoken.text_key(script):
        raise BatchError("spoken_script_required")
    root = local_media_root(media_root)
    paths = [(root / Path(p).expanduser()).resolve(strict=True) for p in sources]
    if not paths or len(set(paths)) != len(paths) or not all(p.is_file() for p in paths):
        raise BatchError("spoken_sources_invalid")
    out = Path(output_dir).expanduser().resolve()
    edl_path = out / "spoken-edl.json"
    if edl_path.exists():
        raise BatchError("spoken_edl_already_exists")
    if transcripts is None:
        transcripts = _transcribe(paths)
    if not isinstance(transcripts, list) or len(transcripts) != len(paths):
        raise BatchError("transcript_count_mismatch")
    documents, durations, candidates = {}, {}, []
    for path, transcript in zip(paths, transcripts):
        doc, duration = _read_take(path, transcript)
        documents[str(path)] = doc
        durations[str(path)] = duration
        candidates.extend({**hit, "source_file": str(path)}
                          for hit in spoken.detect_filler_candidates(doc, filler_words))
    handoff = {"identity": {"work_id": project_id, "work_revision": project_revision}, "script": script}
    alignment, repeats = _retakes(documents, handoff, min_script_alignment)
    candidates.extend(repeats)
    plan = {"precision": "word", "auto_cut_allowed": alignment["mode"] == "script",
            "script_alignment": alignment, "suggestions": candidates}
    clips, captions, duration = _timeline(documents, durations, executable_cuts(plan))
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

"""Offline, synthetic regression cases for spoken-edit QA."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from _support import SCRIPTS, load_script
from creative.review_output_video import check_spoken_output

HDR = {"fps": 60, "hdr": True, "color_transfer": "smpte2084", "bit_depth": 10}
SDR = {"fps": 30, "hdr": False, "color_transfer": "bt709", "bit_depth": 8}


def _encode(path, *args, spec=HDR):
    pix_fmt = "yuv420p10le" if spec["bit_depth"] == 10 else "yuv420p"
    # Some FFmpeg builds omit the HEVC VUI even with MOV +write_colr.
    vui = "colorprim=9:transfer=16:colormatrix=9" if spec["hdr"] else "colorprim=1:transfer=1:colormatrix=1"
    subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", *args, "-c:v", "libx265", "-preset", "ultrafast",
         "-x265-params", f"pools=1:frame-threads=1:log-level=error:{vui}", "-tag:v", "hvc1",
         "-pix_fmt", pix_fmt, "-color_trc", spec["color_transfer"], "-movflags", "+write_colr",
         "-color_primaries", "bt2020" if spec["hdr"] else "bt709",
         "-colorspace", "bt2020nc" if spec["hdr"] else "bt709",
         "-r", str(spec["fps"]), "-c:a", "pcm_s16le", str(path)],
        check=True, timeout=30,
    )
    return path


@pytest.fixture(scope="module")
def source(tmp_path_factory):
    # A fixed seed makes the signal reproducible, with no periodic tone aliases.
    return _encode(tmp_path_factory.mktemp("spoken") / "source.mov",
                   "-f", "lavfi", "-i", "testsrc2=size=96x64:rate=60:duration=6",
                   "-f", "lavfi", "-i", "anoisesrc=sample_rate=16000:duration=6:seed=191")


def _edit(source, tmp_path, spans, *, middle_delay=0, picture_delay=0, double_speed=False, spec=HDR):
    """Render cuts with independent shifts of the middle picture or audio."""
    filters, clips = [], []
    cursor = 0
    for i, (start, end) in enumerate(spans):
        speed = 1.2 * 1.2 if double_speed else 1
        delay = middle_delay if i == 1 else 0
        shift = picture_delay if i == 1 else 0
        filters.append(f"[0:v]trim=start={start-shift}:end={end-shift},setpts=(PTS-STARTPTS)/{speed}[v{i}]")
        tempo = ",atempo=1.2,atempo=1.2" if double_speed else ""
        filters.append(f"[0:a]atrim=start={start-delay}:end={end-delay},asetpts=PTS-STARTPTS{tempo}[a{i}]")
        right = round(cursor + (end - start) / speed, 3)
        clips.append({"source_file": str(source), "source_start_sec": start, "source_end_sec": end,
                      "timeline_start_sec": cursor, "timeline_end_sec": right, "time_range": f"{cursor}-{right}"})
        cursor = right
    inputs = "".join(f"[v{i}][a{i}]" for i in range(len(spans)))
    # Explicit decimation keeps the SDR control on the source clock. Output -r
    # alone can retain the first consecutive frames and delay the rest.
    filters.append(f"{inputs}concat=n={len(spans)}:v=1:a=1[cut][a]")
    cadence = f'[cut]fps={spec["fps"]}'
    filters.append(cadence + ("[v]" if spec["hdr"] else
                              ",setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709[v]"))
    path = _encode(tmp_path / "output.mov", "-i", str(source), "-filter_complex", ";".join(filters),
                   "-map", "[v]", "-map", "[a]", spec=spec)
    return path, {"clips": clips, "delivery_spec": HDR}


def _details(report, check):
    return [item["details"] for item in report["checks"] if item["check"] == check]


def test_clean_hdr_and_word_cut(source, tmp_path, monkeypatch):
    output, edl = _edit(source, tmp_path, [(0, 1), (2, 3)])
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(source.parent))
    for clip in edl["clips"]:
        clip["source_file"] = source.name
    edl["words"] = [{"start": 0.7, "end": 0.94, "text": "合成词"}]
    clean = check_spoken_output(output, edl, HDR)
    assert clean["status"] == "passed", clean
    assert _details(clean, "delivery") == [HDR]
    assert len(_details(clean, "audio_sync")) == 2
    assert check_spoken_output(output, edl, dict(HDR, word_tail_sec=0.1))["warning_codes"] == ["word_tail_cut"]
    edl["words"][0]["end"] = 1.08
    cut = check_spoken_output(output, edl, HDR)
    assert cut["status"] == "warning" and cut["warning_codes"] == ["word_tail_cut"]
    assert [c["details"]["clip_index"] for c in cut["checks"] if c["warning_codes"]] == [0]
    report = json.dumps(cut, ensure_ascii=False)
    assert "合成词" not in report and source.name not in report and str(tmp_path) not in report


def test_dense_cuts_and_short_spans_are_independent(source, tmp_path):
    output, edl = _edit(source, tmp_path, [(0, 1), (2, 2.1), (3, 3.4), (4, 5)])
    report = check_spoken_output(output, edl, HDR)
    assert report["warning_codes"] == ["dense_cuts", "short_clip"]
    assert _details(report, "timing")[-1]["cuts_in_window"] == 3
    relaxed = dict(HDR, min_clip_sec=0.1)
    assert check_spoken_output(output, edl, relaxed)["warning_codes"] == ["dense_cuts"]
    assert check_spoken_output(output, edl, dict(relaxed, cut_window_sec=0.4))["status"] == "passed"


@pytest.mark.parametrize("delay_ms", [12, -16])
def test_only_middle_audio_is_shifted(source, tmp_path, delay_ms):
    output, edl = _edit(source, tmp_path, [(0, 1), (2, 3), (4, 5)], middle_delay=delay_ms / 1000)
    report = check_spoken_output(output, edl, HDR)
    assert report["error_codes"] == ["audio_sync_offset"], report
    assert [d["offset_ms"] for d in _details(report, "audio_sync")] == pytest.approx([0, delay_ms, 0], abs=0.2)
    assert check_spoken_output(output, edl, dict(HDR, max_sync_offset_ms=17))["status"] == "passed"


def test_only_middle_picture_is_two_frames_late(tmp_path):
    spec = dict(HDR, fps=125)
    source = _encode(tmp_path / "fast.mov", "-f", "lavfi", "-i", "testsrc2=size=96x64:rate=125:duration=3",
                     "-f", "lavfi", "-i", "anoisesrc=sample_rate=16000:duration=3:seed=193", spec=spec)
    output, edl = _edit(source, tmp_path, [(0, 1), (1, 2), (2, 3)], picture_delay=0.016, spec=spec)
    report = check_spoken_output(output, edl, spec)
    assert report["error_codes"] == ["audio_sync_offset"], report
    windows = _details(report, "audio_sync")
    assert [w["audio_offset_ms"] for w in windows] == pytest.approx([0, 0, 0], abs=0.2)
    assert [w["picture_offset_ms"] for w in windows] == pytest.approx([0, 16, 0])
    assert [w["offset_ms"] for w in windows] == pytest.approx([0, -16, 0], abs=0.2)
    assert check_spoken_output(output, edl, dict(spec, max_sync_offset_ms=17))["status"] == "passed"


def test_sync_drift_late_in_one_continuous_clip(source, tmp_path):
    # The EDL has one continuous take. The encoder introduces a delay halfway through.
    output, edl = _edit(source, tmp_path, [(0, 2.5), (2.5, 5)], middle_delay=0.012)
    edl["clips"] = [dict(edl["clips"][0], source_end_sec=5, timeline_end_sec=5, time_range="0-5")]
    report = check_spoken_output(output, edl, HDR)
    assert report["error_codes"] == ["audio_sync_offset"], report
    windows = _details(report, "audio_sync")
    assert [d["timeline_start_sec"] for d in windows] == [0, 2.5]
    assert [d["offset_ms"] for d in windows] == pytest.approx([0, 12], abs=0.2)


def test_original_span_catches_compounded_speed(source, tmp_path):
    output, edl = _edit(source, tmp_path, [(0.5, 1.94)], double_speed=True)
    edl["clips"][0]["speed"] = 1.2
    report = check_spoken_output(output, edl, dict(HDR, max_speed=1.3))
    assert report["error_codes"] == ["speed_exceeded"], report
    assert _details(report, "timing")[0]["speed"] == pytest.approx(1.44)
    relaxed = check_spoken_output(output, edl, dict(HDR, max_speed=1.44))
    assert "speed_exceeded" not in relaxed["error_codes"]


def test_delivery_downgrade_and_sdr_positive(source, tmp_path):
    output, edl = _edit(source, tmp_path, [(1, 2)], spec=SDR)
    report = check_spoken_output(output, edl, HDR)
    assert report["error_codes"] == ["bit_depth_mismatch", "color_transfer_mismatch", "fps_mismatch", "hdr_mismatch"]
    assert check_spoken_output(output, edl, SDR)["status"] == "passed"


def test_untagged_ten_bit_video_is_not_proof_of_hdr(source, tmp_path):
    output, edl = _edit(source, tmp_path, [(0, 1)])
    untagged = tmp_path / "untagged.mkv"
    subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
         "testsrc2=size=96x64:rate=60:duration=1", "-i", str(output),
         "-map", "0:v", "-map", "1:a", "-c:v", "ffv1", "-pix_fmt", "yuv420p10le",
         "-c:a", "copy", str(untagged)], check=True, timeout=30,
    )
    report = check_spoken_output(untagged, edl, HDR)
    assert report["error_codes"] == ["color_transfer_unknown", "hdr_unknown"]


def test_missing_unreadable_and_unmeasurable_are_distinct(source, tmp_path):
    output, edl = _edit(source, tmp_path, [(0, 1)])
    assert check_spoken_output(output, edl, dict(HDR, max_speed=float("nan")))["error_codes"] == ["delivery_spec_invalid"]
    assert check_spoken_output(output, {"clips": []}, HDR)["error_codes"] == ["clips_missing"]
    missing = tmp_path / "missing.mkv"
    assert check_spoken_output(missing, edl, HDR)["error_codes"] == ["output_missing"]
    assert check_spoken_output(Path(__file__), edl, HDR)["error_codes"] == ["output_probe_failed"]
    clip = edl["clips"][0]
    clip["source_file"] = str(missing)
    assert check_spoken_output(output, edl, HDR)["error_codes"] == ["source_missing"]
    clip["source_file"] = str(Path(__file__))
    assert check_spoken_output(output, edl, HDR)["error_codes"] == ["audio_decode_failed"]
    clip["source_file"] = str(source)
    clip.update(source_start_sec=3, source_end_sec=4)
    unrelated = check_spoken_output(output, edl, HDR)
    assert unrelated["status"] == "unknown"
    assert _details(unrelated, "audio_sync")[0]["reason"] == "audio_match_unreliable"
    clip["time_range"] = "0-2"
    assert check_spoken_output(output, edl, HDR)["error_codes"] == ["clip_invalid"]


def test_redacted_benchmark_and_repository_scope():
    schema_path = "schemas/spoken-edit-benchmark.schema.json"
    schema = json.loads((SCRIPTS.parent / schema_path).read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)
    clip = {"source_index": 0, "source_start_sec": 1, "source_end_sec": 2,
            "timeline_start_sec": 0, "timeline_end_sec": 1, "words": [{"start": 1.9, "end": 2.1}]}
    case = {"schema_version": 1, "case_index": 0, "delivery_spec": dict(HDR, subtitle_mode="editable"), "clips": [clip],
            "expected_issues": ["word_tail_cut"]}
    validator.validate(case)
    assert not validator.is_valid(dict(case, transcript="原文"))
    assert not validator.is_valid(dict(case, clips=[dict(clip, source_file="private.mkv")]))
    assert not validator.is_valid(dict(case, clips=[dict(clip, words=[dict(clip["words"][0], text="原文")])]))
    safety = load_script("check_repository_safety")
    paths = [schema_path, "benchmarks/spoken/case.jsonl", "docs/benchmarks/cases.md"]
    snapshot = {path: b"/home/example/private" for path in paths + ["docs/reference.md"]}
    assert all(safety.privacy_input(path) for path in paths)
    assert set(safety.local_path_lines(snapshot)) == set(paths)
    assert not safety.local_path_lines({schema_path: json.dumps(schema).encode()})

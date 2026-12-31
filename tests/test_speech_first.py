"""Tests for speech_first.build_first and silence_candidates (S03a)."""
from __future__ import annotations

from fractions import Fraction
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from unittest.mock import patch

import pytest

from _support import load_script
from concat_contract import check_call

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from creative import speech_first, spoken_batch_roughcut as batch, spoken_edit as spoken


class _MemoryMCP:
    """In-memory Concat MCP double that records project creation and timeline state."""
    def __init__(self, *args, **kwargs):
        self.media, self.clips = [], []
        self.tracks = [{"id": "v", "index": 0}]
        self.durations = {}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def call(self, tool, args, **kwargs):
        check_call(tool, args)
        if tool == "project_create":
            video = args["video"]
            self.fps = video["rateNum"] / video["rateDen"]
            self.width, self.height = video["width"], video["height"]
            (Path(args["location"]) / args["name"]).mkdir(parents=True, exist_ok=True)
            return {"timeline": {"tracks": self.tracks}}
        if tool == "media_import":
            path = args["file"]
            info = batch.probe_media(Path(path))
            v = next(s for s in info["streams"] if s["codec_type"] == "video")
            dur = float(v.get("duration") or info["format"]["duration"])
            mid = str(len(self.media))
            self.media.append({"id": mid, "path": path, "duration": dur})
            self.durations[mid] = dur
            return {"createdId": mid, "media": self.media}
        if tool == "clip_add":
            mid = args["mediaId"]
            dur = self.durations[mid]
            self.clips.append({
                "kind": "video", "track": args["trackId"], "media": mid,
                "sourceStart": 0.0, "start": args["start"], "end": args["start"] + dur,
            })
            return {"createdId": str(len(self.clips) - 1)}
        if tool == "clip_trim":
            clip = self.clips[int(args["clipId"])]
            clip[args["edge"]] += args["delta"]
            if args["edge"] == "start":
                clip["sourceStart"] += args["delta"]
        elif tool == "clips_move":
            for move in args["moves"]:
                clip = self.clips[int(move["clipId"])]
                clip["end"] += move["start"] - clip["start"]
                clip["start"] = move["start"]
        elif tool == "captions_add":
            self.tracks.append({"id": "text", "index": 1})
            self.clips.extend(dict(c, kind="text", track="text") for c in args["captions"])
        elif tool == "project_save":
            for clip in self.clips:
                if clip["kind"] == "video":
                    clip["duration"] = clip["end"] - clip["start"]
            state = {
                "project": {"fps": self.fps, "width": self.width, "height": self.height},
                "media": self.media,
                "timeline": {
                    "tracks": self.tracks, "clips": self.clips,
                    "duration": max((c["end"] for c in self.clips), default=0.0),
                },
            }
            (Path(args["path"]) / "concat.json").write_text(json.dumps(state), encoding="utf-8")
        elif tool in ("timeline_read", "project_open"):
            return json.loads((Path(args["path"]) / "concat.json").read_text(encoding="utf-8"))
        elif tool != "project_close":
            raise AssertionError(f"unexpected tool: {tool}")
        return {}


@pytest.fixture(autouse=True)
def offline_concat(monkeypatch):
    monkeypatch.setattr(batch.concat_adapter, "_require_app", lambda app: None)
    monkeypatch.setattr(batch.concat_adapter, "ConcatMCP", _MemoryMCP)


def _make_take_video(path: Path, *, fps: int, hdr: bool, duration: float = 3.0,
                     silence: tuple[float, float] = (1.0, 2.0), seed: int = 101,
                     size: str = "160x90") -> Path:
    """Create a synthetic video with non-periodic noise speech regions and exact digital silence."""
    s0, s1 = silence
    # Two noise segments separated by silence so sync correlation is sharp and unambiguous.
    a_filter = f"volume=enable='between(t,{s0},{s1})':volume=0"
    if hdr:
        v_args = [
            "-c:v", "libx265", "-preset", "ultrafast",
            "-x265-params", "pools=1:frame-threads=1:log-level=error:colorprim=9:transfer=18:colormatrix=9",
            "-tag:v", "hvc1", "-movflags", "+write_colr",
            "-pix_fmt", "yuv420p10le", "-color_trc", "arib-std-b67",
            "-color_primaries", "bt2020", "-colorspace", "bt2020nc",
        ]
    else:
        v_args = [
            "-c:v", "libx264", "-preset", "ultrafast",
            "-x264-params", "colorprim=bt709:transfer=bt709:colormatrix=bt709",
            "-pix_fmt", "yuv420p", "-color_trc", "bt709",
            "-color_primaries", "bt709", "-colorspace", "bt709",
        ]
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc2=size={size}:rate={fps}:duration={duration}",
        "-f", "lavfi", "-i", f"anoisesrc=sample_rate=48000:duration={duration}:seed={seed}",
        "-af", a_filter,
        *v_args, "-r", str(fps), "-c:a", "aac", "-ar", "48000", str(path),
    ], check=True, timeout=60)
    return path


def _make_take_dict(no: int, path: Path, *, start_ms: int | None = None,
                    end_ms: int | None = None, seconds: float = 3.0) -> dict:
    return {
        "no": no,
        "name": path.name,
        "path": str(path),
        "sha256": spoken.source_sha256(path),
        "startMs": start_ms,
        "endMs": end_ms,
        "seconds": seconds,
    }


def _make_transcript(segs: list[tuple[float, float, str]]) -> dict:
    words = [{"start": a, "end": b, "text": txt} for a, b, txt in segs]
    return {
        "segments": [{
            "start_sec": words[0]["start"],
            "end_sec": words[-1]["end"],
            "words": words,
            "text": "".join(w["text"] for w in words),
        }]
    }


def _spec(fps: int, hdr: bool, target: float = 12.0) -> dict:
    return {
        "fps": fps,
        "hdr": hdr,
        "bit_depth": 10 if hdr else 8,
        "color_transfer": "arib-std-b67" if hdr else "bt709",
        "target_duration_sec": target,
        "subtitle_mode": "editable",
    }


def _build_six_takes(tmp_path: Path, *, fps: int, hdr: bool):
    media_src = tmp_path / "src"
    media_src.mkdir()
    sentences = [
        ("第一句说清楚。", "接上第一句尾。"),
        ("第二句讲重点。", "接上第二句尾。"),
        ("第三句给例子。", "接上第三句尾。"),
        ("第四句做对比。", "接上第四句尾。"),
        ("第五句讲步骤。", "接上第五句尾。"),
        ("第六句收好尾。", "接上第六句尾。"),
    ]
    takes, transcripts = [], []
    for i, (head, tail) in enumerate(sentences, 1):
        p = media_src / f"take-{i:02d}.mp4"
        _make_take_video(p, fps=fps, hdr=hdr, duration=3.0, silence=(1.0, 2.0), seed=200 + i)
        takes.append(_make_take_dict(i, p, seconds=3.0))
        transcripts.append(_make_transcript([(0.1, 0.9, head), (2.1, 2.9, tail)]))
    script = "".join(head + tail for head, tail in sentences)
    return takes, transcripts, script, media_src


@pytest.mark.parametrize("fps,hdr", [(60, True), (25, False)])
def test_six_takes_first_cut_pauses_words_preview_bars_and_color(tmp_path, fps, hdr):
    takes, transcripts, script, media_src = _build_six_takes(tmp_path, fps=fps, hdr=hdr)
    out_dir = tmp_path / "out"
    media_dir = tmp_path / "media"
    result = speech_first.build_first(
        takes, transcripts, script, _spec(fps, hdr),
        output_dir=out_dir, media_dir=media_dir,
        project_id="p_six", project_revision=1, media_root=media_src,
    )
    frame = 1.0 / fps
    assert (out_dir / "first.json").is_file()
    assert Path(result["projectDir"]).is_dir()
    assert Path(result["edlPath"]).is_file()
    assert Path(result["previewPath"]).is_file()
    assert Path(result["soundPath"]).is_file()

    edl = json.loads(Path(result["edlPath"]).read_text(encoding="utf-8"))
    # 6 takes * 2 retained clips each = 12 clips. Total duration matches the frame-snapped clips exactly.
    assert len(edl["clips"]) == 12
    assert result["removed"]["pauses"] == 6
    assert abs(result["sourceSeconds"] - 18.0) <= frame
    expected_duration = sum(c["source_end_sec"] - c["source_start_sec"] for c in edl["clips"])
    assert abs(result["seconds"] - expected_duration) <= 1e-3

    # Every word lies completely inside one retained clip.
    for take_idx, tr in enumerate(transcripts, 1):
        take_path = Path(takes[take_idx - 1]["path"])
        take_clips = [c for c in edl["clips"] if c["source_file"] == str(take_path)]
        assert len(take_clips) == 2
        for w in tr["segments"][0]["words"]:
            assert any(c["source_start_sec"] <= w["start"] and w["end"] <= c["source_end_sec"] for c in take_clips)
        # Remaining detected silence inside the take is 0.24s (within 1 frame).
        det_start, det_end = spoken.detect_silences(take_path, threshold_db=-35, min_duration=0.4)[0]
        kept_pause = (take_clips[0]["source_end_sec"] - det_start) + (det_end - take_clips[1]["source_start_sec"])
        assert abs(kept_pause - 0.24) <= frame + 0.01

    # Captions exist and cover all spoken text.
    assert len(edl["captions"]) == 12

    # Preview video: short edge 480, H.264, source fps, SDR BT.709 8-bit, has audio.
    info = batch.probe_media(Path(result["previewPath"]))
    v_stream = next(s for s in info["streams"] if s["codec_type"] == "video")
    a_stream = next(s for s in info["streams"] if s["codec_type"] == "audio")
    assert min(v_stream["width"], v_stream["height"]) == 480
    assert v_stream["codec_name"] == "h264"
    assert a_stream["codec_name"] == "aac"
    assert abs(float(Fraction(v_stream["avg_frame_rate"])) - fps) <= 0.001
    assert v_stream["pix_fmt"] == "yuv420p"
    assert v_stream["color_transfer"] == "bt709"

    # Sound track is mono AAC.
    s_info = batch.probe_media(Path(result["soundPath"]))
    s_audio = next(s for s in s_info["streams"] if s["codec_type"] == "audio")
    assert s_audio["codec_name"] == "aac"
    assert int(s_audio["channels"]) == 1

    # Bars: exactly 170, removed bar count matches cut seconds within 2 bars.
    bars = result["bars"]
    assert len(bars) == 170
    cut_bars = sum(1 for b in bars if b["cut"])
    expected_cut_bars = (result["sourceSeconds"] - result["seconds"]) / result["sourceSeconds"] * 170
    assert abs(cut_bars - expected_cut_bars) <= 2

    # check_spoken_output ran with preview color/depth and source fps.
    assert result["checks"]["status"] in ("passed", "warning"), result["checks"]
    assert "fps_mismatch" not in result["checks"]["codes"]
    assert "color_transfer_mismatch" not in result["checks"]["codes"]
    assert "audio_sync_offset" not in result["checks"]["codes"]


def test_six_takes_hlg_60fps_multiple_cuts_first_and_last_within_one_frame(tmp_path):
    """6 takes at HLG 60fps with 2 silences per take (18 clips): check first and last cuts stay <= 1 frame."""
    from creative.review_output_video import check_spoken_output

    media_src = tmp_path / "src"
    media_src.mkdir()
    takes, transcripts, script_parts = [], [], []
    for i in range(1, 7):
        p = media_src / f"multi-{i:02d}.mp4"
        subprocess.run([
            "ffmpeg", "-nostdin", "-v", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=60:duration=5",
            "-f", "lavfi", "-i", f"anoisesrc=sample_rate=48000:duration=5:seed={400 + i}",
            "-af", "volume=enable='between(t,1.0,2.0)+between(t,3.0,4.0)':volume=0",
            "-c:v", "libx265", "-preset", "ultrafast",
            "-x265-params", "pools=1:frame-threads=1:log-level=error:colorprim=9:transfer=18:colormatrix=9",
            "-tag:v", "hvc1", "-movflags", "+write_colr",
            "-pix_fmt", "yuv420p10le", "-color_trc", "arib-std-b67",
            "-color_primaries", "bt2020", "-colorspace", "bt2020nc",
            "-r", "60", "-c:a", "aac", "-ar", "48000", str(p),
        ], check=True, timeout=60)
        takes.append(_make_take_dict(i, p, seconds=5.0))
        a, b, c = f"第{i}段开头。", f"第{i}段中间。", f"第{i}段结尾。"
        transcripts.append(_make_transcript([(0.1, 0.9, a), (2.1, 2.9, b), (4.1, 4.9, c)]))
        script_parts.append(a + b + c)

    result = speech_first.build_first(
        takes, transcripts, "".join(script_parts), _spec(60, True, 20.0),
        output_dir=tmp_path / "out", media_dir=tmp_path / "media",
        project_id="p_multi60", project_revision=1, media_root=media_src,
    )
    edl = json.loads(Path(result["edlPath"]).read_text(encoding="utf-8"))
    assert len(edl["clips"]) == 18
    assert result["removed"]["pauses"] == 12
    assert result["checks"]["status"] in ("passed", "warning"), result["checks"]
    assert "audio_sync_offset" not in result["checks"]["codes"]

    report = check_spoken_output(
        Path(result["previewPath"]), edl,
        {**_spec(60, True, 20.0), "fps": 60.0, "hdr": False, "bit_depth": 8, "color_transfer": "bt709"},
    )
    syncs = [c["details"] for c in report["checks"] if c["check"] == "audio_sync"]
    assert len(syncs) == 18
    frame_ms = 1000.0 / 60.0
    # First cut boundary (clip 1) and last cut boundary (clip 17) both within 1 frame.
    assert abs(syncs[1]["offset_ms"]) <= frame_ms, syncs[1]
    assert abs(syncs[-1]["offset_ms"]) <= frame_ms, syncs[-1]
    assert abs(syncs[1]["audio_offset_ms"]) <= frame_ms, syncs[1]
    assert abs(syncs[-1]["audio_offset_ms"]) <= frame_ms, syncs[-1]
    assert abs(syncs[1]["picture_offset_ms"]) <= frame_ms, syncs[1]
    assert abs(syncs[-1]["picture_offset_ms"]) <= frame_ms, syncs[-1]


def test_same_file_non_adjacent_ranges_both_kept_in_order(tmp_path):
    src = tmp_path / "single.mp4"
    _make_take_video(src, fps=25, hdr=False, duration=6.0, silence=(2.5, 3.5), seed=301)
    takes = [
        _make_take_dict(1, src, start_ms=0, end_ms=2200, seconds=2.2),
        _make_take_dict(2, src, start_ms=3800, end_ms=6000, seconds=2.2),
    ]
    full_tr = _make_transcript([(0.2, 1.8, "第一段在这里。"), (4.0, 5.6, "第二段在后面。")])
    result = speech_first.build_first(
        takes, [full_tr, full_tr], "第一段在这里。第二段在后面。", _spec(25, False, 5.0),
        output_dir=tmp_path / "out", media_dir=tmp_path / "media",
        project_id="p_same", project_revision=1, media_root=tmp_path,
    )
    edl = json.loads(Path(result["edlPath"]).read_text(encoding="utf-8"))
    assert len(edl["clips"]) == 2
    assert edl["clips"][0]["source_start_sec"] == pytest.approx(0.0, abs=0.05)
    assert edl["clips"][0]["source_end_sec"] == pytest.approx(2.2, abs=0.05)
    assert edl["clips"][1]["source_start_sec"] == pytest.approx(3.8, abs=0.05)
    assert edl["clips"][1]["source_end_sec"] == pytest.approx(6.0, abs=0.05)
    assert [c["text"] for c in edl["captions"]] == ["第一段在这里", "第二段在后面"]
    assert [c["caption"] for c in edl["clips"]] == ["第一段在这里。", "第二段在后面。"]


def test_take_ranges_overlap_and_nothing_left(tmp_path):
    src = tmp_path / "clip.mp4"
    _make_take_video(src, fps=25, hdr=False, duration=4.0, silence=(1.5, 2.5), seed=302)
    tr = _make_transcript([(0.2, 1.2, "开头一句。"), (2.8, 3.8, "结尾一句。")])
    with pytest.raises(batch.BatchError, match="^take_ranges_overlap$"):
        batch.spoken_batch_roughcut(
            [src, src], "开头一句。结尾一句。", _spec(25, False, 4.0),
            output_dir=tmp_path / "overlap", project_id="p_ov", project_revision=1,
            transcripts=[tr, tr], ranges=[(0.0, 2.5), (2.0, 4.0)], media_root=tmp_path,
        )
    # All speech removed via empty range (only silence) -> nothing_left
    with pytest.raises(batch.BatchError, match="^nothing_left$"):
        batch.spoken_batch_roughcut(
            [src], "开头一句。", _spec(25, False, 2.0),
            output_dir=tmp_path / "empty", project_id="p_empty", project_revision=1,
            transcripts=[tr], ranges=[(1.5, 2.5)], pauses={"thresholdDb": -35, "minSeconds": 0.4, "keepSeconds": 0.12},
            media_root=tmp_path,
        )


def test_decisions_keep_longer_filler_and_stable_ids(tmp_path):
    src = tmp_path / "dec.mp4"
    # Two 1-second silences: [1.0, 2.0] and [3.0, 4.0]
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-y",
        "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=25:duration=5",
        "-f", "lavfi", "-i", "anoisesrc=sample_rate=48000:duration=5:seed=303",
        "-af", "volume=enable='between(t,1.0,2.0)+between(t,3.0,4.0)':volume=0",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-color_trc", "bt709", "-color_primaries", "bt709", "-colorspace", "bt709",
        "-r", "25", "-c:a", "aac", "-ar", "48000", str(src),
    ], check=True, timeout=60)
    takes = [_make_take_dict(1, src, seconds=5.0)]
    tr = _make_transcript([
        (0.1, 0.45, "第一句。"),
        (0.5, 0.7, "其实"),
        (0.75, 0.95, "接上。"),
        (2.1, 2.9, "第二句。"),
        (4.1, 4.9, "第三句。"),
    ])
    script = "第一句。接上。第二句。第三句。"
    base = speech_first.build_first(
        takes, [tr], script, _spec(25, False, 5.0),
        output_dir=tmp_path / "base", media_dir=tmp_path / "base_m",
        project_id="p_dec", project_revision=1, media_root=tmp_path,
    )
    pauses = [c for c in base["cuts"] if c["kind"] == "pause"]
    fillers = [c for c in base["cuts"] if c["kind"] == "filler"]
    assert len(pauses) == 2
    assert len(fillers) == 1 and fillers[0]["state"] == "kept"

    p0, p1 = pauses[0], pauses[1]
    cut_len = p0["end"] - p0["start"]
    base_ids = [c["id"] for c in base["cuts"]]

    # keep on p0 -> total duration increases by exactly cut_len; other IDs unchanged
    kept = speech_first.build_first(
        takes, [tr], script, _spec(25, False, 5.0),
        output_dir=tmp_path / "kept", media_dir=tmp_path / "kept_m",
        project_id="p_dec", project_revision=1, media_root=tmp_path,
        decisions={p0["id"]: "keep"},
    )
    assert kept["seconds"] == pytest.approx(base["seconds"] + cut_len, abs=0.05)
    assert [c["id"] for c in kept["cuts"]] == base_ids

    # longer on p0 -> total duration increases by exactly 0.2s; other IDs unchanged
    longer = speech_first.build_first(
        takes, [tr], script, _spec(25, False, 5.0),
        output_dir=tmp_path / "longer", media_dir=tmp_path / "longer_m",
        project_id="p_dec", project_revision=1, media_root=tmp_path,
        decisions={p0["id"]: "longer"},
    )
    assert longer["seconds"] == pytest.approx(base["seconds"] + 0.2, abs=0.05)
    assert [c["id"] for c in longer["cuts"]] == base_ids

    # filler cut -> total duration decreases by filler duration (0.2s)
    fcut = speech_first.build_first(
        takes, [tr], script, _spec(25, False, 5.0),
        output_dir=tmp_path / "fcut", media_dir=tmp_path / "fcut_m",
        project_id="p_dec", project_revision=1, media_root=tmp_path,
        decisions={fillers[0]["id"]: "cut"},
    )
    assert fcut["seconds"] == pytest.approx(base["seconds"] - (fillers[0]["end"] - fillers[0]["start"]), abs=0.05)
    assert next(c for c in fcut["cuts"] if c["id"] == fillers[0]["id"])["state"] == "cut"


def test_kill_during_project_build_leaves_single_clean_project_on_retry(tmp_path):
    src = tmp_path / "k.mp4"
    _make_take_video(src, fps=25, hdr=False, duration=3.0, silence=(1.0, 2.0), seed=304)
    out_dir = tmp_path / "out"
    media_dir = tmp_path / "media"
    payload = {
        "takes": [_make_take_dict(1, src, seconds=3.0)],
        "transcripts": [_make_transcript([(0.1, 0.9, "你好。"), (2.1, 2.9, "世界。")])],
        "script": "你好。世界。",
        "delivery_spec": _spec(25, False, 3.0),
        "output_dir": str(out_dir),
        "media_dir": str(media_dir),
        "media_root": str(tmp_path),
    }
    killer = tmp_path / "run_kill.py"
    killer.write_text(f"""
import json, os, signal, sys
from pathlib import Path
sys.path.insert(0, {str(SCRIPTS)!r})
from creative import speech_first
from edit_backends.editors import concat_adapter

data = json.loads(Path({str(tmp_path / 'req.json')!r}).read_text(encoding='utf-8'))
orig_gen = concat_adapter.Backend.generate_from_edl

def crash(self, **kwargs):
    proj = Path(kwargs['output_dir']) / 'concat-project'
    proj.mkdir(parents=True, exist_ok=True)
    (proj / 'partial.tmp').write_text('half', encoding='utf-8')
    os.kill(os.getpid(), signal.SIGKILL)

concat_adapter.Backend.generate_from_edl = crash
speech_first.build_first(
    data['takes'], data['transcripts'], data['script'], data['delivery_spec'],
    output_dir=Path(data['output_dir']), media_dir=Path(data['media_dir']),
    project_id='p_kill', project_revision=1, media_root=Path(data['media_root']),
)
""", encoding="utf-8")
    (tmp_path / "req.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    proc = subprocess.run([sys.executable, str(killer)], capture_output=True, timeout=60)
    assert proc.returncode == -signal.SIGKILL or proc.returncode == 128 + signal.SIGKILL
    assert (out_dir / "concat-project" / "partial.tmp").is_file()
    assert not (out_dir / "first.json").exists()

    # Re-run cleanly: half-built project is removed and replaced with exactly one complete project.
    result = speech_first.build_first(
        payload["takes"], payload["transcripts"], payload["script"], payload["delivery_spec"],
        output_dir=out_dir, media_dir=media_dir,
        project_id="p_kill", project_revision=1, media_root=tmp_path,
    )
    assert not (out_dir / "concat-project" / "partial.tmp").exists()
    assert (out_dir / "first.json").is_file()
    projects = [p for p in out_dir.iterdir() if p.is_dir() and "concat-project" in p.name]
    assert projects == [Path(result["projectDir"])]


def test_unaligned_script_cuts_only_pauses_and_notes_first_listen(tmp_path):
    src = tmp_path / "unaligned.mp4"
    _make_take_video(src, fps=25, hdr=False, duration=4.0, silence=(1.5, 2.5), seed=305)
    takes = [_make_take_dict(1, src, seconds=4.0)]
    tr = _make_transcript([
        (0.1, 0.7, "完全不同的话。"),
        (0.8, 1.4, "完全不同的话。"),
        (2.6, 3.8, "又说了别的东西。"),
    ])
    result = speech_first.build_first(
        takes, [tr], "稿子写的根本不是这些内容。", _spec(25, False, 4.0),
        output_dir=tmp_path / "out", media_dir=tmp_path / "media",
        project_id="p_un", project_revision=1, media_root=tmp_path,
    )
    assert result["removed"]["pauses"] == 1
    assert result["removed"]["retakes"] == 0
    assert result["listen"], result
    first_item = result["listen"][0]
    assert "对不上" in first_item["why"]
    assert "停顿" in first_item["why"]


def test_listen_risk_ordering_and_handled_count(tmp_path):
    src = tmp_path / "listen.mp4"
    _make_take_video(src, fps=25, hdr=False, duration=5.0, silence=(2.0, 3.0), seed=306)
    takes = [_make_take_dict(1, src, seconds=5.0)]
    # Pack fillers (>8) and a fast line (>7.5 chars/s) and a missing script sentence
    words = [
        (0.1, 0.25, "其实"),
        (0.3, 0.45, "那么"),
        (0.5, 0.65, "就是说"),
        (0.7, 0.85, "其实"),
        (0.9, 1.05, "那么"),
        (1.1, 1.25, "就是说"),
        (1.3, 1.9, "这一句话说得特别特别特别快。"),
        (3.1, 3.25, "其实"),
        (3.3, 3.45, "那么"),
        (3.5, 3.65, "就是说"),
        (3.7, 4.8, "最后再把所有内容收尾完整。"),
    ]
    tr = _make_transcript(words)
    script = "这一句话说得特别特别特别快。最后再把所有内容收尾完整。漏说一句。"
    result = speech_first.build_first(
        takes, [tr], script, _spec(25, False, 5.0),
        output_dir=tmp_path / "out", media_dir=tmp_path / "media",
        project_id="p_lis", project_revision=1, media_root=tmp_path,
    )
    listen = result["listen"]
    order = ["tail", "choppy", "retake", "missed", "fast", "filler"]
    assert sum(row["kind"] == "filler" for row in listen) == 9
    assert listen == sorted(listen, key=lambda row: (order.index(row["kind"]), row["firstAt"], row["id"]))
    assert any(item["kind"] == "missed" and item["text"] == "漏说一句。" for item in listen)
    assert any(item["kind"] == "fast" for item in listen)
    assert result["handledCount"] >= 1
    assert result["handledCount"] == len({row["id"] for row in result["cuts"] if row["state"] == "cut"})


def test_full_listen_tail_and_replayed_choices():
    entry = dict(take_no=1, range_start=0, range_end=12, source_offset=0, document={"segments": []})
    clip = dict(take_no=1, source_start_sec=0, source_end_sec=12, timeline_start_sec=0,
                timeline_end_sec=12, _tail_id="tail")
    fillers = [
        dict(id=str(i), kind="filler", take_no=1, raw_start=i, raw_end=i + 0.2,
             text="其实", state="kept")
        for i in reversed(range(10))
    ]
    meta = dict(takes=[entry], clips=[clip], cuts=fillers, alignment={"mode": "script"})
    report = {"checks": [{"check": "word_tail", "warning_codes": ["word_tail_cut"],
                          "details": {"clip_index": 0}}]}
    choices = {str(i): "keep" for i in range(9)}
    for decisions in (None, choices, choices):
        _, rows, count, _ = speech_first._build_cuts_and_listen(meta, report, decisions)
        assert [row["id"] for row in rows] == ["tail", *map(str, range(10))]
        assert {row["id"]: row["chosen"] for row in rows if row["chosen"]} == (decisions or {})
        assert count == 0

    deleted = dict(fillers[0], state="cut", cut_start=9)
    meta["cuts"] = [deleted, deleted.copy(), *fillers[1:]]
    meta["alignment"] = {"mode": "unaligned"}
    _, rows, count, _ = speech_first._build_cuts_and_listen(meta, report, {"9": "cut"})
    assert [row["kind"] for row in rows] == ["missed", "tail"] + ["filler"] * 11
    assert count == 1


def test_one_classifier_requires_explicit_filler_override():
    document = _make_transcript([(0, 0.2, "一个"), (0.3, 0.5, "其实")])
    document["segments"][0]["precision"] = "word"
    assert [hit["evidence_text"] for hit in spoken.detect_filler_candidates(document)] == ["其实"]
    assert [hit["evidence_text"] for hit in spoken.detect_filler_candidates(document, ["一个"])] == ["一个"]


def test_default_fillers_include_er_and_stay_kept(tmp_path):
    raw = _make_transcript([
        (0.1, 0.3, "嗯"),
        (0.35, 0.55, "额"),
        (0.6, 0.8, "啊"),
        (0.85, 1.05, "一个"),
        (1.1, 1.3, "呃"),
        (1.35, 1.55, "其实"),
        (1.6, 2.2, "第一句。"),
    ])
    validated = spoken.validate_transcript(raw, duration=3.0)
    hits = spoken.detect_filler_candidates(validated)
    assert [hit["evidence_text"] for hit in hits] == ["呃", "其实"]
    assert all(hit["needs_review"] and not hit["auto_cut_allowed"] and hit["cut"] is None for hit in hits)

    src = tmp_path / "er_filler.mp4"
    _make_take_video(src, fps=25, hdr=False, duration=3.0, silence=(2.4, 2.8), seed=309)
    _, meta = batch.build_batch_plan(
        [src], "第一句。", _spec(25, False, 3.0),
        project_id="p_er", project_revision=1,
        transcripts=[raw], ranges=[(0.0, 3.0)], media_root=tmp_path,
    )
    fillers = [row for row in meta["cuts"] if row["kind"] == "filler"]
    assert [row["text"] for row in fillers] == ["呃", "其实"]
    assert all(row["state"] == "kept" and not row["auto_cut_allowed"] for row in fillers)


def test_should_stop_aborts_between_steps_without_first_json(tmp_path):
    src = tmp_path / "stop.mp4"
    _make_take_video(src, fps=25, hdr=False, duration=3.0, silence=(1.0, 2.0), seed=307)
    calls = []

    def stop():
        calls.append(1)
        return len(calls) >= 2

    with pytest.raises(batch.BatchError, match="^stopped$"):
        speech_first.build_first(
            [_make_take_dict(1, src, seconds=3.0)],
            [_make_transcript([(0.1, 0.9, "第一句。"), (2.1, 2.9, "第二句。")])],
            "第一句。第二句。", _spec(25, False, 3.0),
            output_dir=tmp_path / "out", media_dir=tmp_path / "media",
            project_id="p_stop", project_revision=1, media_root=tmp_path,
            should_stop=stop,
        )
    assert not (tmp_path / "out" / "first.json").exists()
    assert not (tmp_path / "media" / "sound.m4a").exists()


def test_silence_candidates_matches_generate_suggestions(tmp_path):
    src = tmp_path / "sil.wav"
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-y",
        "-f", "lavfi", "-i", "anoisesrc=sample_rate=16000:duration=3:seed=308",
        "-af", "volume=enable='between(t,1.0,2.0)':volume=0",
        str(src),
    ], check=True, timeout=30)
    tr = _make_transcript([(0.1, 0.9, "你好。"), (2.1, 2.9, "世界。")])
    doc = spoken.validate_transcript(tr, duration=3.0)
    direct = spoken.silence_candidates(src, doc, duration=3.0, threshold_db=-35, min_silence=0.4)
    full = spoken.generate_suggestions(src, tr, threshold_db=-35, min_silence=0.4)
    assert direct == [s for s in full["suggestions"] if s["type"] == "silence"]
    padded = spoken.silence_candidates(src, doc, duration=3.0, threshold_db=-35, min_silence=0.4, keep_seconds=0.12)
    assert len(padded) == len(direct) == 1
    assert padded[0]["start"] == pytest.approx(direct[0]["start"] + 0.12, abs=1e-6)
    assert padded[0]["end"] == pytest.approx(direct[0]["end"] - 0.12, abs=1e-6)


def _make_numbered_take(path: Path, *, rate: str, duration: float, silences: list[tuple[float, float]],
                        seed: int, freq_hz: int, hdr: bool = False, vfr_drop: bool = False) -> Path:
    """Create a synthetic video with testsrc2 frame/time counter and distinct noise band per take."""
    mute_expr = "+".join(f"between(t,{a},{b})" for a, b in silences)
    a_filter = f"bandpass=f={freq_hz}:width_type=h:w={freq_hz},volume=3.0,volume=enable='{mute_expr}':volume=0"
    if hdr:
        v_codec = [
            "-c:v", "libx265", "-preset", "ultrafast",
            "-x265-params", "pools=1:frame-threads=1:log-level=error:colorprim=9:transfer=18:colormatrix=9",
            "-tag:v", "hvc1", "-movflags", "+write_colr",
            "-pix_fmt", "yuv420p10le", "-color_trc", "arib-std-b67",
            "-color_primaries", "bt2020", "-colorspace", "bt2020nc",
        ]
    else:
        v_codec = [
            "-c:v", "libx264", "-preset", "ultrafast",
            "-x264-params", "colorprim=bt709:transfer=bt709:colormatrix=bt709",
            "-pix_fmt", "yuv420p", "-color_trc", "bt709",
            "-color_primaries", "bt709", "-colorspace", "bt709",
        ]
    cmd = [
        "ffmpeg", "-nostdin", "-v", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc2=size=160x90:rate={rate}:duration={duration}",
        "-f", "lavfi", "-i", f"anoisesrc=sample_rate=48000:duration={duration}:seed={seed}",
        "-af", a_filter,
    ]
    if vfr_drop:
        # Deterministically drop ~30% of frames while keeping original PTS -> true VFR.
        cmd.extend(["-vf", "select='gt(mod(n*7,10),2)'", "-fps_mode", "vfr"])
    else:
        cmd.extend(["-r", rate])
    cmd.extend([*v_codec, "-c:a", "aac", "-ar", "48000", str(path)])
    subprocess.run(cmd, check=True, timeout=60)
    return path


def _assert_words_intact(edl: dict, takes: list[dict], transcripts: list[dict]) -> None:
    for idx, tr in enumerate(transcripts, 1):
        take_clips = [c for c in edl["clips"] if c.get("take_no") == idx]
        assert take_clips, f"missing clips for take {idx}"
        for w in tr["segments"][0]["words"]:
            assert any(
                c["source_start_sec"] <= w["start"] + 1e-6 and w["end"] <= c["source_end_sec"] + 1e-6
                for c in take_clips
            ), f"word cut in take {idx}: {w}"


@pytest.mark.parametrize("rate_str,fps_frac", [
    ("30000/1001", Fraction(30000, 1001)),
    ("60000/1001", Fraction(60000, 1001)),
    ("24000/1001", Fraction(24000, 1001)),
])
def test_ntsc_six_takes_two_pauses_check_passed(tmp_path, rate_str, fps_frac):
    """29.97 / 59.94 / 23.976: 6 takes x 2 pauses (18 clips), first/mid/last cuts <= 1 frame, QA passed."""
    from creative.review_output_video import check_spoken_output

    media_src = tmp_path / "src"
    media_src.mkdir()
    takes, transcripts, script_parts = [], [], []
    freqs = (600, 900, 1200, 1500, 1800, 2100)
    for i, freq in enumerate(freqs, 1):
        p = media_src / f"ntsc-{i:02d}.mp4"
        _make_numbered_take(p, rate=rate_str, duration=5.0, silences=[(1.0, 2.0), (3.0, 4.0)],
                            seed=500 + i, freq_hz=freq)
        takes.append(_make_take_dict(i, p, seconds=5.0))
        a, b, c = f"第{i}段开头。", f"第{i}段中间。", f"第{i}段结尾。"
        transcripts.append(_make_transcript([(0.1, 0.9, a), (2.1, 2.9, b), (4.1, 4.9, c)]))
        script_parts.append(a + b + c)

    spec = {
        "fps": float(fps_frac), "hdr": False, "bit_depth": 8, "color_transfer": "bt709",
        "target_duration_sec": 20.0, "subtitle_mode": "editable",
    }
    result = speech_first.build_first(
        takes, transcripts, "".join(script_parts), spec,
        output_dir=tmp_path / "out", media_dir=tmp_path / "media",
        project_id="p_ntsc", project_revision=1, media_root=media_src,
    )
    edl = json.loads(Path(result["edlPath"]).read_text(encoding="utf-8"))
    assert len(edl["clips"]) == 18
    assert result["removed"]["pauses"] == 12
    _assert_words_intact(edl, takes, transcripts)

    report = check_spoken_output(Path(result["previewPath"]), edl, spec)
    assert report["status"] == "passed", report
    syncs = [c["details"] for c in report["checks"] if c["check"] == "audio_sync"]
    assert len(syncs) == 18
    frame_ms = 1000.0 / float(fps_frac)
    max_err = max(abs(s["offset_ms"]) for s in syncs)
    print(f"NTSC {rate_str} max_offset_ms={max_err:.3f} (1 frame={frame_ms:.3f}ms)")
    for idx in (1, 9, 17):
        s = syncs[idx]
        assert abs(s["offset_ms"]) <= frame_ms, (rate_str, idx, s)
        assert abs(s["audio_offset_ms"]) <= frame_ms, (rate_str, idx, s)
        assert abs(s["picture_offset_ms"]) <= frame_ms, (rate_str, idx, s)


def test_mixed_frame_rates_six_takes_match_edl_and_every_cut(tmp_path):
    """Mix 30, 60, 25, 59.94, 30, 60 fps takes on one output frame grid (30 fps)."""
    from creative.review_output_video import check_spoken_output

    media_src = tmp_path / "src"
    media_src.mkdir()
    rates = ["30", "60", "25", "60000/1001", "30", "60"]
    freqs = (600, 900, 1200, 1500, 1800, 2100)
    takes, transcripts, script_parts = [], [], []
    for i, (rate_str, freq) in enumerate(zip(rates, freqs), 1):
        p = media_src / f"mix-{i:02d}.mp4"
        _make_numbered_take(p, rate=rate_str, duration=4.0, silences=[(1.2, 2.2)],
                            seed=600 + i, freq_hz=freq)
        takes.append(_make_take_dict(i, p, seconds=4.0))
        a, b = f"混剪{i}前半。", f"混剪{i}后半。"
        transcripts.append(_make_transcript([(0.1, 1.0, a), (2.4, 3.8, b)]))
        script_parts.append(a + b)

    spec = {
        "fps": 30.0, "hdr": False, "bit_depth": 8, "color_transfer": "bt709",
        "target_duration_sec": 18.0, "subtitle_mode": "editable",
    }
    result = speech_first.build_first(
        takes, transcripts, "".join(script_parts), spec,
        output_dir=tmp_path / "out", media_dir=tmp_path / "media",
        project_id="p_mix", project_revision=1, media_root=media_src,
    )
    edl = json.loads(Path(result["edlPath"]).read_text(encoding="utf-8"))
    assert len(edl["clips"]) == 12
    _assert_words_intact(edl, takes, transcripts)

    p_info = batch.probe_media(Path(result["previewPath"]))
    v_stream = next(s for s in p_info["streams"] if s["codec_type"] == "video")
    a_stream = next(s for s in p_info["streams"] if s["codec_type"] == "audio")
    one_frame = 1.0 / 30.0
    assert abs(float(v_stream["duration"]) - edl["duration_sec"]) <= one_frame
    assert abs(float(a_stream["duration"]) - edl["duration_sec"]) <= one_frame

    report = check_spoken_output(Path(result["previewPath"]), edl, spec)
    assert report["status"] in ("passed", "warning"), report
    assert "audio_sync_offset" not in report["error_codes"], report
    syncs = [c["details"] for c in report["checks"] if c["check"] == "audio_sync"]
    assert len(syncs) == 12
    frame_ms = 1000.0 / 30.0
    max_err = max(abs(s["offset_ms"]) for s in syncs)
    print(f"MIXED max_offset_ms={max_err:.3f} (1 frame={frame_ms:.3f}ms)")
    for s in syncs:
        assert abs(s["offset_ms"]) <= frame_ms, s
        assert abs(s["audio_offset_ms"]) <= frame_ms, s
        assert abs(s["picture_offset_ms"]) <= frame_ms, s


def test_vfr_dropped_frames_match_by_time_within_one_frame(tmp_path):
    """VFR source with 30% frames dropped (avg != nominal): every cut stays within 1 frame by time."""
    from creative.review_output_video import check_spoken_output

    media_src = tmp_path / "src"
    media_src.mkdir()
    src = media_src / "vfr.mp4"
    _make_numbered_take(src, rate="30", duration=5.0, silences=[(1.0, 2.0), (3.0, 4.0)],
                        seed=701, freq_hz=1100, vfr_drop=True)
    v_info = batch.probe_media(src)
    v_stream = next(s for s in v_info["streams"] if s["codec_type"] == "video")
    avg_fps = float(Fraction(v_stream["avg_frame_rate"]))
    assert abs(avg_fps - 30.0) > 2.0, f"expected real VFR, got avg_frame_rate={avg_fps}"

    takes = [_make_take_dict(1, src, seconds=5.0)]
    tr = _make_transcript([(0.1, 0.9, "掉帧开头。"), (2.1, 2.9, "掉帧中间。"), (4.1, 4.9, "掉帧结尾。")])
    spec = {
        "fps": 30.0, "hdr": False, "bit_depth": 8, "color_transfer": "bt709",
        "target_duration_sec": 3.5, "subtitle_mode": "editable",
    }
    result = speech_first.build_first(
        takes, [tr], "掉帧开头。掉帧中间。掉帧结尾。", spec,
        output_dir=tmp_path / "out", media_dir=tmp_path / "media",
        project_id="p_vfr", project_revision=1, media_root=media_src,
    )
    edl = json.loads(Path(result["edlPath"]).read_text(encoding="utf-8"))
    assert len(edl["clips"]) == 3
    _assert_words_intact(edl, takes, [tr])

    report = check_spoken_output(Path(result["previewPath"]), edl, spec)
    assert report["status"] in ("passed", "warning"), report
    assert "audio_sync_offset" not in report["error_codes"], report
    syncs = [c["details"] for c in report["checks"] if c["check"] == "audio_sync"]
    assert len(syncs) == 3
    frame_ms = 1000.0 / 30.0
    max_err = max(abs(s["offset_ms"]) for s in syncs)
    print(f"VFR avg_fps={avg_fps:.2f} max_offset_ms={max_err:.3f} (1 frame={frame_ms:.3f}ms)")
    for s in syncs:
        assert abs(s["offset_ms"]) <= frame_ms, s
        assert abs(s["audio_offset_ms"]) <= frame_ms, s
        assert abs(s["picture_offset_ms"]) <= frame_ms, s


def test_vfr_shifted_picture_two_frames_is_rejected(tmp_path):
    """Negative proof: delaying preview picture by 2 frames on a VFR source must fail audio_sync_offset."""
    from creative.review_output_video import check_spoken_output

    media_src = tmp_path / "src"
    media_src.mkdir()
    src = media_src / "vfr_pic.mp4"
    _make_numbered_take(src, rate="30", duration=5.0, silences=[(1.0, 2.0), (3.0, 4.0)],
                        seed=702, freq_hz=1100, vfr_drop=True)
    takes = [_make_take_dict(1, src, seconds=5.0)]
    tr = _make_transcript([(0.1, 0.9, "掉帧开头。"), (2.1, 2.9, "掉帧中间。"), (4.1, 4.9, "掉帧结尾。")])
    spec = {
        "fps": 30.0, "hdr": False, "bit_depth": 8, "color_transfer": "bt709",
        "target_duration_sec": 3.5, "subtitle_mode": "editable",
    }
    result = speech_first.build_first(
        takes, [tr], "掉帧开头。掉帧中间。掉帧结尾。", spec,
        output_dir=tmp_path / "out", media_dir=tmp_path / "media",
        project_id="p_vfr_pic", project_revision=1, media_root=media_src,
    )
    edl = json.loads(Path(result["edlPath"]).read_text(encoding="utf-8"))
    shifted = tmp_path / "shifted_pic.mp4"
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-y",
        "-i", str(result["previewPath"]),
        "-vf", "tpad=start=2:start_mode=clone",
        "-r", "30", "-c:v", "libx264", "-preset", "ultrafast",
        "-pix_fmt", "yuv420p", "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
        "-c:a", "copy", str(shifted),
    ], check=True, timeout=60)
    report = check_spoken_output(shifted, edl, spec)
    assert "audio_sync_offset" in report["error_codes"], report


def test_vfr_shifted_audio_40ms_is_rejected(tmp_path):
    """Negative proof: delaying preview audio by 40 ms on a VFR source must fail audio_sync_offset."""
    from creative.review_output_video import check_spoken_output

    media_src = tmp_path / "src"
    media_src.mkdir()
    src = media_src / "vfr_aud.mp4"
    _make_numbered_take(src, rate="30", duration=5.0, silences=[(1.0, 2.0), (3.0, 4.0)],
                        seed=703, freq_hz=1100, vfr_drop=True)
    takes = [_make_take_dict(1, src, seconds=5.0)]
    tr = _make_transcript([(0.1, 0.9, "掉帧开头。"), (2.1, 2.9, "掉帧中间。"), (4.1, 4.9, "掉帧结尾。")])
    spec = {
        "fps": 30.0, "hdr": False, "bit_depth": 8, "color_transfer": "bt709",
        "target_duration_sec": 3.5, "subtitle_mode": "editable",
    }
    result = speech_first.build_first(
        takes, [tr], "掉帧开头。掉帧中间。掉帧结尾。", spec,
        output_dir=tmp_path / "out", media_dir=tmp_path / "media",
        project_id="p_vfr_aud", project_revision=1, media_root=media_src,
    )
    edl = json.loads(Path(result["edlPath"]).read_text(encoding="utf-8"))
    shifted = tmp_path / "shifted_aud.mp4"
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-y",
        "-i", str(result["previewPath"]),
        "-af", "adelay=40:all=1",
        "-c:v", "copy", "-c:a", "aac", "-ar", "48000", str(shifted),
    ], check=True, timeout=60)
    report = check_spoken_output(shifted, edl, spec)
    assert "audio_sync_offset" in report["error_codes"], report


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def test_render_preview_and_sound_stop_kills_real_ffmpeg_and_removes_temp_files(tmp_path, monkeypatch):
    import shutil
    import threading
    import time

    media_src = tmp_path / "src"
    media_src.mkdir()
    src = media_src / "take.mp4"
    _make_numbered_take(src, rate="25", duration=2.0, silences=[(0.5, 0.8)], seed=801, freq_hz=880)
    real_ffmpeg = shutil.which("ffmpeg")
    assert real_ffmpeg

    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    marker = tmp_path / "ff.pid"
    wrapper = fake_bin / "ffmpeg"
    wrapper.write_text(
        f"""#!/usr/bin/env python3
import os, sys, time
from pathlib import Path
args = sys.argv[1:]
Path({str(marker)!r}).write_text(str(os.getpid()))
Path(args[-1]).write_bytes(b"partial")
time.sleep(60)
""",
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}")

    out_dir = tmp_path / "media-out"
    clips = [{"source_file": str(src), "source_start_sec": 0.0, "source_end_sec": 1.0}]
    stop_p = threading.Event()

    def trigger_when_seen():
        deadline = time.monotonic() + 5.0
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        stop_p.set()

    threading.Thread(target=trigger_when_seen, daemon=True).start()
    t0 = time.monotonic()
    with pytest.raises(batch.BatchError) as exc_p:
        speech_first._render_preview(clips, out_dir / "first.mp4", fps_rate=Fraction(25, 1), should_stop=stop_p.is_set)
    assert exc_p.value.code == "stopped"
    assert (time.monotonic() - t0) < 5.0
    assert not _pid_alive(int(marker.read_text(encoding="utf-8").strip()))
    assert list(out_dir.iterdir()) == []

    marker.unlink()
    entries = [{"path": str(src), "range_start": 0.0, "range_end": 1.0}]
    stop_s = threading.Event()

    def trigger_sound():
        deadline = time.monotonic() + 5.0
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        stop_s.set()

    threading.Thread(target=trigger_sound, daemon=True).start()
    t1 = time.monotonic()
    with pytest.raises(batch.BatchError) as exc_s:
        speech_first._render_sound(entries, out_dir / "sound.m4a", should_stop=stop_s.is_set)
    assert exc_s.value.code == "stopped"
    assert (time.monotonic() - t1) < 5.0
    assert not _pid_alive(int(marker.read_text(encoding="utf-8").strip()))
    assert list(out_dir.iterdir()) == []


def test_render_preview_and_sound_timeout_scales_with_duration(tmp_path, monkeypatch):
    import media as media_mod

    media_src = tmp_path / "src"
    media_src.mkdir()
    src = media_src / "take.mp4"
    _make_numbered_take(src, rate="25", duration=1.5, silences=[(0.5, 0.8)], seed=802, freq_hz=770)

    seen_timeouts: list[float] = []

    def fake_run(cmd, *, timeout, should_stop=None, **kwargs):
        seen_timeouts.append(timeout)
        Path(cmd[-1]).write_bytes(b"ok")
        return subprocess.CompletedProcess(list(cmd), 0, b"", b"")

    monkeypatch.setattr(media_mod, "run_until_stopped", fake_run)
    speech_first._render_preview(
        [{"source_file": str(src), "source_start_sec": 0.0, "source_end_sec": 3600.0}],
        tmp_path / "out" / "first.mp4",
        fps_rate=Fraction(25, 1),
    )
    assert seen_timeouts[-1] == 14400.0

    speech_first._render_sound(
        [{"path": str(src), "range_start": 0.0, "range_end": 3600.0}],
        tmp_path / "out" / "sound.m4a",
    )
    assert seen_timeouts[-1] == 14400.0

    speech_first._render_sound(
        [{"path": str(src), "range_start": 0.0, "range_end": 10.0}],
        tmp_path / "out" / "sound2.m4a",
    )
    assert seen_timeouts[-1] == 600.0


def test_tail_longer_stable_id_keep_revert_and_unextendable_cases(tmp_path):
    """Tail longer extends clip end by 0.2s, keeps stable id/row after warning clears, reverts on keep, and marks unextendable cases."""
    # Case 1: extendable tail before a pause cut (retake boundary cap keeps tail inside pause gap).
    src = tmp_path / "tail_retake.mp4"
    _make_take_video(src, fps=25, hdr=False, duration=6.0, silence=(1.0, 2.0), seed=901)
    takes = [_make_take_dict(1, src, seconds=6.0)]
    tr = _make_transcript([
        (0.10, 0.98, "第一句说清楚。"),
        (2.10, 2.80, "第二句讲重点。"),
        (3.00, 3.80, "第二句讲重点。"),
        (3.90, 4.20, "就是说"),
        (4.30, 5.20, "第三句收好尾。"),
    ])
    script = "第一句说清楚。第二句讲重点。第三句收好尾。"
    spec = {**_spec(25, False, 6.0), "word_tail_sec": 0.2}

    v1 = speech_first.build_first(
        takes, [tr], script, spec,
        output_dir=tmp_path / "v1", media_dir=tmp_path / "v1_m",
        project_id="p_tail", project_revision=1, media_root=tmp_path,
    )
    v1_tail = next((x for x in v1["listen"] if x["kind"] == "tail"), None)
    v1_filler = next((x for x in v1["listen"] if x["kind"] == "filler"), None)
    v1_retake = next((x for x in v1["listen"] if x["kind"] == "retake"), None)
    assert v1_tail is not None, v1["listen"]
    assert v1_filler is not None, v1["listen"]
    assert v1_retake is not None, v1["listen"]
    assert v1_tail["why"] == "最后一个字像被切掉了"
    assert v1_tail["actions"] == ["keep", "longer"]
    assert v1_tail["chosen"] is None
    assert v1_filler["why"] == "像口水词，也可能是你的语气"
    assert v1_retake["why"] == "两遍都清楚，默认留后一遍"
    v1_edl = json.loads(Path(v1["edlPath"]).read_text(encoding="utf-8"))

    # v2: choose longer on tail -> extends by 0.2s, warning clears, row & id stay with chosen="longer".
    v2 = speech_first.build_first(
        takes, [tr], script, spec,
        output_dir=tmp_path / "v2", media_dir=tmp_path / "v2_m",
        project_id="p_tail", project_revision=1, media_root=tmp_path,
        decisions={v1_tail["id"]: "longer"},
    )
    v2_edl = json.loads(Path(v2["edlPath"]).read_text(encoding="utf-8"))
    assert v2_edl["clips"][0]["source_end_sec"] == pytest.approx(v1_edl["clips"][0]["source_end_sec"] + 0.2, abs=0.042)
    assert v2_edl["clips"][1]["source_start_sec"] == v1_edl["clips"][1]["source_start_sec"]
    assert v2["seconds"] == pytest.approx(v1["seconds"] + 0.2, abs=0.042)
    assert "word_tail_cut" not in v2["checks"]["codes"]
    v2_tail = next((x for x in v2["listen"] if x["id"] == v1_tail["id"]), None)
    assert v2_tail is not None, v2["listen"]
    assert v2_tail["kind"] == "tail"
    assert v2_tail["chosen"] == "longer"
    assert v2_tail["actions"] == ["keep", "longer"]
    assert v2_tail["why"] == "最后一个字像被切掉了"

    # v2b: re-edit again with filler cut -> tail id still unchanged and chosen="longer".
    v2b = speech_first.build_first(
        takes, [tr], script, spec,
        output_dir=tmp_path / "v2b", media_dir=tmp_path / "v2b_m",
        project_id="p_tail", project_revision=1, media_root=tmp_path,
        decisions={v1_tail["id"]: "longer", v1_filler["id"]: "cut"},
    )
    v2b_tail = next((x for x in v2b["listen"] if x["id"] == v1_tail["id"]), None)
    assert v2b_tail is not None and v2b_tail["chosen"] == "longer"
    assert next(c for c in v2b["cuts"] if c["id"] == v1_filler["id"])["state"] == "cut"

    # v3: switch tail back to keep -> identical clips to v1!
    v3 = speech_first.build_first(
        takes, [tr], script, spec,
        output_dir=tmp_path / "v3", media_dir=tmp_path / "v3_m",
        project_id="p_tail", project_revision=1, media_root=tmp_path,
        decisions={v1_tail["id"]: "keep"},
    )
    v3_edl = json.loads(Path(v3["edlPath"]).read_text(encoding="utf-8"))
    assert v3_edl["clips"] == v1_edl["clips"]
    assert v3["seconds"] == v1["seconds"]
    v3_tail = next((x for x in v3["listen"] if x["id"] == v1_tail["id"]), None)
    assert v3_tail is not None and v3_tail["chosen"] == "keep"

    # Case 2: video ends at clip end (录像到头) -> why="后面没有画面可以放长了", actions=["keep"], unchanged on longer.
    src_end = tmp_path / "tail_end.mp4"
    _make_take_video(src_end, fps=25, hdr=False, duration=3.0, silence=(0.0, 0.05), seed=902)
    takes_end = [_make_take_dict(1, src_end, seconds=3.0)]
    tr_end = _make_transcript([(0.10, 2.98, "这一句一直说到录像结尾。")])
    e1 = speech_first.build_first(
        takes_end, [tr_end], "这一句一直说到录像结尾。", _spec(25, False, 3.0),
        output_dir=tmp_path / "e1", media_dir=tmp_path / "e1_m",
        project_id="p_end", project_revision=1, media_root=tmp_path,
    )
    e1_tail = next((x for x in e1["listen"] if x["kind"] == "tail"), None)
    assert e1_tail is not None, e1["listen"]
    assert e1_tail["why"] == "后面没有画面可以放长了"
    assert e1_tail["actions"] == ["keep"]
    e2 = speech_first.build_first(
        takes_end, [tr_end], "这一句一直说到录像结尾。", _spec(25, False, 3.0),
        output_dir=tmp_path / "e2", media_dir=tmp_path / "e2_m",
        project_id="p_end", project_revision=1, media_root=tmp_path,
        decisions={e1_tail["id"]: "longer"},
    )
    assert json.loads(Path(e2["edlPath"]).read_text(encoding="utf-8"))["clips"] == json.loads(
        Path(e1["edlPath"]).read_text(encoding="utf-8")
    )["clips"]

    # Case 3: adjacent next range on same video (紧挨着下一段) -> why="后面没有画面可以放长了", actions=["keep"].
    src_adj = tmp_path / "tail_adj.mp4"
    _make_take_video(src_adj, fps=25, hdr=False, duration=4.0, silence=(0.0, 0.05), seed=903)
    takes_adj = [
        _make_take_dict(1, src_adj, start_ms=0, end_ms=2000, seconds=2.0),
        _make_take_dict(2, src_adj, start_ms=2000, end_ms=4000, seconds=2.0),
    ]
    tr_adj = _make_transcript([
        (0.10, 1.98, "第一段说到边界。"),
        (2.10, 3.50, "第二段紧接着开始。"),
    ])
    a1 = speech_first.build_first(
        takes_adj, [tr_adj, tr_adj], "第一段说到边界。第二段紧接着开始。", _spec(25, False, 4.0),
        output_dir=tmp_path / "a1", media_dir=tmp_path / "a1_m",
        project_id="p_adj", project_revision=1, media_root=tmp_path,
    )
    a1_tail = next((x for x in a1["listen"] if x["kind"] == "tail" and x["takeNo"] == 1), None)
    assert a1_tail is not None, a1["listen"]
    assert a1_tail["why"] == "后面没有画面可以放长了"
    assert a1_tail["actions"] == ["keep"]
    a2 = speech_first.build_first(
        takes_adj, [tr_adj, tr_adj], "第一段说到边界。第二段紧接着开始。", _spec(25, False, 4.0),
        output_dir=tmp_path / "a2", media_dir=tmp_path / "a2_m",
        project_id="p_adj", project_revision=1, media_root=tmp_path,
        decisions={a1_tail["id"]: "longer"},
    )
    assert json.loads(Path(a2["edlPath"]).read_text(encoding="utf-8"))["clips"] == json.loads(
        Path(a1["edlPath"]).read_text(encoding="utf-8")
    )["clips"]

    # Case 4: pause after clip is < 0.2s -> yields full pause (< 0.2s) without moving next clip.
    src_sp = tmp_path / "tail_short_pause.mp4"
    _make_take_video(src_sp, fps=25, hdr=False, duration=3.5, silence=(1.0, 1.44), seed=904)
    takes_sp = [_make_take_dict(1, src_sp, seconds=3.5)]
    tr_sp = _make_transcript([
        (0.10, 0.95, "前一句。"),
        (1.50, 3.00, "后一句。"),
    ])
    sp1 = speech_first.build_first(
        takes_sp, [tr_sp], "前一句。后一句。", _spec(25, False, 3.5),
        output_dir=tmp_path / "sp1", media_dir=tmp_path / "sp1_m",
        project_id="p_sp", project_revision=1, media_root=tmp_path,
    )
    sp1_edl = json.loads(Path(sp1["edlPath"]).read_text(encoding="utf-8"))
    gap = sp1_edl["clips"][1]["source_start_sec"] - sp1_edl["clips"][0]["source_end_sec"]
    assert 0.04 <= gap < 0.2
    sp_tail_id = batch.compute_tail_id(
        batch.compute_take_key(takes_sp[0]["sha256"], None, None),
        sp1_edl["clips"][0]["source_end_sec"],
    )
    sp2 = speech_first.build_first(
        takes_sp, [tr_sp], "前一句。后一句。", _spec(25, False, 3.5),
        output_dir=tmp_path / "sp2", media_dir=tmp_path / "sp2_m",
        project_id="p_sp", project_revision=1, media_root=tmp_path,
        decisions={sp_tail_id: "longer"},
    )
    sp2_edl = json.loads(Path(sp2["edlPath"]).read_text(encoding="utf-8"))
    assert sp2_edl["clips"][0]["source_end_sec"] == pytest.approx(sp1_edl["clips"][1]["source_start_sec"], abs=0.002)
    assert sp2_edl["clips"][1]["source_start_sec"] == sp1_edl["clips"][1]["source_start_sec"]
    assert sp2["seconds"] == pytest.approx(sp1["seconds"] + gap, abs=0.002)


def test_tail_longer_frame_alignment_at_25_2997_60_fps(tmp_path):
    """Tail longer works cleanly at 25, 29.97, and 60 fps with frame-aligned clip boundaries."""
    tr = _make_transcript([
        (0.10, 0.98, "第一句说清楚。"),
        (2.10, 3.20, "第二句讲重点。"),
    ])
    script = "第一句说清楚。第二句讲重点。"
    for idx, (fps_val, rate_str) in enumerate(((25, "25"), (29.97, "30000/1001"), (60, "60")), 1):
        src = tmp_path / f"fps_{idx}.mp4"
        _make_numbered_take(src, rate=rate_str, duration=4.0, silences=[(1.0, 2.0)], seed=910 + idx, freq_hz=700)
        takes = [_make_take_dict(1, src, seconds=4.0)]
        spec = {
            "fps": fps_val, "hdr": False, "bit_depth": 8, "color_transfer": "bt709",
            "target_duration_sec": 4.0, "subtitle_mode": "editable", "word_tail_sec": 0.2,
        }
        v1 = speech_first.build_first(
            takes, [tr], script, spec,
            output_dir=tmp_path / f"f{idx}_v1", media_dir=tmp_path / f"f{idx}_m1",
            project_id=f"p_fps_{idx}", project_revision=1, media_root=tmp_path,
        )
        v1_tail = next((x for x in v1["listen"] if x["kind"] == "tail"), None)
        assert v1_tail is not None, (fps_val, v1["listen"])
        v1_edl = json.loads(Path(v1["edlPath"]).read_text(encoding="utf-8"))

        v2 = speech_first.build_first(
            takes, [tr], script, spec,
            output_dir=tmp_path / f"f{idx}_v2", media_dir=tmp_path / f"f{idx}_m2",
            project_id=f"p_fps_{idx}", project_revision=1, media_root=tmp_path,
            decisions={v1_tail["id"]: "longer"},
        )
        v2_edl = json.loads(Path(v2["edlPath"]).read_text(encoding="utf-8"))
        fps_rate = batch.resolve_output_fps_rate(spec, src)
        frame_sec = 1.0 / float(fps_rate)
        assert v2_edl["clips"][0]["source_end_sec"] - v1_edl["clips"][0]["source_end_sec"] == pytest.approx(
            0.2, abs=frame_sec + 0.002
        )
        assert v2_edl["clips"][1]["source_start_sec"] == v1_edl["clips"][1]["source_start_sec"]
        assert v2["checks"]["status"] != "failed", v2["checks"]
        assert "speed_exceeded" not in v2["checks"]["codes"]
        for clip in v2_edl["clips"]:
            # Source start/end sit within 2ms of an integer frame tick.
            s_frames = clip["source_start_sec"] * float(fps_rate)
            e_frames = clip["source_end_sec"] * float(fps_rate)
            assert abs(s_frames - round(s_frames)) <= 0.08, (fps_val, clip)
            assert abs(e_frames - round(e_frames)) <= 0.08, (fps_val, clip)


def test_listen_why_copy_matches_spec_and_forbids_jargon(tmp_path):
    """All listen why strings use plain Chinese spec copy without '剪点' or '阈值'."""
    src = tmp_path / "copy.mp4"
    _make_take_video(src, fps=25, hdr=False, duration=6.5, silence=(1.0, 2.0), seed=920)
    takes = [_make_take_dict(1, src, seconds=6.5)]
    tr = _make_transcript([
        (0.10, 0.35, "其实"),
        (0.40, 0.98, "第一句说清楚。"),
        (2.10, 2.90, "第二句讲重点。"),
        (3.00, 3.80, "第二句讲重点。"),
        (3.90, 4.40, "这一句话说得特别特别特别快。"),
        (4.50, 5.70, "最后一句正常说完。"),
    ])
    script = "第一句说清楚。第二句讲重点。这一句话说得特别特别特别快。最后一句正常说完。还有一句没说到。"
    res = speech_first.build_first(
        takes, [tr], script, {**_spec(25, False, 6.5), "word_tail_sec": 0.2},
        output_dir=tmp_path / "out", media_dir=tmp_path / "media",
        project_id="p_copy", project_revision=1, media_root=tmp_path,
    )
    by_kind = {}
    for row in res["listen"]:
        by_kind.setdefault(row["kind"], []).append(row)
        assert "剪点" not in row["why"], row
        assert "阈值" not in row["why"], row
    assert by_kind["filler"][0]["why"] == "像口水词，也可能是你的语气"
    assert by_kind["tail"][0]["why"] == "最后一个字像被切掉了"
    assert by_kind["retake"][0]["why"] == "两遍都清楚，默认留后一遍"


def test_cuts_listen_consistency_retake_first_at_and_actions(tmp_path):
    """cuts[]/listen[] share exact fields/actions; retake firstAt tracks kept pass while again stays pass 2."""
    take1 = _make_take_video(tmp_path / "t1.mp4", fps=25, hdr=False, duration=5.0, silence=(3.2, 4.2), seed=931)
    take2 = _make_take_video(tmp_path / "t2.mp4", fps=25, hdr=False, duration=4.0, silence=(0.0, 0.05), seed=932)
    takes = [
        _make_take_dict(1, take1, seconds=5.0),
        _make_take_dict(2, take2, seconds=4.0),
    ]
    tr1 = _make_transcript([
        (0.10, 0.40, "其实"),
        (0.45, 1.00, "第一句开头。"),
        (1.10, 1.80, "第二句讲重点。"),
        (1.90, 3.00, "顺便插一句闲话。"),
        (4.30, 4.85, "这里接着闲聊。"),
    ])
    tr2 = _make_transcript([
        (0.20, 0.90, "第二句讲重点。"),
        (1.10, 2.00, "最后一句收尾。"),
        (2.10, 2.60, "半句重说"),
        (2.70, 3.80, "半句重说补全。"),
    ])
    script = "第一句开头。第二句讲重点。最后一句收尾。半句重说补全。"
    spec = _spec(25, False, 9.0)

    def _assert_cuts_listen_sync(res: dict) -> None:
        cut_by_id = {c["id"]: c for c in res["cuts"]}
        shared_keys = (
            "id", "kind", "takeNo", "start", "end", "at", "firstAt",
            "text", "state", "again", "actions", "chosen",
        )
        for row in res["cuts"]:
            assert set(row.keys()) == set(shared_keys)
            if row["kind"] == "pause":
                assert row["actions"] == ["cut", "keep", "longer"]
            elif row["kind"] == "filler":
                assert row["actions"] == ["cut", "keep"]
            elif row["kind"] == "retake":
                assert row["actions"] in (["first", "cut", "twice"], ["keep", "cut", "twice"], ["keep", "cut"])
        for lrow in res["listen"]:
            if lrow["id"] in cut_by_id:
                crow = cut_by_id[lrow["id"]]
                for k in shared_keys:
                    assert lrow[k] == crow[k], (k, lrow, crow)
            elif lrow["kind"] in ("choppy", "fast", "missed"):
                assert lrow["actions"] == []
            elif lrow["kind"] == "tail":
                assert lrow["actions"] in (["keep", "longer"], ["keep"])

    # 1) Default (pass 1 cut, pass 2 kept)
    base = speech_first.build_first(
        takes, [tr1, tr2], script, spec,
        output_dir=tmp_path / "base", media_dir=tmp_path / "base_m",
        project_id="p_u07", project_revision=1, media_root=tmp_path,
    )
    _assert_cuts_listen_sync(base)
    ret = next(c for c in base["listen"] if c["kind"] == "retake" and "第二句讲重点" in c["text"])
    ineli = next(c for c in base["cuts"] if c["kind"] == "retake" and "半句重说" in c["text"])
    assert ret["actions"] == ["first", "cut", "twice"]
    assert ret["chosen"] is None
    assert ret["again"] is not None and ret["again"]["takeNo"] == 2
    assert ret["again"]["start"] == pytest.approx(0.2, abs=0.01)
    assert ineli["actions"] == ["keep", "cut", "twice"]  # can_choose_first=False -> no "first"
    assert base["effectiveDecisions"] == {}
    assert ret["id"] in base["retakeBindings"]
    assert ineli["id"] not in base["retakeBindings"]

    base_edl = json.loads(Path(base["edlPath"]).read_text(encoding="utf-8"))
    take2_clip_base = next(c for c in base_edl["clips"] if c["take_no"] == 2)
    expected_pass2_tl = round(take2_clip_base["timeline_start_sec"] + (0.2 - take2_clip_base["source_start_sec"]), 3)
    assert ret["firstAt"] == pytest.approx(expected_pass2_tl, abs=0.04)

    # 2) Explicit "cut": same as default, firstAt still points to pass 2
    cut_res = speech_first.build_first(
        takes, [tr1, tr2], script, spec,
        output_dir=tmp_path / "cut", media_dir=tmp_path / "cut_m",
        project_id="p_u07", project_revision=1, media_root=tmp_path,
        decisions={ret["id"]: "cut"},
        retake_bindings=base["retakeBindings"],
    )
    _assert_cuts_listen_sync(cut_res)
    ret_cut = next(c for c in cut_res["listen"] if c["id"] == ret["id"])
    assert ret_cut["chosen"] == "cut"
    assert ret_cut["firstAt"] == pytest.approx(ret["firstAt"], abs=0.002)
    assert ret_cut["again"] == ret["again"]
    assert cut_res["effectiveDecisions"] == {ret["id"]: "cut"}

    # 3) "first": pass 1 kept, pass 2 cut; firstAt points to pass 1; again stays pass 2!
    first_res = speech_first.build_first(
        takes, [tr1, tr2], script, spec,
        output_dir=tmp_path / "first", media_dir=tmp_path / "first_m",
        project_id="p_u07", project_revision=1, media_root=tmp_path,
        decisions={ret["id"]: "first"},
        retake_bindings=base["retakeBindings"],
    )
    _assert_cuts_listen_sync(first_res)
    ret_first = next(c for c in first_res["listen"] if c["id"] == ret["id"])
    assert ret_first["chosen"] == "first"
    assert ret_first["actions"] == ["first", "cut", "twice"]
    assert ret_first["again"] == ret["again"]
    first_edl = json.loads(Path(first_res["edlPath"]).read_text(encoding="utf-8"))
    take1_clip_first = first_edl["clips"][0]
    expected_pass1_tl = round(take1_clip_first["timeline_start_sec"] + (1.1 - take1_clip_first["source_start_sec"]), 3)
    assert ret_first["firstAt"] == pytest.approx(expected_pass1_tl, abs=0.04)
    assert ret_first["firstAt"] < ret["firstAt"] - 1.0  # clearly pass 1 (take 1), not pass 2 (take 2)
    assert first_res["effectiveDecisions"] == {ret["id"]: "first"}
    assert first_res["retakeBindings"][ret["id"]] == base["retakeBindings"][ret["id"]]

    # 4) Legacy "keep": keeps both passes, NEVER migrated to "first", firstAt points to pass 1
    keep_res = speech_first.build_first(
        takes, [tr1, tr2], script, spec,
        output_dir=tmp_path / "keep", media_dir=tmp_path / "keep_m",
        project_id="p_u07", project_revision=1, media_root=tmp_path,
        decisions={ret["id"]: "keep"},
        retake_bindings=base["retakeBindings"],
    )
    _assert_cuts_listen_sync(keep_res)
    ret_keep = next(c for c in keep_res["listen"] if c["id"] == ret["id"])
    assert ret_keep["chosen"] == "keep"
    assert ret_keep["state"] == "kept"
    assert ret_keep["again"] == ret["again"]
    assert ret_keep["firstAt"] == pytest.approx(expected_pass1_tl, abs=0.04)
    assert keep_res["effectiveDecisions"] == {ret["id"]: "keep"}

    # 5) Retake without repeated_at (again=None) omits both "first" and "twice"
    synth_meta = {
        "takes": [{"take_no": 1, "take_key": "tk1", "range_start": 0.0, "range_end": 5.0, "source_offset": 0.0, "document": {"segments": []}}],
        "clips": [{"take_no": 1, "source_start_sec": 0.0, "source_end_sec": 5.0, "timeline_start_sec": 0.0, "timeline_end_sec": 5.0}],
        "cuts": [{
            "id": "r_no_again", "kind": "retake", "take_no": 1,
            "raw_start": 1.0, "raw_end": 2.0, "cut_start": 1.0, "cut_end": 2.0,
            "text": "无后遍。", "state": "cut", "reason": "script_repeated_sentence",
            "repeated_at": None, "can_choose_first": True,
        }],
        "alignment": {"mode": "script"},
    }
    s_cuts, s_listen, _, _ = speech_first._build_cuts_and_listen(synth_meta, {"checks": []}, None)
    assert s_cuts[0]["actions"] == ["keep", "cut"]
    assert s_listen[0]["actions"] == ["keep", "cut"]


def test_retake_first_invalidated_on_script_change_and_binding_mismatch(tmp_path):
    """Stale 'first' clears to pending listen (chosen=None) on script change or binding mismatch; legacy 'keep' stays."""
    src = _make_take_video(tmp_path / "stale.mp4", fps=25, hdr=False, duration=6.0, silence=(4.4, 5.2), seed=935)
    takes = [_make_take_dict(1, src, seconds=6.0)]
    tr = _make_transcript([
        (0.10, 0.80, "第一句开头。"),
        (0.90, 1.60, "第二句讲重点。"),
        (1.80, 2.50, "第二句讲重点。"),
        (2.70, 3.40, "第二句讲重点。"),
        (3.50, 4.30, "第三句收尾。"),
        (5.30, 5.90, "最后补充。"),
    ])
    # Wait: in v1 we want ONLY two readings of "第二句讲重点。" so can_choose_first=True.
    # Use a 2-reading transcript for v1 and a script change that makes can_choose_first=False!
    tr2 = _make_transcript([
        (0.10, 0.80, "第一句开头。"),
        (0.90, 1.60, "第二句讲重点。"),
        (1.80, 2.50, "第二句讲重点。"),
        (2.70, 4.30, "第三句收尾。"),
        (5.30, 5.90, "最后补充。"),
    ])
    script_v1 = "第一句开头。第二句讲重点。第三句收尾。最后补充。"
    spec = _spec(25, False, 6.0)

    v1 = speech_first.build_first(
        takes, [tr2], script_v1, spec,
        output_dir=tmp_path / "v1", media_dir=tmp_path / "v1_m",
        project_id="p_stale", project_revision=1, media_root=tmp_path,
    )
    ret = next(c for c in v1["listen"] if c["kind"] == "retake")
    pause = next(c for c in v1["cuts"] if c["kind"] == "pause")
    assert ret["actions"] == ["first", "cut", "twice"]
    v1_first = speech_first.build_first(
        takes, [tr2], script_v1, spec,
        output_dir=tmp_path / "v1f", media_dir=tmp_path / "v1f_m",
        project_id="p_stale", project_revision=1, media_root=tmp_path,
        decisions={ret["id"]: "first", pause["id"]: "keep"},
        retake_bindings=v1["retakeBindings"],
    )
    assert v1_first["effectiveDecisions"] == {ret["id"]: "first", pause["id"]: "keep"}

    # Case A: script edited so sentence appears twice in script -> script_unique becomes False -> can_choose_first=False
    script_dup = "第一句开头。第二句讲重点。第二句讲重点。第三句收尾。最后补充。"
    # With 3 readings in tr and duplicate in script, or duplicate in script with 2 readings:
    # Let's test BOTH:
    # A1) 3 readings (tr) with script_v1 -> same retake id, can_choose_first=False (tested even without retake_bindings!)
    v_inelig = speech_first.build_first(
        takes, [tr], script_v1, spec,
        output_dir=tmp_path / "inelig", media_dir=tmp_path / "inelig_m",
        project_id="p_stale", project_revision=2, media_root=tmp_path,
        decisions=v1_first["effectiveDecisions"],
    )
    ret_inelig = next(c for c in v_inelig["listen"] if c["id"] == ret["id"])
    assert ret_inelig["chosen"] is None
    assert ret_inelig["actions"] == ["keep", "cut", "twice"]
    assert ret["id"] not in v_inelig["effectiveDecisions"]
    assert v_inelig["effectiveDecisions"].get(pause["id"]) == "keep"
    assert ret["id"] not in v_inelig["retakeBindings"]

    # Case B: dual-end binding mismatch (repeated_at shifted while can_choose_first stays True)
    bad_bindings = {
        ret["id"]: {
            **v1_first["retakeBindings"][ret["id"]],
            "repeated_at": {
                **v1_first["retakeBindings"][ret["id"]]["repeated_at"],
                "start": 2.9,
                "end": 3.6,
            },
        }
    }
    v_mismatch = speech_first.build_first(
        takes, [tr2], script_v1, spec,
        output_dir=tmp_path / "mismatch", media_dir=tmp_path / "mismatch_m",
        project_id="p_stale", project_revision=2, media_root=tmp_path,
        decisions={ret["id"]: "first", pause["id"]: "keep"},
        retake_bindings=bad_bindings,
    )
    ret_mis = next(c for c in v_mismatch["listen"] if c["id"] == ret["id"])
    assert ret_mis["chosen"] is None
    assert ret_mis["state"] == "cut"
    assert ret["id"] not in v_mismatch["effectiveDecisions"]
    assert v_mismatch["effectiveDecisions"] == {pause["id"]: "keep"}
    # Fresh binding is returned so re-choosing "first" after re-listening works.
    assert v_mismatch["retakeBindings"][ret["id"]] == v1["retakeBindings"][ret["id"]]
    v_rechosen = speech_first.build_first(
        takes, [tr2], script_v1, spec,
        output_dir=tmp_path / "rechosen", media_dir=tmp_path / "rechosen_m",
        project_id="p_stale", project_revision=3, media_root=tmp_path,
        decisions={ret["id"]: "first", pause["id"]: "keep"},
        retake_bindings=v_mismatch["retakeBindings"],
    )
    assert v_rechosen["effectiveDecisions"] == {ret["id"]: "first", pause["id"]: "keep"}
    assert next(c for c in v_rechosen["listen"] if c["id"] == ret["id"])["chosen"] == "first"

    # Case C: script edited so retake disappears completely (unaligned or duplicate-script absorbs it)
    v_gone = speech_first.build_first(
        takes, [tr2], script_dup, spec,
        output_dir=tmp_path / "gone", media_dir=tmp_path / "gone_m",
        project_id="p_stale", project_revision=3, media_root=tmp_path,
        decisions={ret["id"]: "first", pause["id"]: "keep"},
        retake_bindings=v1_first["retakeBindings"],
    )
    assert ret["id"] not in v_gone["effectiveDecisions"]
    assert v_gone["effectiveDecisions"] == {pause["id"]: "keep"}

    # Case D: old "keep" decision is NEVER migrated to "first", even with binding mismatch
    v_old_keep = speech_first.build_first(
        takes, [tr2], script_v1, spec,
        output_dir=tmp_path / "old_keep", media_dir=tmp_path / "old_keep_m",
        project_id="p_stale", project_revision=3, media_root=tmp_path,
        decisions={ret["id"]: "keep"},
        retake_bindings=bad_bindings,
    )
    ret_ok = next(c for c in v_old_keep["listen"] if c["id"] == ret["id"])
    assert ret_ok["chosen"] == "keep"
    assert v_old_keep["effectiveDecisions"] == {ret["id"]: "keep"}


def test_build_first_splits_long_captions_and_respects_cuts_and_off_mode(tmp_path):
    """Studio build_first splits long sentences, strips trailing '。，', keeps clip['caption'], never crosses cuts, and honors subtitle_mode=off."""
    src = _make_take_video(tmp_path / "cap.mp4", fps=25, hdr=False, duration=6.5, silence=(3.2, 4.2), seed=938)
    takes = [_make_take_dict(1, src, seconds=6.5)]
    words_a = [
        (0.10, 0.45, "今天"), (0.45, 0.80, "我们"), (0.80, 1.15, "一起"),
        (1.15, 1.50, "详细"), (1.50, 1.85, "拆解"), (1.85, 2.20, "口播"),
        (2.20, 2.55, "自动"), (2.55, 2.95, "粗剪，"),
    ]
    words_b = [
        (4.30, 4.65, "然后"), (4.65, 5.00, "看看"), (5.00, 5.35, "字幕"),
        (5.35, 5.70, "怎么"), (5.70, 6.20, "拆行。"),
    ]
    tr = {
        "segments": [
            {
                "start_sec": 0.10,
                "end_sec": 2.95,
                "words": [{"start": a, "end": b, "text": t} for a, b, t in words_a],
                "text": "".join(t for _, _, t in words_a),
            },
            {
                "start_sec": 4.30,
                "end_sec": 6.20,
                "words": [{"start": a, "end": b, "text": t} for a, b, t in words_b],
                "text": "".join(t for _, _, t in words_b),
            },
        ]
    }
    script = "".join(t for _, _, t in words_a) + "".join(t for _, _, t in words_b)

    res = speech_first.build_first(
        takes, [tr], script, _spec(25, False, 6.5),
        output_dir=tmp_path / "cap_on", media_dir=tmp_path / "cap_on_m",
        project_id="p_cap", project_revision=1, media_root=tmp_path,
    )
    edl = json.loads(Path(res["edlPath"]).read_text(encoding="utf-8"))
    assert len(edl["clips"]) == 2
    # clip["caption"] keeps original text with punctuation intact.
    assert edl["clips"][0]["caption"] == "今天我们一起详细拆解口播自动粗剪，"
    assert edl["clips"][1]["caption"] == "然后看看字幕怎么拆行。"

    caps = edl["captions"]
    # First clip's 17-char sentence splits into >= 2 cues; total >= 3 cues.
    assert len(caps) >= 3
    for i, cue in enumerate(caps):
        assert cue["end"] > cue["start"]
        assert not cue["text"].endswith(("。", "，")), cue
        if i > 0:
            assert cue["start"] >= caps[i - 1]["end"] - 1e-9
        # Every cue must fall completely inside one clip (never cross cut point).
        assert any(
            clip["timeline_start_sec"] - 1e-9 <= cue["start"]
            and cue["end"] <= clip["timeline_end_sec"] + 1e-9
            for clip in edl["clips"]
        ), (cue, edl["clips"])

    # subtitle_mode="off" -> empty captions list
    off_spec = {**_spec(25, False, 6.5), "subtitle_mode": "off"}
    res_off = speech_first.build_first(
        takes, [tr], script, off_spec,
        output_dir=tmp_path / "cap_off", media_dir=tmp_path / "cap_off_m",
        project_id="p_cap", project_revision=1, media_root=tmp_path,
    )
    edl_off = json.loads(Path(res_off["edlPath"]).read_text(encoding="utf-8"))
    assert edl_off["captions"] == []
    assert edl_off["clips"][0]["caption"] == "今天我们一起详细拆解口播自动粗剪，"

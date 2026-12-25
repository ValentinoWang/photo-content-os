"""U2 integration with generated AV, explicit word evidence and an in-memory MCP."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import pytest

from _support import load_script
from concat_contract import check_call

batch = load_script("creative/spoken_batch_roughcut.py", "spoken_batch")
spoken = batch.spoken
SPEC = {"fps": 60, "hdr": False, "bit_depth": 8, "color_transfer": "bt709",
        "target_duration_sec": 3, "subtitle_mode": "editable"}


@pytest.fixture(scope="module")
def sources(tmp_path_factory):
    root = tmp_path_factory.mktemp("spoken")
    paths = [root / "first.mp4", root / "second.mp4"]
    for path, freq in zip(paths, (400, 630)):
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin",
                        "-f", "lavfi", "-i", "testsrc2=size=96x64:rate=60:duration=2",
                        "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=48000:duration=2",
                        "-c:v", "libx264", "-preset", "ultrafast", "-color_trc", "bt709",
                        "-c:a", "aac", str(path)], check=True, timeout=30)
    return paths


def _transcript(*rows):
    words = [{"start": a, "end": b, "text": text} for a, b, text in rows]
    return {"segments": [{"start_sec": 0, "end_sec": 2, "words": words,
                          "text": "".join(w["text"] for w in words)}]}


@pytest.fixture
def request_data(sources, tmp_path):
    return dict(sources=sources, media_root=sources[0].parent, project_id="synthetic", project_revision=2,
                script="今天看开头。一起看例子。这里是结尾。", delivery_spec=SPEC,
                transcripts=[_transcript((.1, .3, "那么"), (.4, .9, "今天看开头。"), (1.1, 1.7, "一起看例子。")),
                             _transcript((.2, .8, "一起看例子。"), (1., 1.7, "这里是结尾。"))],
                annotations=[{"start": .9, "end": 1.6, "text": "注意切点"}], output_dir=tmp_path / "out")


class _MemoryMCP:
    """Replay the actual trim and caption calls. No application, model or export."""
    def __init__(self, *args, **kwargs):
        self.media, self.clips = [], []
        self.tracks = [{"id": "v", "index": 0}]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def call(self, tool, args, **kwargs):
        check_call(tool, args)
        if tool == "project_create":
            video = args["video"]
            self.fps = video["rateNum"] / video["rateDen"]
            (Path(args["location"]) / args["name"]).mkdir()
            return {"timeline": {"tracks": self.tracks}}
        if tool == "media_import":
            mid = str(len(self.media))
            self.media.append({"id": mid, "path": args["file"], "duration": 2.0})
            return {"createdId": mid, "media": self.media}
        if tool == "clip_add":
            self.clips.append({"kind": "video", "track": args["trackId"], "media": args["mediaId"],
                               "sourceStart": 0.0, "start": args["start"], "end": args["start"] + 2})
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
            state = {"project": {"fps": self.fps, "width": 96, "height": 64}, "media": self.media,
                     "timeline": {"tracks": self.tracks, "clips": self.clips,
                                  "duration": max(c["end"] for c in self.clips)}}
            (Path(args["path"]) / "concat.json").write_text(json.dumps(state))
        elif tool in ("timeline_read", "project_open"):
            return json.loads((Path(args["path"]) / "concat.json").read_text())
        elif tool == "export_start":
            # This case uses two uncut, two-second takes and no text layers.
            state = json.loads((Path(args["path"]) / "concat.json").read_text())
            first, second = state["media"]
            subprocess.run([
                "ffmpeg", "-v", "error", "-nostdin", "-i", first["path"], "-i", second["path"],
                "-filter_complex", "[0:v][0:a][1:v][1:a]concat=n=2:v=1:a=1[v][a]",
                "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-preset", "ultrafast",
                "-x264-params", "colorprim=bt709:transfer=bt709:colormatrix=bt709",
                "-r", f"{args['rateNum']}/{args['rateDen']}", "-c:a", "aac", args["output"],
            ], check=True, timeout=30)
            return {"job": "synthetic"}
        elif tool == "export_wait":
            return {"state": "done", "frame": 240}
        elif tool != "project_close":
            raise AssertionError(tool)
        return {}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(batch.concat_adapter, "_require_app", lambda app: None)
    monkeypatch.setattr(batch.concat_adapter, "ConcatMCP", _MemoryMCP)
    # Exercise the provider's actual missing-package wrapper even on a developer Mac.
    monkeypatch.setitem(sys.modules, "funasr", None)


def test_batch_retains_fillers_and_remaps_independent_tracks(request_data, sources):
    before = [spoken.source_sha256(p) for p in sources]
    result = batch.spoken_batch_roughcut(**request_data)
    edl = json.loads(Path(result["edl_path"]).read_text(encoding="utf-8"))
    assert edl == result["edl"]
    assert edl["delivery_spec"] == SPEC and edl["target_delta_sec"] == .1
    assert edl["script_alignment"]["alignment_rate"] == 1
    assert edl["script_alignment"]["sentences"][1]["source_file"] == str(sources[1])
    assert [(c["source_file"], c["source_start_sec"], c["source_end_sec"], c["timeline_start_sec"],
             c["timeline_end_sec"], c["time_range"]) for c in edl["clips"]] == [
        (str(sources[0]), 0, 1.1, 0, 1.1, "0.000-1.100"), (str(sources[1]), 0, 2., 1.1, 3.1, "1.100-3.100")]
    filler, repeat = edl["suggestions"]
    assert filler["type"] == "filler" and not filler["auto_cut_allowed"] and filler["cut"] is None
    assert repeat["source_file"] == str(sources[0]) and repeat["repeated_at"]["source_file"] == str(sources[1])
    assert edl["clips"][1]["words"][0]["start"] == .2
    assert edl["captions"] == [{"start": .1, "end": .9, "text": "那么今天看开头。"},
                               {"start": 1.3, "end": 2.8, "text": "一起看例子。这里是结尾。"}]
    assert edl["annotations"] == request_data["annotations"]
    assert result["status"] == "candidate"
    assert [r["source"] for r in result["receipt"]["readback"]["pictures"]] == list(map(str, sources))
    assert [spoken.source_sha256(p) for p in sources] == before

    backend = batch.concat_adapter.Backend()
    saved = backend.read_back(project_dir=request_data["output_dir"])
    assert saved["animations"] == []
    assert [span["source_file"] for span in saved["time_map"]] == list(map(str, sources))
    assert [span["output_start"] for span in saved["time_map"]] == [0, 1.1]
    assert result["receipt"]["annotations"]["mode"] == "sidecar"
    with pytest.raises(batch.concat_adapter.BackendError, match="annotation_sidecar_requires_manual_import"):
        backend.render(**saved["render_kwargs"], output_dir=request_data["output_dir"].parent / "export")


def test_multi_source_export_preserves_both_source_clocks(request_data, sources):
    request_data.update(script="完全脱稿。", annotations=[],
                        delivery_spec={**SPEC, "subtitle_mode": "off"})
    batch.spoken_batch_roughcut(**request_data)
    backend = batch.concat_adapter.Backend()
    saved = backend.read_back(project_dir=request_data["output_dir"])
    receipt = backend.render(**saved["render_kwargs"], output_dir=request_data["output_dir"].parent / "export")
    manifest = json.loads(Path(receipt["manifest"]).read_text())
    assert [item["path"] for item in manifest["inputs"] if item["role"] == "original_video"] == list(map(str, sources))
    assert manifest["animation_placements"] == [] and receipt["removed_seconds"] == 0
    assert [(s["source_file"], s["source_start"], s["output_start"]) for s in manifest["time_map"]] == [
        (str(sources[0]), 0, 0), (str(sources[1]), 0, 2)]


def test_interrupted_take_and_same_prefix_with_divergent_tail(request_data):
    request_data.update(script="今天讲算法和应用。这里是结尾。", transcripts=[
        _transcript((0, .5, "今天讲算法，"), (.6, .8, "其实"), (1., 1.4, "今天讲算法"),
                    (1.4, 1.8, "太难。")),
        _transcript((0, .9, "今天讲算法和应用。"), (1., 1.7, "这里是结尾。"))])
    result = batch.spoken_batch_roughcut(**request_data)
    edl = result["edl"]
    assert [cut["cut"] for cut in batch.executable_cuts(edl)] == [{"start": 0, "end": .5}]
    assert edl["captions"][0] == {"start": .1, "end": 1.3, "text": "其实今天讲算法太难。"}
    assert result["receipt"]["readback"]["pictures"][0]["source_start"] == .5


def test_low_alignment_and_intentional_repeat_keep_both_takes(request_data):
    data = dict(request_data, script="完全脱稿。一起看例子。其他内容都没有讲。",
                delivery_spec={**SPEC, "target_duration_sec": .1, "subtitle_mode": "off"})
    edl = batch.spoken_batch_roughcut(**data)["edl"]
    assert edl["script_alignment"]["reason"] == "low_alignment"
    assert not edl["auto_cut_allowed"] and edl["duration_sec"] == 4
    assert edl["captions"] == [] and edl["annotations"] == data["annotations"]
    assert [c["time_range"] for c in edl["clips"]] == ["0.000-2.000", "2.000-4.000"]
    assert batch.executable_cuts({**edl, "auto_cut_allowed": True, "suggestions": [
        {"type": "repetition", "auto_cut_allowed": True}]}) == []
    data.update(script="今天看开头。一起看例子。一起看例子。这里是结尾。",
                output_dir=data["output_dir"].parent / "twice", filler_words=[])
    repeated = batch.spoken_batch_roughcut(**data)["edl"]
    assert repeated["script_alignment"]["mode"] == "script"
    assert repeated["suggestions"] == [] and repeated["duration_sec"] == 4


def test_filler_matches_whole_adjacent_tokens_only():
    raw = _transcript((0, .1, "就"), (.1, .3, "是"), (.3, .5, "说"), (.5, .7, "一个人"),
                      (.8, 1., "其实"), (1., 1.1, "那"), (1.8, 2., "么"))
    doc = spoken.validate_transcript(raw, duration=2)
    hits = spoken.detect_filler_candidates(doc)
    assert [(h["start"], h["end"], h["evidence_text"]) for h in hits] == [(0, .5, "就是说"), (.8, 1., "其实")]
    assert all(h["needs_review"] and h["cut"] is None for h in hits)
    assert [h["evidence_text"] for h in spoken.detect_filler_candidates(doc, ["一个人"])] == ["一个人"]
    assert batch.executable_cuts({"suggestions": [{**hits[0], "auto_cut_allowed": True}]}) == []
    raw["segments"][0].pop("words")
    assert spoken.detect_filler_candidates(spoken.validate_transcript(raw, duration=2)) == []


def test_missing_runtime_and_failed_transcription_are_distinct(request_data):
    data = dict(request_data, transcripts=None)
    with pytest.raises(batch.BatchError, match="^asr_runtime_missing$"):
        batch.spoken_batch_roughcut(**data)
    with patch.object(batch, "FunASRProvider") as provider:
        provider.return_value.transcribe.side_effect = RuntimeError("inference failed")
        with pytest.raises(batch.BatchError, match="^asr_transcription_failed$"):
            batch.spoken_batch_roughcut(**data)
    request_data["transcripts"][0]["segments"][0].pop("words")
    with pytest.raises(batch.BatchError, match="^asr_word_timing_required$"):
        batch.spoken_batch_roughcut(**request_data)
    assert not data["output_dir"].exists()


def test_invalid_track_spec_or_backend_refusal_never_report_success(request_data):
    with pytest.raises(batch.BatchError, match="delivery_color_unsupported"):
        batch.spoken_batch_roughcut(**{**request_data, "delivery_spec": {**SPEC, "hdr": True}})
    with pytest.raises(batch.BatchError, match="annotation_range_invalid"):
        batch.spoken_batch_roughcut(**{**request_data, "annotations": [{"start": 3, "end": 4, "text": "越界"}]})
    with patch.object(batch.concat_adapter.Backend, "generate_from_edl", autospec=True,
                      side_effect=batch.concat_adapter.BackendError("concat_unavailable")):
        with pytest.raises(batch.concat_adapter.BackendError, match="concat_unavailable"):
            batch.spoken_batch_roughcut(**request_data)
    assert (request_data["output_dir"] / "spoken-edl.json").is_file()


def test_batch_ranges_same_source_and_overlap_error(sources, tmp_path):
    src = sources[0]
    tr = _transcript((0.1, 0.7, "前半段内容。"), (1.2, 1.8, "后半段内容。"))
    with pytest.raises(batch.BatchError, match="^take_ranges_overlap$"):
        batch.spoken_batch_roughcut(
            [src, src], "前半段内容。后半段内容。", SPEC,
            output_dir=tmp_path / "ov", project_id="synthetic", project_revision=2,
            transcripts=[tr, tr], ranges=[(0.0, 1.2), (1.0, 2.0)], media_root=src.parent,
        )
    res = batch.spoken_batch_roughcut(
        [src, src], "前半段内容。后半段内容。", SPEC,
        output_dir=tmp_path / "ok", project_id="synthetic", project_revision=2,
        transcripts=[tr, tr], ranges=[(0.0, 0.9), (1.0, 2.0)], media_root=src.parent,
    )
    clips = res["edl"]["clips"]
    assert len(clips) == 2
    assert clips[0]["source_file"] == str(src) and clips[1]["source_file"] == str(src)
    assert clips[0]["source_end_sec"] == 0.9 and clips[1]["source_start_sec"] == 1.0
    assert [c["text"] for c in res["edl"]["captions"]] == ["前半段内容。", "后半段内容。"]


def test_batch_pauses_keep_longer_and_filler_decisions(tmp_path, monkeypatch):
    class _DynamicDurationMCP(_MemoryMCP):
        def call(self, tool, args, **kwargs):
            check_call(tool, args)
            if tool == "media_import":
                info = batch.probe_media(Path(args["file"]))
                v = next(s for s in info["streams"] if s["codec_type"] == "video")
                dur = float(v.get("duration") or info["format"]["duration"])
                mid = str(len(self.media))
                self.media.append({"id": mid, "path": args["file"], "duration": dur})
                return {"createdId": mid, "media": self.media}
            if tool == "clip_add":
                dur = next(m["duration"] for m in self.media if m["id"] == args["mediaId"])
                self.clips.append({"kind": "video", "track": args["trackId"], "media": args["mediaId"],
                                   "sourceStart": 0.0, "start": args["start"], "end": args["start"] + dur})
                return {"createdId": str(len(self.clips) - 1)}
            return super().call(tool, args, **kwargs)

    monkeypatch.setattr(batch.concat_adapter, "ConcatMCP", _DynamicDurationMCP)
    src = tmp_path / "pause.mp4"
    subprocess.run([
        "ffmpeg", "-v", "error", "-nostdin", "-y",
        "-f", "lavfi", "-i", "testsrc2=size=96x64:rate=60:duration=4",
        "-f", "lavfi", "-i", "anoisesrc=sample_rate=48000:duration=4:seed=51",
        "-af", "volume=enable='between(t,1.0,2.0)':volume=0",
        "-c:v", "libx264", "-preset", "ultrafast", "-color_trc", "bt709",
        "-c:a", "aac", "-ar", "48000", str(src),
    ], check=True, timeout=30)
    tr = {"segments": [{"start_sec": 0, "end_sec": 4, "words": [
        {"start": 0.1, "end": 0.45, "text": "前一句。"},
        {"start": 0.5, "end": 0.7, "text": "其实"},
        {"start": 0.75, "end": 0.95, "text": "接上。"},
        {"start": 2.1, "end": 3.5, "text": "后一句。"},
    ], "text": "前一句。其实接上。后一句。"}]}
    spec = {**SPEC, "target_duration_sec": 4}
    base = batch.spoken_batch_roughcut(
        [src], "前一句。接上。后一句。", spec,
        output_dir=tmp_path / "base", project_id="synthetic", project_revision=1,
        transcripts=[tr], pauses={"thresholdDb": -35, "minSeconds": 0.4, "keepSeconds": 0.12},
        media_root=tmp_path,
    )
    assert len(base["edl"]["clips"]) == 2
    # Silence [1.0, 2.0] with keepSeconds=0.12 leaves 0.24s (cuts ~0.76s)
    cut_dur = base["edl"]["clips"][1]["source_start_sec"] - base["edl"]["clips"][0]["source_end_sec"]
    assert cut_dur == pytest.approx(0.76, abs=0.05)

    # Find pause id from build_batch_plan and verify keep/longer/filler cut
    _, meta = batch.build_batch_plan(
        [src], "前一句。接上。后一句。", spec, project_id="synthetic", project_revision=1,
        transcripts=[tr], pauses={"thresholdDb": -35, "minSeconds": 0.4, "keepSeconds": 0.12},
        media_root=tmp_path,
    )
    pause_item = next(c for c in meta["cuts"] if c["kind"] == "pause")
    filler_item = next(c for c in meta["cuts"] if c["kind"] == "filler")
    kept = batch.spoken_batch_roughcut(
        [src], "前一句。接上。后一句。", spec,
        output_dir=tmp_path / "kept", project_id="synthetic", project_revision=1,
        transcripts=[tr], pauses={"thresholdDb": -35, "minSeconds": 0.4, "keepSeconds": 0.12},
        decisions={pause_item["id"]: "keep"}, media_root=tmp_path,
    )
    assert kept["edl"]["duration_sec"] == pytest.approx(base["edl"]["duration_sec"] + cut_dur, abs=0.05)
    longer = batch.spoken_batch_roughcut(
        [src], "前一句。接上。后一句。", spec,
        output_dir=tmp_path / "longer", project_id="synthetic", project_revision=1,
        transcripts=[tr], pauses={"thresholdDb": -35, "minSeconds": 0.4, "keepSeconds": 0.12},
        decisions={pause_item["id"]: "longer"}, media_root=tmp_path,
    )
    assert longer["edl"]["duration_sec"] == pytest.approx(base["edl"]["duration_sec"] + 0.2, abs=0.05)
    cut_filler = batch.spoken_batch_roughcut(
        [src], "前一句。接上。后一句。", spec,
        output_dir=tmp_path / "fcut", project_id="synthetic", project_revision=1,
        transcripts=[tr], pauses={"thresholdDb": -35, "minSeconds": 0.4, "keepSeconds": 0.12},
        decisions={filler_item["id"]: "cut"}, media_root=tmp_path,
    )
    assert cut_filler["edl"]["duration_sec"] == pytest.approx(base["edl"]["duration_sec"] - 0.2, abs=0.05)


def test_tail_longer_extends_across_fps_and_respects_all_caps(tmp_path):
    """Tail longer extends by 0.2s across 25/29.97/60 fps, reverts on keep, and respects all 3 caps."""
    for fps_val, rate_str in ((25, "25"), (29.97, "30000/1001"), (60, "60")):
        src = tmp_path / f"tail_{str(fps_val).replace('.', '_')}.mp4"
        subprocess.run([
            "ffmpeg", "-v", "error", "-nostdin", "-y",
            "-f", "lavfi", "-i", f"testsrc2=size=96x64:rate={rate_str}:duration=4",
            "-f", "lavfi", "-i", "anoisesrc=sample_rate=48000:duration=4:seed=61",
            "-af", "volume=enable='between(t,1.0,2.0)':volume=0",
            "-r", rate_str, "-c:v", "libx264", "-preset", "ultrafast", "-color_trc", "bt709",
            "-c:a", "aac", "-ar", "48000", str(src),
        ], check=True, timeout=45)
        tr = {"segments": [{"start_sec": 0, "end_sec": 4, "words": [
            {"start": 0.1, "end": 0.95, "text": "前一句。"},
            {"start": 2.1, "end": 3.5, "text": "后一句。"},
        ], "text": "前一句。后一句。"}]}
        spec = {**SPEC, "fps": fps_val, "target_duration_sec": 4}
        pauses = {"thresholdDb": -35, "minSeconds": 0.4, "keepSeconds": 0.12}

        base_edl, base_meta = batch.build_batch_plan(
            [src], "前一句。后一句。", spec, project_id="synthetic", project_revision=1,
            transcripts=[tr], pauses=pauses, media_root=tmp_path,
        )
        assert len(base_edl["clips"]) == 2
        fps_rate = base_meta["output_fps_rate"]
        frame_sec = 1.0 / float(fps_rate)
        take_key = base_meta["takes"][0]["take_key"]
        c0_base, c1_base = base_edl["clips"][0], base_edl["clips"][1]
        tail_id = batch.compute_tail_id(take_key, c0_base["source_end_sec"])
        assert base_meta["clips"][0]["_tail_id"] == tail_id
        assert base_meta["clips"][0]["_tail_can_extend"] is True

        longer_edl, longer_meta = batch.build_batch_plan(
            [src], "前一句。后一句。", spec, project_id="synthetic", project_revision=1,
            transcripts=[tr], pauses=pauses, decisions={tail_id: "longer"}, media_root=tmp_path,
        )
        c0_long, c1_long = longer_edl["clips"][0], longer_edl["clips"][1]
        delta = c0_long["source_end_sec"] - c0_base["source_end_sec"]
        assert delta == pytest.approx(0.2, abs=frame_sec + 0.002)
        dur_tol = 0.002 if fps_val in (25, 60) else frame_sec + 0.002
        assert longer_edl["duration_sec"] == pytest.approx(base_edl["duration_sec"] + delta, abs=dur_tol)
        assert c1_long["source_start_sec"] == c1_base["source_start_sec"]
        assert c1_long["timeline_start_sec"] == pytest.approx(c1_base["timeline_start_sec"] + delta, abs=0.002)
        assert longer_edl["captions"][1]["start"] == pytest.approx(base_edl["captions"][1]["start"] + delta, abs=0.002)
        assert longer_meta["clips"][0]["_tail_id"] == tail_id
        assert longer_meta["clips"][0]["_tail_extended"] is True
        # Frame alignment check on every clip
        for mc in longer_meta["clips"]:
            sf, ef = mc["_start_frame"], mc["_end_frame"]
            assert isinstance(sf, int) and isinstance(ef, int) and ef > sf
            assert mc["source_start_sec"] == pytest.approx(float(sf / fps_rate), abs=0.002)
            assert mc["source_end_sec"] == pytest.approx(float(ef / fps_rate), abs=0.002)
        # Pause cut metadata keeps same id/raw bounds while advancing cut_start
        base_pause = next(c for c in base_meta["cuts"] if c["kind"] == "pause")
        long_pause = next(c for c in longer_meta["cuts"] if c["kind"] == "pause")
        assert long_pause["id"] == base_pause["id"]
        assert long_pause["raw_start"] == base_pause["raw_start"]
        assert long_pause["raw_end"] == base_pause["raw_end"]
        assert long_pause["cut_start"] == pytest.approx(c0_long["source_end_sec"], abs=0.002)

        # Keep restores exact v1 clip-for-clip
        kept_edl, _ = batch.build_batch_plan(
            [src], "前一句。后一句。", spec, project_id="synthetic", project_revision=1,
            transcripts=[tr], pauses=pauses, decisions={tail_id: "keep"}, media_root=tmp_path,
        )
        assert kept_edl["clips"] == base_edl["clips"]
        assert kept_edl["captions"] == base_edl["captions"]
        assert kept_edl["duration_sec"] == base_edl["duration_sec"]

    # Boundary 1: video ends at clip end (录像到头) -> cannot extend
    src_end = tmp_path / "at_end.mp4"
    subprocess.run([
        "ffmpeg", "-v", "error", "-nostdin", "-y",
        "-f", "lavfi", "-i", "testsrc2=size=96x64:rate=25:duration=2",
        "-f", "lavfi", "-i", "anoisesrc=sample_rate=48000:duration=2:seed=62",
        "-r", "25", "-c:v", "libx264", "-preset", "ultrafast", "-color_trc", "bt709",
        "-c:a", "aac", "-ar", "48000", str(src_end),
    ], check=True, timeout=30)
    tr_end = {"segments": [{"start_sec": 0, "end_sec": 2, "words": [
        {"start": 0.1, "end": 1.98, "text": "说到最后。"},
    ], "text": "说到最后。"}]}
    spec25 = {**SPEC, "fps": 25, "target_duration_sec": 2}
    pauses = {"thresholdDb": -35, "minSeconds": 0.4, "keepSeconds": 0.12}
    e_base, m_base = batch.build_batch_plan(
        [src_end], "说到最后。", spec25, project_id="synthetic", project_revision=1,
        transcripts=[tr_end], pauses=pauses, media_root=tmp_path,
    )
    assert m_base["clips"][0]["_tail_can_extend"] is False
    e_long, _ = batch.build_batch_plan(
        [src_end], "说到最后。", spec25, project_id="synthetic", project_revision=1,
        transcripts=[tr_end], pauses=pauses,
        decisions={m_base["clips"][0]["_tail_id"]: "longer"}, media_root=tmp_path,
    )
    assert e_long["clips"] == e_base["clips"]

    # Boundary 2: adjacent next range on same file (紧挨着下一段) -> cannot extend; with gap -> extends up to next range
    src_rng = tmp_path / "ranges.mp4"
    subprocess.run([
        "ffmpeg", "-v", "error", "-nostdin", "-y",
        "-f", "lavfi", "-i", "testsrc2=size=96x64:rate=25:duration=4",
        "-f", "lavfi", "-i", "anoisesrc=sample_rate=48000:duration=4:seed=63",
        "-r", "25", "-c:v", "libx264", "-preset", "ultrafast", "-color_trc", "bt709",
        "-c:a", "aac", "-ar", "48000", str(src_rng),
    ], check=True, timeout=30)
    tr_rng = {"segments": [{"start_sec": 0, "end_sec": 4, "words": [
        {"start": 0.1, "end": 1.48, "text": "第一段。"},
        {"start": 1.6, "end": 2.9, "text": "第二段。"},
    ], "text": "第一段。第二段。"}]}
    adj_edl, adj_meta = batch.build_batch_plan(
        [src_rng, src_rng], "第一段。第二段。", {**spec25, "target_duration_sec": 4},
        project_id="synthetic", project_revision=1,
        transcripts=[tr_rng, tr_rng], ranges=[(0.0, 1.5), (1.5, 4.0)], pauses=pauses, media_root=tmp_path,
    )
    assert adj_meta["clips"][0]["_tail_can_extend"] is False
    adj_long, _ = batch.build_batch_plan(
        [src_rng, src_rng], "第一段。第二段。", {**spec25, "target_duration_sec": 4},
        project_id="synthetic", project_revision=1,
        transcripts=[tr_rng, tr_rng], ranges=[(0.0, 1.5), (1.5, 4.0)], pauses=pauses,
        decisions={adj_meta["clips"][0]["_tail_id"]: "longer"}, media_root=tmp_path,
    )
    assert adj_long["clips"] == adj_edl["clips"]

    # With a 0.12s gap before next range, extends by at most 0.12s without crossing next range
    tr_gap = {"segments": [{"start_sec": 0, "end_sec": 4, "words": [
        {"start": 0.1, "end": 1.48, "text": "第一段。"},
        {"start": 1.7, "end": 2.9, "text": "第二段。"},
    ], "text": "第一段。第二段。"}]}
    gap_base, gap_meta = batch.build_batch_plan(
        [src_rng, src_rng], "第一段。第二段。", {**spec25, "target_duration_sec": 4},
        project_id="synthetic", project_revision=1,
        transcripts=[tr_gap, tr_gap], ranges=[(0.0, 1.5), (1.62, 4.0)], pauses=pauses, media_root=tmp_path,
    )
    assert gap_meta["clips"][0]["_tail_can_extend"] is True
    gap_long, _ = batch.build_batch_plan(
        [src_rng, src_rng], "第一段。第二段。", {**spec25, "target_duration_sec": 4},
        project_id="synthetic", project_revision=1,
        transcripts=[tr_gap, tr_gap], ranges=[(0.0, 1.5), (1.62, 4.0)], pauses=pauses,
        decisions={gap_meta["clips"][0]["_tail_id"]: "longer"}, media_root=tmp_path,
    )
    assert gap_long["clips"][0]["source_end_sec"] == pytest.approx(1.6, abs=0.04)
    assert gap_long["clips"][0]["source_end_sec"] <= gap_long["clips"][1]["source_start_sec"]
    assert gap_long["clips"][1]["source_start_sec"] == gap_base["clips"][1]["source_start_sec"]

    # Boundary 3: pause after clip is < 0.2s -> yields entire pause without overlapping next clip
    src_short = tmp_path / "short_pause.mp4"
    subprocess.run([
        "ffmpeg", "-v", "error", "-nostdin", "-y",
        "-f", "lavfi", "-i", "testsrc2=size=96x64:rate=25:duration=3.5",
        "-f", "lavfi", "-i", "anoisesrc=sample_rate=48000:duration=3.5:seed=64",
        "-af", "volume=enable='between(t,1.0,1.44)':volume=0",
        "-r", "25", "-c:v", "libx264", "-preset", "ultrafast", "-color_trc", "bt709",
        "-c:a", "aac", "-ar", "48000", str(src_short),
    ], check=True, timeout=30)
    tr_short = {"segments": [{"start_sec": 0, "end_sec": 3.5, "words": [
        {"start": 0.1, "end": 0.95, "text": "前一句。"},
        {"start": 1.5, "end": 3.0, "text": "后一句。"},
    ], "text": "前一句。后一句。"}]}
    sp_base, sp_meta = batch.build_batch_plan(
        [src_short], "前一句。后一句。", {**spec25, "target_duration_sec": 3.5},
        project_id="synthetic", project_revision=1,
        transcripts=[tr_short], pauses=pauses, media_root=tmp_path,
    )
    assert len(sp_base["clips"]) == 2
    gap_sec = sp_base["clips"][1]["source_start_sec"] - sp_base["clips"][0]["source_end_sec"]
    assert 0.04 <= gap_sec < 0.2
    sp_long, sp_long_meta = batch.build_batch_plan(
        [src_short], "前一句。后一句。", {**spec25, "target_duration_sec": 3.5},
        project_id="synthetic", project_revision=1,
        transcripts=[tr_short], pauses=pauses,
        decisions={sp_meta["clips"][0]["_tail_id"]: "longer"}, media_root=tmp_path,
    )
    assert sp_long["clips"][0]["source_end_sec"] == pytest.approx(sp_base["clips"][1]["source_start_sec"], abs=0.002)
    assert sp_long["clips"][0]["source_end_sec"] <= sp_long["clips"][1]["source_start_sec"]
    assert sp_long["clips"][1]["source_start_sec"] == sp_base["clips"][1]["source_start_sec"]
    assert sp_long["duration_sec"] == pytest.approx(sp_base["duration_sec"] + gap_sec, abs=0.002)
    assert next(c for c in sp_long_meta["cuts"] if c["kind"] == "pause")["state"] == "kept"


def test_simultaneous_pause_retake_filler_and_tail_decisions_no_overlap(tmp_path):
    """Combining tail longer + pause/retake/filler edits applies all without overlap or reversal."""
    src = tmp_path / "combo.mp4"
    subprocess.run([
        "ffmpeg", "-v", "error", "-nostdin", "-y",
        "-f", "lavfi", "-i", "testsrc2=size=96x64:rate=25:duration=6",
        "-f", "lavfi", "-i", "anoisesrc=sample_rate=48000:duration=6:seed=65",
        "-af", "volume=enable='between(t,1.0,2.0)':volume=0",
        "-r", "25", "-c:v", "libx264", "-preset", "ultrafast", "-color_trc", "bt709",
        "-c:a", "aac", "-ar", "48000", str(src),
    ], check=True, timeout=30)
    tr = {"segments": [{"start_sec": 0, "end_sec": 6, "words": [
        {"start": 0.1, "end": 0.95, "text": "第一句讲清楚。"},
        {"start": 2.1, "end": 2.4, "text": "其实"},
        {"start": 2.5, "end": 3.3, "text": "第二句说完整。"},
        {"start": 3.4, "end": 4.2, "text": "第二句说完整。"},
        {"start": 4.3, "end": 4.6, "text": "就是说"},
        {"start": 4.7, "end": 5.5, "text": "第三句收好尾。"},
    ], "text": "第一句讲清楚。其实第二句说完整。第二句说完整。就是说第三句收好尾。"}]}
    script = "第一句讲清楚。第二句说完整。第三句收好尾。"
    spec25 = {**SPEC, "fps": 25, "target_duration_sec": 6}
    pauses = {"thresholdDb": -35, "minSeconds": 0.4, "keepSeconds": 0.12}

    base_edl, base_meta = batch.build_batch_plan(
        [src], script, spec25, project_id="synthetic", project_revision=1,
        transcripts=[tr], pauses=pauses, media_root=tmp_path,
    )
    tail0_id = base_meta["clips"][0]["_tail_id"]
    fillers = [c for c in base_meta["cuts"] if c["kind"] == "filler"]
    retake = next(c for c in base_meta["cuts"] if c["kind"] == "retake")
    assert len(fillers) == 2

    decisions = {
        tail0_id: "longer",
        fillers[0]["id"]: "cut",
        fillers[1]["id"]: "cut",
        retake["id"]: "keep",
    }
    combo_edl, combo_meta = batch.build_batch_plan(
        [src], script, spec25, project_id="synthetic", project_revision=1,
        transcripts=[tr], pauses=pauses, decisions=decisions, media_root=tmp_path,
    )
    clips = combo_edl["clips"]
    assert len(clips) >= 3
    # Tail extended on clip 0
    assert clips[0]["source_end_sec"] == pytest.approx(base_edl["clips"][0]["source_end_sec"] + 0.2, abs=0.04)
    # Fillers cut and retake kept
    cut_by_id = {c["id"]: c for c in combo_meta["cuts"]}
    assert cut_by_id[fillers[0]["id"]]["state"] == "cut"
    assert cut_by_id[fillers[1]["id"]]["state"] == "cut"
    assert cut_by_id[retake["id"]]["state"] == "kept"
    # Strictly monotonic, non-overlapping in both source and timeline
    for i, clip in enumerate(clips):
        assert clip["source_end_sec"] > clip["source_start_sec"]
        assert clip["timeline_end_sec"] > clip["timeline_start_sec"]
        if i > 0:
            prev = clips[i - 1]
            assert clip["source_start_sec"] >= prev["source_end_sec"] - 1e-9
            assert clip["timeline_start_sec"] == pytest.approx(prev["timeline_end_sec"], abs=0.002)


def test_no_decisions_exact_zero_regression(request_data, sources):
    """Without decisions, legacy and non-legacy outputs match fixed baseline without drift."""
    res_none = batch.spoken_batch_roughcut(**request_data)
    edl_none = res_none["edl"]
    assert [(c["source_file"], c["source_start_sec"], c["source_end_sec"],
             c["timeline_start_sec"], c["timeline_end_sec"], c["time_range"]) for c in edl_none["clips"]] == [
        (str(sources[0]), 0, 1.1, 0, 1.1, "0.000-1.100"),
        (str(sources[1]), 0, 2.0, 1.1, 3.1, "1.100-3.100"),
    ]
    assert edl_none["captions"] == [
        {"start": 0.1, "end": 0.9, "text": "那么今天看开头。"},
        {"start": 1.3, "end": 2.8, "text": "一起看例子。这里是结尾。"},
    ]
    assert edl_none["duration_sec"] == 3.1

    plan_none, _ = batch.build_batch_plan(
        sources, request_data["script"], SPEC,
        project_id="synthetic", project_revision=2,
        transcripts=request_data["transcripts"],
        ranges=[(0.0, 2.0), (0.0, 2.0)], media_root=sources[0].parent, decisions=None,
    )
    plan_empty, _ = batch.build_batch_plan(
        sources, request_data["script"], SPEC,
        project_id="synthetic", project_revision=2,
        transcripts=request_data["transcripts"],
        ranges=[(0.0, 2.0), (0.0, 2.0)], media_root=sources[0].parent, decisions={},
    )
    assert plan_none == plan_empty


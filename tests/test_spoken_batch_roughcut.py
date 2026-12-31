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


def _make_av_take(path: Path, *, duration: float, fps: int = 25, freq: int = 400,
                  silence: tuple[float, float] | None = None, seed: int = 71) -> Path:
    cmd = [
        "ffmpeg", "-v", "error", "-nostdin", "-y",
        "-f", "lavfi", "-i", f"testsrc2=size=96x64:rate={fps}:duration={duration}",
    ]
    if silence is not None:
        s0, s1 = silence
        cmd += [
            "-f", "lavfi", "-i", f"anoisesrc=sample_rate=48000:duration={duration}:seed={seed}",
            "-af", f"volume=enable='between(t,{s0},{s1})':volume=0",
        ]
    else:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=48000:duration={duration}"]
    cmd += [
        "-r", str(fps), "-c:v", "libx264", "-preset", "ultrafast", "-color_trc", "bt709",
        "-c:a", "aac", "-ar", "48000", str(path),
    ]
    subprocess.run(cmd, check=True, timeout=30)
    return path


def _seg_transcript(segments: list[dict]) -> dict:
    out = []
    for seg in segments:
        words = [{"start": a, "end": b, "text": t} for a, b, t in seg["words"]]
        row = {
            "start_sec": seg["start_sec"],
            "end_sec": seg["end_sec"],
            "words": words,
            "text": "".join(w["text"] for w in words),
        }
        if "speaker" in seg:
            row["speaker"] = seg["speaker"]
        out.append(row)
    return {"segments": out}


def test_retake_first_eligibility_counterexamples_reject_first(sources, tmp_path):
    """Half-sentence, 3-takes, cross-speaker, conflict, out-of-order, intentional repeat, and non-retakes reject 'first'."""
    root = sources[0].parent
    spec2 = {**SPEC, "target_duration_sec": 3}

    # 1) 半句重启 (half-sentence restart)
    _, meta_half = batch.build_batch_plan(
        sources, "今天讲算法和应用。这里是结尾。", spec2,
        project_id="synthetic", project_revision=1,
        transcripts=[
            _transcript((0.1, 0.7, "今天讲算法，")),
            _transcript((0.1, 0.9, "今天讲算法和应用。"), (1.0, 1.8, "这里是结尾。")),
        ],
        ranges=[(0.0, 2.0), (0.0, 2.0)], media_root=root,
    )
    half_retake = next(c for c in meta_half["cuts"] if c["kind"] == "retake")
    assert half_retake["reason"] == "script_interrupted_restart"
    assert half_retake["auto_cut_allowed"] is True
    assert half_retake["can_choose_first"] is False
    with pytest.raises(batch.BatchError, match="^decision_invalid$"):
        batch.build_batch_plan(
            sources, "今天讲算法和应用。这里是结尾。", spec2,
            project_id="synthetic", project_revision=1,
            transcripts=[
                _transcript((0.1, 0.7, "今天讲算法，")),
                _transcript((0.1, 0.9, "今天讲算法和应用。"), (1.0, 1.8, "这里是结尾。")),
            ],
            ranges=[(0.0, 2.0), (0.0, 2.0)], decisions={half_retake["id"]: "first"}, media_root=root,
        )

    # 2) 三遍 (three takes of the same sentence)
    tr_three = [
        _transcript((0.1, 0.5, "今天看开头。"), (0.6, 1.1, "一起看例子。"), (1.2, 1.8, "一起看例子。")),
        _transcript((0.1, 0.8, "一起看例子。"), (1.0, 1.8, "这里是结尾。")),
    ]
    _, meta_three = batch.build_batch_plan(
        sources, "今天看开头。一起看例子。这里是结尾。", spec2,
        project_id="synthetic", project_revision=1,
        transcripts=tr_three, ranges=[(0.0, 2.0), (0.0, 2.0)], media_root=root,
    )
    three_retakes = [c for c in meta_three["cuts"] if c["kind"] == "retake"]
    assert len(three_retakes) == 2
    assert all(r["can_choose_first"] is False for r in three_retakes)
    for rec in three_retakes:
        with pytest.raises(batch.BatchError, match="^decision_invalid$"):
            batch.build_batch_plan(
                sources, "今天看开头。一起看例子。这里是结尾。", spec2,
                project_id="synthetic", project_revision=1,
                transcripts=tr_three, ranges=[(0.0, 2.0), (0.0, 2.0)],
                decisions={rec["id"]: "first"}, media_root=root,
            )

    # 3) 异人 (different speakers)
    tr_spk = [
        _seg_transcript([{"start_sec": 0.0, "end_sec": 2.0, "speaker": "A",
                          "words": [(0.1, 0.7, "今天看开头。"), (0.9, 1.7, "一起看例子。")]}]),
        _seg_transcript([{"start_sec": 0.0, "end_sec": 2.0, "speaker": "B",
                          "words": [(0.1, 0.8, "一起看例子。"), (1.0, 1.8, "这里是结尾。")]}]),
    ]
    _, meta_spk = batch.build_batch_plan(
        sources, "今天看开头。一起看例子。这里是结尾。", spec2,
        project_id="synthetic", project_revision=1,
        transcripts=tr_spk, ranges=[(0.0, 2.0), (0.0, 2.0)], media_root=root,
    )
    spk_retake = next(c for c in meta_spk["cuts"] if c["kind"] == "retake")
    assert spk_retake["auto_cut_allowed"] is False
    assert spk_retake["can_choose_first"] is False
    with pytest.raises(batch.BatchError, match="^decision_invalid$"):
        batch.build_batch_plan(
            sources, "今天看开头。一起看例子。这里是结尾。", spec2,
            project_id="synthetic", project_revision=1,
            transcripts=tr_spk, ranges=[(0.0, 2.0), (0.0, 2.0)],
            decisions={spk_retake["id"]: "first"}, media_root=root,
        )

    # 4a) 冲突 (half-restart + full retake competing for the same repeated_at)
    tr_conflict = [
        _transcript((0.05, 0.5, "今天讲算法，"), (0.6, 1.6, "今天讲算法和应用。")),
        _transcript((0.1, 0.9, "今天讲算法和应用。"), (1.0, 1.8, "这里是结尾。")),
    ]
    _, meta_conflict = batch.build_batch_plan(
        sources, "今天讲算法和应用。这里是结尾。", spec2,
        project_id="synthetic", project_revision=1,
        transcripts=tr_conflict, ranges=[(0.0, 2.0), (0.0, 2.0)], media_root=root,
    )
    conflict_retakes = [c for c in meta_conflict["cuts"] if c["kind"] == "retake"]
    assert len(conflict_retakes) == 2
    assert any(r["reason"] == "script_repeated_sentence" for r in conflict_retakes)
    assert all(r["can_choose_first"] is False for r in conflict_retakes)
    for rec in conflict_retakes:
        with pytest.raises(batch.BatchError, match="^decision_invalid$"):
            batch.build_batch_plan(
                sources, "今天讲算法和应用。这里是结尾。", spec2,
                project_id="synthetic", project_revision=1,
                transcripts=tr_conflict, ranges=[(0.0, 2.0), (0.0, 2.0)],
                decisions={rec["id"]: "first"}, media_root=root,
            )

    # 4b) 冲突 (third full occurrence appearing after the kept sentence)
    tr_late_third = [
        _transcript((0.1, 0.6, "今天看开头。"), (0.7, 1.2, "一起看例子。"), (1.3, 1.9, "一起看例子。")),
        _transcript((0.1, 0.8, "这里是结尾。"), (1.0, 1.8, "一起看例子。")),
    ]
    _, meta_late = batch.build_batch_plan(
        sources, "今天看开头。一起看例子。这里是结尾。", spec2,
        project_id="synthetic", project_revision=1,
        transcripts=tr_late_third, ranges=[(0.0, 2.0), (0.0, 2.0)], media_root=root,
    )
    late_retake = next(c for c in meta_late["cuts"] if c["kind"] == "retake")
    assert late_retake["can_choose_first"] is False
    with pytest.raises(batch.BatchError, match="^decision_invalid$"):
        batch.build_batch_plan(
            sources, "今天看开头。一起看例子。这里是结尾。", spec2,
            project_id="synthetic", project_revision=1,
            transcripts=tr_late_third, ranges=[(0.0, 2.0), (0.0, 2.0)],
            decisions={late_retake["id"]: "first"}, media_root=root,
        )

    # 5) 错序 (script "甲。乙。" recorded as "乙。甲。乙。", each >= 4 chars)
    tr_order = [
        _transcript((0.1, 0.8, "一起看例子。"), (1.0, 1.8, "今天看开头。")),
        _transcript((0.2, 1.0, "一起看例子。")),
    ]
    _, meta_order = batch.build_batch_plan(
        sources, "今天看开头。一起看例子。", spec2,
        project_id="synthetic", project_revision=1,
        transcripts=tr_order, ranges=[(0.0, 2.0), (0.0, 2.0)], media_root=root,
    )
    order_retake = next(c for c in meta_order["cuts"] if c["kind"] == "retake")
    assert order_retake["reason"] == "script_repeated_sentence"
    assert order_retake["can_choose_first"] is False
    with pytest.raises(batch.BatchError, match="^decision_invalid$"):
        batch.build_batch_plan(
            sources, "今天看开头。一起看例子。", spec2,
            project_id="synthetic", project_revision=1,
            transcripts=tr_order, ranges=[(0.0, 2.0), (0.0, 2.0)],
            decisions={order_retake["id"]: "first"}, media_root=root,
        )

    # 6a) 稿中故意重复 (2 readings for 2 intentional script sentences -> 0 retake candidates)
    tr_intent2 = [
        _transcript((0.1, 0.8, "今天看开头。"), (1.0, 1.8, "一起看例子。")),
        _transcript((0.1, 0.8, "一起看例子。"), (1.0, 1.8, "这里是结尾。")),
    ]
    _, meta_intent2 = batch.build_batch_plan(
        sources, "今天看开头。一起看例子。一起看例子。这里是结尾。", spec2,
        project_id="synthetic", project_revision=1,
        transcripts=tr_intent2, ranges=[(0.0, 2.0), (0.0, 2.0)], media_root=root,
    )
    assert [c for c in meta_intent2["cuts"] if c["kind"] == "retake"] == []

    # 6b) 稿中故意重复 + 多录一遍 (3 readings for 2 intentional script sentences -> can_choose_first=False)
    tr_intent3 = [
        _transcript((0.1, 0.5, "今天看开头。"), (0.6, 1.1, "一起看例子。"), (1.2, 1.8, "一起看例子。")),
        _transcript((0.1, 0.8, "一起看例子。"), (1.0, 1.8, "这里是结尾。")),
    ]
    _, meta_intent3 = batch.build_batch_plan(
        sources, "今天看开头。一起看例子。一起看例子。这里是结尾。", spec2,
        project_id="synthetic", project_revision=1,
        transcripts=tr_intent3, ranges=[(0.0, 2.0), (0.0, 2.0)], media_root=root,
    )
    intent3_retakes = [c for c in meta_intent3["cuts"] if c["kind"] == "retake"]
    assert len(intent3_retakes) == 1
    assert intent3_retakes[0]["can_choose_first"] is False
    with pytest.raises(batch.BatchError, match="^decision_invalid$"):
        batch.build_batch_plan(
            sources, "今天看开头。一起看例子。一起看例子。这里是结尾。", spec2,
            project_id="synthetic", project_revision=1,
            transcripts=tr_intent3, ranges=[(0.0, 2.0), (0.0, 2.0)],
            decisions={intent3_retakes[0]["id"]: "first"}, media_root=root,
        )

    # 7) Non-retake targets (pause / filler / clip tail) must reject 'first'
    src_p = _make_av_take(tmp_path / "non_retake.mp4", duration=4.0, fps=25, silence=(1.0, 2.0), seed=72)
    tr_p = _seg_transcript([{"start_sec": 0.0, "end_sec": 4.0, "words": [
        (0.1, 0.45, "前一句。"), (0.5, 0.7, "其实"), (0.75, 0.95, "接上。"), (2.1, 3.5, "后一句。"),
    ]}])
    pauses_cfg = {"thresholdDb": -35, "minSeconds": 0.4, "keepSeconds": 0.12}
    _, meta_p = batch.build_batch_plan(
        [src_p], "前一句。接上。后一句。", {**SPEC, "fps": 25, "target_duration_sec": 4},
        project_id="synthetic", project_revision=1,
        transcripts=[tr_p], pauses=pauses_cfg, media_root=tmp_path,
    )
    pause_id = next(c["id"] for c in meta_p["cuts"] if c["kind"] == "pause")
    filler_id = next(c["id"] for c in meta_p["cuts"] if c["kind"] == "filler")
    tail_id = meta_p["clips"][0]["_tail_id"]
    for bad_id in (pause_id, filler_id, tail_id):
        with pytest.raises(batch.BatchError, match="^decision_invalid$"):
            batch.build_batch_plan(
                [src_p], "前一句。接上。后一句。", {**SPEC, "fps": 25, "target_duration_sec": 4},
                project_id="synthetic", project_revision=1,
                transcripts=[tr_p], pauses=pauses_cfg, decisions={bad_id: "first"}, media_root=tmp_path,
            )


def test_retake_first_four_scenarios_and_av_verification(tmp_path, monkeypatch):
    """Verify first/cut/keep across same-file, cross-file, different-range, and unequal-length retakes."""
    class _DynamicMCP(_MemoryMCP):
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

    monkeypatch.setattr(batch.concat_adapter, "ConcatMCP", _DynamicMCP)
    spec25 = {**SPEC, "fps": 25, "target_duration_sec": 4}
    script = "今天看开头。一起看例子。这里是结尾。"

    def _caption_count(edl: dict, phrase: str) -> int:
        return "".join(c["text"] for c in edl["captions"]).count(phrase)

    def _assert_av_sync(edl: dict) -> None:
        assert edl["clips"]
        for i, c in enumerate(edl["clips"]):
            src_dur = round(c["source_end_sec"] - c["source_start_sec"], 3)
            tl_dur = round(c["timeline_end_sec"] - c["timeline_start_sec"], 3)
            assert src_dur > 0 and src_dur == pytest.approx(tl_dur, abs=0.002)
            if i > 0:
                assert c["timeline_start_sec"] == pytest.approx(edl["clips"][i - 1]["timeline_end_sec"], abs=0.002)

    # Scenario A: 同文件 (single take)
    same_src = _make_av_take(tmp_path / "same.mp4", duration=4.5, fps=25, freq=440)
    tr_same = _seg_transcript([{"start_sec": 0.0, "end_sec": 4.5, "words": [
        (0.1, 0.8, "今天看开头。"),
        (1.0, 1.7, "一起看例子。"),
        (2.0, 2.7, "一起看例子。"),
        (3.0, 3.8, "这里是结尾。"),
    ]}])
    edl_cut, meta_cut = batch.build_batch_plan(
        [same_src], script, spec25, project_id="synthetic", project_revision=1,
        transcripts=[tr_same], ranges=[(0.0, 4.5)], media_root=tmp_path,
    )
    ret = next(c for c in meta_cut["cuts"] if c["kind"] == "retake")
    tk1 = meta_cut["takes"][0]["take_key"]
    assert ret["can_choose_first"] is True
    assert ret["take_no"] == 1 and ret["take_key"] == tk1
    assert ret["raw_start"] == pytest.approx(1.0) and ret["raw_end"] == pytest.approx(1.7)
    assert ret["repeated_at"] == {
        "source_file": str(same_src), "take_no": 1, "take_key": tk1, "start": 2.0, "end": 2.7,
    }
    assert _caption_count(edl_cut, "一起看例子。") == 1
    assert all(not (c["source_start_sec"] <= 1.0 and c["source_end_sec"] >= 1.7) for c in edl_cut["clips"])
    assert any(c["source_start_sec"] <= 2.0 and c["source_end_sec"] >= 2.7 for c in edl_cut["clips"])

    edl_first, meta_first = batch.build_batch_plan(
        [same_src], script, spec25, project_id="synthetic", project_revision=1,
        transcripts=[tr_same], ranges=[(0.0, 4.5)], decisions={ret["id"]: "first"}, media_root=tmp_path,
    )
    ret_first = next(c for c in meta_first["cuts"] if c["id"] == ret["id"])
    assert ret_first["take_no"] == 1 and ret_first["take_key"] == tk1
    assert ret_first["raw_start"] == pytest.approx(1.0) and ret_first["raw_end"] == pytest.approx(1.7)
    assert ret_first["repeated_at"] == ret["repeated_at"]
    assert ret_first["cut_take_no"] == 1 and ret_first["cut_take_key"] == tk1
    assert ret_first["cut_source_file"] == str(same_src)
    assert ret_first["cut_start"] == pytest.approx(2.0) and ret_first["cut_end"] == pytest.approx(2.7)
    assert ret_first["state"] == "cut"
    assert _caption_count(edl_first, "一起看例子。") == 1
    assert any(c["source_start_sec"] <= 1.0 and c["source_end_sec"] >= 1.7 for c in edl_first["clips"])
    assert all(not (c["source_start_sec"] <= 2.0 and c["source_end_sec"] >= 2.7) for c in edl_first["clips"])
    _assert_av_sync(edl_first)

    edl_keep, meta_keep = batch.build_batch_plan(
        [same_src], script, spec25, project_id="synthetic", project_revision=1,
        transcripts=[tr_same], ranges=[(0.0, 4.5)], decisions={ret["id"]: "keep"}, media_root=tmp_path,
    )
    assert next(c for c in meta_keep["cuts"] if c["id"] == ret["id"])["state"] == "kept"
    assert _caption_count(edl_keep, "一起看例子。") == 2
    _assert_av_sync(edl_keep)

    # End-to-end spoken_batch_roughcut + Concat readback for same-file 'first'
    same_res = batch.spoken_batch_roughcut(
        [same_src], script, spec25, output_dir=tmp_path / "same_first_out",
        project_id="synthetic", project_revision=1, transcripts=[tr_same],
        ranges=[(0.0, 4.5)], decisions={ret["id"]: "first"}, media_root=tmp_path,
    )
    assert same_res["status"] == "candidate"
    assert [p["source_start"] for p in same_res["receipt"]["readback"]["pictures"]] == [0.0, 2.72]

    # Scenario B: 跨文件 (cross file)
    file_a = _make_av_take(tmp_path / "cross_a.mp4", duration=3.0, fps=25, freq=400)
    file_b = _make_av_take(tmp_path / "cross_b.mp4", duration=3.0, fps=25, freq=630)
    tr_cross = [
        _seg_transcript([{"start_sec": 0.0, "end_sec": 3.0, "words": [
            (0.1, 0.8, "今天看开头。"), (1.0, 1.7, "一起看例子。"),
        ]}]),
        _seg_transcript([{"start_sec": 0.0, "end_sec": 3.0, "words": [
            (0.2, 0.9, "一起看例子。"), (1.2, 2.2, "这里是结尾。"),
        ]}]),
    ]
    c_cut_edl, c_cut_meta = batch.build_batch_plan(
        [file_a, file_b], script, spec25, project_id="synthetic", project_revision=1,
        transcripts=tr_cross, ranges=[(0.0, 3.0), (0.0, 3.0)], media_root=tmp_path,
    )
    c_ret = next(c for c in c_cut_meta["cuts"] if c["kind"] == "retake")
    tk_a, tk_b = c_cut_meta["takes"][0]["take_key"], c_cut_meta["takes"][1]["take_key"]
    assert tk_a != tk_b and c_ret["can_choose_first"] is True
    assert c_ret["take_no"] == 1 and c_ret["take_key"] == tk_a
    assert c_ret["repeated_at"] == {
        "source_file": str(file_b), "take_no": 2, "take_key": tk_b, "start": 0.2, "end": 0.9,
    }
    assert _caption_count(c_cut_edl, "一起看例子。") == 1

    c_first_edl, c_first_meta = batch.build_batch_plan(
        [file_a, file_b], script, spec25, project_id="synthetic", project_revision=1,
        transcripts=tr_cross, ranges=[(0.0, 3.0), (0.0, 3.0)],
        decisions={c_ret["id"]: "first"}, media_root=tmp_path,
    )
    c_ret_f = next(c for c in c_first_meta["cuts"] if c["id"] == c_ret["id"])
    assert c_ret_f["take_no"] == 1 and c_ret_f["take_key"] == tk_a
    assert c_ret_f["raw_start"] == pytest.approx(1.0) and c_ret_f["raw_end"] == pytest.approx(1.7)
    assert c_ret_f["repeated_at"] == c_ret["repeated_at"]
    assert c_ret_f["cut_take_no"] == 2 and c_ret_f["cut_take_key"] == tk_b
    assert c_ret_f["cut_source_file"] == str(file_b)
    assert c_ret_f["cut_start"] == pytest.approx(0.2) and c_ret_f["cut_end"] == pytest.approx(0.9)
    assert c_ret_f["state"] == "cut"
    assert _caption_count(c_first_edl, "一起看例子。") == 1
    assert c_first_edl["clips"][0]["source_file"] == str(file_a)
    assert c_first_edl["clips"][0]["source_start_sec"] == pytest.approx(0.0)
    assert c_first_edl["clips"][0]["source_end_sec"] == pytest.approx(3.0)
    assert c_first_edl["clips"][1]["source_file"] == str(file_b)
    assert c_first_edl["clips"][1]["source_start_sec"] == pytest.approx(0.9, abs=0.04)
    assert "一起看例子。" not in c_first_edl["clips"][1]["caption"]
    _assert_av_sync(c_first_edl)

    # Re-run stability (cut -> keep -> first)
    c_keep_edl, _ = batch.build_batch_plan(
        [file_a, file_b], script, spec25, project_id="synthetic", project_revision=1,
        transcripts=tr_cross, ranges=[(0.0, 3.0), (0.0, 3.0)],
        decisions={c_ret["id"]: "keep"}, media_root=tmp_path,
    )
    assert _caption_count(c_keep_edl, "一起看例子。") == 2
    c_first_rerun, _ = batch.build_batch_plan(
        [file_a, file_b], script, spec25, project_id="synthetic", project_revision=1,
        transcripts=tr_cross, ranges=[(0.0, 3.0), (0.0, 3.0)],
        decisions={c_ret["id"]: "first"}, media_root=tmp_path,
    )
    assert c_first_rerun == c_first_edl

    cross_res = batch.spoken_batch_roughcut(
        [file_a, file_b], script, spec25, output_dir=tmp_path / "cross_first_out",
        project_id="synthetic", project_revision=1, transcripts=tr_cross,
        ranges=[(0.0, 3.0), (0.0, 3.0)], decisions={c_ret["id"]: "first"}, media_root=tmp_path,
    )
    assert [p["source"] for p in cross_res["receipt"]["readback"]["pictures"]] == [str(file_a), str(file_b)]
    assert cross_res["receipt"]["readback"]["pictures"][1]["source_start"] == pytest.approx(0.9, abs=0.04)

    # Scenario C: 不同范围 (same file, two non-overlapping ranges)
    tr_ranges = _seg_transcript([{"start_sec": 0.0, "end_sec": 4.5, "words": [
        (0.1, 0.8, "今天看开头。"),
        (1.0, 1.7, "一起看例子。"),
        (2.4, 3.1, "一起看例子。"),
        (3.3, 4.2, "这里是结尾。"),
    ]}])
    r_ranges = [(0.0, 2.0), (2.2, 4.5)]
    r_cut_edl, r_cut_meta = batch.build_batch_plan(
        [same_src, same_src], script, spec25, project_id="synthetic", project_revision=1,
        transcripts=[tr_ranges, tr_ranges], ranges=r_ranges, media_root=tmp_path,
    )
    r_ret = next(c for c in r_cut_meta["cuts"] if c["kind"] == "retake")
    rtk1, rtk2 = r_cut_meta["takes"][0]["take_key"], r_cut_meta["takes"][1]["take_key"]
    assert rtk1 != rtk2 and r_ret["can_choose_first"] is True
    assert r_ret["take_no"] == 1 and r_ret["take_key"] == rtk1
    assert r_ret["repeated_at"] == {
        "source_file": str(same_src), "take_no": 2, "take_key": rtk2, "start": 2.4, "end": 3.1,
    }
    assert _caption_count(r_cut_edl, "一起看例子。") == 1

    r_first_edl, r_first_meta = batch.build_batch_plan(
        [same_src, same_src], script, spec25, project_id="synthetic", project_revision=1,
        transcripts=[tr_ranges, tr_ranges], ranges=r_ranges,
        decisions={r_ret["id"]: "first"}, media_root=tmp_path,
    )
    r_ret_f = next(c for c in r_first_meta["cuts"] if c["id"] == r_ret["id"])
    assert r_ret_f["cut_take_no"] == 2 and r_ret_f["cut_take_key"] == rtk2
    assert r_ret_f["cut_start"] == pytest.approx(2.4) and r_ret_f["cut_end"] == pytest.approx(3.1)
    assert _caption_count(r_first_edl, "一起看例子。") == 1
    assert r_first_edl["clips"][0]["take_no"] == 1
    assert r_first_edl["clips"][0]["source_start_sec"] == pytest.approx(0.0)
    assert r_first_edl["clips"][0]["source_end_sec"] == pytest.approx(2.0)
    assert r_first_edl["clips"][1]["take_no"] == 2
    assert r_first_edl["clips"][1]["source_start_sec"] == pytest.approx(3.1, abs=0.04)
    _assert_av_sync(r_first_edl)

    r_keep_edl, _ = batch.build_batch_plan(
        [same_src, same_src], script, spec25, project_id="synthetic", project_revision=1,
        transcripts=[tr_ranges, tr_ranges], ranges=r_ranges,
        decisions={r_ret["id"]: "keep"}, media_root=tmp_path,
    )
    assert _caption_count(r_keep_edl, "一起看例子。") == 2
    _assert_av_sync(r_keep_edl)

    # Scenario D: 不等长 (unequal-length readings: 0.48s vs 1.48s, frame-aligned at 25fps)
    uneq_a = _make_av_take(tmp_path / "uneq_a.mp4", duration=1.44, fps=25, freq=420)
    uneq_b = _make_av_take(tmp_path / "uneq_b.mp4", duration=3.0, fps=25, freq=660)
    tr_uneq = [
        _seg_transcript([{"start_sec": 0.0, "end_sec": 1.44, "words": [
            (0.04, 0.80, "今天看开头。"), (0.92, 1.40, "一起看例子。"),
        ]}]),
        _seg_transcript([{"start_sec": 0.0, "end_sec": 3.0, "words": [
            (0.04, 1.52, "一起看例子。"), (1.60, 2.92, "这里是结尾。"),
        ]}]),
    ]
    u_cut_edl, u_cut_meta = batch.build_batch_plan(
        [uneq_a, uneq_b], script, spec25, project_id="synthetic", project_revision=1,
        transcripts=tr_uneq, ranges=[(0.0, 1.44), (0.0, 3.0)], media_root=tmp_path,
    )
    u_ret = next(c for c in u_cut_meta["cuts"] if c["kind"] == "retake")
    assert u_ret["can_choose_first"] is True
    u_first_edl, _ = batch.build_batch_plan(
        [uneq_a, uneq_b], script, spec25, project_id="synthetic", project_revision=1,
        transcripts=tr_uneq, ranges=[(0.0, 1.44), (0.0, 3.0)],
        decisions={u_ret["id"]: "first"}, media_root=tmp_path,
    )
    u_keep_edl, _ = batch.build_batch_plan(
        [uneq_a, uneq_b], script, spec25, project_id="synthetic", project_revision=1,
        transcripts=tr_uneq, ranges=[(0.0, 1.44), (0.0, 3.0)],
        decisions={u_ret["id"]: "keep"}, media_root=tmp_path,
    )
    assert _caption_count(u_cut_edl, "一起看例子。") == 1
    assert _caption_count(u_first_edl, "一起看例子。") == 1
    assert _caption_count(u_keep_edl, "一起看例子。") == 2
    # Keeping the 0.48s first reading and cutting the 1.48s second reading yields ~1.0s shorter output than 'cut'
    assert u_cut_edl["duration_sec"] - u_first_edl["duration_sec"] == pytest.approx(1.0, abs=0.08)
    assert u_keep_edl["duration_sec"] - u_cut_edl["duration_sec"] == pytest.approx(0.52, abs=0.08)
    assert u_keep_edl["duration_sec"] - u_first_edl["duration_sec"] == pytest.approx(1.52, abs=0.08)
    _assert_av_sync(u_cut_edl)
    _assert_av_sync(u_first_edl)
    _assert_av_sync(u_keep_edl)


def test_tail_longer_capped_by_deleted_retake_start(tmp_path):
    """Tail longer stops at a same-take deleted retake's start (mid-take, end-of-take, and partial gap)."""
    spec25 = {**SPEC, "fps": 25, "target_duration_sec": 5}

    # Case 1: mid-take deleted retake via 'first' immediately after Clip 0
    src_mid = _make_av_take(tmp_path / "retake_mid.mp4", duration=5.0, fps=25, freq=440)
    tr_mid = _seg_transcript([{"start_sec": 0.0, "end_sec": 5.0, "words": [
        (0.1, 0.8, "今天看开头。"),
        (0.9, 1.72, "一起看例子。"),
        (1.8, 2.7, "一起看例子。"),
        (2.9, 4.0, "这里是结尾。"),
    ]}])
    script_mid = "今天看开头。一起看例子。这里是结尾。"
    _, mid_base_meta = batch.build_batch_plan(
        [src_mid], script_mid, spec25, project_id="synthetic", project_revision=1,
        transcripts=[tr_mid], ranges=[(0.0, 5.0)], media_root=tmp_path,
    )
    mid_ret = next(c for c in mid_base_meta["cuts"] if c["kind"] == "retake")
    mid_first_edl, mid_first_meta = batch.build_batch_plan(
        [src_mid], script_mid, spec25, project_id="synthetic", project_revision=1,
        transcripts=[tr_mid], ranges=[(0.0, 5.0)], decisions={mid_ret["id"]: "first"}, media_root=tmp_path,
    )
    assert mid_first_meta["clips"][0]["_tail_can_extend"] is False
    mid_tail_id = mid_first_meta["clips"][0]["_tail_id"]
    mid_long_edl, mid_long_meta = batch.build_batch_plan(
        [src_mid], script_mid, spec25, project_id="synthetic", project_revision=1,
        transcripts=[tr_mid], ranges=[(0.0, 5.0)],
        decisions={mid_ret["id"]: "first", mid_tail_id: "longer"}, media_root=tmp_path,
    )
    assert mid_long_edl["clips"] == mid_first_edl["clips"]
    assert mid_long_edl["clips"][0]["source_end_sec"] <= 1.8 + 1e-6
    mid_rec = next(c for c in mid_long_meta["cuts"] if c["id"] == mid_ret["id"])
    assert mid_rec["state"] == "cut" and mid_rec["cut_start"] == pytest.approx(1.8)

    # Case 2: end-of-take deleted retake via 'first' (Clip 0 is the LAST clip of the take!)
    src_tail = _make_av_take(tmp_path / "retake_tail.mp4", duration=4.0, fps=25, freq=480)
    tr_tail = _seg_transcript([{"start_sec": 0.0, "end_sec": 4.0, "words": [
        (0.1, 0.8, "今天看开头。"),
        (0.9, 1.72, "一起看例子。"),
        (1.8, 2.8, "一起看例子。"),
    ]}])
    script_tail = "今天看开头。一起看例子。"
    _, tail_base_meta = batch.build_batch_plan(
        [src_tail], script_tail, {**spec25, "target_duration_sec": 4},
        project_id="synthetic", project_revision=1,
        transcripts=[tr_tail], ranges=[(0.0, 4.0)], media_root=tmp_path,
    )
    tail_ret = next(c for c in tail_base_meta["cuts"] if c["kind"] == "retake")
    t_first_edl, t_first_meta = batch.build_batch_plan(
        [src_tail], script_tail, {**spec25, "target_duration_sec": 4},
        project_id="synthetic", project_revision=1,
        transcripts=[tr_tail], ranges=[(0.0, 4.0)], decisions={tail_ret["id"]: "first"}, media_root=tmp_path,
    )
    assert len(t_first_edl["clips"]) == 1
    assert t_first_meta["clips"][0]["_tail_can_extend"] is False
    t_long_edl, _ = batch.build_batch_plan(
        [src_tail], script_tail, {**spec25, "target_duration_sec": 4},
        project_id="synthetic", project_revision=1,
        transcripts=[tr_tail], ranges=[(0.0, 4.0)],
        decisions={tail_ret["id"]: "first", t_first_meta["clips"][0]["_tail_id"]: "longer"}, media_root=tmp_path,
    )
    assert t_long_edl["clips"] == t_first_edl["clips"]
    assert t_long_edl["clips"][0]["source_end_sec"] <= 1.8 + 1e-6

    # Case 3: short pause gap (< 0.2s) before a deleted retake extends only up to deleted retake's start
    src_gap = _make_av_take(tmp_path / "retake_gap.mp4", duration=4.5, fps=25, silence=(1.0, 1.24), seed=73)
    tr_gap_tight = _seg_transcript([{"start_sec": 0.0, "end_sec": 4.5, "words": [
        (0.1, 0.95, "今天看开头。"),
        (1.24, 2.1, "一起看例子。"),
        (2.2, 3.0, "一起看例子。"),
        (3.2, 4.2, "这里是结尾。"),
    ]}])
    pauses_tight = {"thresholdDb": -35, "minSeconds": 0.2, "keepSeconds": 0.08}
    g_base_edl, g_base_meta = batch.build_batch_plan(
        [src_gap], script_mid, {**spec25, "target_duration_sec": 4.5},
        project_id="synthetic", project_revision=1,
        transcripts=[tr_gap_tight], pauses=pauses_tight, media_root=tmp_path,
    )
    assert g_base_meta["clips"][0]["_tail_can_extend"] is True
    assert g_base_edl["clips"][0]["source_end_sec"] < 1.24
    g_long_edl, g_long_meta = batch.build_batch_plan(
        [src_gap], script_mid, {**spec25, "target_duration_sec": 4.5},
        project_id="synthetic", project_revision=1,
        transcripts=[tr_gap_tight], pauses=pauses_tight,
        decisions={g_base_meta["clips"][0]["_tail_id"]: "longer"}, media_root=tmp_path,
    )
    assert g_long_edl["clips"][0]["source_end_sec"] > g_base_edl["clips"][0]["source_end_sec"]
    assert g_long_edl["clips"][0]["source_end_sec"] <= 1.24 + 1e-6
    assert g_long_edl["clips"][0]["source_end_sec"] - g_base_edl["clips"][0]["source_end_sec"] < 0.19
    g_ret = next(c for c in g_long_meta["cuts"] if c["kind"] == "retake")
    assert g_ret["state"] == "cut" and g_ret["cut_start"] == pytest.approx(1.24)


def test_split_captions_opt_in_and_default_zero_drift(tmp_path):
    """split_captions defaults to False (0 drift on batch); True splits long lines, strips trailing punct, clamps to clip, and honors off mode."""
    src = _make_av_take(tmp_path / "split_cap.mp4", duration=6.5, fps=25, silence=(3.2, 4.2), seed=79)
    words_a = [
        (0.10, 0.45, "今天"), (0.45, 0.80, "我们"), (0.80, 1.15, "一起"),
        (1.15, 1.50, "详细"), (1.50, 1.85, "拆解"), (1.85, 2.20, "口播"),
        (2.20, 2.55, "自动"), (2.55, 2.95, "粗剪，"),
    ]
    words_b = [
        (4.30, 4.65, "然后"), (4.65, 5.00, "看看"), (5.00, 5.35, "字幕"),
        (5.35, 5.70, "怎么"), (5.70, 6.20, "拆行。"),
    ]
    tr = _seg_transcript([
        {"start_sec": 0.10, "end_sec": 2.95, "words": words_a},
        {"start_sec": 4.30, "end_sec": 6.20, "words": words_b},
    ])
    script = "".join(t for _, _, t in words_a) + "".join(t for _, _, t in words_b)
    spec25 = {**SPEC, "fps": 25, "target_duration_sec": 6.5}
    pauses = {"thresholdDb": -35, "minSeconds": 0.4, "keepSeconds": 0.12}

    # 1) Default (split_captions=False) keeps 1 cue per segment with trailing punctuation (0 drift).
    edl_def, _ = batch.build_batch_plan(
        [src], script, spec25, project_id="synthetic", project_revision=1,
        transcripts=[tr], pauses=pauses, media_root=tmp_path,
    )
    edl_false, _ = batch.build_batch_plan(
        [src], script, spec25, project_id="synthetic", project_revision=1,
        transcripts=[tr], pauses=pauses, media_root=tmp_path, split_captions=False,
    )
    assert edl_def == edl_false
    assert [c["text"] for c in edl_def["captions"]] == [
        "今天我们一起详细拆解口播自动粗剪，",
        "然后看看字幕怎么拆行。",
    ]

    # 2) Snapped path with split_captions=True splits long line, strips trailing '。，', preserves clip['caption'], clamps inside clips.
    edl_split, _ = batch.build_batch_plan(
        [src], script, spec25, project_id="synthetic", project_revision=1,
        transcripts=[tr], pauses=pauses, media_root=tmp_path, split_captions=True,
    )
    assert [c["caption"] for c in edl_split["clips"]] == [
        "今天我们一起详细拆解口播自动粗剪，",
        "然后看看字幕怎么拆行。",
    ]
    assert len(edl_split["captions"]) >= 3
    for i, cue in enumerate(edl_split["captions"]):
        assert cue["end"] > cue["start"]
        assert not cue["text"].endswith(("。", "，")), cue
        if i > 0:
            assert cue["start"] >= edl_split["captions"][i - 1]["end"] - 1e-9
        assert any(
            clip["timeline_start_sec"] - 1e-9 <= cue["start"]
            and cue["end"] <= clip["timeline_end_sec"] + 1e-9
            for clip in edl_split["clips"]
        ), (cue, edl_split["clips"])

    # 3) Legacy unsnapped path also shares the helper cleanly.
    edl_leg_def, _ = batch.build_batch_plan(
        [src], script, spec25, project_id="synthetic", project_revision=1,
        transcripts=[tr], media_root=tmp_path,
    )
    edl_leg_split, _ = batch.build_batch_plan(
        [src], script, spec25, project_id="synthetic", project_revision=1,
        transcripts=[tr], media_root=tmp_path, split_captions=True,
    )
    assert [c["text"] for c in edl_leg_def["captions"]] == [
        "今天我们一起详细拆解口播自动粗剪，",
        "然后看看字幕怎么拆行。",
    ]
    assert len(edl_leg_split["captions"]) >= 3
    assert edl_leg_split["clips"][0]["caption"] == "今天我们一起详细拆解口播自动粗剪，然后看看字幕怎么拆行。"
    assert all(not c["text"].endswith(("。", "，")) for c in edl_leg_split["captions"])

    # 4) subtitle_mode="off" / "none" yields empty captions even when split_captions=True.
    for mode in ("off", "none"):
        edl_off, _ = batch.build_batch_plan(
            [src], script, {**spec25, "subtitle_mode": mode},
            project_id="synthetic", project_revision=1,
            transcripts=[tr], pauses=pauses, media_root=tmp_path, split_captions=True,
        )
        assert edl_off["captions"] == []
        assert edl_off["clips"][0]["caption"] == "今天我们一起详细拆解口播自动粗剪，"


def test_retake_first_non_integer_frame_boundary_zero_overlap(tmp_path):
    """Non-integer-frame retake spans (e.g. 25fps [2.024, 2.976]) must have zero EDL overlap on both ends."""
    def _assert_av_sync(edl: dict) -> None:
        assert edl["clips"]
        for i, c in enumerate(edl["clips"]):
            src_dur = round(c["source_end_sec"] - c["source_start_sec"], 3)
            tl_dur = round(c["timeline_end_sec"] - c["timeline_start_sec"], 3)
            assert src_dur > 0 and src_dur == pytest.approx(tl_dur, abs=0.002)
            if i > 0:
                assert c["timeline_start_sec"] == pytest.approx(edl["clips"][i - 1]["timeline_end_sec"], abs=0.002)

    spec25 = {**SPEC, "fps": 25, "target_duration_sec": 5}
    src = _make_av_take(tmp_path / "non_int_retake.mp4", duration=5.0, fps=25, freq=440)
    tr = _seg_transcript([{"start_sec": 0.0, "end_sec": 5.0, "words": [
        (0.10, 0.80, "今天看开头。"),
        (0.90, 1.90, "一起看例子。"),
        (2.024, 2.976, "一起看例子。"),
        (3.10, 4.20, "这里是结尾。"),
    ]}])
    script = "今天看开头。一起看例子。这里是结尾。"

    _, base_meta = batch.build_batch_plan(
        [src], script, spec25, project_id="synthetic", project_revision=1,
        transcripts=[tr], ranges=[(0.0, 5.0)], media_root=tmp_path,
    )
    ret = next(c for c in base_meta["cuts"] if c["kind"] == "retake")
    assert ret["can_choose_first"] is True

    first_edl, first_meta = batch.build_batch_plan(
        [src], script, spec25, project_id="synthetic", project_revision=1,
        transcripts=[tr], ranges=[(0.0, 5.0)],
        decisions={ret["id"]: "first"}, media_root=tmp_path,
    )
    assert len(first_edl["clips"]) == 2
    clip0, clip1 = first_edl["clips"]
    # Zero overlap with deleted pass 2 [2.024, 2.976]: clip0 ends <= 2.000, clip1 starts >= 3.000.
    assert clip0["source_end_sec"] <= 2.024 + 1e-9
    assert clip0["source_end_sec"] == pytest.approx(2.0, abs=1e-6)
    assert clip1["source_start_sec"] >= 2.976 - 1e-9
    assert clip1["source_start_sec"] == pytest.approx(3.0, abs=1e-6)
    for clip in first_edl["clips"]:
        assert clip["source_end_sec"] <= 2.024 + 1e-9 or clip["source_start_sec"] >= 2.976 - 1e-9
    assert first_meta["clips"][0]["_tail_can_extend"] is False
    _assert_av_sync(first_edl)

    # Also verify default 'cut' when pass 1 is on non-integer frame bounds [1.024, 1.976].
    tr_cut = _seg_transcript([{"start_sec": 0.0, "end_sec": 5.0, "words": [
        (0.10, 0.88, "今天看开头。"),
        (1.024, 1.976, "一起看例子。"),
        (2.12, 3.00, "一起看例子。"),
        (3.20, 4.20, "这里是结尾。"),
    ]}])
    cut_edl, _ = batch.build_batch_plan(
        [src], script, spec25, project_id="synthetic", project_revision=1,
        transcripts=[tr_cut], ranges=[(0.0, 5.0)], media_root=tmp_path,
    )
    for clip in cut_edl["clips"]:
        assert clip["source_end_sec"] <= 1.024 + 1e-9 or clip["source_start_sec"] >= 1.976 - 1e-9
    _assert_av_sync(cut_edl)


def test_drop_invalid_first_requires_matching_retake_binding(tmp_path):
    """When drop_invalid_first=True (Studio), missing retake_bindings downgrades confirmed 'first' to pending."""
    spec25 = {**SPEC, "fps": 25, "target_duration_sec": 5}
    src = _make_av_take(tmp_path / "missing_binding.mp4", duration=5.0, fps=25, freq=460)
    tr = _seg_transcript([{"start_sec": 0.0, "end_sec": 5.0, "words": [
        (0.10, 0.80, "今天看开头。"),
        (0.90, 1.70, "一起看例子。"),
        (1.90, 2.70, "一起看例子。"),
        (2.90, 4.00, "这里是结尾。"),
    ]}])
    script = "今天看开头。一起看例子。这里是结尾。"

    _, base_meta = batch.build_batch_plan(
        [src], script, spec25, project_id="synthetic", project_revision=1,
        transcripts=[tr], ranges=[(0.0, 5.0)], media_root=tmp_path,
    )
    ret = next(c for c in base_meta["cuts"] if c["kind"] == "retake")
    cid = ret["id"]
    assert cid in base_meta["retake_bindings"]

    # Missing binding (None or {}) with drop_invalid_first=True must clear 'first' and fall back to default cut.
    for missing in (None, {}):
        _, meta_drop = batch.build_batch_plan(
            [src], script, spec25, project_id="synthetic", project_revision=1,
            transcripts=[tr], ranges=[(0.0, 5.0)],
            decisions={cid: "first"}, retake_bindings=missing,
            drop_invalid_first=True, media_root=tmp_path,
        )
        assert cid not in meta_drop["effective_decisions"]
        rec = next(c for c in meta_drop["cuts"] if c["id"] == cid)
        assert rec["_stale_first_cleared"] is True
        assert rec["cut_start"] == pytest.approx(0.90)

    # Matching binding with drop_invalid_first=True keeps 'first' and cuts pass 2.
    _, meta_ok = batch.build_batch_plan(
        [src], script, spec25, project_id="synthetic", project_revision=1,
        transcripts=[tr], ranges=[(0.0, 5.0)],
        decisions={cid: "first"}, retake_bindings=base_meta["retake_bindings"],
        drop_invalid_first=True, media_root=tmp_path,
    )
    assert meta_ok["effective_decisions"].get(cid) == "first"
    rec_ok = next(c for c in meta_ok["cuts"] if c["id"] == cid)
    assert rec_ok["cut_start"] == pytest.approx(1.90)

    # Non-Studio caller (drop_invalid_first=False) still accepts 'first' without retake_bindings.
    _, meta_cli = batch.build_batch_plan(
        [src], script, spec25, project_id="synthetic", project_revision=1,
        transcripts=[tr], ranges=[(0.0, 5.0)],
        decisions={cid: "first"}, retake_bindings=None,
        drop_invalid_first=False, media_root=tmp_path,
    )
    assert meta_cli["effective_decisions"].get(cid) == "first"


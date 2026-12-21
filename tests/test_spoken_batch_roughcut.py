"""U2 integration with generated AV, explicit word evidence and an in-memory MCP."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import pytest

from _support import load_script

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
                "-r", str(args["fps"]), "-c:a", "aac", args["output"],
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

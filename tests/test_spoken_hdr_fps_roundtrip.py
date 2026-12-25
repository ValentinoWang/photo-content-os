"""Offline Concat protocol doubles, real temporary FFmpeg media and ffprobe reads."""
from fractions import Fraction
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from edit_backends.editors import concat_adapter as concat
from edit_backends.interface import BackendError
from video_tools import video_subtitles as subtitles
from test_concat_backend import _make_fake_concat_mcp

SPEC = {"fps": 60, "hdr": True, "color_transfer": "arib-std-b67", "bit_depth": 10,
        "target_duration_sec": 1, "subtitle_mode": "editable"}


def test_empty_readonly_session_never_opens_locked_or_accepts_empty_project(tmp_path):
    calls = []

    class EmptySession:
        def call(self, tool, args):
            calls.append(tool)
            return {"timeline": {"clips": [], "duration": 0}}

    lock = tmp_path / "concat.lock"
    lock.touch()
    with pytest.raises(BackendError, match="concat_project_in_use"):
        concat._read_timeline(EmptySession(), tmp_path, readonly=True)
    assert calls == ["timeline_read"]
    lock.unlink()
    with pytest.raises(BackendError, match="concat_source_clips_missing"):
        concat._read_timeline(EmptySession(), tmp_path, readonly=True)
    assert calls[1:] == ["timeline_read", "project_open", "timeline_read"]


def _synthesize(path, transfer="arib-std-b67", rate=60):
    hdr = transfer != "bt709"
    trc = {"arib-std-b67": 18, "smpte2084": 16, "bt709": 1}[transfer]
    gamut = 9 if hdr else 1
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=s=320x180:r={rate}:d=1",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=1", "-c:a", "aac",
        "-c:v", "libx265", "-preset", "ultrafast",
        "-x265-params", f"pools=1:frame-threads=1:log-level=error:colorprim={gamut}:transfer={trc}:colormatrix={gamut}",
        "-tag:v", "hvc1", "-movflags", "+write_colr",
        "-pix_fmt", "yuv420p10le" if hdr else "yuv420p", "-color_trc", transfer,
        "-color_primaries", "bt2020" if hdr else "bt709", "-colorspace", "bt2020nc" if hdr else "bt709",
        str(path),
    ], check=True, timeout=60)
    video = concat._video_stream(path)
    assert video["color_transfer"] == transfer
    assert video["pix_fmt"] == ("yuv420p10le" if hdr else "yuv420p")
    assert Fraction(video["avg_frame_rate"]) == rate
    return path


@pytest.fixture(scope="module")
def hlg(tmp_path_factory):
    return _synthesize(tmp_path_factory.mktemp("hdr") / "source.mp4")


@pytest.fixture
def srt(tmp_path):
    path = tmp_path / "captions.srt"
    path.write_text("1\n00:00:00,100 --> 00:00:00,900\n合成口播\n", encoding="utf-8")
    return path


@pytest.mark.parametrize("transfer,sdr", [("arib-std-b67", False), ("smpte2084", False), ("arib-std-b67", True)])
def test_burn_preserves_60fps_and_converts_only_as_requested(tmp_path, hlg, srt, transfer, sdr):
    source = hlg if transfer == "arib-std-b67" else _synthesize(tmp_path / "pq.mp4", transfer)
    output = tmp_path / "captioned.mp4"
    subtitles.burn_subtitles(source, srt, output, sdr=sdr)
    streams = concat.probe_media(output)["streams"]
    video = next(row for row in streams if row["codec_type"] == "video")
    assert Fraction(video["avg_frame_rate"]) == 60 and int(video["nb_frames"]) == 60
    assert video["color_transfer"] == ("bt709" if sdr else "arib-std-b67")
    assert video["color_primaries"] == ("bt709" if sdr else "bt2020")
    assert video["pix_fmt"] == ("yuv420p" if sdr else "yuv420p10le")
    assert any(row["codec_type"] == "audio" for row in streams)


def test_non_destructive_validation_checks_cues(tmp_path, hlg, srt):
    output = tmp_path / "candidate.mp4"
    shutil.copyfile(hlg, output)
    before = (output.stat().st_mtime_ns, output.read_bytes())
    assert subtitles.burn_subtitles(hlg, srt, output, validate_only=True) == 0.8
    srt.write_text("invalid")
    with pytest.raises(ValueError, match="subtitle_invalid"):
        subtitles.burn_subtitles(hlg, srt, output, validate_only=True)
    assert before == (output.stat().st_mtime_ns, output.read_bytes())
    assert not output.with_suffix(".subtitle-style.json").exists()


@pytest.mark.parametrize("metadata", [{"color_primaries": "bt2020"}, {"color_space": "bt2020nc"},
                                      {"pix_fmt": "p010le"}, {"bits_per_raw_sample": "10"}])
def test_single_hdr_signal_protects_ten_bits(metadata):
    _, args, transfer = subtitles._caption_encoding(metadata, False)
    assert "yuv420p10le" in args and transfer == "arib-std-b67"


def _protocol(monkeypatch, source, *, native=False, bad_rate=False, drop_captions=False):
    from concat_contract import check_call

    recorded = {}
    parent = _make_fake_concat_mcp(source, 1.0, recorded)

    class MCP(parent):
        def __init__(self, *args, **kwargs):
            super().__init__(*args)

        def _request(self, method, params, **kwargs):
            assert method == "tools/list"
            if native:
                return {"tools": [{"name": "title_add", "inputSchema": {"properties": {
                    "path": {}, "trackId": {}, "start": {}, "duration": {}, "offsetY": {},
                    "style": {"anyOf": [{"properties": {"content": {}, "color": {}, "fontSize": {}}}, {"type": "null"}]},
                }}}]}
            return {"tools": [{"name": "title_add", "inputSchema": {"properties": {"text": {}}}}]}

        def call(self, tool, args, **kwargs):
            check_call(tool, args)
            if tool == "project_save":
                project = Path(args["path"])
                project.mkdir()
                (project / "concat.json").write_text(json.dumps(self._state()))
            if tool == "track_add":
                return {"createdId": "titles"}
            if tool == "title_add":
                style = args["style"]
                assert style["color"] == "#FFFF00" and args["offsetY"] < 0
                self._captions.append({"kind": "text", "track": args["trackId"], "text": style["content"],
                                       "start": args["start"], "end": args["start"] + args["duration"]})
                return {"createdId": "title1"}
            if tool == "export_wait":
                shutil.copyfile(source, recorded["export_output"])
                return {"state": "done", "frame": 60}
            result = super().call(tool, args, **kwargs)
            if tool == "clip_add":
                self._clips[-1]["track"] = args["trackId"]
                result["createdId"] = self._clips[-1]["id"]
            if tool == "timeline_read":
                if bad_rate:
                    result["project"]["fps"] = 30
                if drop_captions:
                    result["timeline"]["clips"] = self._clips
                for row in result["timeline"]["clips"]:
                    if row["kind"] == "text":
                        row.setdefault("track", "captions")
            return result

    monkeypatch.setattr(concat, "ConcatMCP", MCP)
    monkeypatch.setattr(concat, "_require_app", lambda app: None)
    return recorded


def _generate(tmp_path, source):
    edl = tmp_path / "edit.json"
    edl.write_text(json.dumps({
        "clips": [{"slot": 1, "source_file": str(source), "source_start_sec": 0, "source_end_sec": 1,
                   "timeline_start_sec": 0, "timeline_end_sec": 1, "time_range": "0.000-1.000"}],
        "delivery_spec": SPEC, "captions": [{"start": 0.1, "end": 0.9, "text": "口播"}],
        "annotations": [{"start": 0.2, "end": 0.8, "text": "批注"}],
    }))
    return concat.Backend().generate_from_edl(edl_path=edl, media_root=source.parent,
                                              output_dir=tmp_path / "out", project_id="test", project_revision=1)


@pytest.mark.parametrize("native", [False, True])
def test_edl_tracks_and_actual_clock(tmp_path, hlg, monkeypatch, native):
    recorded = _protocol(monkeypatch, hlg, native=native)
    receipt = _generate(tmp_path, hlg)
    video = recorded["calls"][0][1]["video"]
    assert (video["rateNum"], video["rateDen"]) == (60, 1)
    assert receipt["delivery_spec"] == SPEC
    assert receipt["readback"]["fps"] == 60 and receipt["readback"]["frame_tolerance_sec"] == 1 / 60
    assert [c["text"] for c in receipt["readback"]["captions"]] == ["口播"]
    assert receipt["annotations"]["mode"] == ("project" if native else "sidecar")
    if not native:
        sidecar = json.loads(Path(receipt["annotations"]["path"]).read_text())
        assert sidecar["annotations"] == [{"start": 0.2, "end": 0.8, "text": "批注"}]
        assert receipt["annotations"]["reason"] and sidecar["style"]["color"] == "#FFFF00"
    assert "export_start" not in [tool for tool, _ in recorded["calls"]]


@pytest.mark.parametrize("bad_rate,reason", [(True, "fps_mismatch"), (False, "captions_readback_mismatch")])
def test_wrong_project_readback_fails(tmp_path, hlg, monkeypatch, bad_rate, reason):
    _protocol(monkeypatch, hlg, bad_rate=bad_rate, drop_captions=not bad_rate)
    with pytest.raises(BackendError, match=reason):
        _generate(tmp_path, hlg)
    assert json.loads((tmp_path / "out/render-result.json").read_text())["status"] == "failed"


def test_render_forwards_delivery_and_probes_actual_file(tmp_path, hlg, monkeypatch):
    recorded = _protocol(monkeypatch, hlg)
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"delivery_spec": SPEC, "suggestions": []}))
    result = concat.Backend().render(source=hlg, suggestions_path=plan, output_dir=tmp_path / "render")
    args = next(args for tool, args in recorded["calls"] if tool == "export_start")
    assert (args["rateNum"], args["rateDen"]) == (60, 1)
    assert args["hdr"] is True and args["tenBit"] is True
    assert result["fps"] == 60 and result["status"] == "candidate"


def test_fractional_source_and_one_frame_cut():
    assert concat._video_rate({"avg_frame_rate": "0/0", "r_frame_rate": "60000/1001"}) == Fraction(60000, 1001)
    assert concat._video_rate({"avg_frame_rate": "N/A"}) is None
    cut = {"type": "silence", "start": 17 / 60, "end": 18 / 60, "auto_cut_allowed": True}
    kept = concat._source_ranges({}, [cut], 1, 60)
    assert concat._removed_ranges(kept, 1, 60) == [(17, 18)]
    with pytest.raises(BackendError, match="fps_unreadable"):
        concat._check_project_rate({"project": {}}, 60)


@pytest.mark.parametrize("rate,reason", [(30, "fps_mismatch"), (60, "color_mismatch")])
def test_silent_export_downgrade_rejected(tmp_path, monkeypatch, rate, reason):
    source = _synthesize(tmp_path / "sdr.mp4", "bt709", rate)
    _protocol(monkeypatch, source)
    state = {"project": {"width": 320, "height": 180, "fps": 60}}
    with pytest.raises(BackendError, match=reason):
        concat._export(concat.ConcatMCP(), tmp_path, tmp_path / "output.mp4", state, 30, SPEC)


def test_missing_probe_fields_and_unsupported_specs_fail_closed(hlg, monkeypatch):
    stream = {"codec_type": "video", "avg_frame_rate": "60/1"}
    monkeypatch.setattr(concat, "probe_media", lambda _: {"streams": [stream]})
    with pytest.raises(BackendError, match="color_unreadable"):
        concat._verify_export(hlg, 60, SPEC)
    stream.pop("avg_frame_rate")
    with pytest.raises(BackendError, match="fps_unreadable"):
        concat._verify_export(hlg, 60, SPEC)
    for change in ({"fps": 30}, {"hdr": False}, {"bit_depth": 8}, {"color_transfer": "unknown"}):
        with pytest.raises(BackendError, match="concat_delivery_"):
            concat._export_options({**SPEC, **change}, 60)


def test_mcp_refusal_never_retries_without_hdr(tmp_path):
    class Refusal:
        calls = []

        def call(self, tool, args, **kwargs):
            self.calls.append((tool, args))
            raise BackendError("concat_tool_error:export_start:unknown field hdr")

    mcp = Refusal()
    state = {"project": {"width": 320, "height": 180, "fps": 60}}
    with pytest.raises(BackendError, match="unknown field hdr"):
        concat._export(mcp, tmp_path, tmp_path / "out.mp4", state, 20, SPEC)
    assert len(mcp.calls) == 1 and mcp.calls[0][1]["hdr"] is True

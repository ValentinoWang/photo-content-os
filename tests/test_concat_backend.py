"""Concat contract tests with a real stdio child and synthetic tool responses."""
import hashlib
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tarfile
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from concat_contract import check_call
from edit_backends.editors.concat_mcp import ConcatMCP
from edit_backends.interface import BackendError


SERVER = """\
import json
import os
import signal
import sys
import time

assert sys.argv[1:] == ["--mcp", "headless"]
signal.signal(signal.SIGTERM, signal.SIG_IGN)
initialized = False
for line in sys.stdin:
    msg = json.loads(line)
    method = msg["method"]
    if method == "notifications/initialized":
        initialized = True
        continue
    if method == "initialize":
        result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}}
    else:
        assert initialized
        name = msg["params"]["name"]
        if name == "stall":
            sys.stdout.write('{"jsonrpc":')
            sys.stdout.flush()
            time.sleep(60)
        if name == "rpc_error":
            print(json.dumps({"jsonrpc": "2.0", "id": msg["id"],
                              "error": {"code": -32602, "message": "参数错误"}}), flush=True)
            continue
        if name == "fail":
            result = {"isError": True, "content": [{"type": "text", "text": "原始错误\\n详情"}]}
        else:
            data = {"root": os.environ["CONCAT_MCP_ROOTS"], "args": msg["params"]["arguments"]}
            result = {"content": [{"type": "text", "text": json.dumps(data)}]}
    print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}), flush=True)
"""


@pytest.fixture
def fake_app(tmp_path):
    app = tmp_path / "Concat.app"
    binary = app / "Contents/MacOS/concat"
    binary.parent.mkdir(parents=True)
    binary.write_text(f"#!{sys.executable}\n" + SERVER, encoding="utf-8")
    binary.chmod(0o755)
    return app


def test_stdio_handshake_call_and_log(fake_app, tmp_path):
    log = tmp_path / "calls.jsonl"
    with ConcatMCP(fake_app, tmp_path, log) as mcp:
        assert mcp.call("echo", {"text": "字幕"}) == {
            "root": str(tmp_path.resolve()), "args": {"text": "字幕"},
        }
    sent = [row["message"] for line in log.read_text().splitlines()
            if (row := json.loads(line))["direction"] == "out"]
    assert [row["method"] for row in sent] == [
        "initialize", "notifications/initialized", "tools/call",
    ]


@pytest.mark.parametrize(("tool", "message"), [("fail", "原始错误"), ("rpc_error", "参数错误")])
def test_stdio_preserves_tool_error(fake_app, tmp_path, tool, message):
    with ConcatMCP(fake_app, tmp_path, tmp_path / "calls.jsonl") as mcp:
        with pytest.raises(BackendError) as exc:
            mcp.call(tool, {})
        assert str(exc.value) == f"concat_tool_error:{tool}:{message}"


def test_stdio_timeout_and_owned_process_cleanup(fake_app, tmp_path):
    binary = fake_app / "Contents/MacOS/concat"
    peer = subprocess.Popen([str(binary), "--mcp", "headless"], stdin=subprocess.PIPE)
    try:
        with ConcatMCP(fake_app, tmp_path, tmp_path / "calls.jsonl", close_timeout=0.2) as mcp:
            pid = mcp.pid
            started = time.monotonic()
            with pytest.raises(BackendError, match="concat_timeout:stall"):
                mcp.call("stall", {}, timeout=0.2)
            assert time.monotonic() - started < 3
        mcp.close()
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)
        assert peer.poll() is None
    finally:
        peer.send_signal(signal.SIGKILL)
        peer.communicate(timeout=5)


def test_probe_reports_missing_app_separately(tmp_path, monkeypatch):
    from edit_backends.registry import get_backend

    monkeypatch.setenv("CONTENT_OS_CONCAT_APP", str(tmp_path / "missing.app"))
    probe = get_backend("concat").probe()
    assert probe == {"id": "concat", "installed": False, "runnable": False,
                     "version": None, "status": "unavailable", "reason": "concat_app_unavailable"}


def test_failed_save_keeps_original_mcp_reason_and_stops_export(tmp_path, monkeypatch):
    from edit_backends.editors import concat_adapter

    monkeypatch.setenv("CONTENT_OS_CONCAT_APP", str(tmp_path / "Concat.app"))
    binary = tmp_path / "Concat.app/Contents/MacOS/concat"
    binary.parent.mkdir(parents=True)
    binary.touch(mode=0o755)
    source = tmp_path / "source.mp4"
    source.touch()
    suggestions = tmp_path / "suggestions.json"
    suggestions.write_text(json.dumps({"suggestions": []}))
    monkeypatch.setattr(concat_adapter, "probe_media", lambda _: {
        "streams": [{"codec_type": "video", "width": 1080, "height": 1920}],
    })
    seen = []

    class RefusingSave:
        def __init__(self, *args):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def call(self, tool, args, **kwargs):
            check_call(tool, args)
            seen.append(tool)
            if tool == "project_create":
                return {"timeline": {"tracks": [{"id": "T1", "index": 0}]}}
            if tool == "media_import":
                return {"createdId": "m1", "media": [{"id": "m1", "duration": 20}]}
            if tool == "clip_add":
                return {"createdId": "c1"}
            if tool == "project_save":
                raise BackendError("concat_tool_error:project_save:原文")
            pytest.fail(f"unexpected call {tool}")

    monkeypatch.setattr(concat_adapter, "ConcatMCP", RefusingSave)
    output = tmp_path / "output"
    with pytest.raises(BackendError, match="^concat_tool_error:project_save:原文$"):
        concat_adapter.Backend().render(source=source, suggestions_path=suggestions, output_dir=output)
    assert seen == ["project_create", "media_import", "clip_add", "project_save"]
    receipt = json.loads((output / "render-result.json").read_text())
    assert (receipt["status"], receipt["reason"]) == ("failed", "concat_tool_error:project_save:原文")


def _make_fake_concat_mcp(source: Path, duration: float, recorded: dict):
    class FakeConcatMCP:
        def __init__(self, *args):
            self._clips = []
            self._captions = []
            self._next_id = 1
            self._width = 1080
            self._height = 1920
            self._fps = 30

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def _state(self):
            all_clips = [*self._clips, *self._captions]
            timeline_duration = max((c["end"] for c in self._clips), default=0.0)
            return {
                "project": {"width": self._width, "height": self._height, "fps": self._fps},
                "media": [{"id": "m1", "path": str(source.resolve()), "duration": duration}],
                "timeline": {
                    "duration": timeline_duration,
                    "tracks": [{"id": "T1", "index": 0}],
                    "clips": all_clips,
                },
            }

        def _new_id(self, prefix: str) -> str:
            cid = f"{prefix}{self._next_id}"
            self._next_id += 1
            return cid

        def call(self, tool, args, **kwargs):
            check_call(tool, args)
            recorded.setdefault("calls", []).append((tool, args))
            if tool == "project_create":
                self._width = args["video"]["width"]
                self._height = args["video"]["height"]
                self._fps = args["video"]["rateNum"]
                return self._state()
            if tool == "media_import":
                return {"createdId": "m1", "media": [{"id": "m1", "path": args["file"], "duration": duration}]}
            if tool == "clip_add":
                clip = {
                    "id": self._new_id("c"),
                    "kind": "video",
                    "media": args["mediaId"],
                    "start": float(args["start"]),
                    "end": float(args["start"]) + duration,
                    "duration": duration,
                    "sourceStart": 0.0,
                    "speed": 1,
                }
                self._clips.append(clip)
                return self._state()
            if tool == "clips_split":
                at = float(args["time"])
                target_id = args["clipIds"][0]
                updated = []
                for clip in self._clips:
                    if clip["id"] == target_id:
                        left_dur = at - clip["start"]
                        right_dur = clip["end"] - at
                        updated.append({
                            **clip,
                            "end": at,
                            "duration": left_dur,
                        })
                        updated.append({
                            **clip,
                            "id": self._new_id("c"),
                            "start": at,
                            "duration": right_dur,
                            "sourceStart": clip["sourceStart"] + left_dur,
                        })
                    else:
                        updated.append(clip)
                self._clips = updated
                return self._state()
            if tool == "clips_remove":
                drop = set(args["clipIds"])
                kept = [clip for clip in self._clips if clip["id"] not in drop]
                cursor = 0.0
                for clip in kept:
                    clip["start"] = cursor
                    clip["end"] = cursor + clip["duration"]
                    cursor = clip["end"]
                self._clips = kept
                return self._state()
            if tool == "captions_add":
                recorded["captions"] = list(args["captions"])
                for cue in args["captions"]:
                    self._captions.append({
                        "id": self._new_id("t"),
                        "kind": "text",
                        "start": float(cue["start"]),
                        "end": float(cue["end"]),
                        "text": cue["text"],
                    })
                return self._state()
            if tool in {"project_save", "project_close"}:
                return {"ok": True}
            if tool == "timeline_read":
                return self._state()
            if tool == "export_start":
                recorded["export_output"] = Path(args["output"])
                return {"job": "j1"}
            if tool == "export_wait":
                recorded["export_output"].write_bytes(b"mp4-stub")
                return {"state": "done", "frame": int(round(self._state()["timeline"]["duration"] * self._fps))}
            pytest.fail(f"unexpected tool {tool}")

    return FakeConcatMCP


def _setup_fake_concat(tmp_path, monkeypatch, duration: float):
    from edit_backends.editors import concat_adapter

    monkeypatch.setenv("CONTENT_OS_CONCAT_APP", str(tmp_path / "Concat.app"))
    binary = tmp_path / "Concat.app/Contents/MacOS/concat"
    binary.parent.mkdir(parents=True)
    binary.touch(mode=0o755)
    source = tmp_path / "source.mp4"
    source.write_bytes(b"source-stub")
    monkeypatch.setattr(concat_adapter, "probe_media", lambda _: {
        "streams": [{"codec_type": "video", "width": 1080, "height": 1920}],
    })
    recorded = {}
    monkeypatch.setattr(concat_adapter, "ConcatMCP", _make_fake_concat_mcp(source, duration, recorded))
    return concat_adapter, source, recorded


def test_sliver_retained_segments_are_merged_into_cuts(tmp_path, monkeypatch):
    concat_adapter, source, _ = _setup_fake_concat(tmp_path, monkeypatch, duration=73.99)
    suggestions = tmp_path / "suggestions.json"
    suggestions.write_text(json.dumps({
        "precision": "word",
        "auto_cut_allowed": True,
        "suggestions": [
            {"type": "silence", "start": 0.10, "end": 1.00, "auto_cut_allowed": True},
            {"type": "silence", "start": 4.48, "end": 6.521333, "auto_cut_allowed": True},
            {"type": "repetition", "start": 6.59, "end": 9.15, "auto_cut_allowed": True, "precision": "word"},
            {"type": "repetition", "start": 15.87, "end": 16.47, "auto_cut_allowed": True, "precision": "word"},
            {"type": "repetition", "start": 16.67, "end": 17.50, "auto_cut_allowed": True, "precision": "word"},
            {"type": "silence", "start": 37.54, "end": 39.615583, "auto_cut_allowed": True},
            {"type": "repetition", "start": 39.64, "end": 41.12, "auto_cut_allowed": True, "precision": "word"},
        ],
    }), encoding="utf-8")

    output = tmp_path / "output"
    receipt = concat_adapter.Backend().render(source=source, suggestions_path=suggestions, output_dir=output)
    time_map = receipt["time_map"]

    assert all(seg["source_end"] - seg["source_start"] >= 0.2 - 1e-9 for seg in time_map), (
        f"sliver retained segment found: {time_map}"
    )
    assert [(round(s["source_start"], 4), round(s["source_end"], 4)) for s in time_map] == [
        (1.0, 4.4667),
        (9.1333, 15.8667),
        (16.4667, 16.6667),
        (17.5, 37.5333),
        (41.1333, 73.99),
    ]
    assert getattr(concat_adapter, "MIN_RETAINED_SECONDS", None) == 0.2


def test_captions_merge_adjacent_identical_and_drop_short(tmp_path, monkeypatch):
    from creative.review_output_video import read_srt_cues

    concat_adapter, source, recorded = _setup_fake_concat(tmp_path, monkeypatch, duration=73.99)
    suggestions = tmp_path / "suggestions.json"
    suggestions.write_text(json.dumps({
        "precision": "word",
        "auto_cut_allowed": True,
        "suggestions": [
            {"type": "silence", "start": 4.48, "end": 6.521333, "auto_cut_allowed": True},
            {"type": "repetition", "start": 6.59, "end": 9.15, "auto_cut_allowed": True, "precision": "word"},
            {"type": "repetition", "start": 15.87, "end": 16.47, "auto_cut_allowed": True, "precision": "word"},
            {"type": "silence", "start": 37.54, "end": 39.615583, "auto_cut_allowed": True},
            {"type": "repetition", "start": 39.64, "end": 41.12, "auto_cut_allowed": True, "precision": "word"},
            {"type": "repetition", "start": 44.0, "end": 45.32, "auto_cut_allowed": True, "precision": "word"},
        ],
    }), encoding="utf-8")
    subtitles = tmp_path / "subtitles.srt"
    subtitles.write_text(
        "1\n00:00:00,000 --> 00:00:04,440\n我们用一个生活中的例子，讲清楚怎样计算一段旅程的平均速度。\n\n"
        "2\n00:00:06,440 --> 00:00:09,185\n平均速度等于总路程除以总时间。\n\n"
        "3\n00:00:09,185 --> 00:00:11,930\n平均速度等于总路程除以总时间。\n\n"
        "4\n00:00:11,930 --> 00:00:21,623\n假设你骑车去公园，去的时候道路平坦，骑得比较快，回来的时候遇到上坡，骑得比较慢，两段路的距离完全相同。\n\n"
        "5\n00:00:39,520 --> 00:00:41,300\n计算总时间的时候，\n\n"
        "6\n00:00:41,300 --> 00:00:50,236\n计算总时间的时候，要先用去程距离除以去程速度，再用回程距离除以回程速度，把两个时间相加。\n",
        encoding="utf-8",
    )

    output = tmp_path / "output"
    concat_adapter.Backend().render(
        source=source, suggestions_path=suggestions, subtitles=subtitles, output_dir=output,
    )
    sent = recorded["captions"]
    written = read_srt_cues(output / "subtitles.srt")

    assert all(cue["end"] - cue["start"] >= 0.3 - 1e-9 for cue in sent), f"short caption found: {sent}"
    assert all(a["text"] != b["text"] for a, b in zip(sent, sent[1:])), f"consecutive duplicate captions: {sent}"
    assert [cue["text"] for cue in sent] == [
        "我们用一个生活中的例子，讲清楚怎样计算一段旅程的平均速度。",
        "平均速度等于总路程除以总时间。",
        "假设你骑车去公园，去的时候道路平坦，骑得比较快，回来的时候遇到上坡，骑得比较慢，两段路的距离完全相同。",
        "计算总时间的时候，要先用去程距离除以去程速度，再用回程距离除以回程速度，把两个时间相加。",
    ]
    assert len(written) == 4
    assert all(end - start >= 0.3 - 1e-9 for start, end, _ in written)
    assert getattr(concat_adapter, "MIN_CAPTION_SECONDS", None) == 0.3


def test_caption_merge_gap_and_duration_boundaries(tmp_path, monkeypatch):
    concat_adapter, source, recorded = _setup_fake_concat(tmp_path, monkeypatch, duration=20.0)
    suggestions = tmp_path / "suggestions.json"
    suggestions.write_text(json.dumps({"suggestions": []}), encoding="utf-8")
    subtitles = tmp_path / "subtitles.srt"
    subtitles.write_text(
        "1\n00:00:01,000 --> 00:00:01,150\n一帧间隔应合并。\n\n"
        "2\n00:00:01,183 --> 00:00:01,400\n一帧间隔应合并。\n\n"
        "3\n00:00:02,000 --> 00:00:02,120\n合完仍短要丢掉。\n\n"
        "4\n00:00:02,120 --> 00:00:02,250\n合完仍短要丢掉。\n\n"
        "5\n00:00:03,000 --> 00:00:03,500\n两帧间隔不合并。\n\n"
        "6\n00:00:03,567 --> 00:00:04,000\n两帧间隔不合并。\n\n"
        "7\n00:00:05,100 --> 00:00:05,400\n刚好零点三秒留。\n\n"
        "8\n00:00:06,000 --> 00:00:06,290\n零点二九秒丢掉。\n",
        encoding="utf-8",
    )

    output = tmp_path / "output"
    concat_adapter.Backend().render(
        source=source, suggestions_path=suggestions, subtitles=subtitles, output_dir=output,
    )
    sent = [(round(c["start"], 3), round(c["end"], 3), c["text"]) for c in recorded["captions"]]
    assert sent == [
        (1.0, 1.4, "一帧间隔应合并。"),
        (3.0, 3.5, "两帧间隔不合并。"),
        (3.567, 4.0, "两帧间隔不合并。"),
        (5.1, 5.4, "刚好零点三秒留。"),
    ]


def test_cross_build_patches_cpu_only_sources_and_stops_on_drift(tmp_path):
    from atomic_write import atomic_write_text
    from edit_backends.editors import concat_build as build

    speech = tmp_path / "crates/concat-speech"
    cargo = speech / "Cargo.toml"
    transcribe = speech / "src/transcribe.rs"
    whisper = tmp_path / "patches/whisper-rs-sys/build.rs"
    bungee = tmp_path / "crates/concat-stretch/third_party/bungee/src/Instrumentation.cpp"
    sources = {
        cargo: 'whisper-rs = { features = ["raw-api"] }\nwhisper-rs = { features = ["metal"] }\n',
        whisper: 'fn main() {\n    println!("cargo:rustc-link-lib=framework=Accelerate");\n}\n',
        transcribe: ('fn whisper_gpu() -> Result<String, String> {\n'
                     '    fn ask() {\n        ggml_backend_metal_supports_family(backend, 7);\n'
                     '    }\n\n    ask()\n}\n\nfn model_file() {}\n'),
        bungee: '#if defined(__APPLE__)\n#endif\n#if defined(__APPLE__)\n#endif\n',
    }
    # Run just the cross-compile setup, with no network, cargo or SDK.
    script = build.REMOTE.read_text()
    setup = script[script.index("export GGML_ACCELERATE="):script.index('config="$FFMPEG_DIR/')]
    command = ["bash", "-euc", 'set -o pipefail\nscript=$1\n' + setup +
               'test "$GGML_BLAS" = OFF\ntest "$CMAKE_INSTALL_NAME_TOOL" = /bin/true\n',
               "patch", str(build.REMOTE)]
    for drift in (None, cargo, whisper, transcribe, bungee):
        for path, text in sources.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(path, "changed upstream\n" if path == drift else text)
        run = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True, timeout=10)
        if drift:
            assert run.returncode != 0 and str(drift.relative_to(tmp_path)) in run.stderr
            continue
        assert run.returncode == 0, run.stderr
        assert "raw-api" in cargo.read_text() and "metal" not in cargo.read_text()
        assert "Accelerate" not in whisper.read_text()
        assert "ggml_backend_metal" not in transcribe.read_text()
        assert "Err(" in transcribe.read_text() and "fn model_file()" in transcribe.read_text()
        assert bungee.read_text() == sources[bungee].replace("__APPLE__", "BUNGEE_OS_LOG")


@pytest.fixture
def link_package(tmp_path):
    from edit_backends.editors import concat_build as build

    package = tmp_path / "link.tar.gz"
    objects = tmp_path / "object files"
    objects.mkdir()
    obj = objects / "main.o"
    obj.write_bytes(b"object")
    archive = objects / "libstatic.a"
    archive.write_bytes(b"static")
    rlib = objects / "libstd.rlib"
    rlib.write_bytes(b"rust")
    output = tmp_path / "concat-1234"
    env = dict(os.environ, CONCAT_PACKAGE=str(package), CONCAT_COMMIT=build.COMMIT,
               CONCAT_PROFILE="release", CONCAT_PATCH=build.PATCH_DIGEST,
               CONCAT_RUST="1.95.0", CONCAT_ZIG="0.15.2")
    subprocess.run(["bash", "-n", build.REMOTE], check=True, timeout=5)
    subprocess.run(["bash", build.REMOTE, "collect", obj, rlib, "-L", objects, "-lstatic",
                    "-lavcodec", "-framework", "Metal", "-arch", "arm64", "-Wl,-dead_strip",
                    "-o", output], env=env, check=True, timeout=10)
    assert output.read_bytes() == b"link on Mac\n"
    with tarfile.open(package) as archive:
        disabled = json.load(archive.extractfile("manifest.json"))["disabled"]
    assert disabled == ["whisper-metal", "whisper-accelerate", "whisper-openmp",
                        "whisper-native", "whisper-blas", "bungee-os-log"]
    assert build._pins("quick")["disabled"] == build._pins("release")["disabled"] == disabled
    for f in objects.iterdir():
        f.unlink()  # rustc removes temporary objects before the Mac receives the archive.
    return package


def test_link_rejects_invalid_inputs_before_assembly(link_package, tmp_path):
    from edit_backends.editors import concat_build as build

    root = tmp_path / "root"
    dmg = tmp_path / "bad.dmg"
    dmg.write_bytes(b"corrupt")
    with tarfile.open(link_package) as archive:
        original = {m.name: archive.extractfile(m).read() for m in archive}
    bad = tmp_path / "bad.tar"
    for change, reason in [
        ("commit", "manifest_mismatch"), ("patchDigest", "manifest_mismatch"),
        ("profile", "manifest_mismatch"), ("zig", "manifest_mismatch"),
        ("disabled", "manifest_mismatch"), ("old_disabled", "manifest_mismatch"),
        ("missing", "input_missing"),
        ("corrupt", "input_mismatch"), ("extra", "package_mismatch"),
        ("empty", "manifest_mismatch"), ("invalid", "manifest_unreadable"),
        ("absent", "manifest_missing"), ("dmg", "dmg_mismatch"),
    ]:
        data = original.copy()
        manifest = json.loads(data["manifest.json"])
        member = next(iter(manifest["files"].values()))["name"]
        if change in manifest:
            manifest[change] = "wrong"
        elif change == "old_disabled":
            manifest["disabled"] = manifest["disabled"][:-2]
        elif change == "missing":
            del data[member]
        elif change == "corrupt":
            data[member] = b"changed"
        elif change == "extra":
            data["../escaped"] = b"bad"
        elif change == "empty":
            manifest["files"] = {}
        data["manifest.json"] = b"?" if change == "invalid" else json.dumps(manifest).encode()
        if change == "absent":
            del data["manifest.json"]
        with tarfile.open(bad, "w:gz") as archive:
            for name, content in data.items():
                info = tarfile.TarInfo(name)
                info.size = len(content)
                archive.addfile(info, io.BytesIO(content))
        with pytest.raises(BackendError, match=f"^build_failed:{reason}$"):
            build.link_on_mac(bad, dmg, root)
        assert not list(root.iterdir()) and not (tmp_path / "escaped").exists()


def test_devbox_build_signs_probes_and_reuses_only_verified_app(link_package, tmp_path, monkeypatch):
    from edit_backends.editors import concat_build as build

    root = tmp_path / "cache"
    base = b"verified image"
    monkeypatch.setattr(build, "DMG_SIZE", len(base))
    monkeypatch.setattr(build, "DMG_DIGEST", hashlib.sha256(base).hexdigest())
    monkeypatch.setattr(build, "_architectures", lambda path: ["arm64"])
    fake_runtime = tmp_path / "libclang_rt.osx.a"
    fake_runtime.write_bytes(b"runtime")
    fake_runtime_sha = hashlib.sha256(b"runtime").hexdigest()
    monkeypatch.setattr(build, "_compiler_runtime", lambda: (fake_runtime, fake_runtime_sha))
    calls = []
    real_run = build._run

    def remote(folder, profile, *, source_root=None):
        assert profile == "release"
        assert source_root == root
        calls.append("remote")
        return link_package

    def mac(tool, *args, **kwargs):
        if tool == "/usr/bin/curl":
            Path(args[-2]).write_bytes(base)
        elif tool == "/usr/bin/hdiutil":
            calls.append(args[0])
        elif tool == "/usr/bin/ditto":
            contents = args[1] / "Contents"
            (contents / "Frameworks").mkdir(parents=True)
            (contents / "Frameworks/libavcodec.62.dylib").write_bytes(b"lib")
            (contents / "MacOS").mkdir()
            (contents / "MacOS/concat").write_bytes(b"official")
        elif tool == "/usr/bin/clang":
            calls.append("clang")
            output = Path(args[-1])
            assert args[-2] == "-o" and args[-3] == str(fake_runtime) and output.is_relative_to(root)
            assert [Path(a).read_bytes() for a in args if str(a).endswith((".o", ".rlib", ".a", ".dylib"))] == [
                b"object", b"rust", b"static", b"lib", b"runtime"]
            assert "-Wl,-dead_strip" in args and "Metal" in args
            output.write_text(f"#!{sys.executable}\n" + BUILD_SERVER)
            output.chmod(0o755)
        elif tool == "/usr/bin/codesign":
            calls.append(args[0])
        else:
            return real_run(tool, *args, **kwargs)

    monkeypatch.setattr(build, "_remote", remote)
    monkeypatch.setattr(build, "_run", mac)
    real_sub_run = subprocess.run

    def mac_curl(cmd, *args, **kwargs):
        if cmd[0] == "/usr/bin/curl":
            Path(cmd[cmd.index("--output") + 1]).write_bytes(base)
            return subprocess.CompletedProcess(cmd, 0, b"\n200", b"")
        return real_sub_run(cmd, *args, **kwargs)

    monkeypatch.setattr(build.subprocess, "run", mac_curl)
    monkeypatch.setenv("BUILD_DEFECT", "stale")
    pkg_path, sha_path = build._package_paths(root, "release")
    with pytest.raises(BackendError, match="missing_capability:relink_readback"):
        build.build_on_devbox(root)
    assert pkg_path.is_file() and sha_path.is_file()
    assert not (root / f"release-{build.PATCH_DIGEST}").exists()
    monkeypatch.delenv("BUILD_DEFECT")
    calls.clear()
    result = build.build_on_devbox(root)
    assert calls == ["attach", "detach", "clang", "--force", "--verify"]
    assert not pkg_path.exists() and not sha_path.exists()
    assert result == build.build_on_devbox(root)
    assert calls.count("remote") == 0 and calls.count("--verify") == 2
    app = Path(result["app"])
    assert app.is_relative_to(root) and (app / "Contents/MacOS/portable").is_dir()
    receipt = app.parent / "build.json"
    assert json.loads(receipt.read_text())["compilerRuntimeDigest"] == fake_runtime_sha
    receipt.write_text("broken")
    with pytest.raises(BackendError, match="receipt_unreadable"):
        build.build_on_devbox(root)
    receipt.unlink()
    with pytest.raises(BackendError, match="receipt_missing"):
        build.build_on_devbox(root)
    assert calls.count("remote") == 0


def test_saved_package_survives_link_failure_rejects_tamper_and_link_only(link_package, tmp_path, monkeypatch):
    from edit_backends.editors import concat_build as build

    root = tmp_path / "cache"
    root.mkdir()
    base = b"verified image"
    monkeypatch.setattr(build, "DMG_SIZE", len(base))
    monkeypatch.setattr(build, "DMG_DIGEST", hashlib.sha256(base).hexdigest())
    monkeypatch.setattr(build, "_architectures", lambda path: ["arm64"])
    fake_runtime = tmp_path / "libclang_rt.osx.a"
    fake_runtime.write_bytes(b"runtime")
    fake_runtime_sha = hashlib.sha256(b"runtime").hexdigest()
    monkeypatch.setattr(build, "_compiler_runtime", lambda: (fake_runtime, fake_runtime_sha))
    old_pkg = root / f"link-release-{'0' * 64}.tar.gz"
    old_sha = root / f"link-release-{'0' * 64}.sha256"
    old_pkg.write_bytes(b"old")
    old_sha.write_text(f"{'0' * 64}  {old_pkg.name}\n", encoding="utf-8")

    # --link-only exits 3 when no verified package exists for the current patch digest.
    cli = subprocess.run(
        [sys.executable, "-m", "edit_backends.editors.concat_build", "--profile", "release", "--link-only"],
        env={**os.environ, "HOME": str(tmp_path / "empty_home"),
             "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "scripts")},
        capture_output=True, text=True, timeout=15,
    )
    assert cli.returncode == 3 and "还没有编好的包" in cli.stderr

    remote_calls = 0
    fail_clang = True

    def remote(folder, profile, *, source_root=None):
        nonlocal remote_calls
        remote_calls += 1
        return link_package

    real_run = build._run

    def mac(tool, *args, **kwargs):
        if tool == "/usr/bin/hdiutil":
            return b""
        elif tool == "/usr/bin/ditto":
            contents = args[1] / "Contents"
            (contents / "Frameworks").mkdir(parents=True)
            (contents / "Frameworks/libavcodec.62.dylib").write_bytes(b"lib")
            (contents / "MacOS").mkdir()
            (contents / "MacOS/concat").write_bytes(b"official")
        elif tool == "/usr/bin/clang":
            if fail_clang:
                raise subprocess.CalledProcessError(1, (tool, *args), stderr=b"ld failed")
            output = Path(args[-1])
            output.write_text(f"#!{sys.executable}\n" + BUILD_SERVER)
            output.chmod(0o755)
        elif tool == "/usr/bin/codesign":
            return b""
        else:
            return real_run(tool, *args, **kwargs)

    monkeypatch.setattr(build, "_remote", remote)
    monkeypatch.setattr(build, "_run", mac)
    real_sub_run = subprocess.run

    def mac_curl(cmd, *args, **kwargs):
        if cmd[0] == "/usr/bin/curl":
            Path(cmd[cmd.index("--output") + 1]).write_bytes(base)
            return subprocess.CompletedProcess(cmd, 0, b"\n200", b"")
        return real_sub_run(cmd, *args, **kwargs)

    monkeypatch.setattr(build.subprocess, "run", mac_curl)
    pkg_path, sha_path = build._package_paths(root, "release")

    # Link failure preserves the saved package and drops older same-profile packages.
    with pytest.raises(subprocess.CalledProcessError):
        build.build_on_devbox(root)
    assert remote_calls == 1
    assert pkg_path.is_file() and sha_path.is_file()
    assert not old_pkg.exists() and not old_sha.exists()
    assert pkg_path.read_bytes() == link_package.read_bytes()

    # Corrupting one byte invalidates the saved package and triggers a fresh remote build.
    data = bytearray(pkg_path.read_bytes())
    data[0] ^= 0xFF
    pkg_path.write_bytes(bytes(data))
    with pytest.raises(subprocess.CalledProcessError):
        build.build_on_devbox(root)
    assert remote_calls == 2
    assert pkg_path.read_bytes() == link_package.read_bytes()

    # Retry after fixing clang reuses the saved package without calling _remote, then deletes it.
    fail_clang = False
    result = build.build_on_devbox(root)
    assert remote_calls == 2
    assert result["compilerRuntimeDigest"] == fake_runtime_sha
    assert not pkg_path.exists() and not sha_path.exists()


@pytest.mark.skipif(sys.platform != "darwin", reason="只在 Mac 上跑")
def test_mac_link_resolves_is_platform_version_at_least_with_nodefaultlibs(tmp_path):
    from edit_backends.editors import concat_build as build

    source = tmp_path / "probe.c"
    obj = tmp_path / "probe.o"
    out_fail = tmp_path / "probe_fail"
    out_ok = tmp_path / "probe_ok"
    source.write_text(
        "extern int __isPlatformVersionAtLeast(int, int, int, int);\n"
        "int main(void) { return __isPlatformVersionAtLeast(12, 0, 0, 0) ? 0 : 1; }\n",
        encoding="utf-8",
    )
    subprocess.run(["/usr/bin/clang", "-arch", "arm64", "-c", str(source), "-o", str(obj)],
                   check=True, timeout=30)

    # Without libclang_rt.osx.a, -nodefaultlibs must fail on ___isPlatformVersionAtLeast.
    args_without = build._link_args([str(obj), "-nodefaultlibs", "-lSystem", "-o", str(out_fail)],
                                    {str(obj): obj}, tmp_path, out_fail)
    fail = subprocess.run(["/usr/bin/clang", *args_without], capture_output=True, text=True, timeout=30)
    assert fail.returncode != 0 and "___isPlatformVersionAtLeast" in fail.stderr

    # With _compiler_runtime(), linking succeeds and the binary runs cleanly.
    runtime, digest = build._compiler_runtime()
    assert runtime.is_file() and len(digest) == 64
    args_with = build._link_args([str(obj), "-nodefaultlibs", "-lSystem", "-o", str(out_ok)],
                                 {str(obj): obj}, tmp_path, out_ok, runtime=runtime)
    ok = subprocess.run(["/usr/bin/clang", *args_with], capture_output=True, text=True, timeout=30)
    assert ok.returncode == 0, ok.stderr
    run = subprocess.run([str(out_ok)], capture_output=True, timeout=10)
    assert run.returncode == 0


def _make_synthetic_concat_repo(base: Path, ffmpeg_bytes: bytes = b"ffmpeg-bytes"):
    origin = base / "origin"
    origin.mkdir(parents=True)

    def git(cwd: Path, *args: str) -> str:
        env = {
            **os.environ,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_TERMINAL_PROMPT": "0",
        }
        return subprocess.run(
            ["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True
        ).stdout.strip()

    git(origin, "init", "-b", "studio/v0.2.14")
    git(origin, "config", "user.email", "test@example.com")
    git(origin, "config", "user.name", "test")
    (origin / "src").mkdir()
    (origin / "scripts/ci").mkdir(parents=True)
    ffmpeg_sha = hashlib.sha256(ffmpeg_bytes).hexdigest()
    (origin / "scripts/ci/deps.lock").write_text(
        f"# synthetic\nffmpeg-linux64 https://example.com/ffmpeg.tar.xz {ffmpeg_sha}\n",
        encoding="utf-8",
    )
    (origin / "src/main.rs").write_text("fn main() { println!(\"v1\"); }\n", encoding="utf-8")
    git(origin, "add", ".")
    git(origin, "commit", "-m", "c1")
    parent = git(origin, "rev-parse", "HEAD")
    (origin / "src/main.rs").write_text("fn main() { println!(\"v2\"); }\n", encoding="utf-8")
    git(origin, "add", ".")
    git(origin, "commit", "-m", "c2")
    head = git(origin, "rev-parse", "HEAD")
    diff_text = subprocess.run(
        ["git", "diff", "--no-color", "--abbrev=7", "HEAD^", "HEAD", "--", "src"],
        cwd=origin, check=True, capture_output=True,
    ).stdout
    normalized = b"\n".join(b"" if line == b" " else line for line in diff_text.split(b"\n"))
    patch_digest = hashlib.sha256(normalized).hexdigest()

    bare = base / "repo.git"
    git(base, "clone", "--bare", "--single-branch", "--depth", "2", "-b", "studio/v0.2.14",
        f"file://{origin}", str(bare))
    git(bare, "remote", "remove", "origin")
    archive = base / "concat-repo.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        for entry in sorted(bare.rglob("*")):
            tar.add(entry, arcname=entry.relative_to(bare).as_posix(), recursive=False)
    return archive, head, parent, patch_digest, ffmpeg_sha


def test_prepare_sources_reuses_cache_and_stops_on_bad_digest(tmp_path, monkeypatch):
    from edit_backends.editors import concat_build as build

    ffmpeg_bytes = b"ffmpeg-bytes"
    repo_archive, head, parent, patch_digest, ffmpeg_sha = _make_synthetic_concat_repo(
        tmp_path / "src", ffmpeg_bytes
    )
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / build.REPO_ARCHIVE_NAME).write_bytes(repo_archive.read_bytes())
    ffmpeg_path = cache / build.FFMPEG_ARCHIVE_NAME
    ffmpeg_path.write_bytes(ffmpeg_bytes)
    dmg_bytes = b"cached-dmg"
    (cache / build._dmg_name()).write_bytes(dmg_bytes)
    monkeypatch.setattr(build, "DMG_SIZE", len(dmg_bytes))
    monkeypatch.setattr(build, "DMG_DIGEST", hashlib.sha256(dmg_bytes).hexdigest())

    monkeypatch.setattr(build, "COMMIT", head)
    monkeypatch.setattr(build, "PARENT_COMMIT", parent)
    monkeypatch.setattr(build, "PATCH_DIGEST", patch_digest)
    test_extras = []
    for name, url, _, _ in build.EXTRA_PREBUILTS:
        payload = f"payload:{name}".encode("utf-8")
        (cache / name).write_bytes(payload)
        test_extras.append((name, url, len(payload), hashlib.sha256(payload).hexdigest()))
    monkeypatch.setattr(build, "EXTRA_PREBUILTS", tuple(test_extras))
    patch_file = tmp_path / "concat.patch"
    patch_file.write_bytes(b"patch")
    monkeypatch.setattr(build, "PATCH", patch_file)
    monkeypatch.setattr(build, "file_sha256", lambda p: (
        patch_digest if Path(p) == patch_file else hashlib.sha256(Path(p).read_bytes()).hexdigest()
    ))

    fake_proj = tmp_path / "proj"
    fake_remote = fake_proj / "scripts/edit_backends/editors/concat_remote_build.sh"
    fake_remote.parent.mkdir(parents=True)
    fake_remote.write_text("#!/bin/sh\n", encoding="utf-8")
    fake_rbox = fake_proj / ".agents/skills/photo-remote-dev-box/scripts/rbox"
    fake_rbox.parent.mkdir(parents=True)
    rbox_called = tmp_path / "rbox_called"
    fake_rbox.write_text(f"#!/bin/sh\ntouch {rbox_called}\nexit 99\n", encoding="utf-8")
    fake_rbox.chmod(0o755)
    monkeypatch.setattr(build, "REMOTE", fake_remote)
    monkeypatch.setattr(build, "RBOX", fake_rbox)
    monkeypatch.setattr(build, "EVIDENCE_ROOT", tmp_path / "evidence")

    prepared = build._prepare_sources(cache)
    assert Path(prepared["repo"]) == cache / build.REPO_ARCHIVE_NAME
    assert Path(prepared["ffmpeg"]) == ffmpeg_path
    assert prepared["ffmpeg_sha256"] == ffmpeg_sha

    # Corrupted cached ffmpeg stops before staging, pushing, or building.
    ffmpeg_path.write_bytes(b"corrupt")
    with pytest.raises(BackendError, match="^build_failed:ffmpeg_mismatch$"):
        build.build_on_devbox(cache)
    assert not rbox_called.exists()
    assert not (fake_proj / build.INPUTS_DIRNAME).exists()
    assert ffmpeg_path.read_bytes() == b"corrupt"

    # Corrupted cached repo stops before staging, pushing, or building.
    ffmpeg_path.write_bytes(ffmpeg_bytes)
    (cache / build.REPO_ARCHIVE_NAME).write_bytes(b"not-a-tarball")
    with pytest.raises(BackendError, match="^build_failed:repo_unreadable$"):
        build.build_on_devbox(cache)
    assert not rbox_called.exists()
    assert not (fake_proj / build.INPUTS_DIRNAME).exists()

    # Missing ffmpeg download verifies digest and leaves no partial cache file.
    (cache / build.REPO_ARCHIVE_NAME).write_bytes(repo_archive.read_bytes())
    ffmpeg_path.unlink()
    real_run = subprocess.run

    def fake_curl_run(cmd, *args, **kwargs):
        if cmd[0] == "/usr/bin/curl":
            out = Path(cmd[cmd.index("--output") + 1])
            mode = os.environ.get("FAKE_CURL_MODE", "truncated")
            if mode == "fail":
                return subprocess.CompletedProcess(cmd, 28, b"", b"connection timed out")
            out.write_bytes(ffmpeg_bytes if mode == "ok" else b"partial")
            return subprocess.CompletedProcess(cmd, 0, b"", b"")
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(build.subprocess, "run", fake_curl_run)
    monkeypatch.setenv("FAKE_CURL_MODE", "truncated")
    with pytest.raises(BackendError, match="^build_failed:ffmpeg_mismatch$"):
        build._prepare_sources(cache)
    assert not ffmpeg_path.exists()

    monkeypatch.setenv("FAKE_CURL_MODE", "fail")
    with pytest.raises(BackendError, match="^build_failed:ffmpeg_download:.*timed out"):
        build._prepare_sources(cache)
    assert not ffmpeg_path.exists()

    monkeypatch.setenv("FAKE_CURL_MODE", "ok")
    reprepared = build._prepare_sources(cache)
    assert Path(reprepared["ffmpeg"]).read_bytes() == ffmpeg_bytes

    # Missing or tampered extra prebuilt stops before staging or renting a machine.
    extra_name = test_extras[0][0]
    extra_path = cache / extra_name
    good_extra = extra_path.read_bytes()
    extra_path.write_bytes(b"X" * len(good_extra))
    with pytest.raises(BackendError, match=f"^build_failed:prebuilt_mismatch:{extra_name}$"):
        build.build_on_devbox(cache)
    assert not rbox_called.exists()
    assert not (fake_proj / build.INPUTS_DIRNAME).exists()

    extra_path.unlink()
    monkeypatch.setenv("FAKE_CURL_MODE", "fail")
    with pytest.raises(BackendError, match=f"^build_failed:prebuilt_download:.*{extra_name}$"):
        build.build_on_devbox(cache)
    assert not extra_path.exists()
    assert not rbox_called.exists()
    assert not (fake_proj / build.INPUTS_DIRNAME).exists()
    extra_path.write_bytes(good_extra)


def test_devbox_transfer_propagates_failures_and_checks_archive_hash(tmp_path, monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from edit_backends.editors import concat_build as build

    fake_proj = tmp_path / "project"
    fake_remote = fake_proj / "scripts/edit_backends/editors/concat_remote_build.sh"
    fake_remote.parent.mkdir(parents=True)
    fake_remote.write_text("#!/bin/sh\n", encoding="utf-8")
    wrapper = fake_proj / ".agents/skills/photo-remote-dev-box/scripts/rbox"
    wrapper.parent.mkdir(parents=True)
    evidence_root = tmp_path / "evidence"
    day = datetime.now(ZoneInfo("Asia/Taipei")).date().isoformat()
    expected_transfer = evidence_root / f"{day}-pdesk-concat" / "release" / "transfer"

    sources_dir = tmp_path / "sources"
    sources_dir.mkdir()
    repo_src = sources_dir / build.REPO_ARCHIVE_NAME
    ffmpeg_src = sources_dir / build.FFMPEG_ARCHIVE_NAME
    repo_src.write_bytes(b"repo-archive")
    ffmpeg_src.write_bytes(b"ffmpeg-archive")
    repo_sha = hashlib.sha256(b"repo-archive").hexdigest()
    ffmpeg_sha = hashlib.sha256(b"ffmpeg-archive").hexdigest()
    extras = {}
    for name, _, _, _ in build.EXTRA_PREBUILTS:
        p = sources_dir / name
        body = f"extra:{name}".encode("utf-8")
        p.write_bytes(body)
        extras[name] = (p, hashlib.sha256(body).hexdigest())
    monkeypatch.setattr(build, "_prepare_sources", lambda root: {
        "repo": repo_src, "repo_sha256": repo_sha,
        "ffmpeg": ffmpeg_src, "ffmpeg_sha256": ffmpeg_sha,
        "extras": extras,
    })

    staging = fake_proj / build.INPUTS_DIRNAME
    wrapper.write_text(f"""set -eu
case "$1" in
  hold) shift 2; exec "$@" ;;
  run)
    test -z "${{RBOX_ADAPTER:-}}"
    test "${{RBOX_WORKLOAD:-}}/${{RBOX_HOST:-}}" = "build/auto"
    test "${{RBOX_ELASTIC_ALLOW_PAID:-unset}}" != "0"
    test -f "{staging}/{build.REPO_ARCHIVE_NAME}"
    test -f "{staging}/{build.FFMPEG_ARCHIVE_NAME}"
    test -f "{staging}/SHA256SUMS"
    (cd "{staging}" && sha256sum -c SHA256SUMS)
    echo "failure detail line"
    echo "$DIGEST  link.tar.gz"
    exit "$RUN_RC"
    ;;
  pull)
    test "$2" = "{expected_transfer}"
    mkdir -p "$2"
    printf package > "$2/link.tar.gz"
    exit "$PULL_RC"
    ;;
esac
""")
    monkeypatch.setattr(build, "REMOTE", fake_remote)
    monkeypatch.setattr(build, "RBOX", wrapper)
    monkeypatch.setattr(build, "EVIDENCE_ROOT", evidence_root)
    monkeypatch.delenv("RBOX_ADAPTER", raising=False)
    monkeypatch.delenv("RBOX_ELASTIC_ALLOW_PAID", raising=False)
    monkeypatch.setenv("DIGEST", "a" * 64)

    for run, pull in [(75, 0), (101, 0), (0, 23)]:
        monkeypatch.setenv("RUN_RC", str(run))
        monkeypatch.setenv("PULL_RC", str(pull))
        with pytest.raises(subprocess.CalledProcessError) as failure:
            build._remote(tmp_path, "release")
        assert failure.value.returncode == (run or pull)
        assert not staging.exists()
        assert failure.value.stderr and b"failure detail line" in failure.value.stderr
        if run:
            assert not expected_transfer.exists()

    monkeypatch.setenv("RUN_RC", "0")
    monkeypatch.setenv("PULL_RC", "0")
    with pytest.raises(BackendError, match="package_mismatch"):
        build._remote(tmp_path, "release")
    assert not staging.exists()

    monkeypatch.setenv("DIGEST", hashlib.sha256(b"package").hexdigest())
    pkg = build._remote(tmp_path, "release")
    assert pkg == expected_transfer / "link.tar.gz"
    assert pkg.read_bytes() == b"package"
    assert not staging.exists()

    # Build refuses missing/dirty patch before touching sources.
    monkeypatch.setattr(build, "PATCH", tmp_path / "patch")
    with pytest.raises(BackendError, match="patch_missing"):
        build.build_on_devbox(tmp_path)
    build.PATCH.write_bytes(b"dirty")
    with pytest.raises(BackendError, match="patch_mismatch"):
        build.build_on_devbox(tmp_path)


def test_remote_script_has_no_github_and_validates_local_inputs(tmp_path):
    import re
    from edit_backends.editors import concat_build as build

    script = build.REMOTE.read_text(encoding="utf-8")
    subprocess.run(["bash", "-n", build.REMOTE], check=True, timeout=5)
    assert not re.search(r"github\.com|scripts/ci/fetch\.sh|git\s.*clone", script, re.I)

    # Extract helpers + inputs check + unpack + ffmpeg verification block.
    helpers = script[script.index("BUILD_STARTED_AT="):script.index('script=$(realpath "$0")')]
    start = script.index("SKIA_LINUX_NAME=")
    end = script.index("apt_cmd=")
    input_block = helpers + "\n" + script[start:end]

    missing_dir = tmp_path / "missing-inputs"
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    res = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", input_block, "test", "release", str(tmp_path / "dest"),
         str(missing_dir)],
        env={**os.environ, "work": str(work_dir), "repo_root": str(tmp_path),
             "CONCAT_COMMIT": build.COMMIT, "CONCAT_PATCH": build.PATCH_DIGEST},
        capture_output=True, text=True, timeout=10,
    )
    assert res.returncode != 0
    assert "备料" in res.stderr

    # Valid synthetic inputs unpack and pass HEAD, HEAD^, patch digest checks.
    ffmpeg_bytes = b"ffmpeg-payload"
    repo_archive, head, parent, patch_digest, ffmpeg_sha = _make_synthetic_concat_repo(
        tmp_path / "repo_src", ffmpeg_bytes
    )
    inputs_dir = tmp_path / "inputs"
    inputs_dir.mkdir()
    (inputs_dir / build.REPO_ARCHIVE_NAME).write_bytes(repo_archive.read_bytes())
    (inputs_dir / build.FFMPEG_ARCHIVE_NAME).write_bytes(ffmpeg_bytes)
    repo_sha = hashlib.sha256((inputs_dir / build.REPO_ARCHIVE_NAME).read_bytes()).hexdigest()
    sum_rows = [
        (build.REPO_ARCHIVE_NAME, repo_sha),
        (build.FFMPEG_ARCHIVE_NAME, ffmpeg_sha),
    ]
    patched_input_block = input_block.replace("ef21b1520bb72fd49f6db26191f80784f0ab491f", parent)
    for name, _, _, real_sha in build.EXTRA_PREBUILTS:
        body = f"stub:{name}".encode("utf-8")
        (inputs_dir / name).write_bytes(body)
        stub_sha = hashlib.sha256(body).hexdigest()
        sum_rows.append((name, stub_sha))
        patched_input_block = patched_input_block.replace(real_sha, stub_sha)
    sums_path = inputs_dir / "SHA256SUMS"
    sums_path.write_text(
        "".join(f"{sha}  {name}\n" for name, sha in sorted(sum_rows)),
        encoding="utf-8",
    )

    # Extra unexpected file in inputs_dir must fail.
    extra_file = inputs_dir / "unexpected.bin"
    extra_file.write_bytes(b"oops")
    extra_work = tmp_path / "work_extra"
    extra_work.mkdir()
    res_extra = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", patched_input_block, "test", "release",
         str(tmp_path / "dest"), str(inputs_dir)],
        env={**os.environ, "work": str(extra_work), "repo_root": str(tmp_path),
             "CONCAT_COMMIT": head, "CONCAT_PATCH": patch_digest},
        capture_output=True, text=True, timeout=10,
    )
    assert res_extra.returncode != 0 and "文件清单异常" in res_extra.stderr
    extra_file.unlink()

    # Missing one required prebuilt file must fail.
    missing_one = inputs_dir / build.EXTRA_PREBUILTS[0][0]
    saved_one = missing_one.read_bytes()
    missing_one.unlink()
    miss_work = tmp_path / "work_miss"
    miss_work.mkdir()
    res_miss = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", patched_input_block, "test", "release",
         str(tmp_path / "dest"), str(inputs_dir)],
        env={**os.environ, "work": str(miss_work), "repo_root": str(tmp_path),
             "CONCAT_COMMIT": head, "CONCAT_PATCH": patch_digest},
        capture_output=True, text=True, timeout=10,
    )
    assert res_miss.returncode != 0 and "备料文件缺失" in res_miss.stderr
    missing_one.write_bytes(saved_one)

    # Tampered checksum must fail.
    bad_work = tmp_path / "work_bad"
    bad_work.mkdir()
    (inputs_dir / build.FFMPEG_ARCHIVE_NAME).write_bytes(b"tampered")
    res_bad = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", patched_input_block, "test", "release",
         str(tmp_path / "dest"), str(inputs_dir)],
        env={**os.environ, "work": str(bad_work), "repo_root": str(tmp_path),
             "CONCAT_COMMIT": head, "CONCAT_PATCH": patch_digest},
        capture_output=True, text=True, timeout=10,
    )
    assert res_bad.returncode != 0

    # Restored valid inputs must pass.
    (inputs_dir / build.FFMPEG_ARCHIVE_NAME).write_bytes(ffmpeg_bytes)
    ok_work = tmp_path / "work_ok"
    ok_work.mkdir()
    res_ok = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", patched_input_block, "test", "release",
         str(tmp_path / "dest"), str(inputs_dir)],
        env={**os.environ, "work": str(ok_work), "repo_root": str(tmp_path),
             "CONCAT_COMMIT": head, "CONCAT_PATCH": patch_digest},
        capture_output=True, text=True, timeout=10,
    )
    assert res_ok.returncode == 0, res_ok.stderr
    assert (ok_work / "repo/src/main.rs").is_file()


def test_remote_script_offline_build_and_dead_proxy_blocks_network(tmp_path):
    from edit_backends.editors import concat_build as build

    script = build.REMOTE.read_text(encoding="utf-8")
    assert 'export SKIA_BINARIES_URL="file://$inputs_dir/skia-binaries-{key}.tar.gz"' in script
    assert "FORCE_SKIA_BINARIES_DOWNLOAD" not in script
    assert "cargo test --locked --offline" in script
    assert "cargo build --locked --offline" in script
    assert 'ORT_LIB_PATH="$work/ort-linux"' in script
    assert 'ORT_LIB_PATH="$work/ort-macos"' in script
    for var in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        assert script.count(f'{var}="$OFFLINE_PROXY"') >= 3

    # Prebuild of skia-bindings and ort-sys must precede full test and full build.
    pre_linux_skia = script.index("prebuild_offline_dep skia-bindings 0.157.0")
    pre_linux_ort = script.index("prebuild_offline_dep ort-sys 2.0.0-rc.13")
    full_test = script.index("cargo test --locked --offline -p concat")
    pre_mac_skia = script.index("prebuild_offline_dep skia-bindings 0.157.0", full_test)
    pre_mac_ort = script.index("prebuild_offline_dep ort-sys 2.0.0-rc.13", full_test)
    full_build = script.index("cargo build --locked --offline --profile")
    assert pre_linux_skia < pre_linux_ort < full_test < pre_mac_skia < pre_mac_ort < full_build

    # Failing prebuild must stop immediately and name both package and URL.
    helpers = script[script.index("BUILD_STARTED_AT="):script.index('script=$(realpath "$0")')]
    pre_fn = script[script.index("prebuild_offline_dep() {"):script.index("export CARGO_BUILD_JOBS=")]
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    cargo = fake_bin / "cargo"
    cargo.write_text(
        '#!/bin/sh\necho "FROM: https://example.invalid/skia-test.tar.gz"\nexit 101\n',
        encoding="utf-8",
    )
    cargo.chmod(0o755)
    lock_src = tmp_path / "repo/src"
    lock_src.mkdir(parents=True)
    (lock_src / "Cargo.lock").write_text("version = 3\n", encoding="utf-8")
    pre_res = subprocess.run(
        ["bash", "-euo", "pipefail", "-c",
         f'{helpers}\nOFFLINE_PROXY="http://127.0.0.1:9"\nwork="{tmp_path}"\n{pre_fn}\n'
         f'prebuild_offline_dep skia-bindings 0.157.0 "pdf" "{tmp_path}/ort" "{tmp_path}/pre.log"\n'
         'echo "SHOULD_NOT_REACH"\n'],
        env={**os.environ, "PATH": f"{fake_bin}:/usr/bin:/bin"},
        capture_output=True, text=True, timeout=10,
    )
    assert pre_res.returncode == 1
    assert "SHOULD_NOT_REACH" not in pre_res.stdout
    assert "包=skia-bindings" in pre_res.stderr
    assert "https://example.invalid/skia-test.tar.gz" in pre_res.stderr

    # Run the exact dead-proxy snippet with a fake build script attempting outbound HTTPS.
    proxy_line = next(line for line in script.splitlines() if line.startswith("DEAD_PROXY_PORT="))
    probe = (
        f"{proxy_line}\n"
        'OFFLINE_PROXY="http://127.0.0.1:${DEAD_PROXY_PORT}"\n'
        'export http_proxy="$OFFLINE_PROXY" https_proxy="$OFFLINE_PROXY" all_proxy="$OFFLINE_PROXY"\n'
        'export HTTP_PROXY="$OFFLINE_PROXY" HTTPS_PROXY="$OFFLINE_PROXY" ALL_PROXY="$OFFLINE_PROXY"\n'
        'export no_proxy="" NO_PROXY=""\n'
        "python3 - <<'PY'\n"
        "import sys, urllib.request\n"
        "url = 'https://example.invalid/unexpected-build-download'\n"
        "try:\n"
        "    urllib.request.urlopen(url, timeout=5)\n"
        "except Exception as exc:\n"
        "    print(f'blocked {url}: {exc}', file=sys.stderr)\n"
        "    sys.exit(42)\n"
        "PY\n"
    )
    started = time.monotonic()
    res = subprocess.run(["bash", "-euo", "pipefail", "-c", probe],
                         capture_output=True, text=True, timeout=10)
    assert res.returncode == 42
    assert time.monotonic() - started < 5.0
    assert "https://example.invalid/unexpected-build-download" in res.stderr
    assert "127.0.0.1" in res.stderr or "refused" in res.stderr.lower()


def test_remote_script_apt_uses_sudo_n_for_non_root(tmp_path):
    from edit_backends.editors import concat_build as build

    script = build.REMOTE.read_text(encoding="utf-8")
    apt_block = script[script.index("apt_cmd="):script.index('cd "$work"')]
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    log = tmp_path / "calls.log"
    for name, body in {
        "id": '#!/bin/sh\necho "$FAKE_UID"\n',
        "sudo": f'#!/bin/sh\nif [ "$1" = "-n" ] && [ "$2" = "true" ]; then exit "$FAKE_SUDO_OK"; fi\necho "sudo $*" >> "{log}"\nshift; if [ "$1" = "env" ]; then shift 2; fi; exec "$@"\n',
        "apt-get": f'#!/bin/sh\necho "apt-get $*" >> "{log}"\n',
        "env": '#!/bin/sh\nif [ "$1" = "DEBIAN_FRONTEND=noninteractive" ]; then shift; fi\nexec "$@"\n',
    }.items():
        tool = fake_bin / name
        tool.write_text(body, encoding="utf-8")
        tool.chmod(0o755)

    def run_case(uid: str, sudo_ok: str, include_sudo: bool = True):
        if log.exists():
            log.unlink()
        prefix = ""
        if not include_sudo:
            # Real /usr/bin/sudo exists on Ubuntu; hide it deterministically inside bash.
            prefix = 'command() { if [ "${1:-}" = "-v" ] && [ "${2:-}" = "sudo" ]; then return 1; fi; builtin command "$@"; }\n'
        return subprocess.run(
            ["bash", "-euo", "pipefail", "-c", prefix + apt_block],
            env={**os.environ, "PATH": f"{fake_bin}:/usr/bin:/bin", "FAKE_UID": uid,
                 "FAKE_SUDO_OK": sudo_ok},
            capture_output=True, text=True, timeout=10,
        )

    # Root calls apt-get directly without sudo.
    res = run_case("0", "0")
    assert res.returncode == 0, res.stderr
    lines = log.read_text(encoding="utf-8").splitlines()
    assert not any(line.startswith("sudo ") for line in lines)
    assert any(line.startswith("apt-get -qq update") for line in lines)

    # Non-root with passwordless sudo runs sudo -n.
    res = run_case("1000", "0")
    assert res.returncode == 0, res.stderr
    lines = log.read_text(encoding="utf-8").splitlines()
    assert any(line.startswith("sudo -n env DEBIAN_FRONTEND=noninteractive apt-get -qq update") for line in lines)
    assert any(line.startswith("sudo -n env DEBIAN_FRONTEND=noninteractive apt-get -qq install") for line in lines)

    # Non-root without passwordless sudo fails clearly without running apt-get.
    res = run_case("1000", "1")
    assert res.returncode != 0 and "sudo" in res.stderr
    assert not log.exists()

    # Non-root without sudo binary fails clearly.
    res = run_case("1000", "0", include_sudo=False)
    assert res.returncode != 0 and "sudo" in res.stderr
    assert not log.exists()


def test_remote_script_download_retries_and_rejects_bad_digest(tmp_path):
    from edit_backends.editors import concat_build as build

    script = build.REMOTE.read_text(encoding="utf-8")
    helpers = script[script.index("BUILD_STARTED_AT="):script.index('script=$(realpath "$0")')]
    dl_block = helpers + "\n" + script[script.index("download() {"):script.index("apt_cmd=")]
    assert "CARGO_NET_RETRY=5" in script and "CARGO_HTTP_TIMEOUT=120" in script
    assert "BUILD_TOTAL_TIMEOUT=${CONCAT_BUILD_TOTAL_TIMEOUT:-5400}" in script
    assert "DOWNLOAD_STEP_TIMEOUT=${CONCAT_DOWNLOAD_STEP_TIMEOUT:-300}" in script
    assert "DOWNLOAD_TOTAL_BUDGET=${CONCAT_DOWNLOAD_TOTAL_BUDGET:-900}" in script
    assert "https://mirrors.ustc.edu.cn/rust-static/rustup/archive/1.28.2/" in script
    assert "https://rsproxy.cn/rustup/archive/1.28.2/" in script
    assert "https://pkg.machengine.org/zig/zig-x86_64-linux-0.15.2.tar.xz" in script
    assert "https://zigmirror.com/zig-x86_64-linux-0.15.2.tar.xz" in script
    assert "821ff14e4c4a1cbe1e8915f35aff0a3fbbdf8d293ad48ab8f31e3b0440c581f9" in script
    assert "RBOX_MIRROR_APT" in script

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    curl_args = tmp_path / "curl.args"
    curl = fake_bin / "curl"
    curl.write_text(
        f'#!/bin/sh\nprintf "%s\\n" "$@" > "{curl_args}"\n'
        'out=""\nwhile [ $# -gt 0 ]; do if [ "$1" = "-o" ]; then out="$2"; shift 2; else shift; fi; done\n'
        'printf "%s" "$FAKE_BODY" > "$out"\n',
        encoding="utf-8",
    )
    curl.chmod(0o755)
    body = b"verified-binary"
    sha = hashlib.sha256(body).hexdigest()
    target = tmp_path / "tool.bin"

    env = {**os.environ, "PATH": f"{fake_bin}:/usr/bin:/bin", "FAKE_BODY": "corrupt"}
    bad = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", f'{dl_block}\ndownload https://example.com/t "{target}" {sha} tool'],
        env=env, capture_output=True, text=True, timeout=10,
    )
    assert bad.returncode != 0
    assert not target.exists() and not target.with_name("tool.bin.part").exists()
    args_text = curl_args.read_text(encoding="utf-8")
    assert "--connect-timeout" in args_text and "--max-time" in args_text

    env["FAKE_BODY"] = body.decode()
    ok = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", f'{dl_block}\ndownload https://example.com/t "{target}" {sha} tool'],
        env=env, capture_output=True, text=True, timeout=10,
    )
    assert ok.returncode == 0, ok.stderr
    assert target.read_bytes() == body and not target.with_name("tool.bin.part").exists()
    assert "下好了 tool" in ok.stdout


def test_remote_script_mirror_fallback_with_local_http_server(tmp_path):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import re
    import threading
    from edit_backends.editors import concat_build as build

    good_body = b"expected-mirror-payload"
    good_sha = hashlib.sha256(good_body).hexdigest()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/slow":
                time.sleep(3.0)
                try:
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b"too-late")
                except BrokenPipeError:
                    pass
                return
            if self.path == "/bad":
                payload = b"wrong-bytes"
            elif self.path == "/good":
                payload = good_body
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        script = build.REMOTE.read_text(encoding="utf-8")
        helpers = script[script.index("BUILD_STARTED_AT="):script.index('script=$(realpath "$0")')]
        dl_block = helpers + "\n" + script[script.index("download() {"):script.index("apt_cmd=")]
        base_env = {
            **os.environ,
            "CONCAT_ALLOW_HTTP_TEST": "1",
            "CONCAT_DOWNLOAD_STEP_TIMEOUT": "1",
            "CONCAT_DOWNLOAD_TOTAL_BUDGET": "10",
            "CONCAT_CARGO_HEARTBEAT_SECONDS": "1",
        }
        base_url = f"http://127.0.0.1:{port}"

        # 1. Slow primary times out -> automatically switches to backup mirror.
        out1 = tmp_path / "from_slow.bin"
        r1 = subprocess.run(
            ["bash", "-euo", "pipefail", "-c",
             f'{dl_block}\ndownload_mirrors "test-tool" "{out1}" {good_sha} '
             f'{base_url}/slow {base_url}/good'],
            env=base_env, capture_output=True, text=True, timeout=15,
        )
        assert r1.returncode == 0, r1.stderr
        assert out1.read_bytes() == good_body
        assert re.search(r"^\d\d:\d\d:\d\d 开始下 test-tool", r1.stdout, re.M)
        assert re.search(r"^\d\d:\d\d:\d\d 下好了 test-tool", r1.stdout, re.M)
        assert f"{base_url}/slow" in r1.stderr and "已下=" in r1.stderr
        assert "rc=0" not in r1.stderr and re.search(r"rc=(?!0\b)\d+", r1.stderr)

        # 2. Bad digest primary -> switches to next mirror and succeeds.
        out2 = tmp_path / "from_bad.bin"
        r2 = subprocess.run(
            ["bash", "-euo", "pipefail", "-c",
             f'{dl_block}\ndownload_mirrors "test-tool" "{out2}" {good_sha} '
             f'{base_url}/bad {base_url}/good'],
            env=base_env, capture_output=True, text=True, timeout=15,
        )
        assert r2.returncode == 0, r2.stderr
        assert out2.read_bytes() == good_body
        assert "下载校验失败" in r2.stderr and f"{base_url}/bad" in r2.stderr
        assert not out2.with_name("from_bad.bin.part").exists()

        # 3. All three mirrors return bad digest -> stops with exit code 1.
        out3 = tmp_path / "all_bad.bin"
        r3 = subprocess.run(
            ["bash", "-euo", "pipefail", "-c",
             f'{dl_block}\ndownload_mirrors "test-tool" "{out3}" {good_sha} '
             f'{base_url}/bad {base_url}/bad {base_url}/bad'],
            env=base_env, capture_output=True, text=True, timeout=15,
        )
        assert r3.returncode == 1
        assert not out3.exists() and not out3.with_name("all_bad.bin.part").exists()
        assert "下载全部失败" in r3.stderr and "test-tool" in r3.stderr

        # 4. Total download budget exhausted -> stops with exit code 1.
        out4 = tmp_path / "budget.bin"
        budget_env = {**base_env, "CONCAT_DOWNLOAD_TOTAL_BUDGET": "2"}
        r4 = subprocess.run(
            ["bash", "-euo", "pipefail", "-c",
             f'{dl_block}\ndownload_mirrors "test-tool" "{out4}" {good_sha} '
             f'{base_url}/slow {base_url}/slow {base_url}/slow'],
            env=budget_env, capture_output=True, text=True, timeout=15,
        )
        assert r4.returncode == 1
        assert not out4.exists()
        assert "下载总时限已到" in r4.stderr

        # 5. Cargo mirror config + heartbeat emit timestamped lines with crate name.
        cargo_home = tmp_path / "cargo"
        hb_log = tmp_path / "hb.log"
        r5 = subprocess.run(
            ["bash", "-euo", "pipefail", "-c",
             f'{dl_block}\nexport CARGO_HOME="{cargo_home}"\n'
             'write_cargo_config ustc\ngrep -F "mirrors.ustc.edu.cn/crates.io-index/" "$CARGO_HOME/config.toml"\n'
             'write_cargo_config rsproxy\ngrep -F "rsproxy.cn/index/" "$CARGO_HOME/config.toml"\n'
             'write_cargo_config official\ntest ! -e "$CARGO_HOME/config.toml"\n'
             f'run_cargo_with_heartbeat "测试编译" "{hb_log}" bash -c '
             "'echo \"   Compiling serde v1.0.200\"; sleep 1.6'\n"],
            env=base_env, capture_output=True, text=True, timeout=15,
        )
        assert r5.returncode == 0, r5.stderr
        assert re.search(r"^\d\d:\d\d:\d\d 开始测试编译", r5.stdout, re.M)
        assert re.search(r"^\d\d:\d\d:\d\d 测试编译进行中：Compiling serde v1\.0\.200", r5.stdout, re.M)
        assert re.search(r"^\d\d:\d\d:\d\d 完成测试编译", r5.stdout, re.M)
    finally:
        server.shutdown()
        server.server_close()


def test_verify_build_probes_the_compiled_executable(fake_app, tmp_path, monkeypatch):
    from edit_backends.editors import concat_build as build

    binary = fake_app / "Contents/MacOS/concat"
    binary.write_text(f"#!{sys.executable}\n" + BUILD_SERVER)
    digest = hashlib.sha256(binary.read_bytes()).hexdigest()
    with pytest.raises(BackendError, match="build_failed:provenance"):
        build.verify_build(fake_app)
    (fake_app / "Contents/MacOS/portable").mkdir()
    (fake_app.parent / "build.json").write_text(json.dumps({
        **build._pins("release"), "binaryDigest": digest, "dmgDigest": build.DMG_DIGEST,
    }))
    real_run = build._run
    monkeypatch.setattr(build, "_run", lambda tool, *args, **kw:
                        b"" if tool == "/usr/bin/codesign" else real_run(tool, *args, **kw))
    monkeypatch.setattr(build, "_architectures", lambda path: ["x86_64"])
    with pytest.raises(BackendError, match="build_failed:architecture"):
        build.verify_build(fake_app)
    monkeypatch.setattr(build, "_architectures", lambda path: ["arm64"])
    for defect, expected in (
        ("version", "build_failed:version"),
        ("schema", "missing_capability:project.snapshot"),
        ("readonly", "missing_capability:timeline_read"),
        ("media_relink", "missing_capability:media_relink"),
        ("stale", "missing_capability:relink_readback"),
        ("empty", "missing_capability:caption_readback"),
        ("write", "missing_capability:readonly"),
    ):
        monkeypatch.setenv("BUILD_DEFECT", defect)
        with pytest.raises(BackendError, match=expected):
            build.verify_build(fake_app)
    monkeypatch.delenv("BUILD_DEFECT")
    result = build.verify_build(fake_app)
    assert result["commit"] == build.COMMIT
    assert result["binaryDigest"] == digest
    assert result["app"] == str(fake_app.resolve())
    assert {"captions_import_srt", "media_relink", "project.snapshot", "timeline_read"} <= set(result["capabilities"])
    assert not list(tmp_path.rglob("*.srt"))
    binary.write_text("changed")
    with pytest.raises(BackendError, match="build_failed:artifact_mismatch"):
        build.verify_build(fake_app)


def test_verify_build_clones_bundle_preserves_portable_and_reuses_used_cache(tmp_path, monkeypatch):
    from edit_backends.editors import concat_build as build

    cache_root = tmp_path / "cache"
    slot = cache_root / f"release-{build.PATCH_DIGEST}"
    app = slot / "Concat.app"
    binary = app / "Contents/MacOS/concat"
    portable = app / "Contents/MacOS/portable"
    resources = app / "Contents/Resources"
    portable.mkdir(parents=True)
    resources.mkdir(parents=True)
    # Simulate an app that writes portable recents files whenever launched.
    server_src = BUILD_SERVER.replace(
        'root = Path(os.environ["CONCAT_MCP_ROOTS"])',
        'root = Path(os.environ["CONCAT_MCP_ROOTS"])\n'
        'pdir = Path(__file__).resolve().parent / "portable"\n'
        '(pdir / "recents.json").write_text("dirty-by-probe", encoding="utf-8")\n'
        '(pdir / "recents.lock").write_text("lock", encoding="utf-8")',
    )
    binary.write_text(f"#!{sys.executable}\n" + server_src, encoding="utf-8")
    binary.chmod(0o755)
    digest = hashlib.sha256(binary.read_bytes()).hexdigest()
    (slot / "build.json").write_text(json.dumps({
        **build._pins("release"), "binaryDigest": digest, "dmgDigest": build.DMG_DIGEST,
    }), encoding="utf-8")

    # Pre-seed user recents and fix an older mtime to confirm verify_build never touches it.
    recents = portable / "recents.json"
    recents.write_text('{"recent": ["keep-me"]}', encoding="utf-8")
    old_ts = 1700000000
    os.utime(recents, (old_ts, old_ts))
    before_mtime = recents.stat().st_mtime_ns
    before_bytes = recents.read_bytes()

    real_run = build._run
    checked_apps = []

    def fake_run(tool, *args, **kw):
        if tool == "/usr/bin/codesign":
            target = Path(args[-1])
            checked_apps.append(target)
            # Signature check fails if portable/ is non-empty or anything exists outside it.
            if list((target / "Contents/MacOS/portable").iterdir()):
                raise subprocess.CalledProcessError(1, (tool, *args), stderr=b"portable dirty")
            if list((target / "Contents/Resources").iterdir()):
                raise subprocess.CalledProcessError(1, (tool, *args), stderr=b"sealed resource modified")
            return b""
        return real_run(tool, *args, **kw)

    monkeypatch.setattr(build, "_run", fake_run)
    monkeypatch.setattr(build, "_architectures", lambda path: ["arm64"])
    monkeypatch.setattr(build, "_remote", lambda *a, **kw: pytest.fail("should reuse cached app"))

    # Two consecutive verify_build calls succeed on the same used bundle.
    first = build.verify_build(app)
    second = build.verify_build(app)
    assert first == second
    assert first["app"] == str(app.resolve())
    assert all(target != app.resolve() for target in checked_apps)
    assert recents.read_bytes() == before_bytes
    assert recents.stat().st_mtime_ns == before_mtime
    assert not (portable / "recents.lock").exists()

    # _cached / build_on_devbox reuses the used bundle without rebuilding.
    reused = build.build_on_devbox(cache_root, profile="release")
    assert reused["app"] == str(app.resolve())
    assert recents.read_bytes() == before_bytes
    assert recents.stat().st_mtime_ns == before_mtime

    # Extra file outside portable/ must still fail with build_failed:signature.
    extra = resources / "extra.txt"
    extra.write_text("tampered", encoding="utf-8")
    with pytest.raises(BackendError, match="^build_failed:signature$"):
        build.verify_build(app)


BUILD_SERVER = r'''
import json
import os
from pathlib import Path
import sys

defect = os.environ.get("BUILD_DEFECT")
if sys.argv[1:] == ["--version"]:
    print("concat 0.2.13" if defect == "version" else "concat 0.2.14")
    sys.exit()
if sys.argv[1:] == ["--schema"]:
    replies = {"project.get": {"$ref": "#/$defs/EditorView"}}
    if defect != "schema":
        replies["project.snapshot"] = replies["project.get"]
    print(json.dumps({"concat": "0.2.14", "replies": replies}))
    sys.exit()
assert sys.argv[1:] == ["--mcp", "headless"]
root = Path(os.environ["CONCAT_MCP_ROOTS"])
closed = False
for line in sys.stdin:
    msg = json.loads(line)
    method = msg["method"]
    if method == "notifications/initialized":
        continue
    if method == "initialize":
        result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}}
    elif method == "tools/list":
        props = {"path": {"type": "string"}, "file": {}, "clipId": {}, "style": {}, "captions": {}}
        if defect != "readonly":
            props["readonly"] = {"type": "boolean"}
        result = {"tools": [{"name": name, "inputSchema": {"properties": props}} for name in
                  ("timeline_read", "title_add", "captions_add", "captions_import_srt", "media_relink")
                  if name != defect]}
    else:
        name, args = msg["params"]["name"], msg["params"]["arguments"]
        data = {}
        if name == "project_create":
            project = Path(args["location"]) / args["name"]
            assert project.parent == root
            project.mkdir()
            data = {"timeline": {"tracks": [{"id": "t"}]}}
        elif name == "media_import":
            source = args["file"]
            assert Path(source).is_file()
            data = {"createdId": "m1"}
        elif name == "clip_add":
            assert args["mediaId"] == "m1"
            data = {"createdId": "c1"}
        elif name == "media_relink":
            assert args["clipId"] == "c1" and Path(args["file"]).is_file()
            target = source if defect == "stale" else args["file"]
        elif name == "captions_import_srt":
            caption = Path(args["file"]).read_text().strip().splitlines()[-1]
        elif name == "project_save":
            (project / "concat.json").write_text("{}")
            (project / "project.concat").write_text("{}")
        elif name == "project_close":
            closed = True
        elif name == "timeline_read":
            assert closed and args["readonly"] is True and Path(args["path"]) == project
            if defect == "write":
                (project / "project.concat").write_text("changed")
            data = {"timeline": {"clips": [{"id": "c1", "media": "m2"},
                                           {"text": "" if defect == "empty" else caption}]},
                    "media": [{"id": "m2", "path": target}]}
        else:
            raise AssertionError(name)
        result = {"structuredContent": data}
    print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}), flush=True)
'''


def test_all_concat_tool_calls_exist_in_contract_specs():
    import ast
    from concat_contract import load_concat_specs

    root = Path(__file__).resolve().parents[1]
    specs = load_concat_specs()
    assert set(specs.keys()) == {"0.2.13", "0.2.14"}
    found: set[str] = set()
    for base in ("scripts", "studio"):
        for path in sorted((root / base).rglob("*.py")):
            src = path.read_text(encoding="utf-8")
            if "ConcatMCP" not in src and "concat_mcp" not in src and "mcp.call" not in src:
                continue
            tree = ast.parse(src, filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    fn = node.func
                    is_call = (isinstance(fn, ast.Name) and fn.id == "call") or (
                        isinstance(fn, ast.Attribute) and fn.attr == "call"
                    )
                    if is_call and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                        found.add(node.args[0].value)
    assert found, "expected to discover Concat MCP calls"
    for ver, tools in specs.items():
        missing = sorted(found - set(tools.keys()))
        assert not missing, f"Concat tools missing from {ver} contract fixture: {missing}"


def test_ensure_dmg_reuses_local_verified_rejects_symlink_and_renames_corrupt(tmp_path, monkeypatch):
    from edit_backends.editors import concat_build as build

    payload = b"good-dmg-content-123456"
    digest = hashlib.sha256(payload).hexdigest()
    monkeypatch.setattr(build, "DMG_SIZE", len(payload))
    monkeypatch.setattr(build, "DMG_DIGEST", digest)
    name = build._dmg_name(build.DMG_URL)
    assert name == "Concat-0.2.14-macos-arm64.dmg"

    root = tmp_path / "root"
    root.mkdir()
    dmg_path = root / name
    dmg_path.write_bytes(payload)

    curl_calls: list[list[str]] = []

    def fake_run(cmd, *args, **kwargs):
        curl_calls.append(list(cmd))
        out = Path(cmd[cmd.index("--output") + 1])
        out.write_bytes(payload)
        return subprocess.CompletedProcess(cmd, 0, b"\n200", b"")

    monkeypatch.setattr(build.subprocess, "run", fake_run)

    # Good local file: zero curl calls.
    got = build._ensure_dmg(root)
    assert got == dmg_path
    assert curl_calls == []

    # Symlink: rejected, zero curl calls.
    real_target = tmp_path / "real.dmg"
    real_target.write_bytes(payload)
    dmg_path.unlink()
    dmg_path.symlink_to(real_target)
    with pytest.raises(BackendError, match="^build_failed:dmg_invalid$"):
        build._ensure_dmg(root)
    assert curl_calls == []
    dmg_path.unlink()

    # Corrupt regular file: renamed aside (still preserved!), then downloaded fresh.
    dmg_path.write_bytes(b"corrupt-bytes")
    got2 = build._ensure_dmg(root)
    assert got2 == dmg_path
    assert dmg_path.read_bytes() == payload
    assert len(curl_calls) == 1
    bad_files = list(root.glob(f"{name}.bad-*"))
    assert len(bad_files) == 1
    assert bad_files[0].read_bytes() == b"corrupt-bytes"


def test_ensure_dmg_resume_416_restart_digest_fail_and_runs_before_devbox(tmp_path, monkeypatch):
    from edit_backends.editors import concat_build as build

    first_half = b"first-half-012345"
    second_half = b"second-half-67890"
    payload = first_half + second_half
    digest = hashlib.sha256(payload).hexdigest()
    monkeypatch.setattr(build, "DMG_SIZE", len(payload))
    monkeypatch.setattr(build, "DMG_DIGEST", digest)
    name = build._dmg_name(build.DMG_URL)

    root = tmp_path / "root"
    root.mkdir()
    part_path = root / f"{name}.part"
    dmg_path = root / name

    # Case 1: first attempt drops mid-download, second resumes with -C - and completes.
    attempts: list[list[str]] = []

    def resume_run(cmd, *args, **kwargs):
        attempts.append(list(cmd))
        out = Path(cmd[cmd.index("--output") + 1])
        if len(attempts) == 1:
            assert "-C" not in cmd
            out.write_bytes(first_half)
            return subprocess.CompletedProcess(cmd, 18, b"\n200", b"partial transfer")
        assert "-C" in cmd and cmd[cmd.index("-C") + 1] == "-"
        with out.open("ab") as fh:
            fh.write(second_half)
        return subprocess.CompletedProcess(cmd, 0, b"\n206", b"")

    monkeypatch.setattr(build.subprocess, "run", resume_run)
    events: list[str] = []

    def fake_remote(folder, profile, *, source_root=None):
        events.append("remote")
        assert dmg_path.is_file() and dmg_path.read_bytes() == payload
        raise BackendError("stop_after_remote_check")

    monkeypatch.setattr(build, "_remote", fake_remote)
    with pytest.raises(BackendError, match="stop_after_remote_check"):
        build.build_on_devbox(root)
    assert events == ["remote"]
    assert len(attempts) == 2
    assert dmg_path.read_bytes() == payload
    assert not part_path.exists()

    # Case 2: download always fails -> devbox is NEVER called.
    dmg_path.unlink()
    events.clear()
    fail_attempts = 0

    def always_fail(cmd, *args, **kwargs):
        nonlocal fail_attempts
        fail_attempts += 1
        return subprocess.CompletedProcess(cmd, 28, b"\n000", b"network down")

    monkeypatch.setattr(build.subprocess, "run", always_fail)
    with pytest.raises(BackendError, match="^build_failed:dmg_download:network down$"):
        build.build_on_devbox(root)
    assert events == []
    assert fail_attempts == 5

    # Case 3: server rejects resume with HTTP 416 -> .part discarded, retried from byte 0.
    part_path.write_bytes(first_half)
    r416_cmds: list[list[str]] = []

    def reject_416(cmd, *args, **kwargs):
        r416_cmds.append(list(cmd))
        out = Path(cmd[cmd.index("--output") + 1])
        if len(r416_cmds) == 1:
            assert "-C" in cmd
            return subprocess.CompletedProcess(cmd, 22, b"\n416", b"range not satisfiable")
        assert "-C" not in cmd
        out.write_bytes(payload)
        return subprocess.CompletedProcess(cmd, 0, b"\n200", b"")

    monkeypatch.setattr(build.subprocess, "run", reject_416)
    build._ensure_dmg(root)
    assert len(r416_cmds) == 2
    assert dmg_path.read_bytes() == payload
    assert not part_path.exists()

    # Case 4: server ignores -C - and returns HTTP 200 -> .part discarded, retried from byte 0.
    dmg_path.unlink()
    part_path.write_bytes(first_half)
    r200_cmds: list[list[str]] = []

    def ignore_resume_200(cmd, *args, **kwargs):
        r200_cmds.append(list(cmd))
        out = Path(cmd[cmd.index("--output") + 1])
        if len(r200_cmds) == 1:
            assert "-C" in cmd
            with out.open("ab") as fh:
                fh.write(payload)
            return subprocess.CompletedProcess(cmd, 0, b"\n200", b"")
        assert "-C" not in cmd
        out.write_bytes(payload)
        return subprocess.CompletedProcess(cmd, 0, b"\n200", b"")

    monkeypatch.setattr(build.subprocess, "run", ignore_resume_200)
    build._ensure_dmg(root)
    assert len(r200_cmds) == 2
    assert dmg_path.read_bytes() == payload
    assert not part_path.exists()

    # Case 5: completed download with bad digest -> .part deleted.
    dmg_path.unlink()

    def bad_digest(cmd, *args, **kwargs):
        out = Path(cmd[cmd.index("--output") + 1])
        out.write_bytes(b"X" * len(payload))
        return subprocess.CompletedProcess(cmd, 0, b"\n200", b"")

    monkeypatch.setattr(build.subprocess, "run", bad_digest)
    with pytest.raises(BackendError, match="^build_failed:dmg_mismatch$"):
        build._ensure_dmg(root)
    assert not part_path.exists()
    assert not dmg_path.exists()

    # Case 6: --link-only reuses local DMG without calling curl.
    dmg_path.write_bytes(payload)
    link_calls: list[str] = []

    def no_curl(cmd, *args, **kwargs):
        link_calls.append("curl")
        raise AssertionError("curl should not be called when local DMG is valid")

    pkg_path, sha_path = build._package_paths(root, "release")
    pkg_path.write_bytes(b"fake-pkg")
    sha_path.write_text(f"{hashlib.sha256(b'fake-pkg').hexdigest()}  {pkg_path.name}\n", encoding="utf-8")
    monkeypatch.setattr(build.subprocess, "run", no_curl)
    monkeypatch.setattr(build, "link_on_mac", lambda pkg, dmg, isolated, *, profile: {
        "profile": profile, "app": str(isolated / "Concat.app"), "dmg": str(dmg),
    })
    linked = build.build_on_devbox(root, link_only=True)
    assert linked["dmg"] == str(dmg_path)
    assert link_calls == []

"""Concat contract tests with a real stdio child and synthetic tool responses."""
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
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


def test_build_refuses_missing_source_and_unpinned_inputs(tmp_path):
    from edit_backends.editors import concat_build as build

    checkout = tmp_path / "source"
    root = tmp_path / "build"
    digest = hashlib.sha256(Path(build.__file__).with_name("concat-0.2.14.patch").read_bytes()).hexdigest()
    assert digest == build.PATCH_DIGEST
    assert build.COMMIT == "ef21b1520bb72fd49f6db26191f80784f0ab491f"
    for tag, patch, reason in [
        ("v0.2.13", digest, "tag"), ("v0.2.14", "0" * 64, "patch_digest"),
        ("v0.2.14", digest, "source_missing"),
    ]:
        with pytest.raises(BackendError, match=f"^build_failed:{reason}$"):
            build.build_concat(checkout, tag, patch, root)
    checkout.mkdir()
    with pytest.raises(BackendError, match="build_failed:overlap"):
        build.build_concat(checkout, "v0.2.14", digest, checkout / "out")
    assert not root.exists() and not list(checkout.iterdir())


def test_build_patches_only_the_pinned_copy(tmp_path, monkeypatch):
    from edit_backends.editors import concat_build as build

    checkout = tmp_path / "source"
    checkout.mkdir()

    def git(*args):
        return subprocess.run(["git", *args], cwd=checkout, check=True, timeout=15,
                              capture_output=True, text=True).stdout.strip()

    git("init")
    original = checkout / "example"
    original.write_text("before\n")
    git("add", "example")
    git("-c", "user.name=fixture", "-c", "user.email=test@example.invalid", "commit", "-m", "fixture")
    git("tag", "v0.2.14")
    original.write_text("after\n")
    patch = tmp_path / "fixture.patch"
    patch.write_text(git("diff") + "\n")
    original.write_text("local edits\n")
    digest = hashlib.sha256(patch.read_bytes()).hexdigest()
    monkeypatch.setattr(build, "PATCH", patch)
    monkeypatch.setattr(build, "PATCH_DIGEST", digest)
    with pytest.raises(BackendError, match="build_failed:commit"):
        build.build_concat(checkout, "v0.2.14", digest, tmp_path / "wrong")
    monkeypatch.setattr(build, "COMMIT", git("rev-parse", "HEAD"))
    root = tmp_path / "build"

    def compile_copy(source, app):
        assert source.is_relative_to(root) and app.is_relative_to(root)
        assert (source / "example").read_text() == "after\n"
        raise subprocess.CalledProcessError(101, "cargo")

    monkeypatch.setattr(build, "_compile", compile_copy)
    with pytest.raises(BackendError, match="build_failed:compile") as failure:
        build.build_concat(checkout, "v0.2.14", digest, root)
    assert failure.value.__cause__.returncode == 101

    def compile_fixture(source, app):
        assert (source / "example").read_text() == "after\n"
        binary = app / "Contents/MacOS/concat"
        (binary.parent / "portable").mkdir(parents=True)
        binary.write_text(f"#!{sys.executable}\n" + BUILD_SERVER)
        binary.chmod(0o755)

    monkeypatch.setattr(build, "_compile", compile_fixture)
    monkeypatch.setattr(build, "_architectures", lambda path: ["arm64"])
    proof = build.build_concat(checkout, "v0.2.14", digest, root)
    assert proof["commit"] == git("rev-parse", "HEAD")
    assert proof["patchDigest"] == digest
    assert proof == build.verify_build(Path(proof["app"]))
    assert original.read_text() == "local edits\n"
    assert git("status", "--porcelain") == "M example"

    # The public branch must be reproducible from the tag, even with a dirty source.
    heads = []
    for name in ("one", "two"):
        dest = tmp_path / name
        heads.append(build.prepare_studio_branch(checkout, dest))
        assert git("-C", str(dest), "branch", "--show-current") == "studio/v0.2.14"
        assert git("-C", str(dest), "rev-parse", "--is-shallow-repository") == "true"
        assert git("-C", str(dest), "rev-parse", "HEAD^") == build.COMMIT
        assert git("-C", str(dest), "rev-parse", "HEAD") == heads[-1]
        assert git("-C", str(dest), "log", "-1", "--format=%ae %ce").count("@users.noreply.github.com") == 2
        assert (dest / "example").read_text() == "after\n"
        assert (dest / ".github/workflows/studio-build.yml").read_bytes() == build.WORKFLOW.read_bytes()
    assert heads[0] == heads[1] and original.read_text() == "local edits\n"
    with pytest.raises(BackendError, match="build_failed:destination"):
        build.prepare_studio_branch(checkout, dest)


def test_studio_workflow_and_local_compiler_split(tmp_path, monkeypatch):
    from edit_backends.editors import concat_build as build

    workflow = yaml.load(build.WORKFLOW.read_bytes(), Loader=yaml.BaseLoader)
    assert workflow["on"] == {"push": {"branches": ["studio/**"]}}
    assert workflow["permissions"] == {"contents": "read"}
    job, = workflow["jobs"].values()
    assert job["runs-on"] == "macos-15"
    commands = [step["run"] for step in job["steps"] if "run" in step]
    for command in commands:
        subprocess.run(["bash", "-n", "-c", command], check=True, timeout=5)
    script = "\n".join(commands)
    assert script.index("studio_return_binds_each_export_to_one_ticket") < script.index("cargo build")
    assert build.PATCH_DIGEST in script and build.COMMIT in script
    assert job["steps"][-1]["with"]["name"] == build.ARTIFACT
    assert all(len(step["uses"].split("@")[1]) == 40 for step in job["steps"] if "uses" in step)

    def fake_cargo(*args, **kwargs):
        assert args[:2] == ("cargo", "build")
        binary = tmp_path / "target/debug/concat"
        binary.parent.mkdir(parents=True)
        binary.write_bytes(b"fixture")

    monkeypatch.setattr(build.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(build.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(build, "_run", fake_cargo)
    build._compile(tmp_path, tmp_path / "Concat.app")
    assert (tmp_path / "Concat.app/Contents/MacOS/concat").read_bytes() == b"fixture"


def test_fetch_build_only_runs_the_verified_studio_artifact(tmp_path, monkeypatch):
    from edit_backends.editors import concat_build as build

    artifact = tmp_path / "artifact"
    binary = artifact / "Concat.app/Contents/MacOS/concat"
    binary.parent.mkdir(parents=True)
    binary.write_text(f"#!{sys.executable}\n" + BUILD_SERVER)
    binary.chmod(0o644)
    digest = hashlib.sha256(binary.read_bytes()).hexdigest()
    receipt = {"commit": build.STUDIO_COMMIT, "patchDigest": build.PATCH_DIGEST,
               "binaryDigest": digest, "runId": 314}
    run = {"databaseId": 314, "status": "completed", "conclusion": "success",
           "headSha": build.STUDIO_COMMIT, "headBranch": "studio/v0.2.14",
           "event": "push", "workflowName": "Studio macOS arm64"}
    metadata = tmp_path / "run.json"
    gh = tmp_path / "gh"
    gh.write_text(f"#!{sys.executable}\n" + r"""
import os, shutil, sys
from pathlib import Path
args = sys.argv[1:]
base = Path(__file__).parent
assert args[0] == "run" and args[2] == "314"
assert args[args.index("--repo")+1] == "ValentinoWang/Concat"
if args[1] == "view":
    print((base / "run.json").read_text())
else:
    assert args[1] == "download" and args[args.index("--name")+1] == "Concat-macos-arm64"
    (base / "requested").touch()
    if os.getenv("DOWNLOAD_FAIL"):
        sys.exit(1)
    shutil.copytree(base / "artifact", args[args.index("--dir")+1], dirs_exist_ok=True)
""")
    gh.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    root = tmp_path / "downloads"

    def rejected(reason):
        with pytest.raises(BackendError, match=f"^build_failed:{reason}$"):
            build.fetch_build(314, root)

    with pytest.raises(BackendError, match="build_failed:run_id"):
        build.fetch_build("--help", root)
    rejected("run_unavailable")
    metadata.write_text("broken")
    rejected("run_unreadable")
    for changes, reason in [
        ({"status": "in_progress", "conclusion": None}, "run_pending"),
        ({"conclusion": "failure"}, "run_failed"),
        ({"status": "unknown"}, "run_unreadable"),
        ({"headBranch": "main"}, "run_mismatch"),
        ({"headSha": build.COMMIT}, "run_mismatch"),
        ({"databaseId": 315}, "run_mismatch"),
        ({"workflowName": "Other"}, "run_mismatch"),
    ]:
        metadata.write_text(json.dumps({**run, **changes}))
        rejected(reason)
    assert not (tmp_path / "requested").exists()
    metadata.write_text(json.dumps(run))
    monkeypatch.setenv("DOWNLOAD_FAIL", "1")
    rejected("download")
    monkeypatch.delenv("DOWNLOAD_FAIL")
    rejected("receipt_missing")
    manifest = artifact / "build.json"
    manifest.write_text("broken")
    rejected("receipt_unreadable")
    for key, bad in [("commit", build.COMMIT), ("patchDigest", "a" * 64),
                     ("binaryDigest", "b" * 64), ("runId", 315)]:
        manifest.write_text(json.dumps({**receipt, key: bad}))
        rejected("artifact_mismatch")
    manifest.write_text(json.dumps(receipt))
    monkeypatch.setattr(build, "_architectures", lambda path: ["arm64"])
    monkeypatch.setenv("BUILD_DEFECT", "stale")
    with pytest.raises(BackendError, match="missing_capability:relink_readback"):
        build.fetch_build("314", root)
    monkeypatch.delenv("BUILD_DEFECT")
    assert not list(root.iterdir())
    result = build.fetch_build("314", root)
    app = Path(result["app"])
    assert app.is_relative_to(root) and (app / "Contents/MacOS/portable").is_dir()
    assert result == build.verify_build(app)
    assert all(result[key] == value for key, value in receipt.items())
    assert "project.snapshot" in result["capabilities"]
    (app / "Contents/MacOS/concat").write_bytes(b"changed")
    with pytest.raises(BackendError, match="build_failed:artifact_mismatch"):
        build.verify_build(app)


def test_verify_build_probes_the_compiled_executable(fake_app, tmp_path, monkeypatch):
    from edit_backends.editors import concat_build as build

    binary = fake_app / "Contents/MacOS/concat"
    binary.write_text(f"#!{sys.executable}\n" + BUILD_SERVER)
    digest = hashlib.sha256(binary.read_bytes()).hexdigest()
    with pytest.raises(BackendError, match="build_failed:provenance"):
        build.verify_build(fake_app)
    (fake_app / "Contents/MacOS/portable").mkdir()
    (fake_app / "Contents/build.json").write_text(json.dumps({
        "commit": build.COMMIT, "patchDigest": build.PATCH_DIGEST, "binaryDigest": digest,
    }))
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
    assert {"captions_import_srt", "media_relink", "project.snapshot", "timeline_read"} <= set(result["capabilities"])
    assert not list(tmp_path.rglob("*.srt"))
    binary.write_text("changed")
    with pytest.raises(BackendError, match="build_failed:provenance"):
        build.verify_build(fake_app)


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

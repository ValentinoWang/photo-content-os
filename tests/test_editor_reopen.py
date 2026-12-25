"""E08: Source relinking, reopen verification, lock-aware open, and render_saved checks."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from concat_contract import check_call
from edit_backends.editors import concat_adapter, kdenlive_adapter, kdenlive_readback, kdenlive_render, relink_sources
from edit_backends.editors.kdenlive_render import build_timeline, melt_executable, sha256_file, srt_timestamp, timeline_tractor, write_json
from edit_backends.interface import BackendError


def _make_numbered_clip(path: Path, *, duration: float = 2.0, freq: int = 440, color: str = "0x204060", fps: int = 30) -> None:
    """Create a synthetic video with frame numbers drawn on every frame and a distinct sine tone."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # Use drawbox + drawtext when available; fall back to testsrc2+hue which also differs per frame.
    vf = (
        f"drawtext=text='%{{n}}':x=(w-text_w)/2:y=(h-text_h)/2:fontsize=64:"
        f"fontcolor=white:box=1:boxcolor=black@0.8:boxborderw=10"
    )
    cmd = [
        "ffmpeg", "-nostdin", "-y", "-v", "error",
        "-f", "lavfi", "-i", f"color=c={color}:s=320x240:r={fps}:d={duration}",
        "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=48000:duration={duration}",
        "-vf", vf,
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "18", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k", "-shortest", str(path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if res.returncode != 0:
        # Fallback if ffmpeg was built without drawtext/freetype.
        cmd[cmd.index("-vf") + 1] = "format=yuv420p"
        cmd[cmd.index("color=c=" + color + f":s=320x240:r={fps}:d={duration}")] = (
            f"testsrc2=s=320x240:r={fps}:d={duration}"
        )
        subprocess.run(cmd, check=True, timeout=60)


def _write_material_usage(workspace: Path, items: list[dict]) -> Path:
    usage_path = workspace / "ai-analysis" / "material-usage.json"
    usage_path.parent.mkdir(parents=True, exist_ok=True)
    usage_path.write_text(json.dumps({
        "schema_version": 1,
        "revision": 1,
        "updated_at": "2026-12-25T00:00:00Z",
        "items": items,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return usage_path


def _usage_item(workspace: Path, path: Path, asset_id: str, duration_ms: int = 2000) -> dict:
    rel = path.resolve().relative_to(workspace.resolve()).as_posix()
    return {
        "relPath": rel,
        "assetId": asset_id,
        "sha256": sha256_file(path),
        "size": path.stat().st_size,
        "ranges": [{"startMs": 0, "endMs": duration_ms}],
        "receiptIds": [f"rcpt-{asset_id}"],
    }


def _build_kdenlive_project(tmp_path: Path, *, duration: float = 2.0, freq: int = 550):
    workspace = tmp_path / "workspace"
    media_dir = workspace / "raw"
    media_dir.mkdir(parents=True)
    source = media_dir / "take1.mp4"
    _make_numbered_clip(source, duration=duration, freq=freq, color="0x224466", fps=30)
    subs = workspace / "source.srt"
    subs.write_text(f"1\n00:00:00,000 --> {srt_timestamp(duration)}\n合成镜头\n", encoding="utf-8")
    sugg = workspace / "suggestions.json"
    suggestions = {"precision": "word", "suggestions": []}
    write_json(sugg, suggestions)
    project_dir = tmp_path / "kdenlive-proj"
    project_dir.mkdir()
    plan = build_timeline(
        source=source, suggestions=suggestions, subtitles=subs, animations=[],
        output_dir=project_dir, project_id="e08-kdenlive", project_revision=1,
    )
    plan["inputs"].append({"path": str(sugg), "sha256": sha256_file(sugg), "role": "edit_suggestions"})
    write_json(project_dir / "render-plan.json", plan)
    write_json(project_dir / "render-result.json", {
        "status": "candidate", "editor_backend": "otio_kdenlive",
        "project_id": "e08-kdenlive", "project_revision": 1,
    })
    _write_material_usage(workspace, [_usage_item(workspace, source, "asset-take1", int(duration * 1000))])
    return workspace, project_dir, source, plan


def _build_concat_project(tmp_path: Path, *, media_files: list[tuple[str, Path]] | None = None):
    workspace = tmp_path / "workspace"
    media_dir = workspace / "clips"
    media_dir.mkdir(parents=True)
    if media_files is None:
        clip_a = media_dir / "a.mp4"
        clip_b = media_dir / "b.mp4"
        _make_numbered_clip(clip_a, duration=1.5, freq=440, color="0x224466", fps=30)
        _make_numbered_clip(clip_b, duration=1.5, freq=880, color="0x664422", fps=30)
        media_files = [("m1", clip_a), ("m2", clip_b)]
    project_dir = tmp_path / "concat-out"
    concat_proj = project_dir / "concat-project"
    concat_proj.mkdir(parents=True)
    media_rows = []
    clips = []
    cursor = 0.0
    usage_items = []
    for idx, (mid, path) in enumerate(media_files):
        dur = 1.5
        media_rows.append({"id": mid, "path": str(path.resolve()), "duration": dur, "sha256": sha256_file(path)})
        clips.append({
            "id": f"c{idx+1}", "kind": "video", "media": mid, "track": "T1",
            "start": cursor, "end": cursor + dur, "duration": dur, "sourceStart": 0.0, "speed": 1,
        })
        cursor += dur
        usage_items.append(_usage_item(workspace, path, f"asset-{mid}", int(dur * 1000)))
    state = {
        "project": {"width": 320, "height": 240, "fps": 30},
        "media": media_rows,
        "timeline": {
            "duration": cursor,
            "tracks": [{"id": "T1", "index": 0}],
            "clips": clips,
        },
    }
    write_json(concat_proj / "concat.json", state)
    write_json(project_dir / "render-result.json", {
        "editor_backend": "concat",
        "status": "candidate",
        "project_id": "e08-concat",
        "project_revision": 1,
        "source": str(media_files[0][1].resolve()),
        "project_dir": str(concat_proj.resolve()),
        "fps": 30.0,
        "video_track": "T1",
    })
    _write_material_usage(workspace, usage_items)
    return workspace, project_dir, concat_proj, media_files


def _install_fake_concat_mcp(monkeypatch, tmp_path: Path, state_file: Path, recorded: list | None = None,
                             *, fail_on_save: bool = False):
    app = tmp_path / "Concat.app"
    binary = app / "Contents/MacOS/concat"
    binary.parent.mkdir(parents=True, exist_ok=True)
    binary.touch(mode=0o755)
    monkeypatch.setenv("CONTENT_OS_CONCAT_APP", str(app))

    class DiskConcatMCP:
        def __init__(self, *args, **kwargs):
            self._state_file = state_file

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def _load(self):
            return json.loads(self._state_file.read_text(encoding="utf-8"))

        def _save(self, data):
            self._state_file.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        def call(self, tool, args, **kwargs):
            check_call(tool, args)
            if recorded is not None:
                recorded.append((tool, args))
            if tool == "timeline_read":
                return self._load()
            if tool == "project_save" and fail_on_save:
                raise BackendError("concat_tool_error:project_save:simulated_save_failure")
            if tool in {"project_open", "project_save", "project_close"}:
                return {"ok": True}
            if tool == "edit_apply":
                data = self._load()
                cmd = args.get("command", args)
                assert cmd.get("op") == "batch"
                media_by_id = {m["id"]: m for m in data["media"]}
                for sub in cmd["commands"]:
                    assert sub["op"] == "updateMediaPath"
                    media_by_id[sub["mediaId"]]["path"] = sub["newPath"]
                self._save(data)
                return data
            raise AssertionError(f"unexpected tool {tool}")

    monkeypatch.setattr(concat_adapter, "ConcatMCP", DiskConcatMCP)
    return app


def _probe_audio_stats(video: Path, start: float, duration: float) -> dict:
    from creative.review_output_video import parse_volumedetect
    res = subprocess.run([
        "ffmpeg", "-nostdin", "-v", "info", "-ss", str(start), "-t", str(duration),
        "-i", str(video), "-vn", "-af", "volumedetect", "-f", "null", "-",
    ], capture_output=True, text=True, timeout=30)
    return parse_volumedetect(res.stderr)


# ---------------------------------------------------------------------------
# 1. Kdenlive: two rounds of rename/move + relink + real melt export + prove
# ---------------------------------------------------------------------------

@pytest.mark.skipif(not melt_executable(), reason="real melt executable required")
def test_kdenlive_two_rounds_rename_move_relink_and_export(tmp_path):
    workspace, project_dir, source, _ = _build_kdenlive_project(tmp_path, duration=2.0, freq=660)
    original_sha = sha256_file(source)

    # Round 0 baseline export using real melt
    rev0 = kdenlive_readback.read_project(project_dir)["engine_revision"]
    out0 = tmp_path / "export-0"
    res0 = kdenlive_readback.render_saved(
        project_dir=project_dir, expected_revision=rev0, output_dir=out0, timeout_seconds=120,
    )
    assert res0["status"] == "candidate"
    export0 = Path(res0["output"])
    loud0 = _probe_audio_stats(export0, 0.0, 2.0)

    baseline = {
        "reference_output": str(export0),
        "output": str(export0),
        "fps": 30.0,
        "clips": [{
            "id": "clip-0",
            "path": str(source),
            "sha256": original_sha,
            "source_start": 0.0,
            "source_end": 2.0,
            "output_start": 0.0,
            "audio": loud0,
        }],
    }

    # Sanity: baseline matches itself
    proof0 = relink_sources.prove_reopen(project_dir, editor="otio_kdenlive", workspace=workspace, baseline=baseline)
    assert proof0["verified"] is True, proof0

    # Round 1: rename folder inside workspace
    renamed_dir = workspace / "raw-renamed"
    (workspace / "raw").rename(renamed_dir)
    moved1 = renamed_dir / "take1.mp4"
    check1 = relink_sources.check_sources(project_dir, editor="otio_kdenlive", workspace=workspace)
    assert check1["ok"] is False
    assert check1["missing"] == []
    assert check1["ambiguous"] == []
    assert len(check1["moved"]) == 1
    assert Path(check1["moved"][0]["to"]).resolve() == moved1.resolve()

    rel1 = relink_sources.relink(
        project_dir, editor="otio_kdenlive", workspace=workspace,
        moves=[{"media": check1["moved"][0]["media"], "from": str(source), "to": str(moved1)}],
    )
    assert Path(rel1["backup"]).is_dir()
    assert Path(rel1["backup"]).name.startswith("before-relink-")
    assert relink_sources.check_sources(project_dir, editor="otio_kdenlive", workspace=workspace)["ok"] is True

    rev1 = kdenlive_readback.read_project(project_dir)["engine_revision"]
    out1 = tmp_path / "export-1"
    res1 = kdenlive_readback.render_saved(
        project_dir=project_dir, expected_revision=rev1, output_dir=out1, timeout_seconds=120,
    )
    assert res1["status"] == "candidate"
    proof1 = relink_sources.prove_reopen(
        project_dir, editor="otio_kdenlive", workspace=workspace,
        baseline={**baseline, "output": res1["output"]},
    )
    assert proof1["verified"] is True, proof1

    # Round 2: move clip into a deeper subfolder with a different filename
    deep_dir = workspace / "archive" / "day-2"
    deep_dir.mkdir(parents=True)
    moved2 = deep_dir / "take1-relocated.mp4"
    moved1.rename(moved2)
    check2 = relink_sources.check_sources(project_dir, editor="otio_kdenlive", workspace=workspace)
    assert check2["ok"] is False
    assert len(check2["moved"]) == 1
    assert Path(check2["moved"][0]["to"]).resolve() == moved2.resolve()

    relink_sources.relink(
        project_dir, editor="otio_kdenlive", workspace=workspace,
        moves=[{"media": check2["moved"][0]["media"], "from": str(moved1), "to": str(moved2)}],
    )
    rev2 = kdenlive_readback.read_project(project_dir)["engine_revision"]
    out2 = tmp_path / "export-2"
    res2 = kdenlive_readback.render_saved(
        project_dir=project_dir, expected_revision=rev2, output_dir=out2, timeout_seconds=120,
    )
    assert res2["status"] == "candidate"
    proof2 = relink_sources.prove_reopen(
        project_dir, editor="otio_kdenlive", workspace=workspace,
        baseline={**baseline, "output": res2["output"]},
    )
    assert proof2["verified"] is True, proof2


# ---------------------------------------------------------------------------
# 2. Concat: two rounds with fake MCP + batch updateMediaPath + backup
# ---------------------------------------------------------------------------

def test_concat_two_rounds_relink_uses_edit_apply_batch(tmp_path, monkeypatch):
    workspace, project_dir, concat_proj, media_files = _build_concat_project(tmp_path)
    recorded = []
    _install_fake_concat_mcp(monkeypatch, tmp_path, concat_proj / "concat.json", recorded)
    assert relink_sources.check_sources(project_dir, editor="concat", workspace=workspace)["ok"] is True

    # Round 1: rename clips folder
    (workspace / "clips").rename(workspace / "clips-v2")
    chk = relink_sources.check_sources(project_dir, editor="concat", workspace=workspace)
    assert chk["ok"] is False
    assert len(chk["moved"]) == 2
    assert chk["missing"] == [] and chk["ambiguous"] == []

    moves = [{"media": m["media"], "from": m["from"], "to": m["to"]} for m in chk["moved"]]
    rel = relink_sources.relink(project_dir, editor="concat", workspace=workspace, moves=moves)
    assert len(rel["relinked"]) == 2
    assert Path(rel["backup"]).is_dir()
    # Verify edit_apply batch updateMediaPath was used
    edit_calls = [args for tool, args in recorded if tool == "edit_apply"]
    assert len(edit_calls) == 1
    cmd = edit_calls[0]["command"]
    assert cmd["op"] == "batch"
    assert [c["op"] for c in cmd["commands"]] == ["updateMediaPath", "updateMediaPath"]
    assert relink_sources.check_sources(project_dir, editor="concat", workspace=workspace)["ok"] is True

    # Round 2: move again to another subfolder
    dest = workspace / "moved-again"
    dest.mkdir()
    for mid, old in media_files:
        src = workspace / "clips-v2" / old.name
        src.rename(dest / f"renamed-{old.name}")
    chk2 = relink_sources.check_sources(project_dir, editor="concat", workspace=workspace)
    assert chk2["ok"] is False and len(chk2["moved"]) == 2
    moves2 = [{"media": m["media"], "from": m["from"], "to": m["to"]} for m in chk2["moved"]]
    relink_sources.relink(project_dir, editor="concat", workspace=workspace, moves=moves2)
    assert relink_sources.check_sources(project_dir, editor="concat", workspace=workspace)["ok"] is True


# ---------------------------------------------------------------------------
# 3. Same name different content, 1-frame shift, removed audio, unrun export
# ---------------------------------------------------------------------------

def test_same_name_different_content_is_missing_not_substituted(tmp_path):
    workspace, project_dir, source, _ = _build_kdenlive_project(tmp_path, duration=1.5, freq=440)
    original_size = source.stat().st_size
    source.unlink()
    # (1) Different size -> caught by default deep=False without hashing.
    source.write_bytes(b"X" * (original_size + 123))
    chk_size = relink_sources.check_sources(project_dir, editor="otio_kdenlive", workspace=workspace)
    assert chk_size["ok"] is False
    assert len(chk_size["missing"]) == 1
    assert chk_size["moved"] == []
    assert chk_size["missing"][0]["reason"] == "size_mismatch"

    # (2) Exact same size, different content -> skipped by default deep=False, caught by deep=True.
    source.write_bytes(b"Y" * original_size)
    chk_fast = relink_sources.check_sources(project_dir, editor="otio_kdenlive", workspace=workspace)
    assert chk_fast["ok"] is True

    chk_deep = relink_sources.check_sources(project_dir, editor="otio_kdenlive", workspace=workspace, deep=True)
    assert chk_deep["ok"] is False
    assert len(chk_deep["missing"]) == 1
    assert chk_deep["moved"] == []
    assert chk_deep["missing"][0]["reason"] == "hash_mismatch"

    with pytest.raises(relink_sources.RelinkError) as exc:
        relink_sources.relink(
            project_dir, editor="otio_kdenlive", workspace=workspace,
            moves=[{"media": chk_deep["missing"][0]["media"], "from": str(source), "to": str(source)}],
        )
    assert exc.value.status == 409
    assert exc.value.code == "missing_media"


@pytest.mark.skipif(not melt_executable(), reason="real melt executable required")
def test_prove_reopen_rejects_one_frame_shift_missing_audio_wrong_hash_and_unrun(tmp_path):
    workspace, project_dir, source, _ = _build_kdenlive_project(tmp_path, duration=2.0, freq=660)
    rev = kdenlive_readback.read_project(project_dir)["engine_revision"]
    out0 = tmp_path / "export-ok"
    res0 = kdenlive_readback.render_saved(
        project_dir=project_dir, expected_revision=rev, output_dir=out0, timeout_seconds=120,
    )
    export0 = Path(res0["output"])
    loud0 = _probe_audio_stats(export0, 0.0, 2.0)
    baseline = {
        "reference_output": str(export0),
        "output": str(export0),
        "fps": 30.0,
        "clips": [{
            "id": "clip-0",
            "path": str(source),
            "sha256": sha256_file(source),
            "source_start": 0.0,
            "source_end": 2.0,
            "output_start": 0.0,
            "audio": loud0,
        }],
    }

    # (a) Unrun export -> verified: False
    unrun = relink_sources.prove_reopen(
        project_dir, editor="otio_kdenlive", workspace=workspace,
        baseline={**baseline, "output": str(tmp_path / "never-exported.mp4")},
    )
    assert unrun["verified"] is False
    assert unrun["reason"]

    # (b) Audio stripped from exported video -> verified: False naming clip-0
    no_audio = tmp_path / "no-audio.mp4"
    subprocess.run([
        "ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(export0),
        "-c:v", "copy", "-an", str(no_audio),
    ], check=True, timeout=30)
    proof_no_audio = relink_sources.prove_reopen(
        project_dir, editor="otio_kdenlive", workspace=workspace,
        baseline={**baseline, "output": str(no_audio)},
    )
    assert proof_no_audio["verified"] is False
    assert "clip-0" in proof_no_audio["reason"]

    # (c) Wrong source hash in baseline -> verified: False naming clip-0
    proof_bad_hash = relink_sources.prove_reopen(
        project_dir, editor="otio_kdenlive", workspace=workspace,
        baseline={**baseline, "clips": [{**baseline["clips"][0], "sha256": "0" * 64}]},
    )
    assert proof_bad_hash["verified"] is False
    assert "clip-0" in proof_bad_hash["reason"]

    # (d) 1-frame shift in timeline XML -> verified: False naming clip-0
    proj_xml = project_dir / "timeline.kdenlive"
    tree = ET.parse(proj_xml)
    entry = tree.getroot().find("playlist[@id='playlist0']/entry")
    entry.set("in", "1")
    entry.set("out", "59")
    timeline_tractor(tree.getroot()).set("out", "58")
    tree.write(proj_xml, encoding="unicode")
    proof_shift = relink_sources.prove_reopen(
        project_dir, editor="otio_kdenlive", workspace=workspace, baseline=baseline,
    )
    assert proof_shift["verified"] is False
    assert "clip-0" in proof_shift["reason"]


# ---------------------------------------------------------------------------
# 4. Duplicate identical copies -> ambiguous (never auto-picks)
# ---------------------------------------------------------------------------

def test_duplicate_copies_are_ambiguous_not_picked(tmp_path):
    workspace, project_dir, source, _ = _build_kdenlive_project(tmp_path, duration=1.5, freq=440)
    copy1 = workspace / "copy-a" / "take1.mp4"
    copy2 = workspace / "copy-b" / "take1.mp4"
    copy1.parent.mkdir()
    copy2.parent.mkdir()
    copy1.write_bytes(source.read_bytes())
    copy2.write_bytes(source.read_bytes())
    source.unlink()

    chk = relink_sources.check_sources(project_dir, editor="otio_kdenlive", workspace=workspace)
    assert chk["ok"] is False
    assert len(chk["ambiguous"]) == 1
    assert len(chk["ambiguous"][0]["candidates"]) == 2
    assert chk["moved"] == []

    with pytest.raises(relink_sources.RelinkError) as exc:
        relink_sources.relink(project_dir, editor="otio_kdenlive", workspace=workspace, moves=None)
    assert exc.value.status == 409
    assert exc.value.code == "ambiguous_source"


# ---------------------------------------------------------------------------
# 5. Interrupted relink leaves project openable (backup + atomic write / rollback)
# ---------------------------------------------------------------------------

def test_failed_relink_rolls_back_project_intact(tmp_path, monkeypatch):
    workspace, project_dir, concat_proj, media_files = _build_concat_project(tmp_path)
    state_file = concat_proj / "concat.json"
    original_bytes = state_file.read_bytes()
    _install_fake_concat_mcp(monkeypatch, tmp_path, state_file)

    # Rename clips folder
    (workspace / "clips").rename(workspace / "clips-new")
    chk = relink_sources.check_sources(project_dir, editor="concat", workspace=workspace)
    moves = [{"media": m["media"], "from": m["from"], "to": m["to"]} for m in chk["moved"]]

    # Force post-relink check to fail partway so rollback must restore original concat.json
    real_check = relink_sources.check_sources
    calls = {"n": 0}

    def flaky_check(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] >= 2:
            return {"ok": False, "missing": [{"media": "m1", "path": "x", "reason": "forced"}], "moved": [], "ambiguous": []}
        return real_check(*args, **kwargs)

    monkeypatch.setattr(relink_sources, "check_sources", flaky_check)
    with pytest.raises(relink_sources.RelinkError):
        relink_sources.relink(project_dir, editor="concat", workspace=workspace, moves=moves)
    assert state_file.read_bytes() == original_bytes


def test_kdenlive_relink_killed_mid_write_still_openable(tmp_path, monkeypatch):
    workspace, project_dir, source, _ = _build_kdenlive_project(tmp_path, duration=1.5, freq=440)
    proj_xml = project_dir / "timeline.kdenlive"
    before_bytes = proj_xml.read_bytes()
    renamed = workspace / "renamed"
    renamed.mkdir()
    new_source = renamed / "take1.mp4"
    source.rename(new_source)

    # Simulate crash during os.replace inside atomic_write
    import atomic_write as aw
    real_replace = aw.os.replace

    def boom_replace(src, dst):
        if Path(dst).name == "timeline.kdenlive":
            raise OSError("simulated kill mid-write")
        return real_replace(src, dst)

    monkeypatch.setattr(aw.os, "replace", boom_replace)
    with pytest.raises((OSError, relink_sources.RelinkError)):
        relink_sources.relink(
            project_dir, editor="otio_kdenlive", workspace=workspace,
            moves=[{"media": str(source), "from": str(source), "to": str(new_source)}],
        )
    # Original XML is untouched and still valid XML
    assert proj_xml.read_bytes() == before_bytes
    ET.fromstring(before_bytes)


# ---------------------------------------------------------------------------
# 6. Open project refuses relink byte-for-byte; double open launches only once
# ---------------------------------------------------------------------------

def test_relink_refuses_when_concat_project_open_byte_for_byte(tmp_path, monkeypatch):
    workspace, project_dir, concat_proj, media_files = _build_concat_project(tmp_path)
    state_file = concat_proj / "concat.json"
    before = state_file.read_bytes()
    _install_fake_concat_mcp(monkeypatch, tmp_path, state_file)

    lock = concat_proj / "concat.lock"
    with lock.open("w", encoding="utf-8") as handle:
        handle.write(f"{os.getpid()}\n")
        handle.flush()
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert concat_adapter.project_open(project_dir) is True
        with pytest.raises(relink_sources.RelinkError) as exc:
            relink_sources.relink(project_dir, editor="concat", workspace=workspace, moves=[])
        assert exc.value.status == 409
        assert exc.value.code == "editor_open"
    assert state_file.read_bytes() == before


def test_concat_project_open_states_and_single_launch(tmp_path, monkeypatch):
    workspace, project_dir, concat_proj, _ = _build_concat_project(tmp_path)
    app = tmp_path / "Concat.app"
    binary = app / "Contents/MacOS/concat"
    binary.parent.mkdir(parents=True)
    binary.touch(mode=0o755)
    monkeypatch.setenv("CONTENT_OS_CONCAT_APP", str(app))

    # No lock -> False
    assert concat_adapter.project_open(project_dir) is False

    # Unreadable/corrupt lock -> None, and open_for_refine refuses to launch
    lock = concat_proj / "concat.lock"
    lock.write_text("not-a-pid\n", encoding="utf-8")
    assert concat_adapter.project_open(project_dir) is None
    with pytest.raises(BackendError, match="concat_open_failed"):
        concat_adapter.Backend().open_for_refine(project_dir=project_dir, app=app)

    # Empty lock without flock -> None
    lock.write_text("", encoding="utf-8")
    assert concat_adapter.project_open(project_dir) is None

    # Stale lock with dead PID and no flock -> False
    lock.write_text("99999999\n", encoding="utf-8")
    assert concat_adapter.project_open(project_dir) is False

    # Double click: first call launches with --studio-url, second activates existing window only
    lock.unlink()
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        if cmd[:2] == ["/usr/bin/open", "-n"]:
            lock.write_text(f"{os.getpid()}\n", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(concat_adapter.subprocess, "run", fake_run)
    backend = concat_adapter.Backend()
    first = backend.open_for_refine(project_dir=project_dir, app=app, studio_url="http://127.0.0.1:4321")
    second = backend.open_for_refine(project_dir=project_dir, app=app, studio_url="http://127.0.0.1:4321")
    expected = {"editor_backend": "concat", "opened": True, "local_only": True}
    assert first == expected
    assert second == expected
    launches = [c for c in calls if c[:2] == ["/usr/bin/open", "-n"]]
    assert len(launches) == 1
    assert "--studio-url" in launches[0]
    assert "http://127.0.0.1:4321" in launches[0]


# ---------------------------------------------------------------------------
# 7. render_saved rejects missing files and bad melt outputs even on exit 0
# ---------------------------------------------------------------------------

def test_render_saved_rejects_missing_file_before_melt(tmp_path):
    workspace, project_dir, source, _ = _build_kdenlive_project(tmp_path, duration=1.5, freq=440)
    rev = kdenlive_readback.read_project(project_dir)["engine_revision"]
    source.unlink()
    with pytest.raises(BackendError):
        kdenlive_readback.render_saved(
            project_dir=project_dir, expected_revision=rev, output_dir=tmp_path / "out-missing", timeout_seconds=60,
        )


def test_render_saved_rejects_melt_exit_zero_with_black_silent_or_wrong_frames(tmp_path, monkeypatch):
    monkeypatch.setattr(kdenlive_render, "melt_executable", lambda: "melt")
    workspace, project_dir, source, _ = _build_kdenlive_project(tmp_path, duration=1.5, freq=440)
    rev = kdenlive_readback.read_project(project_dir)["engine_revision"]

    def fake_melt_factory(mode: str):
        def fake_run(cmd, **kwargs):
            target = next(c.split(":", 1)[1] for c in cmd if str(c).startswith("avformat:"))
            if mode == "black":
                subprocess.run([
                    "ffmpeg", "-nostdin", "-y", "-v", "error",
                    "-f", "lavfi", "-i", "color=c=black:s=320x240:r=30:d=1.5",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=1.5",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", target,
                ], check=True)
            elif mode == "silent":
                subprocess.run([
                    "ffmpeg", "-nostdin", "-y", "-v", "error",
                    "-f", "lavfi", "-i", "color=c=0x224466:s=320x240:r=30:d=1.5",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-an", target,
                ], check=True)
            elif mode == "wrong_frames":
                subprocess.run([
                    "ffmpeg", "-nostdin", "-y", "-v", "error",
                    "-f", "lavfi", "-i", "color=c=0x224466:s=320x240:r=30:d=1.0",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=1.0",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", target,
                ], check=True)
            return subprocess.CompletedProcess(cmd, 0)
        return fake_run

    real_run = subprocess.run
    for mode in ("black", "silent", "wrong_frames"):
        def dispatch(cmd, *args, _mode=mode, **kwargs):
            if any(str(c).startswith("avformat:") for c in cmd):
                return fake_melt_factory(_mode)(cmd, **kwargs)
            return real_run(cmd, *args, **kwargs)

        monkeypatch.setattr(subprocess, "run", dispatch)
        out = tmp_path / f"out-{mode}"
        with pytest.raises(BackendError):
            kdenlive_readback.render_saved(
                project_dir=project_dir, expected_revision=rev, output_dir=out, timeout_seconds=60,
            )
        receipt = json.loads((out / "render-result.json").read_text(encoding="utf-8"))
        assert receipt["status"] == "failed"


def test_kdenlive_project_open_states(tmp_path):
    workspace, project_dir, _, _ = _build_kdenlive_project(tmp_path, duration=1.5, freq=440)
    assert kdenlive_adapter.project_open(project_dir) is False
    lock = project_dir / "timeline.kdenlive.lock"
    with lock.open("w", encoding="utf-8") as handle:
        handle.write(f"{os.getpid()}\n")
        handle.flush()
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert kdenlive_adapter.project_open(project_dir) is True
    lock.write_text("bad-pid\n", encoding="utf-8")
    assert kdenlive_adapter.project_open(project_dir) is None
    lock.write_text("99999999\n", encoding="utf-8")
    assert kdenlive_adapter.project_open(project_dir) is False


# ---------------------------------------------------------------------------
# 8. E08 r2: fast default check, size-filtered scan, backup cap/space, single rollback
# ---------------------------------------------------------------------------

def test_check_sources_default_sparse_2gb_skips_hashing_and_is_fast(tmp_path, monkeypatch):
    workspace = tmp_path / "sparse-ws"
    clips_dir = workspace / "clips"
    clips_dir.mkdir(parents=True)
    sparse_size = 2 * 1024 * 1024 * 1024
    media_rows = []
    clips = []
    usage_items = []
    for idx in range(1, 6):
        path = clips_dir / f"sparse_{idx}.mp4"
        with path.open("wb") as handle:
            handle.write(f"SPARSE-{idx}".encode("ascii"))
            handle.truncate(sparse_size)
        media_rows.append({"id": f"m{idx}", "path": str(path.resolve()), "duration": 1.0, "sha256": f"{idx}" * 64})
        clips.append({
            "id": f"c{idx}", "kind": "video", "media": f"m{idx}", "track": "T1",
            "start": float(idx - 1), "end": float(idx), "duration": 1.0, "sourceStart": 0.0, "speed": 1,
        })
        usage_items.append({
            "relPath": f"clips/sparse_{idx}.mp4",
            "assetId": f"sp-{idx}",
            "sha256": f"{idx}" * 64,
            "size": sparse_size,
            "ranges": [{"startMs": 0, "endMs": 1000}],
            "receiptIds": [f"r-{idx}"],
        })
    project_dir = tmp_path / "concat-sparse"
    concat_proj = project_dir / "concat-project"
    concat_proj.mkdir(parents=True)
    write_json(concat_proj / "concat.json", {
        "project": {"width": 320, "height": 240, "fps": 30},
        "media": media_rows,
        "timeline": {"duration": 5.0, "tracks": [{"id": "T1", "index": 0}], "clips": clips},
    })
    write_json(project_dir / "render-result.json", {
        "editor_backend": "concat", "status": "candidate",
        "project_id": "e08-sparse", "project_revision": 1,
        "source": media_rows[0]["path"], "project_dir": str(concat_proj.resolve()),
        "fps": 30.0, "video_track": "T1",
    })
    _write_material_usage(workspace, usage_items)
    _install_fake_concat_mcp(monkeypatch, tmp_path, concat_proj / "concat.json")

    hash_calls = []

    def fail_if_hashed(p, *args, **kwargs):
        hash_calls.append(Path(p))
        raise AssertionError(f"should not hash in default mode: {p}")

    monkeypatch.setattr(relink_sources, "file_sha256", fail_if_hashed)
    monkeypatch.setattr(relink_sources, "cached_sha256", fail_if_hashed)

    started = time.perf_counter()
    res = relink_sources.check_sources(project_dir, editor="concat", workspace=workspace)
    elapsed = time.perf_counter() - started
    assert res == {"ok": True, "missing": [], "moved": [], "ambiguous": []}
    assert hash_calls == []
    assert elapsed < 1.0


def test_check_sources_moved_filters_by_size_and_reuses_shot_segments_cache(tmp_path, monkeypatch):
    from pipeline import shot_segments

    workspace = tmp_path / "ws"
    clips_dir = workspace / "clips"
    clips_dir.mkdir(parents=True)
    target_src = clips_dir / "target.mp4"
    decoy_diff_size = clips_dir / "decoy_diff_size.mp4"
    target_src.write_bytes(b"T" * 1024)
    decoy_diff_size.write_bytes(b"D" * 2048)
    target_sha = sha256_file(target_src)

    project_dir = tmp_path / "concat-move"
    concat_proj = project_dir / "concat-project"
    concat_proj.mkdir(parents=True)
    write_json(concat_proj / "concat.json", {
        "project": {"width": 320, "height": 240, "fps": 30},
        "media": [{"id": "m1", "path": str(target_src.resolve()), "duration": 1.0, "sha256": target_sha}],
        "timeline": {
            "duration": 1.0, "tracks": [{"id": "T1", "index": 0}],
            "clips": [{"id": "c1", "kind": "video", "media": "m1", "track": "T1",
                       "start": 0.0, "end": 1.0, "duration": 1.0, "sourceStart": 0.0, "speed": 1}],
        },
    })
    write_json(project_dir / "render-result.json", {
        "editor_backend": "concat", "status": "candidate",
        "project_id": "e08-size-filter", "project_revision": 1,
        "source": str(target_src.resolve()), "project_dir": str(concat_proj.resolve()),
        "fps": 30.0, "video_track": "T1",
    })
    _write_material_usage(workspace, [_usage_item(workspace, target_src, "asset-target", 1000)])
    _install_fake_concat_mcp(monkeypatch, tmp_path, concat_proj / "concat.json")

    # Move target to a new folder/name
    moved_dir = workspace / "relocated"
    moved_dir.mkdir()
    moved_target = moved_dir / "target_moved.mp4"
    target_src.rename(moved_target)

    import media as media_mod

    media_mod._SHA256_CACHE.clear()
    hashed_names = []
    real_hash = media_mod.file_sha256

    def spy_hash(path, **kwargs):
        hashed_names.append(Path(path).name)
        return real_hash(path, **kwargs)

    monkeypatch.setattr(media_mod, "file_sha256", spy_hash)

    res1 = relink_sources.check_sources(project_dir, editor="concat", workspace=workspace)
    assert res1["ok"] is False
    assert len(res1["moved"]) == 1
    assert Path(res1["moved"][0]["to"]).resolve() == moved_target.resolve()
    assert "decoy_diff_size.mp4" not in hashed_names
    assert hashed_names == ["target_moved.mp4"]

    # Second call reuses shot_segments' SHA-256 cache without re-reading the file.
    hashed_names.clear()
    res2 = relink_sources.check_sources(project_dir, editor="concat", workspace=workspace)
    assert res2 == res1
    assert hashed_names == []


def test_relink_keeps_only_three_backups_and_rejects_low_disk_space(tmp_path, monkeypatch):
    workspace, project_dir, concat_proj, media_files = _build_concat_project(tmp_path)
    state_file = concat_proj / "concat.json"
    _install_fake_concat_mcp(monkeypatch, tmp_path, state_file)

    # First check low disk space: 507 no_space and project untouched byte-for-byte.
    before_bytes = state_file.read_bytes()
    dest0 = workspace / "step-0"
    (workspace / "clips").rename(dest0)
    chk0 = relink_sources.check_sources(project_dir, editor="concat", workspace=workspace)
    moves0 = [{"media": m["media"], "from": m["from"], "to": m["to"]} for m in chk0["moved"]]

    from collections import namedtuple
    Usage = namedtuple("Usage", ["total", "used", "free"])
    monkeypatch.setattr(relink_sources.shutil, "disk_usage", lambda _: Usage(1000, 999, 1))
    with pytest.raises(relink_sources.RelinkError) as exc:
        relink_sources.relink(project_dir, editor="concat", workspace=workspace, moves=moves0)
    assert exc.value.status == 507
    assert exc.value.code == "no_space"
    assert exc.value.message == "放备份的地方不够，先没动"
    assert state_file.read_bytes() == before_bytes
    assert list(project_dir.glob("before-relink-*")) == []

    # Restore real disk_usage and perform 5 successful relinks -> only 3 latest backups kept.
    monkeypatch.undo()
    _install_fake_concat_mcp(monkeypatch, tmp_path, state_file)
    cur_dir = dest0
    for step in range(1, 6):
        next_dir = workspace / f"step-{step}"
        cur_dir.rename(next_dir)
        cur_dir = next_dir
        chk = relink_sources.check_sources(project_dir, editor="concat", workspace=workspace)
        assert len(chk["moved"]) == 2
        moves = [{"media": m["media"], "from": m["from"], "to": m["to"]} for m in chk["moved"]]
        relink_sources.relink(project_dir, editor="concat", workspace=workspace, moves=moves)
    backups = sorted(p.name for p in project_dir.glob("before-relink-*") if p.is_dir())
    assert len(backups) == 3


def test_relink_rolls_back_once_and_reports_verify_mismatch(tmp_path, monkeypatch):
    workspace, project_dir, concat_proj, _ = _build_concat_project(tmp_path)
    state_file = concat_proj / "concat.json"
    original_bytes = state_file.read_bytes()
    _install_fake_concat_mcp(monkeypatch, tmp_path, state_file)

    (workspace / "clips").rename(workspace / "clips-moved")
    chk = relink_sources.check_sources(project_dir, editor="concat", workspace=workspace)
    moves = [{"media": m["media"], "from": m["from"], "to": m["to"]} for m in chk["moved"]]

    real_check = relink_sources.check_sources
    check_calls = {"n": 0}

    def flaky_check(*args, **kwargs):
        check_calls["n"] += 1
        if check_calls["n"] >= 2:
            return {"ok": False, "missing": [{"media": "m1", "path": "x", "reason": "forced"}], "moved": [], "ambiguous": []}
        return real_check(*args, **kwargs)

    restore_calls = {"n": 0}
    real_restore = relink_sources._restore_from_backup

    def spy_restore(backup, target_dir):
        restore_calls["n"] += 1
        return real_restore(backup, target_dir)

    monkeypatch.setattr(relink_sources, "check_sources", flaky_check)
    monkeypatch.setattr(relink_sources, "_restore_from_backup", spy_restore)

    with pytest.raises(relink_sources.RelinkError) as exc:
        relink_sources.relink(project_dir, editor="concat", workspace=workspace, moves=moves)
    assert exc.value.status == 409
    assert restore_calls["n"] == 1
    assert state_file.read_bytes() == original_bytes

    # If post-rollback verification disagrees with backup, report 503 and mention backup beside project.
    monkeypatch.setattr(relink_sources, "_verify_matches_backup", lambda backup, target_dir: False)
    check_calls["n"] = 0
    restore_calls["n"] = 0
    with pytest.raises(relink_sources.RelinkError) as exc2:
        relink_sources.relink(project_dir, editor="concat", workspace=workspace, moves=moves)
    assert exc2.value.status == 503
    assert exc2.value.code == "project_unreadable"
    assert "备份" in exc2.value.message
    assert Path(exc2.value.details["backup"]).is_dir()
    assert restore_calls["n"] == 1


# ---------------------------------------------------------------------------
# L17: Concat schema contract, receipt sources, remember_sources, rollback
# ---------------------------------------------------------------------------

def test_concat_contract_rejects_legacy_update_media_path():
    with pytest.raises(BackendError, match="missing field mediaId"):
        check_call("edit_apply", {
            "path": "/tmp/fake-project",
            "command": {
                "op": "batch",
                "commands": [{"op": "updateMediaPath", "media": "m1", "path": "/tmp/new.mp4"}],
            },
        })


def _make_multi_source_edl_project(tmp_path: Path, monkeypatch):
    workspace = tmp_path / "workspace"
    media_dir = workspace / "clips"
    media_dir.mkdir(parents=True)
    clip_a = media_dir / "a.mp4"
    clip_b = media_dir / "b.mp4"
    _make_numbered_clip(clip_a, duration=1.0, freq=440, color="0x224466", fps=30)
    _make_numbered_clip(clip_b, duration=1.0, freq=880, color="0x664422", fps=30)
    edl_path = tmp_path / "edl.json"
    write_json(edl_path, {
        "clips": [
            {"slot": 1, "time_range": "0.000-1.000", "source_start_sec": 0.0, "source_file": str(clip_a)},
            {"slot": 2, "time_range": "1.000-2.000", "source_start_sec": 0.0, "source_file": str(clip_b)},
        ],
    })
    app = tmp_path / "Concat.app"
    binary = app / "Contents/MacOS/concat"
    binary.parent.mkdir(parents=True, exist_ok=True)
    binary.touch(mode=0o755)
    monkeypatch.setenv("CONTENT_OS_CONCAT_APP", str(app))
    out_dir = tmp_path / "multi-out"
    state_holder: dict = {"media": [], "clips": [], "tracks": [{"id": "T1", "index": 0}]}

    class BuildMCP:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def call(self, tool, args, **kwargs):
            check_call(tool, args)
            if tool == "project_create":
                proj = Path(args["location"]) / args["name"]
                proj.mkdir(parents=True, exist_ok=True)
                return {"timeline": {"tracks": state_holder["tracks"], "clips": [], "duration": 0.0}, "media": []}
            if tool == "media_import":
                mid = f"m{len(state_holder['media']) + 1}"
                state_holder["media"].append({"id": mid, "path": args["file"], "duration": 1.0})
                return {"createdId": mid, "media": list(state_holder["media"])}
            if tool == "clip_add":
                cid = f"c{len(state_holder['clips']) + 1}"
                state_holder["clips"].append({
                    "id": cid, "kind": "video", "track": args["trackId"], "media": args["mediaId"],
                    "start": args["start"], "end": args["start"] + 1.0, "duration": 1.0, "sourceStart": 0.0, "speed": 1,
                })
                return {"createdId": cid}
            if tool == "project_save":
                state = {
                    "project": {"width": 320, "height": 240, "fps": 30},
                    "media": list(state_holder["media"]),
                    "timeline": {
                        "duration": 2.0,
                        "tracks": list(state_holder["tracks"]),
                        "clips": list(state_holder["clips"]),
                    },
                }
                write_json(Path(args["path"]) / "concat.json", state)
                return {"ok": True}
            if tool == "timeline_read":
                return json.loads((Path(args["path"]) / "concat.json").read_text(encoding="utf-8"))
            if tool in {"project_open", "project_close", "clip_trim", "clips_move"}:
                return {"ok": True}
            raise AssertionError(f"unexpected tool {tool}")

    monkeypatch.setattr(concat_adapter, "ConcatMCP", BuildMCP)
    receipt = concat_adapter.Backend().generate_from_edl(
        edl_path=edl_path, output_dir=out_dir, media_root=workspace,
        project_id="l17-multi", project_revision=1,
    )
    assert receipt["status"] == "candidate"
    assert len(receipt["sources"]) == 2
    assert {s["mediaId"] for s in receipt["sources"]} == {"m1", "m2"}
    assert all(s["sha256"] and s["size"] > 0 for s in receipt["sources"])
    _write_material_usage(workspace, [
        _usage_item(workspace, clip_a, "asset-a", 1000),
        _usage_item(workspace, clip_b, "asset-b", 1000),
    ])
    return workspace, out_dir, out_dir / "concat-project", clip_a, clip_b


def test_concat_multi_source_relink_updates_receipt_and_handles_updated_usage(tmp_path, monkeypatch):
    workspace, out_dir, concat_proj, clip_a, clip_b = _make_multi_source_edl_project(tmp_path, monkeypatch)
    _install_fake_concat_mcp(monkeypatch, tmp_path, concat_proj / "concat.json")

    # Round 1: rename & move both clips AND rewrite material-usage.json with the new names only.
    old_paths = [str(clip_a.resolve()), str(clip_b.resolve())]
    dir1 = workspace / "renamed-round-1"
    dir1.mkdir()
    a1 = dir1 / "take-alpha.mp4"
    b1 = dir1 / "take-beta.mp4"
    clip_a.rename(a1)
    clip_b.rename(b1)
    _write_material_usage(workspace, [
        _usage_item(workspace, a1, "asset-a", 1000),
        _usage_item(workspace, b1, "asset-b", 1000),
    ])

    chk1 = relink_sources.check_sources(out_dir, editor="concat", workspace=workspace)
    assert chk1["ok"] is False and chk1["missing"] == [] and chk1["ambiguous"] == []
    assert len(chk1["moved"]) == 2
    rel1 = relink_sources.relink(out_dir, editor="concat", workspace=workspace)
    assert len(rel1["relinked"]) == 2

    state1_text = (concat_proj / "concat.json").read_text(encoding="utf-8")
    rec1_text = (out_dir / "render-result.json").read_text(encoding="utf-8")
    for old_p in old_paths:
        assert old_p not in state1_text
        assert old_p not in rec1_text
    for new_p in (str(a1.resolve()), str(b1.resolve())):
        assert new_p in state1_text
        assert new_p in rec1_text

    # Round 2: move & rename again, rewrite material-usage.json again, relink still succeeds.
    dir2 = workspace / "renamed-round-2"
    dir2.mkdir()
    a2 = dir2 / "final-a.mp4"
    b2 = dir2 / "final-b.mp4"
    a1.rename(a2)
    b1.rename(b2)
    _write_material_usage(workspace, [
        _usage_item(workspace, a2, "asset-a", 1000),
        _usage_item(workspace, b2, "asset-b", 1000),
    ])

    chk2 = relink_sources.check_sources(out_dir, editor="concat", workspace=workspace)
    assert chk2["ok"] is False and chk2["missing"] == [] and len(chk2["moved"]) == 2
    rel2 = relink_sources.relink(out_dir, editor="concat", workspace=workspace)
    assert len(rel2["relinked"]) == 2

    state2_text = (concat_proj / "concat.json").read_text(encoding="utf-8")
    rec2_text = (out_dir / "render-result.json").read_text(encoding="utf-8")
    for prev_p in (str(a1.resolve()), str(b1.resolve())):
        assert prev_p not in state2_text
        assert prev_p not in rec2_text
    for cur_p in (str(a2.resolve()), str(b2.resolve())):
        assert cur_p in state2_text
        assert cur_p in rec2_text


def test_concat_single_source_relink_updates_manifest_and_read_back(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    raw_dir = workspace / "raw"
    raw_dir.mkdir(parents=True)
    source = raw_dir / "solo.mp4"
    _make_numbered_clip(source, duration=1.0, freq=520, color="0x335577", fps=30)
    suggestions = tmp_path / "suggestions.json"
    write_json(suggestions, {"suggestions": []})
    app = tmp_path / "Concat.app"
    binary = app / "Contents/MacOS/concat"
    binary.parent.mkdir(parents=True, exist_ok=True)
    binary.touch(mode=0o755)
    monkeypatch.setenv("CONTENT_OS_CONCAT_APP", str(app))
    out_dir = tmp_path / "solo-out"
    concat_proj = out_dir / "concat-project"

    class RenderMCP:
        def __init__(self, *args, **kwargs):
            self._media = []
            self._clips = []
            self._out = None

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def call(self, tool, args, **kwargs):
            check_call(tool, args)
            if tool == "project_create":
                (Path(args["location"]) / args["name"]).mkdir(parents=True, exist_ok=True)
                return {"timeline": {"tracks": [{"id": "T1", "index": 0}], "clips": [], "duration": 0.0}, "media": []}
            if tool == "media_import":
                self._media = [{"id": "m1", "path": args["file"], "duration": 1.0}]
                return {"createdId": "m1", "media": list(self._media)}
            if tool == "clip_add":
                self._clips = [{
                    "id": "c1", "kind": "video", "track": args["trackId"], "media": "m1",
                    "start": 0.0, "end": 1.0, "duration": 1.0, "sourceStart": 0.0, "speed": 1,
                }]
                return {"project": {"width": 320, "height": 240, "fps": 30}, "media": list(self._media),
                        "timeline": {"duration": 1.0, "tracks": [{"id": "T1", "index": 0}], "clips": list(self._clips)}}
            if tool == "project_save":
                write_json(Path(args["path"]) / "concat.json", {
                    "project": {"width": 320, "height": 240, "fps": 30},
                    "media": list(self._media),
                    "timeline": {"duration": 1.0, "tracks": [{"id": "T1", "index": 0}], "clips": list(self._clips)},
                })
                return {"ok": True}
            if tool == "timeline_read":
                return json.loads((Path(args["path"]) / "concat.json").read_text(encoding="utf-8"))
            if tool == "export_start":
                self._out = Path(args["output"])
                return {"job": "j1"}
            if tool == "export_wait":
                self._out.write_bytes(b"mp4-stub")
                return {"state": "done", "frame": 30}
            if tool in {"project_open", "project_close"}:
                return {"ok": True}
            raise AssertionError(f"unexpected tool {tool}")

    monkeypatch.setattr(concat_adapter, "ConcatMCP", RenderMCP)
    receipt = concat_adapter.Backend().render(
        source=source, suggestions_path=suggestions, output_dir=out_dir,
        project_id="l17-solo", project_revision=1,
    )
    assert receipt["sources"] == [{
        "mediaId": "m1",
        "path": str(source.resolve()),
        "sha256": sha256_file(source),
        "size": source.stat().st_size,
    }]

    moved_dir = workspace / "moved-solo"
    moved_dir.mkdir()
    moved = moved_dir / "solo-renamed.mp4"
    old_path = str(source.resolve())
    source.rename(moved)
    _write_material_usage(workspace, [_usage_item(workspace, moved, "asset-solo", 1000)])

    _install_fake_concat_mcp(monkeypatch, tmp_path, concat_proj / "concat.json")
    rel = relink_sources.relink(out_dir, editor="concat", workspace=workspace)
    assert len(rel["relinked"]) == 1

    new_path = str(moved.resolve())
    for p in (concat_proj / "concat.json", out_dir / "render-result.json", out_dir / "candidate.mp4.manifest.json"):
        text = p.read_text(encoding="utf-8")
        assert old_path not in text
        assert new_path in text

    rb = concat_adapter.Backend().read_back(project_dir=out_dir)
    assert rb["render_kwargs"]["source"].resolve() == moved.resolve()
    assert len(rb["time_map"]) == 1


def test_remember_sources_backfills_old_project_and_skips_when_present_or_missing(tmp_path, monkeypatch):
    workspace, out_dir, concat_proj, media_files = _build_concat_project(tmp_path)
    state_file = concat_proj / "concat.json"
    receipt_file = out_dir / "render-result.json"

    # Strip sha256 from concat.json and keep render-result.json without `sources` (legacy project).
    state = json.loads(state_file.read_text(encoding="utf-8"))
    for row in state["media"]:
        row.pop("sha256", None)
    write_json(state_file, state)
    receipt = json.loads(receipt_file.read_text(encoding="utf-8"))
    assert "sources" not in receipt

    _install_fake_concat_mcp(monkeypatch, tmp_path, state_file)

    # check_sources must stay strictly read-only.
    assert relink_sources.check_sources(out_dir, editor="concat", workspace=workspace)["ok"] is True
    assert "sources" not in json.loads(receipt_file.read_text(encoding="utf-8"))

    # Backfill fingerprints via remember_sources.
    res = relink_sources.remember_sources(out_dir, editor="concat", workspace=workspace)
    assert res["updated"] is True and res["reason"] == "recorded" and res["count"] == 2
    updated_receipt = json.loads(receipt_file.read_text(encoding="utf-8"))
    assert len(updated_receipt["sources"]) == 2

    # Fast path: when sources already exist, do not open ConcatMCP and return quickly.
    def fail_mcp(*args, **kwargs):
        raise AssertionError("ConcatMCP must not be called when sources already exist")

    monkeypatch.setattr(concat_adapter, "ConcatMCP", fail_mcp)
    t0 = time.perf_counter()
    res_fast = relink_sources.remember_sources(out_dir, editor="concat", workspace=workspace)
    elapsed_ms = (time.perf_counter() - t0) * 1000
    assert res_fast == {"updated": False, "reason": "already_present", "count": 2}
    assert elapsed_ms < 50.0

    # After backfilling, rename files + update material-usage.json -> relink still succeeds!
    _install_fake_concat_mcp(monkeypatch, tmp_path, state_file)
    dest = workspace / "after-remember"
    dest.mkdir()
    new_items = []
    for mid, path in media_files:
        new_p = dest / f"new-{path.name}"
        path.rename(new_p)
        new_items.append(_usage_item(workspace, new_p, f"asset-{mid}", 1500))
    _write_material_usage(workspace, new_items)

    chk = relink_sources.check_sources(out_dir, editor="concat", workspace=workspace)
    assert chk["ok"] is False and len(chk["moved"]) == 2 and chk["missing"] == []
    relink_sources.relink(out_dir, editor="concat", workspace=workspace)
    assert relink_sources.check_sources(out_dir, editor="concat", workspace=workspace)["ok"] is True

    # Missing file on a legacy project without sources -> do NOT write sources.
    sub = tmp_path / "missing-case"
    ws2, out2, cp2, mf2 = _build_concat_project(sub)
    st2 = json.loads((cp2 / "concat.json").read_text(encoding="utf-8"))
    for row in st2["media"]:
        row.pop("sha256", None)
    write_json(cp2 / "concat.json", st2)
    _write_material_usage(ws2, [])
    mf2[0][1].unlink()
    _install_fake_concat_mcp(monkeypatch, sub, cp2 / "concat.json")
    rec2_before = (out2 / "render-result.json").read_bytes()
    res_miss = relink_sources.remember_sources(out2, editor="concat", workspace=ws2)
    assert res_miss["updated"] is False and res_miss["reason"] == "missing_media"
    assert (out2 / "render-result.json").read_bytes() == rec2_before
    chk_miss = relink_sources.check_sources(out2, editor="concat", workspace=ws2)
    assert chk_miss["ok"] is False and any(m["reason"] == "missing_without_fingerprint" for m in chk_miss["missing"])


def test_concat_relink_save_failure_leaves_project_receipt_and_manifest_unchanged(tmp_path, monkeypatch):
    workspace, out_dir, concat_proj, media_files = _build_concat_project(tmp_path)
    state_file = concat_proj / "concat.json"
    receipt_file = out_dir / "render-result.json"
    manifest_file = out_dir / "candidate.mp4.manifest.json"
    write_json(manifest_file, {
        "contract": "video_pipeline_manifest.v1",
        "inputs": [{"path": str(media_files[0][1].resolve()), "sha256": sha256_file(media_files[0][1]), "role": "original_video"}],
    })
    receipt = json.loads(receipt_file.read_text(encoding="utf-8"))
    receipt["manifest"] = str(manifest_file)
    receipt["sources"] = [
        {"mediaId": mid, "path": str(p.resolve()), "sha256": sha256_file(p), "size": p.stat().st_size}
        for mid, p in media_files
    ]
    write_json(receipt_file, receipt)

    before_state = state_file.read_bytes()
    before_receipt = receipt_file.read_bytes()
    before_manifest = manifest_file.read_bytes()

    (workspace / "clips").rename(workspace / "clips-moved")
    _install_fake_concat_mcp(monkeypatch, tmp_path, state_file, fail_on_save=True)
    with pytest.raises(relink_sources.RelinkError):
        relink_sources.relink(out_dir, editor="concat", workspace=workspace)

    assert state_file.read_bytes() == before_state
    assert receipt_file.read_bytes() == before_receipt
    assert manifest_file.read_bytes() == before_manifest


def test_concat_same_name_different_content_refused_without_mutating_receipt(tmp_path, monkeypatch):
    workspace, out_dir, concat_proj, media_files = _build_concat_project(tmp_path)
    state_file = concat_proj / "concat.json"
    receipt_file = out_dir / "render-result.json"
    receipt = json.loads(receipt_file.read_text(encoding="utf-8"))
    receipt["sources"] = [
        {"mediaId": mid, "path": str(p.resolve()), "sha256": sha256_file(p), "size": p.stat().st_size}
        for mid, p in media_files
    ]
    write_json(receipt_file, receipt)

    before_state = state_file.read_bytes()
    before_receipt = receipt_file.read_bytes()
    target = media_files[0][1]
    original_size = target.stat().st_size
    target.unlink()
    target.write_bytes(b"Z" * original_size)

    _install_fake_concat_mcp(monkeypatch, tmp_path, state_file)
    chk = relink_sources.check_sources(out_dir, editor="concat", workspace=workspace, deep=True)
    assert chk["ok"] is False and chk["moved"] == []
    assert chk["missing"][0]["reason"] == "hash_mismatch"

    with pytest.raises(relink_sources.RelinkError) as exc:
        relink_sources.relink(
            out_dir, editor="concat", workspace=workspace,
            moves=[{"media": media_files[0][0], "from": str(target), "to": str(target)}],
        )
    assert exc.value.status == 409 and exc.value.code == "missing_media"
    assert state_file.read_bytes() == before_state
    assert receipt_file.read_bytes() == before_receipt

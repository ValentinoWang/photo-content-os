"""Tests for PG_R329 C3: storyboard-ordered roughcut arrangement without music."""
from __future__ import annotations

import copy
from dataclasses import replace as dc_replace
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from scripts.atomic_write import write_json_atomic
from scripts.edit_backends import handoff_pack
from scripts.intake import asset_library_index
from scripts.media import file_sha256
from studio.desk.sessions import issue_session
from studio.project_store import ProjectStore
from studio.roughcut import board_arrange
from studio.roughcut.application import RoughcutService
from studio.roughcut.desk_steps import desk_steps
from studio.roughcut.drafts import (
    DraftError,
    _readback_video_with_duration,
    compile_board_edl,
    generate_draft,
    generate_preview,
    readback_video,
)
from studio.roughcut.store import RoughcutError
from studio.routes import RequestContext
from studio.script_tables import storyboard
from studio.server import StudioApplication


def _run(args: list[str | Path]) -> bytes:
    proc = subprocess.run([str(x) for x in args], capture_output=True, timeout=120)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")[-2000:]
    return proc.stdout


def _make_video(path: Path, *, duration_sec: float = 6.0, color: str = "blue", freq_hz: int = 440) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    _run([
        "ffmpeg", "-nostdin", "-v", "error", "-y",
        "-f", "lavfi", "-i", f"color=c={color}:s=160x90:r=30:d={duration_sec:.3f}",
        "-f", "lavfi", "-i", f"sine=frequency={freq_hz}:sample_rate=48000:duration={duration_sec:.3f}",
        "-shortest", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-ar", "48000", "-ac", "2",
        path,
    ])
    return path


def _seed_index(
    index_path: Path,
    entries: list[dict],
) -> dict:
    idx = asset_library_index.load_index(index_path) if index_path.exists() else asset_library_index.empty_index()
    for entry in entries:
        media_path = Path(entry["path"])
        sha = file_sha256(media_path)
        size = media_path.stat().st_size
        rel = entry["rel"]
        idx, _ = asset_library_index.upsert_asset(
            idx,
            {
                "asset_id": entry["asset_id"],
                "title": entry.get("title", entry["asset_id"]),
                "category": "travel",
                "card_path": f"assets/{entry['asset_id']}.asset.md",
                "source_project": entry.get("source_project", "trip"),
                "source": entry.get("source_project", "trip"),
                "source_relative_path": rel,
                "source_sha256": sha,
                "sha256": sha,
                "source_size": size,
                "public_status": "internal",
                "tags": [],
                "uses": [],
                "cuts": [],
                "icloud_copy": None,
                "notes": "",
            },
        )
        # Attach explicit durationMs and location on version 1 for exact version checks.
        for item in idx["assets"]:
            if item["asset_id"] == entry["asset_id"]:
                if "duration_ms" in entry:
                    item["durationMs"] = entry["duration_ms"]
                    item["versions"][-1]["durationMs"] = entry["duration_ms"]
                item["versions"][-1]["locations"] = [
                    {"locationId": "local", "path": rel, "kind": "original"}
                ]
    asset_library_index.save_index(index_path, idx)
    return idx


def _make_app(tmp_path: Path, monkeypatch) -> tuple[StudioApplication, Path, dict, Path]:
    media_root = tmp_path / "media"
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    workspace = media_root / "projects/trip/work"
    workspace.mkdir(parents=True)
    write_json_atomic(workspace.parent / "project-manifest.json", {"title": "旅行片"})
    write_json_atomic(workspace / "project-manifest.json", {"title": "第一集"})
    store = ProjectStore(tmp_path / "state")
    project = store.create_project(title="第一集", local_workspace=str(workspace))
    app = StudioApplication(store)
    app.doctor_checks = [
        {"id": "kdenlive", "status": "ready"},
        {"id": "concat", "status": "missing"},
        {"id": "jianying", "status": "ready"},
        {"id": "edit_tool_openchatcut", "status": "missing"},
    ]
    app.doctor_checked_at = "2026-12-29T00:00:00Z"
    app.chatcut_mcp = type("StubChatcut", (), {"state": {"available": False, "visible": False}})()
    app._video_editor_choice = lambda _pid: {"editor": "otio_kdenlive", "method": "external", "revision": 1}
    index_path = Path(app.store.state_dir) / "asset-library" / asset_library_index.INDEX_NAME
    app.asset_index_path = index_path
    return app, workspace, project, index_path


def _wait_job(service: RoughcutService, job_id: str, timeout: float = 30.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        pub = service.job(job_id)
        if pub["status"] in ("done", "failed", "stopped"):
            return pub
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} did not finish within {timeout}s")


def _call_desk(app: StudioApplication, op: str, value: dict):
    desk = getattr(app, "_test_desk_session", None)
    if desk is None:
        desk = issue_session(app.store.state_dir, "http://127.0.0.1:8765")
        app._test_desk_session = desk
        app._test_desk_cookie = desk.exchange(desk.link.split("#")[1]).split(";")[0]
        app.desk_hooks = dc_replace(app.desk_hooks, approval_session=lambda _ctx: desk)
    ctx = RequestContext(
        app=app,
        headers={"Host": desk.host, "Cookie": app._test_desk_cookie, "Origin": desk.origin},
        method="POST",
        path=f"/api/desk/run/{op}",
        params={"op": op},
        query="",
    )
    return app.registry.dispatch(ctx, op, value)


def _fake_board_preview(**kwargs) -> dict:
    workspace = Path(kwargs["workspace"]).resolve()
    plan = kwargs["plan"]
    board_inputs = kwargs["board_inputs"]
    sources = kwargs["sources_by_media"]
    project_id = kwargs["project_id"]
    project_revision = kwargs["project_revision"]
    plan_revision = kwargs["plan_revision"]
    edl = compile_board_edl(
        plan=plan,
        board_inputs=board_inputs,
        sources_by_media=sources,
        project_id=project_id,
        project_revision=project_revision,
    )
    directory = workspace / "draft-project/roughcut" / str(plan_revision) / ("a" * 32)
    directory.mkdir(parents=True, exist_ok=True)
    edl_path = directory / "06_edit_decision_list.json"
    edl_path.write_text(json.dumps(edl, ensure_ascii=False), encoding="utf-8")
    preview = directory / "preview.mp4"
    preview.write_bytes(b"fake-preview-mp4")
    aid = "draft-" + hashlib.sha256(f"{plan_revision}:preview".encode()).hexdigest()[:32]
    return {
        "result": {
            "project_revision": project_revision,
            "edl_digest": hashlib.sha256(edl_path.read_bytes()).hexdigest(),
            "checks": [{"id": "duration", "status": "passed"}],
            "artifact_ids": [aid],
        },
        "artifacts": [{
            "id": aid,
            "kind": "preview",
            "content_type": "video/mp4",
            "revision": plan_revision,
            "shot_id": None,
            "url": f"/api/review/pieces/{project_id}/roughcut/media/{aid}",
        }],
        "artifact_index": {
            aid: {
                "relative_path": preview.relative_to(workspace).as_posix(),
                "allowed_root": directory.relative_to(workspace).as_posix(),
                "content_type": "video/mp4",
            }
        },
        "directory": str(directory),
        "receipt_path": str(directory / "receipt.json"),
        "duration_sec": plan["metrics"]["duration_sec"],
    }


def test_board_order_and_exact_spans_without_music(tmp_path, monkeypatch):
    """Shots 1, 2, 10 arrange in numeric order with exact ms spans, reusing one source, no music or local pick."""
    app, workspace, project, index_path = _make_app(tmp_path, monkeypatch)
    pid = project["id"]
    # Create clips with mtimes reversed relative to storyboard shot order (10 oldest, 1 newest).
    clip_late = workspace / "raw/clip_late.mp4"
    clip_early = workspace / "raw/clip_early.mp4"
    clip_late.parent.mkdir(parents=True, exist_ok=True)
    clip_late.write_bytes(b"synth-video-late")
    clip_early.write_bytes(b"synth-video-early")
    _seed_index(index_path, [
        {"asset_id": "asset_a", "path": clip_late, "rel": "raw/clip_late.mp4", "title": "海边全景", "duration_ms": 10000},
        {"asset_id": "asset_b", "path": clip_early, "rel": "raw/clip_early.mp4", "title": "步道特写", "duration_ms": 10000},
    ])

    # Deliberately out of order in read_shots return (10, 1, 2), and script seconds != selected spans.
    fake_board = {
        "version": 4,
        "followsScript": 1,
        "seconds": 99.0,
        "missing": [],
        "due": [],
        "shots": [
            {
                "no": 10,
                "id": "S10",
                "planItemRef": "ref-10",
                "footageBindingId": "bind-10",
                "seconds": 8.0,
                "title": "结尾回头",
                "asset": {"assetId": "asset_a", "version": 1, "label": "海边全景", "startMs": 4200, "endMs": 5500, "by": "desk"},
            },
            {
                "no": 1,
                "id": "S01",
                "planItemRef": "ref-1",
                "footageBindingId": "bind-1",
                "seconds": 5.0,
                "title": "开场起跑",
                "asset": {"assetId": "asset_a", "version": 1, "label": "海边全景", "startMs": 1250, "endMs": 3750, "by": "desk"},
            },
            {
                "no": 2,
                "id": "S02",
                "planItemRef": "ref-2",
                "footageBindingId": "bind-2",
                "seconds": 9.0,
                "title": "中景切入",
                "asset": {"assetId": "asset_b", "version": 1, "label": "步道特写", "startMs": 600, "endMs": 1700, "by": "desk"},
            },
        ],
    }
    monkeypatch.setattr(storyboard, "read_shots", lambda *_a, **_kw: copy.deepcopy(fake_board))

    service = RoughcutService(app, start_jobs=True)
    service.preview_renderer = _fake_board_preview
    app.roughcut = service
    try:
        # First open defaults to board mode without shots.json confirmation or music.
        initial = service.state(pid)
        assert initial["mode"] == "board"
        assert initial["status"] == "board_preview"
        assert initial["plan"]["schema_version"] == "roughcut_board_plan_v1"
        assert initial["plan"]["songs"] == []

        # Order MUST be numeric 1, 2, 10 (not 1, 10, 2 and not raw order).
        clips = initial["plan"]["clips"]
        assert [c["shot_no"] for c in clips] == [1, 2, 10]
        assert clips[0]["timeline_start_ms"] == 0 and clips[0]["timeline_end_ms"] == 2500
        assert clips[0]["source_start_ms"] == 1250 and clips[0]["source_end_ms"] == 3750
        assert clips[1]["timeline_start_ms"] == 2500 and clips[1]["timeline_end_ms"] == 3600
        assert clips[1]["source_start_ms"] == 600 and clips[1]["source_end_ms"] == 1700
        assert clips[2]["timeline_start_ms"] == 3600 and clips[2]["timeline_end_ms"] == 4900
        assert clips[2]["source_start_ms"] == 4200 and clips[2]["source_end_ms"] == 5500
        # Same source reused in shot 1 and shot 10 with distinct spans.
        assert clips[0]["asset_id"] == clips[2]["asset_id"] == "asset_a"
        assert initial["plan"]["metrics"]["total_duration_ms"] == 4900
        assert initial["plan"]["metrics"]["duration_sec"] == 4.9

        # cut.show skips local shots.json and music, never falls into need_shots/need_music.
        code, show_resp = _call_desk(app, "cut.show", {"projectId": pid})
        assert code == 200 and show_resp["ok"] is True
        assert show_resp["data"]["mode"] == "board"
        assert show_resp["data"]["stage"] == "ready"
        assert show_resp["data"]["track"] is None
        assert [c["shot_no"] for c in show_resp["data"]["board"]["clips"]] == [1, 2, 10]

        # Run arrange_board via cut.draft and verify published state + desk_steps.
        code, cmd_resp = _call_desk(app, "cut.draft", {
            "projectId": pid,
            "expectedRevision": initial["revision"],
            "projectRevision": initial["project_revision"],
            "selectionDigest": initial["source_summary"]["selection_digest"],
            "command": {"type": "arrange_board"},
        })
        assert code == 202 and cmd_resp["ok"] is True
        pub = _wait_job(service, cmd_resp["data"]["jobId"])
        assert pub["status"] == "done"

        ready = service.state(pid)
        assert ready["status"] == "ready"
        assert ready["plan_revision"] == ready["revision"]
        assert ready["playback"]["status"] == "ready"
        assert ready["display"]["draft_allowed"] is True

        steps = {s["id"]: s for s in desk_steps(app, project)["steps"]}
        assert steps["cut"]["note"] == "按分镜排好了"
        assert steps["cut"]["note"] != "还没选歌"
        assert steps["cut"]["state"] == "done"
    finally:
        service.close()


def test_missing_material_keeps_slot_and_reason(tmp_path, monkeypatch):
    """Exact example: 1250-3750, missing 2000ms, 600-1700 -> shot 3 starts at 4500ms, total 5600ms; plus conflict & G7 reasons."""
    app, workspace, project, index_path = _make_app(tmp_path, monkeypatch)
    pid = project["id"]
    clip_a = workspace / "raw/a.mp4"
    clip_a.parent.mkdir(parents=True, exist_ok=True)
    clip_a.write_bytes(b"synth-a")
    _seed_index(index_path, [
        {"asset_id": "asset_a", "path": clip_a, "rel": "raw/a.mp4", "title": "主素材", "duration_ms": 8000},
    ])

    # Exact canonical example from plan.md & C3.md.
    example_board = {
        "version": 2,
        "followsScript": 1,
        "seconds": 6.0,
        "missing": [2],
        "due": [],
        "shots": [
            {
                "no": 1,
                "id": "S1",
                "planItemRef": "ref-1",
                "footageBindingId": "bind-1",
                "seconds": 4.0,
                "title": "第一镜",
                "asset": {"assetId": "asset_a", "version": 1, "label": "主素材", "startMs": 1250, "endMs": 3750, "by": "desk"},
            },
            {
                "no": 2,
                "id": "S2",
                "planItemRef": "ref-2",
                "footageBindingId": "bind-2",
                "footageInvalidReason": "withdrawn",
                "seconds": 2.0,
                "title": "第二镜",
                "asset": None,
                "note": "这段素材已撤回",
            },
            {
                "no": 3,
                "id": "S3",
                "planItemRef": "ref-3",
                "footageBindingId": "bind-3",
                "seconds": 5.0,
                "title": "第三镜",
                "asset": {"assetId": "asset_a", "version": 1, "label": "主素材", "startMs": 600, "endMs": 1700, "by": "desk"},
            },
        ],
    }
    monkeypatch.setattr(storyboard, "read_shots", lambda *_a, **_kw: copy.deepcopy(example_board))

    ctx = board_arrange.build_board_context(app, pid, project=project, workspace=workspace)
    plan = ctx["plan"]
    assert [c["shot_no"] for c in plan["clips"]] == [1, 3]
    assert plan["clips"][0]["timeline_start_ms"] == 0
    assert plan["clips"][0]["timeline_end_ms"] == 2500
    assert plan["clips"][1]["timeline_start_ms"] == 4500
    assert plan["clips"][1]["timeline_end_ms"] == 5600
    assert plan["metrics"]["total_duration_ms"] == 5600
    assert plan["metrics"]["duration_sec"] == 5.6
    assert len(plan["gaps"]) == 1
    gap = plan["gaps"][0]
    assert gap["shot_no"] == 2
    assert gap["timeline_start_ms"] == 2500
    assert gap["timeline_end_ms"] == 4500
    assert gap["duration_ms"] == 2000
    assert gap["reason_code"] == "withdrawn"
    assert gap["reason"] == "这段素材已撤回"

    edl = compile_board_edl(
        plan=plan,
        board_inputs=ctx["board_inputs"],
        sources_by_media=ctx["sources_by_media"],
        project_id=pid,
        project_revision=project["revision"],
    )
    assert edl["provenance"]["planner"] == "board_arrange"
    assert "music" not in edl or edl["music"] == []
    assert [c["slot"] for c in edl["clips"]] == [1, 3]
    assert edl["clips"][0]["time_range"] == "0.000-2.500"
    assert edl["clips"][0]["source_start_sec"] == 1.25
    assert edl["clips"][1]["time_range"] == "4.500-5.600"
    assert edl["clips"][1]["source_start_sec"] == 0.6
    assert len(edl["missing_materials"]) == 1
    assert edl["missing_materials"][0]["slot"] == 2
    assert edl["missing_materials"][0]["time_range"] == "2.500-4.500"
    assert edl["missing_materials"][0]["duration_ms"] == 2000
    assert edl["missing_materials"][0]["reason"] == "这段素材已撤回"

    # Also check unresolved conflict, out_of_range, superseded, and missing-with-selected-span.
    mixed_board = {
        "version": 3,
        "followsScript": 1,
        "seconds": 10.0,
        "missing": [2, 3, 4],
        "due": [],
        "shots": [
            {
                "no": 1, "id": "S1", "planItemRef": "r1", "footageBindingId": "b1", "seconds": 3.0, "title": "冲突镜",
                "conflict": {"web": {"title": "甲"}, "desk": {"title": "乙"}},
                "asset": {"assetId": "asset_a", "version": 1, "label": "主素材", "startMs": 1000, "endMs": 2800, "by": "desk"},
            },
            {
                "no": 2, "id": "S2", "planItemRef": "r2", "footageBindingId": "b2", "seconds": 1.5, "title": "超长镜",
                "asset": {"assetId": "asset_a", "version": 1, "label": "主素材", "startMs": 5000, "endMs": 9500, "by": "desk"},
            },
            {
                "no": 3, "id": "S3", "planItemRef": "r3", "footageBindingId": "b3", "seconds": 3.0, "title": "缺原片保留选段时长",
                "assetMissing": True,
                "ownFootage": {"fingerprint": "a" * 64, "startMs": 500, "endMs": 1900, "title": "丢失片"},
                "note": "这台电脑上没找到原片",
            },
            {
                "no": 4, "id": "S4", "planItemRef": "r4", "footageBindingId": "b4", "seconds": 2.0, "title": "正常镜",
                "asset": {"assetId": "asset_a", "version": 1, "label": "主素材", "startMs": 0, "endMs": 1000, "by": "desk"},
            },
        ],
    }
    monkeypatch.setattr(storyboard, "read_shots", lambda *_a, **_kw: copy.deepcopy(mixed_board))
    mixed_ctx = board_arrange.build_board_context(app, pid, project=project, workspace=workspace)
    mixed_plan = mixed_ctx["plan"]
    assert [g["shot_no"] for g in mixed_plan["gaps"]] == [1, 2, 3]
    assert [(g["reason_code"], g["duration_ms"]) for g in mixed_plan["gaps"]] == [
        ("conflict", 1800),
        ("out_of_range", 1500),
        ("missing", 1400),
    ]
    assert [c["shot_no"] for c in mixed_plan["clips"]] == [4]
    assert mixed_plan["clips"][0]["timeline_start_ms"] == 1800 + 1500 + 1400
    assert mixed_plan["metrics"]["total_duration_ms"] == 5700


def test_preview_and_draft_preserve_leading_middle_trailing_gaps(tmp_path, monkeypatch):
    """Real ffmpeg preview, handoff_pack guide, and Kdenlive readback preserve leading, middle, and trailing gaps."""
    app, workspace, project, index_path = _make_app(tmp_path, monkeypatch)
    pid = project["id"]
    media_root = tmp_path / "media"
    vid1 = _make_video(workspace / "raw/v1.mp4", duration_sec=5.0, color="red", freq_hz=440)
    vid2 = _make_video(workspace / "raw/v2.mp4", duration_sec=5.0, color="green", freq_hz=660)
    _seed_index(index_path, [
        {"asset_id": "v1", "path": vid1, "rel": "raw/v1.mp4", "title": "红镜", "duration_ms": 5000},
        {"asset_id": "v2", "path": vid2, "rel": "raw/v2.mp4", "title": "绿镜", "duration_ms": 5000},
    ])

    # Shot 1: leading gap 1.0s (0..1000ms)
    # Shot 2: real v1 1000..2500ms -> timeline 1000..2500ms (1.5s)
    # Shot 3: middle gap 1.2s -> timeline 2500..3700ms
    # Shot 4: real v2 500..1500ms -> timeline 3700..4700ms (1.0s)
    # Shot 5: trailing gap 1.3s -> timeline 4700..6000ms
    # Total duration: 6000ms (6.0s)
    board_with_all_gaps = {
        "version": 1,
        "followsScript": 1,
        "seconds": 6.0,
        "missing": [1, 3, 5],
        "due": [],
        "shots": [
            {"no": 1, "id": "S1", "planItemRef": "r1", "footageBindingId": "b1", "footageInvalidReason": "withdrawn", "seconds": 1.0, "title": "首缺", "asset": None, "note": "这段素材已撤回"},
            {"no": 2, "id": "S2", "planItemRef": "r2", "footageBindingId": "b2", "seconds": 2.0, "title": "实镜一", "asset": {"assetId": "v1", "version": 1, "label": "红镜", "startMs": 1000, "endMs": 2500, "by": "desk"}},
            {"no": 3, "id": "S3", "planItemRef": "r3", "footageBindingId": "b3", "footageInvalidReason": "superseded", "seconds": 1.2, "title": "中缺", "asset": None, "note": "这段素材已换新版"},
            {"no": 4, "id": "S4", "planItemRef": "r4", "footageBindingId": "b4", "seconds": 2.0, "title": "实镜二", "asset": {"assetId": "v2", "version": 1, "label": "绿镜", "startMs": 500, "endMs": 1500, "by": "desk"}},
            {"no": 5, "id": "S5", "planItemRef": "r5", "footageBindingId": "b5", "footageInvalidReason": "out_of_range", "seconds": 1.3, "title": "尾缺", "asset": None, "note": "这段超出了片长"},
        ],
    }
    monkeypatch.setattr(storyboard, "read_shots", lambda *_a, **_kw: copy.deepcopy(board_with_all_gaps))
    ctx = board_arrange.build_board_context(app, pid, project=project, workspace=workspace)
    plan = ctx["plan"]
    assert plan["metrics"]["total_duration_ms"] == 6000

    # 1. Real preview with black silent gap proxies
    prev = generate_preview(
        workspace=workspace,
        plan=plan,
        board_inputs=ctx["board_inputs"],
        sources_by_media=ctx["sources_by_media"],
        project_id=pid,
        project_revision=project["revision"],
        plan_revision=2,
        media_root=media_root,
        width=160,
        height=90,
    )
    prev_dir = Path(prev["directory"])
    probe = json.loads(_run(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", prev_dir / "preview.mp4"]))
    assert abs(float(probe["format"]["duration"]) - 6.0) <= 1 / 30 + 0.02
    assert {s["codec_type"] for s in probe["streams"]} >= {"video", "audio"}
    # Canonical EDL and shot_bindings contain ONLY real clips (no gap proxies).
    canonical_edl = json.loads((prev_dir / "06_edit_decision_list.json").read_text(encoding="utf-8"))
    assert [c["slot"] for c in canonical_edl["clips"]] == [2, 4]
    assert [m["slot"] for m in canonical_edl["missing_materials"]] == [1, 3, 5]
    receipt = json.loads(Path(prev["receipt_path"]).read_text(encoding="utf-8"))
    assert [b["shot_no"] for b in receipt["shot_bindings"]] == [2, 4]
    assert all("gap-sources" not in b["original_source"] for b in receipt["shot_bindings"])

    # 2. Real Kdenlive draft: absolute clip positions + trailing blank preserving total 6.0s duration + audio positions.
    kd = generate_draft(
        workspace=workspace,
        plan=plan,
        board_inputs=ctx["board_inputs"],
        sources_by_media=ctx["sources_by_media"],
        project_id=pid,
        project_revision=project["revision"],
        plan_revision=3,
        editor_choice={"editor": "otio_kdenlive", "method": "external"},
        media_root=media_root,
        width=160,
        height=90,
    )
    kd_dir = Path(kd["directory"])
    kd_receipt = json.loads(Path(kd["receipt_path"]).read_text(encoding="utf-8"))
    assert kd_receipt["status"] == "done"
    rows, total_dur = _readback_video_with_duration(kd_dir / "kdenlive/timeline.kdenlive")
    assert [r["slot"] for r in rows] == [2, 4]
    assert abs(rows[0]["start"] - 1.0) <= 1 / 30 + 0.002
    assert abs(rows[0]["end"] - 2.5) <= 1 / 30 + 0.002
    assert abs(rows[0]["source_start"] - 1.0) <= 1 / 30 + 0.002
    assert abs(rows[1]["start"] - 3.7) <= 1 / 30 + 0.002
    assert abs(rows[1]["end"] - 4.7) <= 1 / 30 + 0.002
    assert abs(rows[1]["source_start"] - 0.5) <= 1 / 30 + 0.002
    assert abs(total_dur - 6.0) <= 1 / 30 + 0.002
    audio_segs = kd_receipt["readback"]["audio"]["audio_segments"]
    assert len(audio_segs) == 2
    assert abs(audio_segs[0]["timeline_start_sec"] - 1.0) <= 1 / 30 + 0.002
    assert abs(audio_segs[1]["timeline_start_sec"] - 3.7) <= 1 / 30 + 0.002

    # 3. Guide (handoff_pack) draft uses contiguous gap-filled EDL and passes validation.
    guide = generate_draft(
        workspace=workspace,
        plan=plan,
        board_inputs=ctx["board_inputs"],
        sources_by_media=ctx["sources_by_media"],
        project_id=pid,
        project_revision=project["revision"],
        plan_revision=4,
        editor_choice={"editor": "otio_kdenlive", "method": "guide"},
        media_root=media_root,
        width=160,
        height=90,
    )
    guide_dir = Path(guide["directory"])
    handoff_pack.validate(guide_dir / f"edit-handoff/{project['revision']}/manifest.json")


def test_empty_or_all_missing_board_lists_reasons(tmp_path, monkeypatch):
    """Empty board reports '还没有分镜'; all-missing board lists every slot/reason and blocks draft."""
    app, workspace, project, _index_path = _make_app(tmp_path, monkeypatch)
    pid = project["id"]

    # Case 1: Empty storyboard
    empty_board = {"version": 1, "followsScript": 1, "seconds": 0.0, "missing": [], "due": [], "shots": []}
    monkeypatch.setattr(storyboard, "read_shots", lambda *_a, **_kw: copy.deepcopy(empty_board))
    empty_ctx = board_arrange.build_board_context(app, pid, project=project, workspace=workspace)
    assert empty_ctx["plan"]["empty"] is True
    assert empty_ctx["plan"]["empty_message"] == "还没有分镜"
    assert empty_ctx["plan"]["clips"] == []
    assert empty_ctx["plan"]["metrics"]["total_duration_ms"] == 0
    with pytest.raises(DraftError):
        compile_board_edl(
            plan=empty_ctx["plan"],
            board_inputs=empty_ctx["board_inputs"],
            sources_by_media=empty_ctx["sources_by_media"],
            project_id=pid,
            project_revision=project["revision"],
        )

    # Case 2: All-missing storyboard
    all_missing_board = {
        "version": 2,
        "followsScript": 1,
        "seconds": 5.5,
        "missing": [1, 2, 3],
        "due": [],
        "shots": [
            {"no": 1, "id": "S1", "planItemRef": "r1", "footageBindingId": "b1", "footageInvalidReason": "withdrawn", "seconds": 1.5, "title": "甲", "asset": None, "note": "这段素材已撤回"},
            {"no": 2, "id": "S2", "planItemRef": "r2", "footageBindingId": "b2", "footageInvalidReason": "out_of_range", "seconds": 2.0, "title": "乙", "asset": None, "note": "这段超出了片长"},
            {"no": 3, "id": "S3", "planItemRef": "r3", "footageBindingId": "b3", "assetMissing": True, "seconds": 2.0, "title": "丙", "asset": None, "note": "这台电脑上没找到原片"},
        ],
    }
    monkeypatch.setattr(storyboard, "read_shots", lambda *_a, **_kw: copy.deepcopy(all_missing_board))
    service = RoughcutService(app, start_jobs=True)
    app.roughcut = service
    try:
        st = service.state(pid)
        assert st["mode"] == "board"
        assert st["plan"]["all_missing"] is True
        assert st["plan"]["clips"] == []
        assert [g["reason"] for g in st["plan"]["gaps"]] == [
            "这段素材已撤回",
            "这段超出了片长",
            "这台电脑上没找到原片",
        ]
        assert st["display"]["draft_allowed"] is False
        assert "no_executable_clips" in st["display"]["draft_blockers"]

        accepted = service.command(pid, {
            "expectedRevision": st["revision"],
            "projectRevision": st["project_revision"],
            "selectionDigest": st["source_summary"]["selection_digest"],
            "command": {"type": "arrange_board"},
        })
        pub = _wait_job(service, accepted["job_id"])
        assert pub["status"] == "done"

        after = service.state(pid)
        assert after["status"] == "ready"
        assert after["plan"]["all_missing"] is True
        assert after["input_binding"]["edl_digest"] is None
        assert after["display"]["draft_allowed"] is False
        assert "no_executable_clips" in after["display"]["draft_blockers"]
        with pytest.raises(RoughcutError, match="draft_failed"):
            service.draft(pid, {
                "expectedRevision": after["revision"],
                "projectRevision": after["project_revision"],
                "editorChoiceRevision": 1,
                "edlDigest": "0" * 64,
            })
    finally:
        service.close()


def test_board_digest_rejects_stale_draft(tmp_path, monkeypatch):
    """Changing a source file or board span after arrange invalidates preview and rejects stale draft."""
    app, workspace, project, index_path = _make_app(tmp_path, monkeypatch)
    pid = project["id"]
    clip_a = workspace / "raw/a.mp4"
    clip_a.parent.mkdir(parents=True, exist_ok=True)
    clip_a.write_bytes(b"original-video-bytes-v1")
    _seed_index(index_path, [
        {"asset_id": "asset_a", "path": clip_a, "rel": "raw/a.mp4", "title": "原片", "duration_ms": 8000},
    ])

    board_state = {
        "version": 1,
        "followsScript": 1,
        "seconds": 3.0,
        "missing": [],
        "due": [],
        "shots": [
            {
                "no": 1, "id": "S1", "planItemRef": "r1", "footageBindingId": "b1", "seconds": 3.0, "title": "一",
                "asset": {"assetId": "asset_a", "version": 1, "label": "原片", "startMs": 1000, "endMs": 3000, "by": "desk"},
            },
        ],
    }
    monkeypatch.setattr(storyboard, "read_shots", lambda *_a, **_kw: copy.deepcopy(board_state))

    service = RoughcutService(app, start_jobs=True)
    service.preview_renderer = _fake_board_preview
    app.roughcut = service
    try:
        st = service.state(pid)
        accepted = service.command(pid, {
            "expectedRevision": st["revision"],
            "projectRevision": st["project_revision"],
            "selectionDigest": st["source_summary"]["selection_digest"],
            "command": {"type": "arrange_board"},
        })
        assert _wait_job(service, accepted["job_id"])["status"] == "done"
        ready = service.state(pid)
        old_edl_digest = ready["input_binding"]["edl_digest"]
        preview_id = ready["playback"]["preview_artifact_id"]
        assert old_edl_digest and preview_id

        # Replace source bytes on disk in-place (same size, different content) without touching the index.
        clip_a.write_bytes(b"replaced-video-bytes-v2")

        stale = service.state(pid)
        assert stale["status"] == "failed"
        assert stale["failure"]["code"] == "roughcut_inputs_stale"
        assert stale["playback"]["status"] == "unavailable"
        assert stale["display"]["draft_allowed"] is False

        with pytest.raises(RoughcutError, match="roughcut_inputs_stale"):
            service.draft(pid, {
                "expectedRevision": ready["revision"],
                "projectRevision": ready["project_revision"],
                "editorChoiceRevision": 1,
                "edlDigest": old_edl_digest,
            })

        with pytest.raises(RoughcutError, match="roughcut_inputs_stale"):
            service.media(pid, preview_id)

        # Also check compile_board_edl rejects mismatched board_inputs directly.
        fresh_ctx = board_arrange.build_board_context(app, pid, project=project, workspace=workspace)
        mutated_inputs = copy.deepcopy(fresh_ctx["board_inputs"])
        mutated_inputs["items"][0]["source_end_ms"] = 3500
        with pytest.raises(DraftError, match="roughcut_inputs_stale"):
            compile_board_edl(
                plan=fresh_ctx["plan"],
                board_inputs=mutated_inputs,
                sources_by_media=fresh_ctx["sources_by_media"],
                project_id=pid,
                project_revision=project["revision"],
            )
    finally:
        service.close()


def test_unselected_project_defaults_to_music_and_can_switch(tmp_path, monkeypatch):
    """Project without web selections defaults to music mode; switching between music and board invalidates old previews."""
    app, workspace, project, index_path = _make_app(tmp_path, monkeypatch)
    pid = project["id"]

    # Seed confirmed local shots and one music track for the legacy music path.
    clip_a = workspace / "travel/clip1.mp4"
    clip_a.parent.mkdir(parents=True, exist_ok=True)
    clip_a.write_bytes(b"local-shot-video")
    song_file = tmp_path / "media/library/music/song-a/track.wav"
    song_file.parent.mkdir(parents=True, exist_ok=True)
    song_file.write_bytes(b"music-bytes")
    write_json_atomic(workspace / "ai-analysis/media-manifest.json", {
        "items": [{"media_id": "m1", "relative_path": "travel/clip1.mp4", "media_type": "video", "has_audio": True}],
    })
    shots_doc = {
        "shots": [{
            "id": "S0001", "media_id": "m1", "kind": "video", "scene": "travel",
            "source_relative_path": "travel/clip1.mp4", "start_sec": 0.0, "end_sec": 20.0,
            "duration_sec": 20.0, "status": "selected", "frames": [],
        }],
        "run_status": "complete",
        "hook_candidates": [],
    }
    write_json_atomic(workspace / "ai-analysis/shots/shots.json", shots_doc)
    cur_shots = app.media_review.shots(pid)
    app.media_review.decide(pid, {"expectedVersion": cur_shots["version"], "confirm": True})

    # Seed index for board switch later.
    _seed_index(index_path, [
        {"asset_id": "asset_a", "path": clip_a, "rel": "travel/clip1.mp4", "title": "山路", "duration_ms": 20000},
    ])

    beats = [round(i * 0.5, 3) for i in range(120)]
    beat_map = {
        "track_id": "song-a",
        "title": "山谷晴风",
        "duration_seconds": 60.0,
        "bpm": 120,
        "meter": 4,
        "beats": beats,
        "downbeats": beats[::4],
        "beat_energy": [0.5] * len(beats),
        "sections": [{"start": 0.0, "end": 60.0, "kind": "build"}],
        "registry_version": 1,
    }

    # Unselected local storyboard (no web ownFootage/binding/invalidation).
    local_board = {
        "version": 1,
        "followsScript": 1,
        "seconds": 3.0,
        "missing": [],
        "due": [],
        "shots": [
            {
                "no": 1, "id": "L1", "seconds": 3.0, "title": "本地镜",
                "asset": {"assetId": "asset_a", "version": 1, "label": "山路", "startMs": 1000, "endMs": 3000, "by": "user"},
            },
        ],
    }
    monkeypatch.setattr(storyboard, "read_shots", lambda *_a, **_kw: copy.deepcopy(local_board))

    from tests.test_r226_api import fake_generated

    def _dual_preview(**kwargs):
        if kwargs.get("board_inputs") is not None:
            return _fake_board_preview(**kwargs)
        return fake_generated(**kwargs)

    service = RoughcutService(
        app,
        beat_loader=lambda _tid, **_kw: copy.deepcopy(beat_map),
        start_jobs=True,
    )
    service.music_resolver = lambda _tid: song_file
    service.preview_renderer = _dual_preview
    app.roughcut = service
    try:
        # 1. Default mode is music, status is no_music (unchanged legacy behavior).
        initial = service.state(pid)
        assert initial["mode"] == "music"
        assert initial["status"] == "no_music"

        # 2. Arrange in music mode.
        m_cmd = service.command(pid, {
            "expectedRevision": initial["revision"],
            "projectRevision": initial["project_revision"],
            "selectionDigest": initial["source_summary"]["selection_digest"],
            "command": {"type": "select_music", "track_ids": ["song-a"]},
        })
        assert _wait_job(service, m_cmd["job_id"])["status"] == "done"
        music_ready = service.state(pid)
        assert music_ready["mode"] == "music"
        assert music_ready["status"] == "ready"
        music_preview_id = music_ready["playback"]["preview_artifact_id"]
        assert music_preview_id is not None

        # 3. Switch to board mode -> old music preview invalidated.
        b_cmd = service.command(pid, {
            "expectedRevision": music_ready["revision"],
            "projectRevision": music_ready["project_revision"],
            "selectionDigest": music_ready["source_summary"]["selection_digest"],
            "command": {"type": "arrange_board"},
        })
        assert _wait_job(service, b_cmd["job_id"])["status"] == "done"
        board_ready = service.state(pid)
        assert board_ready["mode"] == "board"
        assert board_ready["status"] == "ready"
        assert board_ready["plan"]["schema_version"] == "roughcut_board_plan_v1"
        assert board_ready["selection"] == {"mode": "board", "playlist": []}
        board_preview_id = board_ready["playback"]["preview_artifact_id"]
        assert board_preview_id and board_preview_id != music_preview_id
        with pytest.raises(RoughcutError, match="roughcut_inputs_stale"):
            service.media(pid, music_preview_id)

        # 4. Switch back to music mode -> old board preview invalidated.
        m2_cmd = service.command(pid, {
            "expectedRevision": board_ready["revision"],
            "projectRevision": board_ready["project_revision"],
            "selectionDigest": board_ready["source_summary"]["selection_digest"],
            "command": {"type": "select_music", "track_ids": ["song-a"]},
        })
        assert _wait_job(service, m2_cmd["job_id"])["status"] == "done"
        music_again = service.state(pid)
        assert music_again["mode"] == "music"
        assert music_again["status"] == "ready"
        assert music_again["plan"]["schema_version"] == "roughcut_plan_v1"
        with pytest.raises(RoughcutError, match="roughcut_inputs_stale"):
            service.media(pid, board_preview_id)
    finally:
        service.close()


def test_corrupt_handoff_reports_unreadable_instead_of_music(tmp_path, monkeypatch):
    """Corrupt handoff/run files fail as unreadable on state() and cut.show; legacy projects without handoff default to music."""
    from studio.direct.handoff_contract import selection_root
    from tests.test_storyboard_table import _seed_delivered_handoff

    app, workspace, project, _index_path = _make_app(tmp_path, monkeypatch)
    media_root = tmp_path / "media"

    # 1. Legacy project with no delivered handoff defaults to music mode cleanly.
    service = RoughcutService(app, start_jobs=False)
    app.roughcut = service
    try:
        legacy_state = service.state(project["id"])
        assert legacy_state["mode"] == "music"
        code, legacy_show = _call_desk(app, "cut.show", {"projectId": project["id"]})
        assert code == 200 and legacy_show["ok"] is True
        assert legacy_show["data"]["mode"] == "music"

        # 2. Corrupt video.json descriptor on delivered handoff -> unreadable, NEVER music fallback.
        corrupt_proj, _ = _seed_delivered_handoff(
            app.store, media_root, corrupt_descriptor=True, job_id="job-corrupt-desc",
        )
        with pytest.raises(RoughcutError, match="roughcut_state_unreadable"):
            service.state(corrupt_proj["id"])
        code, bad_show = _call_desk(app, "cut.show", {"projectId": corrupt_proj["id"]})
        assert code == 503 and bad_show["ok"] is False
        assert bad_show["error"]["code"] == "cut_unreadable"

        # 3. Corrupt runs/*.json journal file -> unreadable, NEVER music fallback.
        runs_dir = selection_root(media_root) / "runs"
        runs_dir.mkdir(parents=True, exist_ok=True)
        (runs_dir / "broken.json").write_text("{not-json", encoding="utf-8")
        with pytest.raises(RoughcutError, match="roughcut_state_unreadable"):
            service.state(project["id"])
        code, bad_run_show = _call_desk(app, "cut.show", {"projectId": project["id"]})
        assert code == 503 and bad_run_show["ok"] is False
        assert bad_run_show["error"]["code"] == "cut_unreadable"
    finally:
        service.close()


def test_six_g7_reasons_and_conflict_pending_from_real_read_shots(tmp_path, monkeypatch):
    """All 6 G7 reasons flow through real C2 storyboard.read_shots() without hand-crafted rows, plus conflict_pending."""
    from scripts.intake import inbox_frame
    from tests.test_storyboard_table import (
        _asset_entry_with_versions,
        _handoff_shot,
        _seed_delivered_handoff,
        _version_entry,
        _write_asset_index,
        _write_media_clip,
    )

    app, _workspace, _project, _index_path = _make_app(tmp_path, monkeypatch)
    media_root = tmp_path / "media"

    fp_ready = hashlib.sha256(b"c3-real-ready").hexdigest()
    fp_offline = hashlib.sha256(b"c3-real-offline").hexdigest()
    fp_missing = hashlib.sha256(b"c3-real-missing").hexdigest()
    fp_short = hashlib.sha256(b"c3-real-short").hexdigest()

    _write_media_clip(media_root, "clips/ready.mp4", size=1024)
    _write_media_clip(media_root, "clips/short.mp4", size=1024)
    monkeypatch.setattr(inbox_frame, "_resolve_external_root", lambda _app, _loc_id: None)

    assets = [
        _asset_entry_with_versions(
            "clip-ready", "可用素材",
            [_version_entry(1, fp_ready, duration_ms=10000, size=1024, locations=[
                {"locationId": "local", "kind": "original", "path": "clips/ready.mp4"},
            ])],
        ),
        _asset_entry_with_versions(
            "clip-offline", "离线素材",
            [_version_entry(1, fp_offline, duration_ms=10000, size=1024, locations=[
                {"locationId": "ext-drive-1", "kind": "original", "path": "ext/offline.mp4"},
            ])],
        ),
        _asset_entry_with_versions(
            "clip-missing", "丢失素材",
            [_version_entry(1, fp_missing, duration_ms=10000, size=1024, locations=[
                {"locationId": "local", "kind": "original", "path": "clips/does-not-exist.mp4"},
            ])],
        ),
        _asset_entry_with_versions(
            "clip-short", "短片素材",
            [_version_entry(1, fp_short, duration_ms=3000, size=1024, locations=[
                {"locationId": "local", "kind": "original", "path": "clips/short.mp4"},
            ])],
        ),
    ]
    _write_asset_index(app.asset_index_path, assets, revision=2)

    shots = [
        _handoff_shot(
            "hs_1", 0.0, 2.0, "一", "已撤回",
            plan_item_ref="pi_1", footage_binding_id="bind_c3_0000000001",
            footage_invalid_reason="withdrawn",
        ),
        _handoff_shot(
            "hs_2", 2.0, 4.0, "二", "已换版",
            plan_item_ref="pi_2", footage_binding_id="bind_c3_0000000002",
            footage_invalid_reason="superseded",
        ),
        _handoff_shot(
            "hs_3", 4.0, 6.0, "三", "超片长",
            plan_item_ref="pi_3", footage_binding_id="bind_c3_0000000003",
            own_footage={"fingerprint": fp_short, "startMs": 1000, "endMs": 5000, "title": "超长片"},
        ),
        _handoff_shot(
            "hs_4", 6.0, 8.0, "四", "盘离线",
            plan_item_ref="pi_4", footage_binding_id="bind_c3_0000000004",
            own_footage={"fingerprint": fp_offline, "startMs": 0, "endMs": 2000, "title": "离线片"},
        ),
        _handoff_shot(
            "hs_5", 8.0, 10.0, "五", "原片丢",
            plan_item_ref="pi_5", footage_binding_id="bind_c3_0000000005",
            own_footage={"fingerprint": fp_missing, "startMs": 0, "endMs": 2000, "title": "丢文件"},
        ),
        _handoff_shot(
            "hs_6", 10.0, 12.0, "六", "格式坏",
            plan_item_ref="pi_6", footage_binding_id="bind_c3_0000000006",
            own_footage={"fingerprint": fp_ready, "startMs": 3000, "endMs": 1000, "title": "起止倒挂"},
        ),
        _handoff_shot(
            "hs_7", 12.0, 15.0, "七", "可用镜",
            plan_item_ref="pi_7", footage_binding_id="bind_c3_0000000007",
            own_footage={"fingerprint": fp_ready, "startMs": 1000, "endMs": 2500, "title": "正常可用"},
        ),
    ]
    proj, _ = _seed_delivered_handoff(app.store, media_root, job_id="job-c3-g7-real", shots=shots)
    proj_ws = app.store.local_workspace_path(proj["id"])

    # Real storyboard.read_shots() end-to-end (no monkeypatch of read_shots!).
    assert board_arrange.detect_board_default(app, proj["id"], project=proj) is True
    ctx = board_arrange.build_board_context(app, proj["id"], project=proj, workspace=proj_ws)
    plan = ctx["plan"]
    assert plan["handoff_job_id"] == "job-c3-g7-real"
    assert [(g["shot_no"], g["reason_code"], g["reason"], g["action"]) for g in plan["gaps"]] == [
        (1, "withdrawn", storyboard.DESK_OWN_FOOTAGE_WITHDRAWN_MESSAGE, "换一段"),
        (2, "superseded", storyboard.DESK_OWN_FOOTAGE_SUPERSEDED_MESSAGE, "重选新版"),
        (3, "out_of_range", storyboard.DESK_OWN_FOOTAGE_OUT_OF_RANGE_MESSAGE, "改起止或重选"),
        (4, "offline", storyboard.DESK_OWN_FOOTAGE_OFFLINE_MESSAGE, "接上硬盘再试"),
        (5, "missing", storyboard.DESK_OWN_FOOTAGE_MISSING_MESSAGE, "找回原片或换一段"),
        (6, "invalid", storyboard.DESK_OWN_FOOTAGE_INVALID_MESSAGE, "重新交接"),
    ]
    assert len(plan["clips"]) == 1
    assert plan["clips"][0]["shot_no"] == 7
    assert plan["clips"][0]["timeline_start_ms"] == 12000
    assert plan["clips"][0]["timeline_end_ms"] == 13500
    assert plan["clips"][0]["source_start_ms"] == 1000
    assert plan["clips"][0]["source_end_ms"] == 2500
    assert plan["metrics"]["total_duration_ms"] == 13500

    # Verify conflict_pending syncStatus is also treated as an unresolved conflict gap.
    assert board_arrange._has_unresolved_conflict({"syncStatus": "conflict_pending", "conflict": None}) is True
    assert board_arrange._has_unresolved_conflict({"syncStatus": "synced", "conflict": None}) is False

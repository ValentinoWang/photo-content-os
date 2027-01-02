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
from studio.script_sheet import constants as sheet_constants
from studio.script_sheet.service import ScriptSheetError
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


def _wait_for_removal(path: Path) -> None:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and path.exists():
        time.sleep(0.05)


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
                "footageReason": "withdrawn",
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
            {"no": 1, "id": "S1", "planItemRef": "r1", "footageBindingId": "b1", "footageInvalidReason": "withdrawn", "footageReason": "withdrawn", "seconds": 1.0, "title": "首缺", "asset": None, "note": "这段素材已撤回"},
            {"no": 2, "id": "S2", "planItemRef": "r2", "footageBindingId": "b2", "seconds": 2.0, "title": "实镜一", "asset": {"assetId": "v1", "version": 1, "label": "红镜", "startMs": 1000, "endMs": 2500, "by": "desk"}},
            {"no": 3, "id": "S3", "planItemRef": "r3", "footageBindingId": "b3", "footageInvalidReason": "superseded", "footageReason": "superseded", "seconds": 1.2, "title": "中缺", "asset": None, "note": "这段素材已换新版"},
            {"no": 4, "id": "S4", "planItemRef": "r4", "footageBindingId": "b4", "seconds": 2.0, "title": "实镜二", "asset": {"assetId": "v2", "version": 1, "label": "绿镜", "startMs": 500, "endMs": 1500, "by": "desk"}},
            {"no": 5, "id": "S5", "planItemRef": "r5", "footageBindingId": "b5", "footageInvalidReason": "out_of_range", "footageReason": "out_of_range", "seconds": 1.3, "title": "尾缺", "asset": None, "note": "这段超出了片长"},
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
            {"no": 1, "id": "S1", "planItemRef": "r1", "footageBindingId": "b1", "footageInvalidReason": "withdrawn", "footageReason": "withdrawn", "seconds": 1.5, "title": "甲", "asset": None, "note": "这段素材已撤回"},
            {"no": 2, "id": "S2", "planItemRef": "r2", "footageBindingId": "b2", "footageInvalidReason": "out_of_range", "footageReason": "out_of_range", "seconds": 2.0, "title": "乙", "asset": None, "note": "这段超出了片长"},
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
            sheet_constants.DESK_OWN_FOOTAGE_WITHDRAWN_MESSAGE,
            sheet_constants.DESK_OWN_FOOTAGE_OUT_OF_RANGE_MESSAGE,
            sheet_constants.DESK_OWN_FOOTAGE_MISSING_MESSAGE,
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

        # After same-size tamper, fresh build_board_context rejects tampered file as missing (Issue #3).
        tampered_ctx = board_arrange.build_board_context(app, pid, project=project, workspace=workspace)
        assert tampered_ctx["plan"]["clips"] == []
        assert tampered_ctx["plan"]["gaps"][0]["reason_code"] == "missing"

        # Restore original bytes and check compile_board_edl rejects mismatched board_inputs directly.
        clip_a.write_bytes(b"original-video-bytes-v1")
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

    ready_clip_path = _write_media_clip(media_root, "clips/ready.mp4", size=1024)
    ready_clip_path.write_bytes(b"R" * 1024)
    short_clip_path = _write_media_clip(media_root, "clips/short.mp4", size=1024)
    short_clip_path.write_bytes(b"S" * 1024)
    fp_ready = file_sha256(ready_clip_path)
    fp_offline = hashlib.sha256(b"c3-real-offline").hexdigest()
    fp_missing = hashlib.sha256(b"c3-real-missing").hexdigest()
    fp_short = file_sha256(short_clip_path)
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
        (1, "withdrawn", sheet_constants.DESK_OWN_FOOTAGE_WITHDRAWN_MESSAGE, "换一段"),
        (2, "superseded", sheet_constants.DESK_OWN_FOOTAGE_SUPERSEDED_MESSAGE, "重选新版"),
        (3, "out_of_range", sheet_constants.DESK_OWN_FOOTAGE_OUT_OF_RANGE_MESSAGE, "改起止或重选"),
        (4, "offline", sheet_constants.DESK_OWN_FOOTAGE_OFFLINE_MESSAGE, "接上硬盘再试"),
        (5, "missing", sheet_constants.DESK_OWN_FOOTAGE_MISSING_MESSAGE, "找回原片或换一段"),
        (6, "invalid", sheet_constants.DESK_OWN_FOOTAGE_INVALID_MESSAGE, "重新交接"),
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


def _probe_video_and_audio_transition(mp4: Path, *, fps: int = 30) -> tuple[float, float]:
    """Measure first green-dominant frame time and 880Hz-over-440Hz audio onset time from an actual rendered mp4."""
    import array
    import math

    # 1. Probe width/height and decode raw RGB24 frames
    probe = json.loads(_run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                             "-show_entries", "stream=width,height", "-of", "json", mp4]))
    w = int(probe["streams"][0]["width"])
    h = int(probe["streams"][0]["height"])
    raw_rgb = _run([
        "ffmpeg", "-nostdin", "-v", "error", "-i", mp4,
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
    ])
    frame_bytes = w * h * 3
    n_frames = len(raw_rgb) // frame_bytes
    assert n_frames > 0
    green_frame_idx = None
    # Sample center pixel of each frame
    cy, cx = h // 2, w // 2
    offset = (cy * w + cx) * 3
    for idx in range(n_frames):
        base = idx * frame_bytes + offset
        r, g, b = raw_rgb[base], raw_rgb[base + 1], raw_rgb[base + 2]
        if g > r + 40 and g > b + 40:
            green_frame_idx = idx
            break
    assert green_frame_idx is not None, "never saw green clip frame in rendered preview"
    video_cut_sec = green_frame_idx / float(fps)

    # 2. Decode mono 48kHz float32 PCM and detect 880Hz vs 440Hz via Goertzel in 10ms windows
    sr = 48000
    raw_pcm = _run([
        "ffmpeg", "-nostdin", "-v", "error", "-i", mp4,
        "-vn", "-ac", "1", "-ar", str(sr), "-f", "f32le", "-",
    ])
    samples = array.array("f")
    samples.frombytes(raw_pcm)

    def _goertzel(buf, freq: float) -> float:
        w_rad = 2.0 * math.pi * freq / sr
        coeff = 2.0 * math.cos(w_rad)
        s0 = s1 = s2 = 0.0
        for x in buf:
            s0 = x + coeff * s1 - s2
            s2 = s1
            s1 = s0
        return s1 * s1 + s2 * s2 - coeff * s1 * s2

    win = sr // 100  # 10ms
    audio_onset_sec = None
    for start in range(0, len(samples) - win, win):
        chunk = samples[start:start + win]
        e440 = _goertzel(chunk, 440.0)
        e880 = _goertzel(chunk, 880.0)
        if e880 > e440 * 4.0 and e880 > 1.0:
            audio_onset_sec = start / float(sr)
            break
    assert audio_onset_sec is not None, "never detected 880Hz audio onset in rendered preview"
    return video_cut_sec, audio_onset_sec


def test_c3_fix01_stale_board_and_mode_switch_block_refine_open_and_export(tmp_path, monkeypatch):
    """Issue #1: Board reorder or mode switch blocks cut.open & edit.export with clear message without deleting files."""
    from edit_backends.editors import concat_adapter
    from studio.roughcut import refine_session

    app, workspace, project, index_path = _make_app(tmp_path, monkeypatch)
    pid = project["id"]
    app.doctor_checks = [
        {"id": "concat", "status": "ready"},
        {"id": "kdenlive", "status": "ready"},
        {"id": "jianying", "status": "ready"},
        {"id": "edit_tool_openchatcut", "status": "missing"},
    ]
    app._video_editor_choice = lambda _pid: {"editor": "concat", "method": "external", "revision": 1}

    clip_a = _make_video(workspace / "raw/a.mp4", duration_sec=3.0, color="red", freq_hz=440)
    clip_b = _make_video(workspace / "raw/b.mp4", duration_sec=3.0, color="green", freq_hz=660)
    _seed_index(index_path, [
        {"asset_id": "a1", "path": clip_a, "rel": "raw/a.mp4", "title": "红", "duration_ms": 3000},
        {"asset_id": "a2", "path": clip_b, "rel": "raw/b.mp4", "title": "绿", "duration_ms": 3000},
    ])

    board_ref = {
        "version": 1,
        "followsScript": 1,
        "seconds": 3.0,
        "missing": [],
        "due": [],
        "shots": [
            {"no": 1, "id": "S1", "planItemRef": "r1", "footageBindingId": "b1", "seconds": 1.5, "title": "一",
             "asset": {"assetId": "a1", "version": 1, "label": "红", "startMs": 0, "endMs": 1500, "by": "desk"}},
            {"no": 2, "id": "S2", "planItemRef": "r2", "footageBindingId": "b2", "seconds": 1.5, "title": "二",
             "asset": {"assetId": "a2", "version": 1, "label": "绿", "startMs": 0, "endMs": 1500, "by": "desk"}},
        ],
    }
    monkeypatch.setattr(storyboard, "read_shots", lambda *_a, **_kw: copy.deepcopy(board_ref))

    # Prepare local confirmed shots + music so we can also test switching board -> music later.
    song_file = tmp_path / "media/library/music/song-a/track.wav"
    song_file.parent.mkdir(parents=True, exist_ok=True)
    song_file.write_bytes(b"music-bytes")
    write_json_atomic(workspace / "ai-analysis/media-manifest.json", {
        "items": [{"media_id": "m1", "relative_path": "raw/a.mp4", "media_type": "video", "has_audio": True}],
    })
    write_json_atomic(workspace / "ai-analysis/shots/shots.json", {
        "shots": [{
            "id": "S0001", "media_id": "m1", "kind": "video", "scene": "travel",
            "source_relative_path": "raw/a.mp4", "start_sec": 0.0, "end_sec": 3.0,
            "duration_sec": 3.0, "status": "selected", "frames": [],
        }],
        "run_status": "complete",
        "hook_candidates": [],
    })
    cur_shots = app.media_review.shots(pid)
    app.media_review.decide(pid, {"expectedVersion": cur_shots["version"], "confirm": True})
    beats = [round(i * 0.5, 3) for i in range(60)]
    beat_map = {
        "track_id": "song-a", "title": "曲", "duration_seconds": 30.0, "bpm": 120, "meter": 4,
        "beats": beats, "downbeats": beats[::4], "beat_energy": [0.5] * len(beats),
        "sections": [{"start": 0.0, "end": 30.0, "kind": "build"}], "registry_version": 1,
    }

    draft_dir_holder: dict[str, Path] = {}

    def _fake_concat_draft(**kwargs):
        prev = _fake_board_preview(**kwargs)
        d = Path(prev["directory"])
        cdir = d / "concat"
        proj_dir = cdir / "concat-project"
        proj_dir.mkdir(parents=True, exist_ok=True)
        concat_json = proj_dir / "concat.json"
        concat_json.write_text(json.dumps({
            "project_id": pid,
            "project_revision": project["revision"],
            "project": {"width": 160, "height": 90, "fps": 30},
            "media": [],
            "timeline": {"duration": 3.0, "tracks": [], "clips": []},
        }), encoding="utf-8")
        (cdir / "concat-receipt.json").write_text(json.dumps({
            "editor_backend": "concat",
            "status": "candidate",
            "project_dir": str(proj_dir.resolve()),
            "project_id": pid,
            "project_revision": project["revision"],
            "source": str(clip_a.resolve()),
            "sources": [],
            "readback": {"duration": 3.0, "pictures": []},
        }), encoding="utf-8")
        cid = "draft-" + hashlib.sha256(f"{kwargs['plan_revision']}:concat".encode()).hexdigest()[:32]
        prev["artifacts"].append({
            "id": cid, "kind": "draft", "content_type": "application/vnd.concat.project+json",
            "revision": kwargs["plan_revision"], "shot_id": None,
            "url": f"/api/review/pieces/{pid}/roughcut/media/{cid}",
        })
        prev["artifact_index"][cid] = {
            "relative_path": concat_json.relative_to(workspace).as_posix(),
            "allowed_root": d.relative_to(workspace).as_posix(),
            "content_type": "application/vnd.concat.project+json",
        }
        prev["result"].update(editor="concat", method="external", artifact_ids=[a["id"] for a in prev["artifacts"]])
        (d / "receipt.json").write_text(json.dumps({
            "preview_duration_sec": 3.0,
            "draft_duration_sec": 3.0,
            "readback": {"duration": 3.0},
        }), encoding="utf-8")
        draft_dir_holder["proj_dir"] = proj_dir
        draft_dir_holder["concat_json"] = concat_json
        return prev

    opened_calls: list[Path] = []
    monkeypatch.setattr(concat_adapter.Backend, "open_for_refine",
                        lambda _self, *, project_dir, **_kw: (opened_calls.append(Path(project_dir)), {"editor_backend": "concat", "opened": True, "local_only": True})[1])
    monkeypatch.setattr(concat_adapter, "_app", lambda: tmp_path / "Concat.app")
    monkeypatch.setattr(concat_adapter, "_require_app", lambda _p: None)
    monkeypatch.setattr(refine_session, "_project_open_state", lambda _dir, _ed: False)

    service = RoughcutService(app, beat_loader=lambda _tid, **_kw: copy.deepcopy(beat_map), start_jobs=True)
    service.music_resolver = lambda _tid: song_file
    service.preview_renderer = _fake_board_preview
    service.draft_generator = _fake_concat_draft
    app.roughcut = service
    try:
        st = service.state(pid)
        cmd = service.command(pid, {
            "expectedRevision": st["revision"],
            "projectRevision": st["project_revision"],
            "selectionDigest": st["source_summary"]["selection_digest"],
            "command": {"type": "arrange_board"},
        })
        assert _wait_job(service, cmd["job_id"])["status"] == "done"
        ready = service.state(pid)
        djob = service.draft(pid, {
            "expectedRevision": ready["revision"],
            "projectRevision": ready["project_revision"],
            "editorChoiceRevision": 1,
            "edlDigest": ready["input_binding"]["edl_digest"],
        })
        assert _wait_job(service, djob["job_id"])["status"] == "done"
        drafted = service.state(pid)
        old_project_art = drafted["draft"]["project_artifact_id"]
        assert old_project_art is not None
        assert draft_dir_holder["concat_json"].is_file()

        # Reorder shots in storyboard (keep original media files unchanged)
        board_ref["version"] = 2
        board_ref["shots"][0]["no"], board_ref["shots"][1]["no"] = 2, 1

        code_open, resp_open = _call_desk(app, "cut.open", {"projectId": pid})
        assert code_open == 409, resp_open
        assert resp_open["error"]["message"] == "分镜改过了，先重新排一次"
        assert opened_calls == []
        assert draft_dir_holder["concat_json"].is_file()

        code_exp, resp_exp = _call_desk(app, "edit.export", {"projectId": pid})
        assert code_exp == 409, resp_exp
        assert resp_exp["error"]["message"] == "分镜改过了，先重新排一次"
        assert draft_dir_holder["concat_json"].is_file()

        # Even if editor is currently open, do not kill/focus/delete files, still reject stale open/export
        monkeypatch.setattr(refine_session, "_project_open_state", lambda _dir, _ed: True)
        code_open_live, resp_open_live = _call_desk(app, "cut.open", {"projectId": pid})
        assert code_open_live == 409 and resp_open_live["error"]["message"] == "分镜改过了，先重新排一次"
        code_exp_live, resp_exp_live = _call_desk(app, "edit.export", {"projectId": pid})
        assert code_exp_live == 409 and resp_exp_live["error"]["message"] == "分镜改过了，先重新排一次"
        assert opened_calls == []
        assert draft_dir_holder["concat_json"].is_file()
        monkeypatch.setattr(refine_session, "_project_open_state", lambda _dir, _ed: False)

        # Restore board order, then switch to music without drafting again -> edit.export must reject old draft
        board_ref["version"] = 1
        board_ref["shots"][0]["no"], board_ref["shots"][1]["no"] = 1, 2
        ready2 = service.state(pid)
        m_cmd = service.command(pid, {
            "expectedRevision": ready2["revision"],
            "projectRevision": ready2["project_revision"],
            "selectionDigest": ready2["source_summary"]["selection_digest"],
            "command": {"type": "select_music", "track_ids": ["song-a"]},
        })
        assert _wait_job(service, m_cmd["job_id"])["status"] in ("done", "failed")

        code_exp2, resp_exp2 = _call_desk(app, "edit.export", {"projectId": pid})
        assert code_exp2 == 409, resp_exp2
        assert resp_exp2["error"]["message"] == "分镜改过了，先重新排一次"
        assert draft_dir_holder["concat_json"].is_file()
        with pytest.raises(RoughcutError, match="roughcut_inputs_stale"):
            service.media(pid, old_project_art)
    finally:
        service.close()


def test_c3_fix02_selected_span_preserves_missing_shot_duration(tmp_path, monkeypatch):
    """Issue #2: Real C2 storyboard.read_shots() selectedSpan preserves missing/offline/unmatched gap durations."""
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

    ready_clip_path = _write_media_clip(media_root, "clips/ready.mp4", size=1024)
    ready_clip_path.write_bytes(b"R" * 1024)
    short_clip_path = _write_media_clip(media_root, "clips/short.mp4", size=1024)
    short_clip_path.write_bytes(b"S" * 1024)
    fp_ready = file_sha256(ready_clip_path)
    fp_offline = hashlib.sha256(b"c3-fix02-offline").hexdigest()
    fp_missing = hashlib.sha256(b"c3-fix02-missing").hexdigest()
    fp_unmatched = hashlib.sha256(b"c3-fix02-unmatched").hexdigest()
    fp_short = file_sha256(short_clip_path)
    # Register ext-drive-1 pointing to an offline (non-existent) mount point
    app.archive_roots = {"ext-drive-1": tmp_path / "unmounted-ssd"}

    assets = [
        _asset_entry_with_versions(
            "clip-ready", "正常片",
            [_version_entry(1, fp_ready, duration_ms=10000, size=1024, locations=[
                {"locationId": "local", "kind": "original", "path": "clips/ready.mp4"},
            ])],
        ),
        _asset_entry_with_versions(
            "clip-offline", "离线片",
            [_version_entry(1, fp_offline, duration_ms=10000, size=1024, locations=[
                {"locationId": "ext-drive-1", "kind": "original", "path": "ext/offline.mp4"},
            ])],
        ),
        _asset_entry_with_versions(
            "clip-missing", "丢文件",
            [_version_entry(1, fp_missing, duration_ms=10000, size=1024, locations=[
                {"locationId": "local", "kind": "original", "path": "clips/absent.mp4"},
            ])],
        ),
        _asset_entry_with_versions(
            "clip-short", "短片",
            [_version_entry(1, fp_short, duration_ms=3000, size=1024, locations=[
                {"locationId": "local", "kind": "original", "path": "clips/short.mp4"},
            ])],
        ),
    ]
    _write_asset_index(app.asset_index_path, assets, revision=2)

    # Exact repro from review/c3.md #2 through real storyboard.read_shots() (no mock!):
    # Shot 4 is offline with selectedSpan 500..1900 (1400ms) while storyboard seconds=2.0 -> shot 7 starts at 11400ms.
    shots = [
        _handoff_shot("hs_1", 0.0, 2.0, "一", "已撤回", plan_item_ref="p1", footage_binding_id="bind_02_0000000001", footage_invalid_reason="withdrawn"),
        _handoff_shot("hs_2", 2.0, 4.0, "二", "已换版", plan_item_ref="p2", footage_binding_id="bind_02_0000000002", footage_invalid_reason="superseded"),
        _handoff_shot("hs_3", 4.0, 6.0, "三", "超片长", plan_item_ref="p3", footage_binding_id="bind_02_0000000003", own_footage={"fingerprint": fp_short, "startMs": 1000, "endMs": 5000, "title": "超长"}),
        _handoff_shot("hs_4", 6.0, 8.0, "四", "盘离线", plan_item_ref="p4", footage_binding_id="bind_02_0000000004", own_footage={"fingerprint": fp_offline, "startMs": 500, "endMs": 1900, "title": "离线片"}),
        _handoff_shot("hs_5", 8.0, 10.0, "五", "原片丢", plan_item_ref="p5", footage_binding_id="bind_02_0000000005", own_footage={"fingerprint": fp_missing, "startMs": 0, "endMs": 2000, "title": "丢文件"}),
        _handoff_shot("hs_6", 10.0, 12.0, "六", "格式坏", plan_item_ref="p6", footage_binding_id="bind_02_0000000006", own_footage={"fingerprint": fp_ready, "startMs": 3000, "endMs": 1000, "title": "倒挂"}),
        _handoff_shot("hs_7", 12.0, 15.0, "七", "可用镜", plan_item_ref="p7", footage_binding_id="bind_02_0000000007", own_footage={"fingerprint": fp_ready, "startMs": 1000, "endMs": 2500, "title": "正常片"}),
        _handoff_shot("hs_8", 15.0, 17.0, "八", "未命中指纹", plan_item_ref="p8", footage_binding_id="bind_02_0000000008", own_footage={"fingerprint": fp_unmatched, "startMs": 200, "endMs": 1300, "title": "未登记"}),
    ]
    proj, _ = _seed_delivered_handoff(app.store, media_root, job_id="job-c3-fix02-real", shots=shots)
    proj_ws = app.store.local_workspace_path(proj["id"])

    real_board = storyboard.read_shots(app, proj["id"])
    assert real_board["shots"][3]["selectedSpan"] == {"startMs": 500, "endMs": 1900}
    assert real_board["shots"][7]["selectedSpan"] == {"startMs": 200, "endMs": 1300}

    ctx = board_arrange.build_board_context(app, proj["id"], project=proj, workspace=proj_ws)
    plan = ctx["plan"]
    gap4 = next(g for g in plan["gaps"] if g["shot_no"] == 4)
    gap8 = next(g for g in plan["gaps"] if g["shot_no"] == 8)
    assert gap4["reason_code"] == "offline"
    assert gap4["duration_ms"] == 1400
    assert gap8["reason_code"] == "missing"
    assert gap8["duration_ms"] == 1100
    assert plan["clips"][0]["shot_no"] == 7
    assert plan["clips"][0]["timeline_start_ms"] == 11400
    assert plan["metrics"]["total_duration_ms"] == 14000


def test_c3_fix03_same_size_tampered_file_rejected_and_falls_through_to_valid_copy(tmp_path, monkeypatch):
    """Issue #3: Same-size tampered video never enters cut as original fingerprint; valid fallback copy is accepted via accept."""
    app, workspace, project, index_path = _make_app(tmp_path, monkeypatch)
    pid = project["id"]
    good_bytes = b"original-video-bytes-v1"
    bad_bytes = b"replaced-video-bytes-v2"
    assert len(good_bytes) == len(bad_bytes)

    clip_a = workspace / "raw/a.mp4"
    clip_a.parent.mkdir(parents=True, exist_ok=True)
    clip_a.write_bytes(good_bytes)
    good_sha = file_sha256(clip_a)
    _seed_index(index_path, [
        {"asset_id": "a1", "path": clip_a, "rel": "raw/a.mp4", "title": "原片", "duration_ms": 8000},
    ])

    board = {
        "version": 1, "followsScript": 1, "seconds": 2.0, "missing": [], "due": [],
        "shots": [
            {"no": 1, "id": "S1", "planItemRef": "r1", "footageBindingId": "b1", "seconds": 2.0, "title": "一",
             "asset": {"assetId": "a1", "version": 1, "label": "原片", "startMs": 0, "endMs": 2000, "by": "desk"}},
        ],
    }
    monkeypatch.setattr(storyboard, "read_shots", lambda *_a, **_kw: copy.deepcopy(board))

    # Build valid context first for direct compile_board_edl tamper check later
    valid_ctx = board_arrange.build_board_context(app, pid, project=project, workspace=workspace)
    assert len(valid_ctx["plan"]["clips"]) == 1
    assert valid_ctx["plan"]["clips"][0]["fingerprint"] == good_sha

    # Tamper file in place with identical byte length
    clip_a.write_bytes(bad_bytes)

    # 1. Re-arranging must reject tampered file as missing (NEVER accept as original fingerprint)
    tampered_ctx = board_arrange.build_board_context(app, pid, project=project, workspace=workspace)
    assert tampered_ctx["plan"]["clips"] == []
    assert len(tampered_ctx["plan"]["gaps"]) == 1
    assert tampered_ctx["plan"]["gaps"][0]["reason_code"] == "missing"

    # 2. Direct compile_board_edl must reject tampered file against plan fingerprint
    with pytest.raises(DraftError, match="roughcut_inputs_stale"):
        compile_board_edl(
            plan=valid_ctx["plan"],
            board_inputs=valid_ctx["board_inputs"],
            sources_by_media=valid_ctx["sources_by_media"],
            project_id=pid,
            project_revision=project["revision"],
        )

    # 3. With real C2-fix _resolve_version_media(accept=...), tampered copy #1 is skipped and valid copy #2 is chosen
    copy2 = workspace / "raw/a_backup.mp4"
    copy2.write_bytes(good_bytes)
    idx_data = asset_library_index.load_index(index_path)
    idx_data["revision"] += 1
    idx_data["assets"][0]["versions"][-1]["locations"] = [
        {"locationId": "local", "kind": "original", "path": "raw/a.mp4", "size": len(good_bytes)},
        {"locationId": "local", "kind": "original", "path": "raw/a_backup.mp4", "size": len(good_bytes)},
    ]
    asset_library_index.save_index(index_path, idx_data)

    recovered_ctx = board_arrange.build_board_context(app, pid, project=project, workspace=workspace)
    assert len(recovered_ctx["plan"]["clips"]) == 1
    assert recovered_ctx["plan"]["clips"][0]["fingerprint"] == good_sha
    assert recovered_ctx["sources_by_media"][recovered_ctx["plan"]["clips"][0]["media_id"]] == copy2.resolve()


def test_c3_fix04_authorized_external_drive_media_works_end_to_end(tmp_path, monkeypatch):
    """Issue #4: Authorized external drive media outside media_root works from locate through preview and Kdenlive draft."""
    app, workspace, project, index_path = _make_app(tmp_path, monkeypatch)
    pid = project["id"]
    media_root = tmp_path / "media"

    # External drive outside media_root (same registration pattern as test_trip_text_open.py:398-424)
    ext_dir = tmp_path / "ext-drive-ssd"
    ext_clip = _make_video(ext_dir / "trip/ext_clip.mp4", duration_sec=4.0, color="green", freq_hz=550)
    ext_sha = file_sha256(ext_clip)
    ext_size = ext_clip.stat().st_size

    idx = asset_library_index.empty_index()
    idx, _ = asset_library_index.upsert_asset(idx, {
        "asset_id": "ext_a1", "title": "外接盘镜头", "category": "travel",
        "card_path": "assets/ext_a1.asset.md", "source_project": "trip", "source": "trip",
        "source_relative_path": "trip/ext_clip.mp4", "source_sha256": ext_sha, "sha256": ext_sha,
        "source_size": ext_size, "public_status": "internal", "tags": [], "uses": [], "cuts": [],
        "icloud_copy": None, "notes": "",
    })
    idx["assets"][0]["durationMs"] = 4000
    idx["assets"][0]["versions"][-1]["durationMs"] = 4000
    idx["assets"][0]["versions"][-1]["locations"] = [
        {"locationId": "ext-disk-1", "path": "trip/ext_clip.mp4", "kind": "original"}
    ]
    asset_library_index.save_index(index_path, idx)
    app.archive_roots = {"ext-disk-1": ext_dir}

    board = {
        "version": 1, "followsScript": 1, "seconds": 2.0, "missing": [], "due": [],
        "shots": [
            {"no": 1, "id": "S1", "planItemRef": "r1", "footageBindingId": "b1", "seconds": 2.0, "title": "外接镜",
             "asset": {"assetId": "ext_a1", "version": 1, "label": "外接盘镜头", "startMs": 500, "endMs": 2000, "by": "desk"}},
        ],
    }
    monkeypatch.setattr(storyboard, "read_shots", lambda *_a, **_kw: copy.deepcopy(board))

    ctx = board_arrange.build_board_context(app, pid, project=project, workspace=workspace)
    assert len(ctx["plan"]["clips"]) == 1
    assert ctx["plan"]["gaps"] == []
    assert ext_dir.resolve() in ctx["allowed_source_roots"]

    prev = generate_preview(
        workspace=workspace,
        plan=ctx["plan"],
        board_inputs=ctx["board_inputs"],
        sources_by_media=ctx["sources_by_media"],
        allowed_source_roots=ctx["allowed_source_roots"],
        project_id=pid,
        project_revision=project["revision"],
        plan_revision=2,
        media_root=media_root,
        width=160,
        height=90,
    )
    assert abs(prev["duration_sec"] - 1.5) <= 1 / 30 + 0.02

    # Unauthorized path outside media_root without allowed_source_roots must still be blocked
    with pytest.raises(DraftError, match="draft_failed"):
        generate_preview(
            workspace=workspace,
            plan=ctx["plan"],
            board_inputs=ctx["board_inputs"],
            sources_by_media=ctx["sources_by_media"],
            project_id=pid,
            project_revision=project["revision"],
            plan_revision=3,
            media_root=media_root,
            width=160,
            height=90,
        )

    # External copy listed before local copy: when external drive is offline/unmounted, falls through to valid local copy
    local_copy = workspace / "raw/local_copy.mp4"
    local_copy.parent.mkdir(parents=True, exist_ok=True)
    local_copy.write_bytes(ext_clip.read_bytes())
    idx["revision"] += 1
    idx["assets"][0]["versions"][-1]["locations"] = [
        {"locationId": "ext-disk-1", "path": "trip/ext_clip.mp4", "kind": "original"},
        {"locationId": "local", "path": "raw/local_copy.mp4", "kind": "original"},
    ]
    asset_library_index.save_index(index_path, idx)
    app.archive_roots = {"ext-disk-1": tmp_path / "offline-drive"}
    fallback_ctx = board_arrange.build_board_context(app, pid, project=project, workspace=workspace)
    assert len(fallback_ctx["plan"]["clips"]) == 1
    assert fallback_ctx["sources_by_media"][fallback_ctx["plan"]["clips"][0]["media_id"]] == local_copy.resolve()


def test_c3_fix05_replaced_local_asset_ignores_stale_footage_invalid_reason(tmp_path, monkeypatch):
    """Issue #5: Local replacement with footageReason=None is arranged even when raw footageInvalidReason remains."""
    app, workspace, project, index_path = _make_app(tmp_path, monkeypatch)
    pid = project["id"]
    clip_a = workspace / "raw/new_clip.mp4"
    clip_a.parent.mkdir(parents=True, exist_ok=True)
    clip_a.write_bytes(b"valid-local-replacement")
    _seed_index(index_path, [
        {"asset_id": "new_a", "path": clip_a, "rel": "raw/new_clip.mp4", "title": "新换素材", "duration_ms": 10000},
    ])

    board = {
        "version": 3, "followsScript": 1, "seconds": 6.0, "missing": [], "due": [],
        "shots": [
            {"no": 1, "id": "S1", "planItemRef": "r1", "footageBindingId": "b1",
             "footageInvalidReason": "withdrawn", "footageReason": None, "seconds": 2.0, "title": "撤回后换新",
             "asset": {"assetId": "new_a", "version": 1, "label": "新换素材", "startMs": 0, "endMs": 1500, "by": "user"}},
            {"no": 2, "id": "S2", "planItemRef": "r2", "footageBindingId": "b2",
             "footageInvalidReason": "superseded", "footageReason": None, "seconds": 2.0, "title": "换版后换新",
             "asset": {"assetId": "new_a", "version": 1, "label": "新换素材", "startMs": 1500, "endMs": 3000, "by": "user"}},
            {"no": 3, "id": "S3", "planItemRef": "r3", "footageBindingId": "b3",
             "footageInvalidReason": "out_of_range", "footageReason": None, "seconds": 2.0, "title": "超长后改起止",
             "asset": {"assetId": "new_a", "version": 1, "label": "新换素材", "startMs": 3000, "endMs": 4500, "by": "user"}},
        ],
    }
    monkeypatch.setattr(storyboard, "read_shots", lambda *_a, **_kw: copy.deepcopy(board))

    ctx = board_arrange.build_board_context(app, pid, project=project, workspace=workspace)
    assert [c["shot_no"] for c in ctx["plan"]["clips"]] == [1, 2, 3]
    assert ctx["plan"]["gaps"] == []
    assert ctx["plan"]["metrics"]["total_duration_ms"] == 4500


def test_c3_fix06_concat_preserves_trailing_gap_and_verifies_real_duration(tmp_path, monkeypatch):
    """Issue #6: Concat fills trailing gap with muted black clip and readback rejects truncated duration."""
    from edit_backends.editors import concat_adapter

    app, workspace, project, index_path = _make_app(tmp_path, monkeypatch)
    pid = project["id"]
    media_root = tmp_path / "media"
    vid1 = _make_video(workspace / "raw/v1.mp4", duration_sec=5.0, color="red", freq_hz=440)
    vid2 = _make_video(workspace / "raw/v2.mp4", duration_sec=5.0, color="green", freq_hz=660)
    _seed_index(index_path, [
        {"asset_id": "v1", "path": vid1, "rel": "raw/v1.mp4", "title": "红镜", "duration_ms": 5000},
        {"asset_id": "v2", "path": vid2, "rel": "raw/v2.mp4", "title": "绿镜", "duration_ms": 5000},
    ])

    board = {
        "version": 1, "followsScript": 1, "seconds": 6.0, "missing": [1, 3, 5], "due": [],
        "shots": [
            {"no": 1, "id": "S1", "planItemRef": "r1", "footageBindingId": "b1", "footageReason": "withdrawn", "seconds": 1.0, "title": "首缺", "asset": None},
            {"no": 2, "id": "S2", "planItemRef": "r2", "footageBindingId": "b2", "seconds": 2.0, "title": "实镜一",
             "asset": {"assetId": "v1", "version": 1, "label": "红镜", "startMs": 1000, "endMs": 2500, "by": "desk"}},
            {"no": 3, "id": "S3", "planItemRef": "r3", "footageBindingId": "b3", "footageReason": "superseded", "seconds": 1.2, "title": "中缺", "asset": None},
            {"no": 4, "id": "S4", "planItemRef": "r4", "footageBindingId": "b4", "seconds": 2.0, "title": "实镜二",
             "asset": {"assetId": "v2", "version": 1, "label": "绿镜", "startMs": 500, "endMs": 1500, "by": "desk"}},
            {"no": 5, "id": "S5", "planItemRef": "r5", "footageBindingId": "b5", "footageReason": "out_of_range", "seconds": 1.3, "title": "尾缺", "asset": None},
        ],
    }
    monkeypatch.setattr(storyboard, "read_shots", lambda *_a, **_kw: copy.deepcopy(board))
    ctx = board_arrange.build_board_context(app, pid, project=project, workspace=workspace)
    plan = ctx["plan"]
    assert plan["metrics"]["total_duration_ms"] == 6000

    fake_app = tmp_path / "Concat.app"
    (fake_app / "Contents/MacOS").mkdir(parents=True)
    binary = fake_app / "Contents/MacOS/concat"
    binary.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    binary.chmod(0o755)
    monkeypatch.setenv("CONTENT_OS_CONCAT_APP", str(fake_app))

    def _make_fake_mcp(*, truncate_duration: float | None = None):
        class _FakeMCP:
            def __init__(self, *args, **kwargs):
                self.media_rows: list[dict] = []
                self.clips: list[dict] = []
                self.clip_seq = 0
                self.track_seq = 1

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def call(self, tool, args, **kwargs):
                if tool == "project_create":
                    proj = Path(args["location"]) / args["name"]
                    proj.mkdir(parents=True, exist_ok=True)
                    (proj / "concat.json").write_text('{"ok":true}\n', encoding="utf-8")
                    return {"timeline": {"tracks": [{"id": "t0", "index": 0}], "clips": [], "duration": 0.0}, "media": []}
                if tool == "media_import":
                    mid = f"m{len(self.media_rows) + 1}"
                    probe = json.loads(_run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", args["file"]]))
                    dur = float(probe["format"]["duration"])
                    self.media_rows.append({"id": mid, "path": args["file"], "duration": dur})
                    return {"createdId": mid, "media": list(self.media_rows)}
                if tool == "track_add":
                    self.track_seq += 1
                    return {"createdId": f"t{self.track_seq}"}
                if tool == "clip_add":
                    self.clip_seq += 1
                    cid = f"c{self.clip_seq}"
                    mdur = next(m["duration"] for m in self.media_rows if m["id"] == args["mediaId"])
                    self.clips.append({
                        "id": cid, "kind": "video", "track": args["trackId"], "media": args["mediaId"],
                        "start": float(args["start"]), "end": float(args["start"]) + mdur,
                        "duration": mdur, "sourceStart": 0.0, "muted": False,
                    })
                    return {"createdId": cid}
                if tool == "clip_trim":
                    c = next(x for x in self.clips if x["id"] == args["clipId"])
                    delta = float(args["delta"])
                    if args["edge"] == "end":
                        c["end"] += delta
                        c["duration"] = c["end"] - c["start"]
                    else:
                        c["sourceStart"] += delta
                        c["start"] += delta
                        c["duration"] = c["end"] - c["start"]
                    return {"ok": True}
                if tool == "clips_move":
                    for mv in args["moves"]:
                        c = next(x for x in self.clips if x["id"] == mv["clipId"])
                        c["start"] = float(mv["start"])
                        c["end"] = c["start"] + c["duration"]
                    return {"ok": True}
                if tool == "clip_update":
                    c = next(x for x in self.clips if x["id"] == args["clipId"])
                    c.update(args.get("patch") or {})
                    return {"ok": True}
                if tool in ("project_save", "project_close"):
                    return {"ok": True}
                if tool == "timeline_read":
                    total = max((c["end"] for c in self.clips), default=0.0)
                    if truncate_duration is not None:
                        total = truncate_duration
                    return {
                        "project": {"fps": 30, "width": 160, "height": 90},
                        "media": list(self.media_rows),
                        "timeline": {
                            "duration": round(total, 6),
                            "tracks": [{"id": "t0", "index": 0}],
                            "clips": list(self.clips),
                        },
                    }
                raise AssertionError(f"unexpected tool {tool}")

        return _FakeMCP

    monkeypatch.setattr(concat_adapter, "ConcatMCP", _make_fake_mcp())
    res = generate_draft(
        workspace=workspace,
        plan=plan,
        board_inputs=ctx["board_inputs"],
        sources_by_media=ctx["sources_by_media"],
        project_id=pid,
        project_revision=project["revision"],
        plan_revision=2,
        editor_choice={"editor": "concat", "method": "external"},
        media_root=media_root,
        width=160,
        height=90,
    )
    rec = json.loads(Path(res["receipt_path"]).read_text(encoding="utf-8"))
    assert abs(rec["readback"]["duration"] - 6.0) <= 1 / 30 + 0.002
    assert [p["slot"] for p in rec["readback"]["pictures"]] == [2, 4]
    assert rec["readback"].get("trailing_gap_filled") is True

    # Negative check: truncated Concat timeline duration (4.7s vs 6.0s) must fail draft even if preview is 6.0s
    monkeypatch.setattr(concat_adapter, "ConcatMCP", _make_fake_mcp(truncate_duration=4.7))
    with pytest.raises(DraftError, match="draft_failed"):
        generate_draft(
            workspace=workspace,
            plan=plan,
            board_inputs=ctx["board_inputs"],
            sources_by_media=ctx["sources_by_media"],
            project_id=pid,
            project_revision=project["revision"],
            plan_revision=3,
            editor_choice={"editor": "concat", "method": "external"},
            media_root=media_root,
            width=160,
            height=90,
        )


def test_c3_fix07_preview_av_sync_exact_after_ten_half_frame_clips(tmp_path, monkeypatch):
    """Issue #7: 10 repeated 1050ms clips + 11th distinct clip -> frame cut and audio onset both at 10.500s (<=1 frame)."""
    app, workspace, project, index_path = _make_app(tmp_path, monkeypatch)
    pid = project["id"]
    media_root = tmp_path / "media"
    red_vid = _make_video(workspace / "raw/red.mp4", duration_sec=3.0, color="red", freq_hz=440)
    green_vid = _make_video(workspace / "raw/green.mp4", duration_sec=3.0, color="green", freq_hz=880)
    _seed_index(index_path, [
        {"asset_id": "red", "path": red_vid, "rel": "raw/red.mp4", "title": "红", "duration_ms": 3000},
        {"asset_id": "green", "path": green_vid, "rel": "raw/green.mp4", "title": "绿", "duration_ms": 3000},
    ])

    shots = [
        {"no": i, "id": f"S{i}", "planItemRef": f"r{i}", "footageBindingId": f"b{i}", "seconds": 1.05, "title": f"红{i}",
         "asset": {"assetId": "red", "version": 1, "label": "红", "startMs": 0, "endMs": 1050, "by": "desk"}}
        for i in range(1, 11)
    ]
    shots.append(
        {"no": 11, "id": "S11", "planItemRef": "r11", "footageBindingId": "b11", "seconds": 1.0, "title": "绿11",
         "asset": {"assetId": "green", "version": 1, "label": "绿", "startMs": 0, "endMs": 1000, "by": "desk"}}
    )
    board = {"version": 1, "followsScript": 1, "seconds": 11.5, "missing": [], "due": [], "shots": shots}
    monkeypatch.setattr(storyboard, "read_shots", lambda *_a, **_kw: copy.deepcopy(board))

    ctx = board_arrange.build_board_context(app, pid, project=project, workspace=workspace)
    assert ctx["plan"]["clips"][10]["timeline_start_ms"] == 10500
    assert ctx["plan"]["metrics"]["total_duration_ms"] == 11500

    prev = generate_preview(
        workspace=workspace,
        plan=ctx["plan"],
        board_inputs=ctx["board_inputs"],
        sources_by_media=ctx["sources_by_media"],
        project_id=pid,
        project_revision=project["revision"],
        plan_revision=2,
        media_root=media_root,
        width=160,
        height=90,
    )
    video_cut_sec, audio_onset_sec = _probe_video_and_audio_transition(Path(prev["directory"]) / "preview.mp4", fps=30)
    assert abs(video_cut_sec - 10.500) <= 1 / 30 + 1e-6, f"video cut drifted to {video_cut_sec:.4f}s"
    assert abs(audio_onset_sec - 10.500) <= 1 / 30 + 1e-6, f"audio onset drifted to {audio_onset_sec:.4f}s"
    assert abs(video_cut_sec - audio_onset_sec) <= 1 / 30 + 1e-6


def test_c3_fix08_mode_switch_replay_and_live_digest_consistency(tmp_path, monkeypatch):
    """Issue #8: Mode switch replays return same job idempotently, and only live submit-time digest is accepted."""
    app, workspace, project, index_path = _make_app(tmp_path, monkeypatch)
    pid = project["id"]
    clip_a = workspace / "travel/clip1.mp4"
    clip_a.parent.mkdir(parents=True, exist_ok=True)
    clip_a.write_bytes(b"local-shot-video")
    song_file = tmp_path / "media/library/music/song-a/track.wav"
    song_file.parent.mkdir(parents=True, exist_ok=True)
    song_file.write_bytes(b"music-bytes")
    write_json_atomic(workspace / "ai-analysis/media-manifest.json", {
        "items": [{"media_id": "m1", "relative_path": "travel/clip1.mp4", "media_type": "video", "has_audio": True}],
    })
    write_json_atomic(workspace / "ai-analysis/shots/shots.json", {
        "shots": [{
            "id": "S0001", "media_id": "m1", "kind": "video", "scene": "travel",
            "source_relative_path": "travel/clip1.mp4", "start_sec": 0.0, "end_sec": 20.0,
            "duration_sec": 20.0, "status": "selected", "frames": [],
        }],
        "run_status": "complete",
        "hook_candidates": [],
    })
    cur_shots = app.media_review.shots(pid)
    app.media_review.decide(pid, {"expectedVersion": cur_shots["version"], "confirm": True})
    _seed_index(index_path, [
        {"asset_id": "asset_a", "path": clip_a, "rel": "travel/clip1.mp4", "title": "山路", "duration_ms": 20000},
    ])
    beats = [round(i * 0.5, 3) for i in range(120)]
    beat_map = {
        "track_id": "song-a", "title": "曲", "duration_seconds": 60.0, "bpm": 120, "meter": 4,
        "beats": beats, "downbeats": beats[::4], "beat_energy": [0.5] * len(beats),
        "sections": [{"start": 0.0, "end": 60.0, "kind": "build"}], "registry_version": 1,
    }
    board_ref = {
        "version": 1, "followsScript": 1, "seconds": 3.0, "missing": [], "due": [],
        "shots": [
            {"no": 1, "id": "L1", "seconds": 3.0, "title": "本地镜",
             "asset": {"assetId": "asset_a", "version": 1, "label": "山路", "startMs": 1000, "endMs": 3000, "by": "user"}},
        ],
    }
    monkeypatch.setattr(storyboard, "read_shots", lambda *_a, **_kw: copy.deepcopy(board_ref))

    # Part A: music -> board replay while still queued (start_jobs=False)
    service = RoughcutService(app, beat_loader=lambda _tid, **_kw: copy.deepcopy(beat_map), start_jobs=False)
    service.music_resolver = lambda _tid: song_file
    service.preview_renderer = _fake_board_preview
    app.roughcut = service
    try:
        st0 = service.state(pid)
        assert st0["mode"] == "music"
        req_to_board = {
            "expectedRevision": st0["revision"],
            "projectRevision": st0["project_revision"],
            "selectionDigest": st0["source_summary"]["selection_digest"],
            "command": {"type": "arrange_board"},
        }
        r1 = service.command(pid, req_to_board)
        r2 = service.command(pid, req_to_board)
        assert r2["job_id"] == r1["job_id"]

        # Finish board arrange manually by running job inline
        import threading
        service._run_job(r1["job_id"], threading.Event())
        board_ready = service.state(pid)
        assert board_ready["mode"] == "board" and board_ready["status"] == "ready"
        old_board_digest = board_ready["input_binding"]["selection_digest"]

        # Edit board span -> live board digest changes from old_board_digest to new_board_digest
        board_ref["shots"][0]["asset"]["endMs"] = 3500
        refreshed = service.state(pid)
        new_board_digest = refreshed["source_summary"]["selection_digest"]
        assert new_board_digest != old_board_digest

        # Stale saved board digest must be rejected when switching to music
        with pytest.raises(RoughcutError, match="roughcut_inputs_stale"):
            service.command(pid, {
                "expectedRevision": refreshed["revision"],
                "projectRevision": refreshed["project_revision"],
                "selectionDigest": old_board_digest,
                "command": {"type": "select_music", "track_ids": ["song-a"]},
            })

        # Fresh live board digest is accepted AND replaying while queued returns same job_id
        req_to_music = {
            "expectedRevision": refreshed["revision"],
            "projectRevision": refreshed["project_revision"],
            "selectionDigest": new_board_digest,
            "command": {"type": "select_music", "track_ids": ["song-a"]},
        }
        m1 = service.command(pid, req_to_music)
        m2 = service.command(pid, req_to_music)
        assert m2["job_id"] == m1["job_id"]
    finally:
        service.close()


def test_c3_fix09_rearrange_inflight_reports_arranging_not_failed(tmp_path, monkeypatch):
    """Issue #9: Re-arranging an already published board keeps status queued/arranging instead of failing as stale."""
    import threading

    app, workspace, project, index_path = _make_app(tmp_path, monkeypatch)
    pid = project["id"]
    clip_a = workspace / "raw/a.mp4"
    clip_a.parent.mkdir(parents=True, exist_ok=True)
    clip_a.write_bytes(b"synth-a")
    _seed_index(index_path, [
        {"asset_id": "a1", "path": clip_a, "rel": "raw/a.mp4", "title": "片", "duration_ms": 8000},
    ])
    board = {
        "version": 1, "followsScript": 1, "seconds": 2.0, "missing": [], "due": [],
        "shots": [
            {"no": 1, "id": "S1", "planItemRef": "r1", "footageBindingId": "b1", "seconds": 2.0, "title": "一",
             "asset": {"assetId": "a1", "version": 1, "label": "片", "startMs": 0, "endMs": 2000, "by": "desk"}},
        ],
    }
    monkeypatch.setattr(storyboard, "read_shots", lambda *_a, **_kw: copy.deepcopy(board))

    service = RoughcutService(app, start_jobs=False)
    service.preview_renderer = _fake_board_preview
    app.roughcut = service
    try:
        st0 = service.state(pid)
        c1 = service.command(pid, {
            "expectedRevision": st0["revision"],
            "projectRevision": st0["project_revision"],
            "selectionDigest": st0["source_summary"]["selection_digest"],
            "command": {"type": "arrange_board"},
        })
        service._run_job(c1["job_id"], threading.Event())
        ready = service.state(pid)
        assert ready["status"] == "ready"
        assert ready["input_binding"]["edl_digest"] is not None

        # Trigger re-arrange with identical inputs; job remains queued (edl_digest is None on new binding)
        c2 = service.command(pid, {
            "expectedRevision": ready["revision"],
            "projectRevision": ready["project_revision"],
            "selectionDigest": ready["source_summary"]["selection_digest"],
            "command": {"type": "arrange_board"},
        })
        assert c2["status"] == "queued"

        inflight_state = service.state(pid)
        assert inflight_state["status"] == "queued"
        assert inflight_state["failure"] is None

        code, show_resp = _call_desk(app, "cut.show", {"projectId": pid})
        assert code == 200 and show_resp["ok"] is True
        assert show_resp["data"]["stage"] == "arranging"
        assert show_resp["data"]["reason"] is None

        steps = {s["id"]: s for s in desk_steps(app, project)["steps"]}
        assert steps["cut"]["note"] == "正在排"
    finally:
        service.close()


def test_c3_fix10_discriminated_union_rejects_mixed_schema_and_corrupt_store(tmp_path, monkeypatch):
    """Issue #10: Mode discriminates full schema and store shape; mixed or incomplete persisted records fail as unreadable."""
    from studio.constants import SCHEMAS
    from studio.roughcut.store import validate

    # 1. Schema: music ready example with board input_binding must be rejected
    music_example = copy.deepcopy(SCHEMAS["roughcut-api.schema.json"]["$defs"]["state_response"]["examples"][0])
    validate("state_response", music_example)
    mixed_example = copy.deepcopy(music_example)
    mixed_example["input_binding"] = {
        "mode": "board",
        "project_revision": 7,
        "board_digest": "a" * 64,
        "selection_digest": "a" * 64,
        "editor_choice_revision": None,
        "edl_digest": None,
    }
    with pytest.raises(RoughcutError):
        validate("state_response", mixed_example)

    # 2. Store: mixed selection/published and missing board_inputs/playback must raise roughcut_state_unreadable
    app, workspace, project, index_path = _make_app(tmp_path, monkeypatch)
    pid = project["id"]
    clip_a = workspace / "raw/a.mp4"
    clip_a.parent.mkdir(parents=True, exist_ok=True)
    clip_a.write_bytes(b"synth-a")
    _seed_index(index_path, [
        {"asset_id": "a1", "path": clip_a, "rel": "raw/a.mp4", "title": "片", "duration_ms": 8000},
    ])
    board = {
        "version": 1, "followsScript": 1, "seconds": 2.0, "missing": [], "due": [],
        "shots": [
            {"no": 1, "id": "S1", "planItemRef": "r1", "footageBindingId": "b1", "seconds": 2.0, "title": "一",
             "asset": {"assetId": "a1", "version": 1, "label": "片", "startMs": 0, "endMs": 2000, "by": "desk"}},
        ],
    }
    monkeypatch.setattr(storyboard, "read_shots", lambda *_a, **_kw: copy.deepcopy(board))

    service = RoughcutService(app, start_jobs=True)
    service.preview_renderer = _fake_board_preview
    app.roughcut = service
    try:
        st = service.state(pid)
        cmd = service.command(pid, {
            "expectedRevision": st["revision"],
            "projectRevision": st["project_revision"],
            "selectionDigest": st["source_summary"]["selection_digest"],
            "command": {"type": "arrange_board"},
        })
        assert _wait_job(service, cmd["job_id"])["status"] == "done"

        state_file = service.store.state_path(pid)
        saved_board_record = json.loads(state_file.read_text(encoding="utf-8"))

        # Corrupt A: remove both playback and board_inputs from board published record
        corrupt_missing_keys = copy.deepcopy(saved_board_record)
        corrupt_missing_keys["published"].pop("playback", None)
        corrupt_missing_keys["published"].pop("board_inputs", None)
        state_file.write_text(json.dumps(corrupt_missing_keys), encoding="utf-8")
        service.store.validated_states.clear()
        with pytest.raises(RoughcutError, match="roughcut_state_unreadable"):
            service.store.read_state(pid)

        # Corrupt B: music selection paired with board published record
        corrupt_mixed = copy.deepcopy(saved_board_record)
        corrupt_mixed["selection"] = {
            "playlist": [], "preset_id": "trip", "preset_revision": 1,
            "technique_overrides": {}, "occurrence_overrides": {}, "swap_positions": {},
        }
        state_file.write_text(json.dumps(corrupt_mixed), encoding="utf-8")
        service.store.validated_states.clear()
        with pytest.raises(RoughcutError, match="roughcut_state_unreadable"):
            service.store.read_state(pid)

        # Corrupt C: board selection paired with music published record (review/c3.md #10 reverse repro)
        corrupt_reverse = copy.deepcopy(saved_board_record)
        corrupt_reverse["published"]["plan"] = copy.deepcopy(music_example["plan"])
        corrupt_reverse["published"]["binding"] = copy.deepcopy(music_example["input_binding"])
        corrupt_reverse["published"]["preset"] = {
            "id": "trip", "revision": 1, "origin": "builtin", "base_preset_id": None,
            "name": "旅行", "category": "旅行", "description": "desc",
            "recipe": {"beats_per_cut": 4, "techniques": [], "order": "chronological"},
            "overrides": {}, "created_at": None,
        }
        corrupt_reverse["published"].pop("board_inputs", None)
        state_file.write_text(json.dumps(corrupt_reverse), encoding="utf-8")
        service.store.validated_states.clear()
        with pytest.raises(RoughcutError, match="roughcut_state_unreadable"):
            service.store.read_state(pid)
    finally:
        service.close()


def test_c3_fix11_board_mode_ignores_corrupt_builtin_presets(tmp_path, monkeypatch):
    """Issue #11: Board mode never reads beat-cut builtin presets; corrupt presets only affect music mode."""
    app, workspace, project, index_path = _make_app(tmp_path, monkeypatch)
    pid = project["id"]
    clip_a = workspace / "raw/a.mp4"
    clip_a.parent.mkdir(parents=True, exist_ok=True)
    clip_a.write_bytes(b"synth-a")
    _seed_index(index_path, [
        {"asset_id": "a1", "path": clip_a, "rel": "raw/a.mp4", "title": "片", "duration_ms": 8000},
    ])
    board = {
        "version": 1, "followsScript": 1, "seconds": 2.0, "missing": [], "due": [],
        "shots": [
            {"no": 1, "id": "S1", "planItemRef": "r1", "footageBindingId": "b1", "seconds": 2.0, "title": "一",
             "asset": {"assetId": "a1", "version": 1, "label": "片", "startMs": 0, "endMs": 2000, "by": "desk"}},
        ],
    }
    monkeypatch.setattr(storyboard, "read_shots", lambda *_a, **_kw: copy.deepcopy(board))

    service = RoughcutService(app, start_jobs=False)
    app.roughcut = service
    # Simulate missing item in builtin presets config
    monkeypatch.setattr(service, "_config", lambda: (_ for _ in ()).throw(RoughcutError("builtin_presets_invalid")))
    try:
        st = service.state(pid)
        assert st["mode"] == "board"
        code, show_resp = _call_desk(app, "cut.show", {"projectId": pid})
        assert code == 200 and show_resp["ok"] is True
        assert show_resp["data"]["mode"] == "board"
        assert show_resp["data"]["presets"] is None

        # Switch to a legacy music-default project -> corrupt builtin presets STILL fails music mode
        proj_music = app.store.create_project(title="纯音乐", local_workspace=str(workspace))
        monkeypatch.setattr(storyboard, "read_shots", lambda *_a, **_kw: {"version": 1, "shots": []})
        with pytest.raises(RoughcutError, match="builtin_presets_invalid"):
            service.state(proj_music["id"])
        code_m, _ = _call_desk(app, "cut.show", {"projectId": proj_music["id"]})
        assert code_m == 503
    finally:
        service.close()


def test_c3_fix12_gap_sources_cleaned_on_preview_fail_cancel_and_guide_replace(tmp_path, monkeypatch):
    """Issue #12: Temporary gap-sources are cleaned on preview success/fail/cancel; guide packs keep them until replaced."""
    from studio.roughcut import drafts as drafts_mod

    app, workspace, project, index_path = _make_app(tmp_path, monkeypatch)
    pid = project["id"]
    media_root = tmp_path / "media"
    vid1 = _make_video(workspace / "raw/v1.mp4", duration_sec=4.0, color="red", freq_hz=440)
    _seed_index(index_path, [
        {"asset_id": "v1", "path": vid1, "rel": "raw/v1.mp4", "title": "红", "duration_ms": 4000},
    ])
    board = {
        "version": 1, "followsScript": 1, "seconds": 4.0, "missing": [1, 3], "due": [],
        "shots": [
            {"no": 1, "id": "S1", "planItemRef": "r1", "footageBindingId": "b1", "footageReason": "withdrawn", "seconds": 1.0, "title": "首缺", "asset": None},
            {"no": 2, "id": "S2", "planItemRef": "r2", "footageBindingId": "b2", "seconds": 2.0, "title": "实镜",
             "asset": {"assetId": "v1", "version": 1, "label": "红", "startMs": 0, "endMs": 2000, "by": "desk"}},
            {"no": 3, "id": "S3", "planItemRef": "r3", "footageBindingId": "b3", "footageReason": "out_of_range", "seconds": 1.0, "title": "尾缺", "asset": None},
        ],
    }
    monkeypatch.setattr(storyboard, "read_shots", lambda *_a, **_kw: copy.deepcopy(board))
    ctx = board_arrange.build_board_context(app, pid, project=project, workspace=workspace)
    plan = ctx["plan"]

    # 1. Standalone preview cleans gap-sources on success (repeated runs leave zero gap-sources)
    for rev in (2, 3):
        prev = generate_preview(
            workspace=workspace, plan=plan, board_inputs=ctx["board_inputs"],
            sources_by_media=ctx["sources_by_media"], project_id=pid,
            project_revision=project["revision"], plan_revision=rev,
            media_root=media_root, width=160, height=90,
        )
        assert not (Path(prev["directory"]) / "gap-sources").exists()

    # 2. External Kdenlive draft also cleans gap-sources
    kd = generate_draft(
        workspace=workspace, plan=plan, board_inputs=ctx["board_inputs"],
        sources_by_media=ctx["sources_by_media"], project_id=pid,
        project_revision=project["revision"], plan_revision=4,
        editor_choice={"editor": "otio_kdenlive", "method": "external"},
        media_root=media_root, width=160, height=90,
    )
    assert not (Path(kd["directory"]) / "gap-sources").exists()

    # 3. Failed preview cleans gap-sources
    orig_exec = drafts_mod.execute_plan
    monkeypatch.setattr(drafts_mod, "execute_plan", lambda _p: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(DraftError) as exc_info:
        generate_preview(
            workspace=workspace, plan=plan, board_inputs=ctx["board_inputs"],
            sources_by_media=ctx["sources_by_media"], project_id=pid,
            project_revision=project["revision"], plan_revision=5,
            media_root=media_root, width=160, height=90,
        )
    failed_dir = Path(exc_info.value.receipt_path).parent
    assert not (failed_dir / "gap-sources").exists()
    monkeypatch.setattr(drafts_mod, "execute_plan", orig_exec)

    # 4. Guide handoff pack keeps gap-sources while active, cleans when replaced by a newer guide draft
    app._video_editor_choice = lambda _pid: {"editor": "otio_kdenlive", "method": "guide", "revision": 1}
    service = RoughcutService(app, start_jobs=True)
    app.roughcut = service
    try:
        st = service.state(pid)
        c1 = service.command(pid, {
            "expectedRevision": st["revision"],
            "projectRevision": st["project_revision"],
            "selectionDigest": st["source_summary"]["selection_digest"],
            "command": {"type": "arrange_board"},
        })
        assert _wait_job(service, c1["job_id"])["status"] == "done"
        ready = service.state(pid)

        d1 = service.draft(pid, {
            "expectedRevision": ready["revision"],
            "projectRevision": ready["project_revision"],
            "editorChoiceRevision": 1,
            "edlDigest": ready["input_binding"]["edl_digest"],
        })
        assert _wait_job(service, d1["job_id"])["status"] == "done"
        rec1 = service.store.read_state(pid)
        guide1_root = workspace / next(iter(rec1["draft_published"]["artifact_index"].values()))["allowed_root"]
        assert (guide1_root / "gap-sources").is_dir()
        handoff_pack.validate(guide1_root / f"edit-handoff/{project['revision']}/manifest.json")

        # Cancelled guide draft cleans its own gap-sources while keeping active guide1 intact
        import threading
        cancelled_dir_holder: list[Path] = []
        orig_gen_draft = drafts_mod.generate_draft
        cancel_ev = threading.Event()

        def _cancelling_guide_draft(**kwargs):
            out = orig_gen_draft(**kwargs)
            cancelled_dir_holder.append(Path(out["directory"]))
            assert (Path(out["directory"]) / "gap-sources").is_dir()
            cancel_ev.set()
            return out

        service_cancel = RoughcutService(app, start_jobs=False)
        service_cancel.draft_generator = _cancelling_guide_draft
        try:
            ready_c = service_cancel.state(pid)
            dc = service_cancel.draft(pid, {
                "expectedRevision": ready_c["revision"],
                "projectRevision": ready_c["project_revision"],
                "editorChoiceRevision": 1,
                "edlDigest": ready_c["input_binding"]["edl_digest"],
            })
            service_cancel._run_job(dc["job_id"], cancel_ev)
            assert len(cancelled_dir_holder) == 1
            assert not (cancelled_dir_holder[0] / "gap-sources").exists()
            assert (guide1_root / "gap-sources").is_dir()
        finally:
            service_cancel.close()

        # Generate a second guide draft to replace guide1 -> guide1's gap-sources must be cleaned, guide2's kept
        ready2 = service.state(pid)
        d2 = service.draft(pid, {
            "expectedRevision": ready2["revision"],
            "projectRevision": ready2["project_revision"],
            "editorChoiceRevision": 1,
            "edlDigest": ready2["input_binding"]["edl_digest"],
        })
        assert _wait_job(service, d2["job_id"])["status"] == "done"
        rec2 = service.store.read_state(pid)
        guide2_root = workspace / next(iter(rec2["draft_published"]["artifact_index"].values()))["allowed_root"]
        assert guide2_root != guide1_root
        # The job reports done before the worker finishes cleaning the previous guide.
        _wait_for_removal(guide1_root / "gap-sources")
        assert not (guide1_root / "gap-sources").exists()
        assert (guide2_root / "gap-sources").is_dir()
        handoff_pack.validate(guide2_root / f"edit-handoff/{project['revision']}/manifest.json")
    finally:
        service.close()


def test_c5_missing_storyboard_reader_and_index_errors_fail_loudly(tmp_path, monkeypatch):
    """BE-11: Unwired app.read_storyboard_shots, ScriptSheetError, and corrupt index fail loudly instead of empty board."""
    app, workspace, project, index_path = _make_app(tmp_path, monkeypatch)
    pid = project["id"]

    # 1. Missing or non-callable read_storyboard_shots raises roughcut_state_unreadable (never empty board).
    broken_app = type("BrokenApp", (), {"store": app.store, "asset_index_path": index_path})()
    with pytest.raises(RoughcutError, match="roughcut_state_unreadable"):
        board_arrange.build_board_context(broken_app, pid, project=project, workspace=workspace)

    # Project with storyboard document also fails loudly in detect_board_default instead of returning False.
    project_with_board = {**project, "documents": {**project.get("documents", {}), sheet_constants.BOARD_DOC: {"blocks": []}}}
    with pytest.raises(RoughcutError, match="roughcut_state_unreadable"):
        board_arrange.detect_board_default(broken_app, pid, project=project_with_board)

    # 2. ScriptSheetError translation via StudioApplication.read_storyboard_shots.
    monkeypatch.setattr(
        storyboard,
        "read_shots",
        lambda *_a, **_kw: (_ for _ in ()).throw(ScriptSheetError(404, "project_not_found", "找不到作品")),
    )
    with pytest.raises(RoughcutError, match="project_not_found"):
        board_arrange.build_board_context(app, pid, project=project, workspace=workspace)

    monkeypatch.setattr(
        storyboard,
        "read_shots",
        lambda *_a, **_kw: (_ for _ in ()).throw(ScriptSheetError(503, "board_overlay_unreadable", "分镜读不了")),
    )
    with pytest.raises(RoughcutError, match="roughcut_state_unreadable"):
        board_arrange.build_board_context(app, pid, project=project, workspace=workspace)

    # 3. Uninitialized index file yields missing gap; corrupt index JSON raises roughcut_state_unreadable (BE-11).
    sample_board = {
        "version": 1,
        "followsScript": 1,
        "seconds": 2.0,
        "missing": [],
        "due": [],
        "shots": [
            {
                "no": 1,
                "id": "S1",
                "planItemRef": "r1",
                "footageBindingId": "b1",
                "seconds": 2.0,
                "title": "一",
                "asset": {"assetId": "a1", "version": 1, "label": "片", "startMs": 0, "endMs": 2000, "by": "desk"},
            },
        ],
    }
    monkeypatch.setattr(storyboard, "read_shots", lambda *_a, **_kw: copy.deepcopy(sample_board))
    assert not index_path.exists()
    ctx_uninit = board_arrange.build_board_context(app, pid, project=project, workspace=workspace)
    assert ctx_uninit["plan"]["clips"] == []
    assert ctx_uninit["plan"]["gaps"][0]["reason_code"] == "missing"

    index_path.parent.mkdir(parents=True, exist_ok=True)
    index_path.write_text("{corrupt-json", encoding="utf-8")
    with pytest.raises(RoughcutError, match="roughcut_state_unreadable"):
        board_arrange.build_board_context(app, pid, project=project, workspace=workspace)


def test_c6_known_reason_codes_ignore_row_note_and_unknown_uses_note(tmp_path, monkeypatch):
    """Known reason codes always use _FALLBACK_REASONS; row note is only used for unknown codes."""
    from scripts.intake import inbox_frame
    from tests.test_storyboard_table import (
        _asset_entry_with_versions,
        _version_entry,
        _write_asset_index,
        _write_media_clip,
    )

    app, workspace, project, _index_path = _make_app(tmp_path, monkeypatch)
    media_root = tmp_path / "media"
    short_clip_path = _write_media_clip(media_root, "clips/short.mp4", size=1024)
    short_clip_path.write_bytes(b"S" * 1024)
    fp_short = file_sha256(short_clip_path)
    fp_offline = hashlib.sha256(b"c6-offline").hexdigest()
    fp_missing = hashlib.sha256(b"c6-missing").hexdigest()
    monkeypatch.setattr(inbox_frame, "_resolve_external_root", lambda _app, _loc_id: None)

    _write_asset_index(
        app.asset_index_path,
        [
            _asset_entry_with_versions(
                "clip-missing", "移走素材",
                [_version_entry(1, fp_missing, duration_ms=10000, size=1024, locations=[
                    {"locationId": "local", "kind": "original", "path": "clips/moved-away.mp4"},
                ])],
            ),
            _asset_entry_with_versions(
                "clip-short", "短片素材",
                [_version_entry(1, fp_short, duration_ms=3000, size=1024, locations=[
                    {"locationId": "local", "kind": "original", "path": "clips/short.mp4"},
                ])],
            ),
            _asset_entry_with_versions(
                "clip-offline", "离线素材",
                [_version_entry(1, fp_offline, duration_ms=10000, size=1024, locations=[
                    {"locationId": "ext-drive-1", "kind": "original", "path": "ext/offline.mp4"},
                ])],
            ),
        ],
        revision=2,
    )

    note = "还没对上"
    board = {
        "version": 1,
        "followsScript": 1,
        "seconds": 10.0,
        "missing": [1, 2, 3, 4, 5],
        "due": [],
        "shots": [
            {
                "no": 1, "id": "S1", "planItemRef": "r1", "footageBindingId": "b1",
                "seconds": 2.0, "title": "原片移走", "note": note,
                "asset": {"assetId": "clip-missing", "version": 1, "label": "移走素材", "startMs": 0, "endMs": 2000, "by": "desk"},
            },
            {
                "no": 2, "id": "S2", "planItemRef": "r2", "footageBindingId": "b2",
                "seconds": 2.0, "title": "超出片长", "note": note,
                "asset": {"assetId": "clip-short", "version": 1, "label": "短片素材", "startMs": 1000, "endMs": 5000, "by": "desk"},
            },
            {
                "no": 3, "id": "S3", "planItemRef": "r3", "footageBindingId": "b3",
                "footageInvalidReason": "withdrawn", "footageReason": "withdrawn",
                "seconds": 2.0, "title": "已撤回", "asset": None, "note": note,
            },
            {
                "no": 4, "id": "S4", "planItemRef": "r4", "footageBindingId": "b4",
                "footageInvalidReason": "superseded", "footageReason": "superseded",
                "seconds": 2.0, "title": "已换新版", "asset": None, "note": note,
            },
            {
                "no": 5, "id": "S5", "planItemRef": "r5", "footageBindingId": "b5",
                "seconds": 2.0, "title": "盘没插", "note": note,
                "asset": {"assetId": "clip-offline", "version": 1, "label": "离线素材", "startMs": 0, "endMs": 2000, "by": "desk"},
            },
        ],
    }
    monkeypatch.setattr(storyboard, "read_shots", lambda *_a, **_kw: copy.deepcopy(board))

    ctx = board_arrange.build_board_context(app, project["id"], project=project, workspace=workspace)
    assert [(g["shot_no"], g["reason_code"], g["reason"]) for g in ctx["plan"]["gaps"]] == [
        (1, "missing", sheet_constants.DESK_OWN_FOOTAGE_MISSING_MESSAGE),
        (2, "out_of_range", sheet_constants.DESK_OWN_FOOTAGE_OUT_OF_RANGE_MESSAGE),
        (3, "withdrawn", sheet_constants.DESK_OWN_FOOTAGE_WITHDRAWN_MESSAGE),
        (4, "superseded", sheet_constants.DESK_OWN_FOOTAGE_SUPERSEDED_MESSAGE),
        (5, "offline", sheet_constants.DESK_OWN_FOOTAGE_OFFLINE_MESSAGE),
    ]
    assert all(g["reason"] != note for g in ctx["plan"]["gaps"])
    assert board_arrange._reason_and_action("unknown_future_code", note) == (note, board_arrange._GAP_ACTIONS["missing"])
    assert board_arrange._reason_and_action("unknown_future_code", None) == (
        sheet_constants.DESK_OWN_FOOTAGE_MISSING_MESSAGE,
        board_arrange._GAP_ACTIONS["missing"],
    )


def test_c8_writeback_confirmed_asset_arranges_into_timeline_and_reports_moved_file(tmp_path, monkeypatch):
    """After writeback succeeds, fresh read feeds confirmedAsset straight into roughcut timeline; moved file becomes gap."""
    from studio.script_sheet import desk_port as dp
    from tests.test_storyboard_table import (
        _FakeWritebackPort,
        _asset_entry_with_versions,
        _handoff_shot,
        _seed_delivered_handoff,
        _seed_sent_trip,
        _version_entry,
        _write_asset_index,
        _write_media_clip,
    )

    app, workspace, _project, _index_path = _make_app(tmp_path, monkeypatch)
    media_root = tmp_path / "media"

    clip1_path = _write_media_clip(media_root, "clips/clip-c8-a.mp4", size=1024)
    clip1_path.write_bytes(b"A" * 1024)
    clip2_path = _write_media_clip(media_root, "clips/clip-c8-b.mp4", size=1024)
    clip2_path.write_bytes(b"B" * 1024)
    fp1 = file_sha256(clip1_path)
    fp2 = file_sha256(clip2_path)

    assets = [
        _asset_entry_with_versions(
            "clip-c8-a", "旧片段",
            [_version_entry(1, fp1, duration_ms=10000, size=1024, locations=[
                {"locationId": "local", "kind": "original", "path": "clips/clip-c8-a.mp4"},
            ])],
        ),
        _asset_entry_with_versions(
            "clip-c8-b", "刚换的片段",
            [_version_entry(1, fp2, duration_ms=10000, size=1024, locations=[
                {"locationId": "local", "kind": "original", "path": "clips/clip-c8-b.mp4"},
            ])],
        ),
    ]
    _write_asset_index(app.asset_index_path, assets, revision=2)

    trip_id = "c8abc8abc8abc8ab"
    pub_ref = "ftg_" + "f" * 32
    _seed_sent_trip(
        app, trip_id=trip_id, revision=1,
        clips={
            "clip-c8-a:1": {"fingerprint": fp1, "sendTitle": "旧片段", "who": ""},
            "clip-c8-b:1": {"fingerprint": fp2, "sendTitle": "刚换的片段", "who": ""},
        },
    )
    fake_port = _FakeWritebackPort(
        shows={
            trip_id: {
                "tripId": trip_id, "publicRef": pub_ref, "revision": 1,
                "clips": [
                    {"fingerprint": fp1, "publicSourceId": f"{pub_ref}_{fp1[:32]}", "live": True},
                    {"fingerprint": fp2, "publicSourceId": f"{pub_ref}_{fp2[:32]}", "live": True},
                ],
            }
        },
        handler=lambda _call: {
            "applied": [{"planItemRef": "pi_c8_arr", "footageBindingId": "bind_c8_arr_000002"}],
            "skipped": [],
            "conflicts": [],
        },
    )
    monkeypatch.setattr(dp, "port_for", lambda _app: fake_port)

    shots = [
        _handoff_shot(
            "hs_1", 0.0, 4.0, "第一句", "镜一",
            plan_item_ref="pi_c8_arr", footage_binding_id="bind_c8_arr_000001",
            own_footage={"fingerprint": fp1, "startMs": 0, "endMs": 3000, "title": "旧片段"},
        ),
    ]
    proj, _ = _seed_delivered_handoff(app.store, media_root, job_id="job-c8-arr-1", shots=shots)
    pid = proj["id"]
    b0 = storyboard.read_shots(app, pid)
    storyboard.write_shot(
        app, pid, "hs_1",
        {"asset": {"assetId": "clip-c8-b", "version": 1, "label": "刚换的片段", "startMs": 500, "endMs": 3500}},
        base_version=b0["version"], plan_item_ref="pi_c8_arr", handoff_job_id="job-c8-arr-1",
    )

    assert board_arrange.detect_board_default(app, pid, project=proj) is True
    ctx = board_arrange.build_board_context(app, pid, project=proj, workspace=workspace)
    assert ctx["plan"]["gaps"] == []
    assert len(ctx["plan"]["clips"]) == 1
    clip = ctx["plan"]["clips"][0]
    assert clip["shot_no"] == 1
    assert clip["source_start_ms"] == 500
    assert clip["source_end_ms"] == 3500
    assert clip["duration_ms"] == 3000

    # Moving the local original file turns the shot into an explicit missing gap
    clip2_path.unlink()
    ctx_missing = board_arrange.build_board_context(app, pid, project=proj, workspace=workspace)
    assert ctx_missing["plan"]["clips"] == []
    assert len(ctx_missing["plan"]["gaps"]) == 1
    assert ctx_missing["plan"]["gaps"][0]["reason_code"] == "missing"
    assert ctx_missing["plan"]["gaps"][0]["reason"] == sheet_constants.DESK_OWN_FOOTAGE_MISSING_MESSAGE


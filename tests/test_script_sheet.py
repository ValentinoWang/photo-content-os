"""Tests for S11: script_sheet pure segment helpers, service, and routes."""
from __future__ import annotations

import importlib.machinery
import sys
import types
from pathlib import Path
from threading import Thread

import pytest

from studio.desk import cli
from studio.desk.registry import Registry
from studio.project_store import ProjectStore, _text
from studio.routes import RequestContext, script as script_routes
from studio.script_sheet import segments as segs
from studio.script_sheet import service
from studio.server import serve

EXPECTED_TOP_KEYS = {
    "projectId", "page", "title", "group", "version", "readAt",
    "link", "canEdit", "tabs", "steps", "script", "board", "plan",
    "ai", "talk", "versions", "finalVersion", "refs",
}


def _fake_module(monkeypatch, name: str, **attrs):
    parts = name.split(".")
    for i in range(1, len(parts)):
        parent_name = ".".join(parts[:i])
        if parent_name not in sys.modules:
            pkg = types.ModuleType(parent_name)
            pkg.__path__ = []
            pkg.__spec__ = importlib.machinery.ModuleSpec(parent_name, loader=None, is_package=True)
            monkeypatch.setitem(sys.modules, parent_name, pkg)
    mod = types.ModuleType(name)
    mod.__spec__ = importlib.machinery.ModuleSpec(name, loader=None)
    for k, v in attrs.items():
        setattr(mod, k, v)
    monkeypatch.setitem(sys.modules, name, mod)
    return mod


def _legacy_three_blocks():
    return [
        {"id": "script-hook", "title": "开头钩子", "body": "断更一个月，我以为是懒。\n其实是怕：怕发出去没人看。", "locked": False},
        {"id": "script-body", "title": "主体推进", "body": "后来我翻了后台，最差的那条也有八百人看过。\n八百人，坐满一个小剧场。", "locked": False},
        {"id": "script-ending", "title": "结尾与行动", "body": "所以这个月我只定一条规矩：周三录，周四发。\n做得不好，也先发出去。", "locked": False},
    ]


def _make_app(tmp_path: Path, monkeypatch):
    media_root = tmp_path / "media"
    media_root.mkdir(exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    store = ProjectStore(tmp_path / "state")
    app = types.SimpleNamespace(store=store, desk_hooks=types.SimpleNamespace(approval_session=None))
    return app, store, media_root


def _seed_legacy_script(store: ProjectStore):
    project = store.create_project(title="断更一个月的复盘", platform="抖音")
    blocks = _legacy_three_blocks()
    updated = store.save_blocks(
        project["id"], "script", blocks,
        base_version=project["documents"]["script"]["version"],
        actor="user", reason="legacy_three_blocks",
    )
    return updated


def test_split_blocks_legacy_six_segments_stable_ids():
    blocks = _legacy_three_blocks()
    first = segs.split_blocks(blocks)
    second = segs.split_blocks(blocks)
    assert len(first) == 6
    assert [s["id"] for s in first] == [s["id"] for s in second]
    assert [s["id"] for s in first] == [
        "script-hook", "script-hook~2",
        "script-body", "script-body~2",
        "script-ending", "script-ending~2",
    ]
    assert first[0]["title"] == "开头钩子"
    assert first[1]["title"] == ""
    assert first[2]["title"] == "主体推进"
    assert first[4]["title"] == "结尾与行动"


def test_carry_ids_preserves_unchanged_and_isolated_edits():
    old = segs.split_blocks(_legacy_three_blocks())
    old_ids = [s["id"] for s in old]
    # Edit segment 2 and insert a new segment between 3 and 4
    texts = [
        old[0]["text"],
        "其实是怕：录了九遍还是不敢发。",
        old[2]["text"],
        "这一句是新插进来的。",
        old[3]["text"],
        old[4]["text"],
        old[5]["text"],
    ]
    carried = segs.carry_ids(old, texts)
    assert len(carried) == 7
    assert carried[0]["id"] == old_ids[0]
    assert carried[1]["id"] == old_ids[1]
    assert carried[2]["id"] == old_ids[2]
    assert carried[3]["id"].startswith("sg_") and len(carried[3]["id"]) == 13
    assert carried[3]["id"] not in old_ids
    assert carried[4]["id"] == old_ids[3]
    assert carried[5]["id"] == old_ids[4]
    assert carried[6]["id"] == old_ids[5]


def test_merge_changes_auto_merges_and_reports_clashes():
    base = segs.split_blocks(_legacy_three_blocks())
    now = [dict(s) for s in base]
    now[0]["text"] = "别人改了第 1 段。"
    now[2]["text"] = "别人改了第 3 段。"

    changes = [
        {"id": base[1]["id"], "text": "我改了第 2 段。"},
        {"after": "", "text": "插在最前面。"},
        {"after": base[3]["id"], "text": "插在第 4 段后面。"},
        {"id": base[5]["id"], "drop": True},
        {"id": base[2]["id"], "text": "我也改了第 3 段。"},
    ]
    merged, clashes = segs.merge_changes(base, now, changes)

    assert len(clashes) == 1
    assert clashes[0]["id"] == base[2]["id"]
    assert clashes[0]["now"] == "别人改了第 3 段。"
    assert clashes[0]["mine"] == "我也改了第 3 段。"

    by_id = {s["id"]: s for s in merged}
    assert by_id[base[0]["id"]]["text"] == "别人改了第 1 段。"
    assert by_id[base[1]["id"]]["text"] == "我改了第 2 段。"
    assert by_id[base[2]["id"]]["text"] == "别人改了第 3 段。"
    assert base[5]["id"] not in by_id
    assert merged[0]["text"] == "插在最前面。"
    idx4 = next(i for i, s in enumerate(merged) if s["id"] == base[3]["id"])
    assert merged[idx4 + 1]["text"] == "插在第 4 段后面。"


def test_runs_and_estimate_seconds():
    diff_runs = segs.runs(
        "后来我翻了后台，最差的那条也有八百人看过。",
        "后来我去翻后台。最差的那条，也有八百个人看完了开头。",
    )
    assert "".join(r["t"] for r in diff_runs) == "后来我去翻后台。最差的那条，也有八百个人看完了开头。"
    assert any(r.get("new") is True for r in diff_runs)
    for r in diff_runs:
        assert "start" not in r and "end" not in r

    # 5.1 chars per second
    assert segs.estimate_seconds(["a" * 51]) == 10.0
    assert segs.estimate_seconds([]) == 0.0
    assert segs.estimate_seconds(["断更一个月"]) == round(5 / 5.1, 1)


def test_read_sheet_matches_example_shape_and_ai_off(tmp_path, monkeypatch):
    app, store, _ = _make_app(tmp_path, monkeypatch)
    project = _seed_legacy_script(store)

    sheet = service.read_sheet(app, project["id"], "script")
    assert set(sheet.keys()) == EXPECTED_TOP_KEYS
    assert sheet["projectId"] == project["id"]
    assert sheet["page"] == "script"
    assert sheet["link"]["state"] == "local_only"
    assert sheet["ai"]["state"] == "idle"
    assert sheet["finalVersion"] is None
    assert sheet["board"] is None and sheet["plan"] is None
    assert len(sheet["script"]["segments"]) == 6
    assert [s["no"] for s in sheet["script"]["segments"]] == [1, 2, 3, 4, 5, 6]
    assert [st["key"] for st in sheet["steps"]] == ["script", "takes", "first", "edit", "film"]
    assert set(sheet["link"].keys()) == {"state", "pending", "clashes", "why", "openUrl"}
    assert set(sheet["canEdit"].keys()) == {"script", "board", "plan"}
    assert set(sheet["tabs"].keys()) == {"script", "board", "plan"}
    assert set(sheet["ai"].keys()) == {
        "state", "askId", "targets", "payer", "via",
        "estimateCny", "spentCny", "dayCapCny", "daySpentCny", "openUrl", "why",
    }
    assert set(sheet["talk"].keys()) == {"earlierLabel", "earlier", "now"}
    assert set(sheet["versions"][0].keys()) == {"version", "at", "where", "by", "what", "kept"}

    # Exported text never contains segment IDs
    exported = _text(store.get_project(project["id"])["documents"]["script"]["blocks"])
    for seg in sheet["script"]["segments"]:
        assert seg["id"] not in exported


def test_read_sheet_ai_off_when_module_absent(tmp_path, monkeypatch):
    app, store, _ = _make_app(tmp_path, monkeypatch)
    project = _seed_legacy_script(store)
    real_loader = service._load_optional

    def hide_ai(module_name: str):
        if module_name == "studio.script_sheet.ai":
            return None
        return real_loader(module_name)

    monkeypatch.setattr(service, "_load_optional", hide_ai)
    sheet = service.read_sheet(app, project["id"], "script")
    assert sheet["ai"]["state"] == "off"


def test_read_sheet_calls_optional_addons_and_surfaces_broken_addon(tmp_path, monkeypatch):
    app, store, _ = _make_app(tmp_path, monkeypatch)
    project = _seed_legacy_script(store)
    calls = []

    def make_adder(name):
        def add_part(a, p, pg, sh):
            calls.append((name, pg))
            if name == "ai":
                sh["ai"] = {**sh["ai"], "state": "idle"}
            elif name == "board":
                sh["tabs"]["board"]["shots"] = 7
            elif name == "plan":
                sh["tabs"]["plan"]["seconds"] = 32.1
            return sh
        return add_part

    _fake_module(monkeypatch, "studio.script_sheet.ai", add_part=make_adder("ai"))
    _fake_module(monkeypatch, "studio.script_tables.storyboard", add_part=make_adder("board"))
    _fake_module(monkeypatch, "studio.script_tables.edit_plan", add_part=make_adder("plan"))

    sheet = service.read_sheet(app, project["id"], "script")
    assert calls == [("ai", "script"), ("board", "script"), ("plan", "script")]
    assert sheet["ai"]["state"] == "idle"
    assert sheet["tabs"]["board"]["shots"] == 7
    assert sheet["tabs"]["plan"]["seconds"] == 32.1

    # Broken installed addon MUST raise, never silently fallback to off/empty
    def broken(a, p, pg, sh):
        raise RuntimeError("boom")

    _fake_module(monkeypatch, "studio.script_sheet.ai", add_part=broken)
    with pytest.raises(RuntimeError, match="boom"):
        service.read_sheet(app, project["id"], "script")


def test_lock_segment_5_protects_new_api_patch_and_rollback(tmp_path, monkeypatch):
    app, store, _ = _make_app(tmp_path, monkeypatch)
    project = _seed_legacy_script(store)
    initial = service.read_sheet(app, project["id"], "script")
    seg5 = initial["script"]["segments"][4]
    seg2 = initial["script"]["segments"][1]

    # Lock segment 5 via service (splits legacy 3 blocks into 6 single-segment blocks)
    locked = service.set_lock(
        app, project["id"],
        base_version=initial["version"], segment_id=seg5["id"], locked=True,
    )
    assert locked["locked"] is True
    v_after_lock = locked["version"]

    # New draft API cannot change locked segment 5
    with pytest.raises(service.ScriptSheetError) as exc_info:
        service.save_draft(
            app, project["id"],
            base_version=v_after_lock,
            changes=[{"id": seg5["id"], "text": "试图改锁住的第 5 段"}],
        )
    assert exc_info.value.code == "block_locked"

    # Legacy patch_document cannot change locked segment 5
    with pytest.raises(Exception, match="block_locked"):
        store.patch_document(
            project["id"], "script",
            {seg5["id"]: "旧接口也改不了"},
            selected_block_ids=[seg5["id"]],
        )

    # Edit unlocked segment 2 works and keeps segment 5 unchanged
    drafted = service.save_draft(
        app, project["id"],
        base_version=v_after_lock,
        changes=[{"id": seg2["id"], "text": "新改的第 2 段"}],
    )
    assert drafted["clashes"] == []

    # Rollback to version 1 keeps locked segment 5 text and lock!
    restored = service.restore_version(
        app, project["id"],
        base_version=drafted["version"], target_version=1,
    )
    after = service.read_sheet(app, project["id"], "script")
    by_id = {s["id"]: s for s in after["script"]["segments"]}
    assert by_id[seg5["id"]]["text"] == seg5["text"]
    assert by_id[seg5["id"]]["locked"] is True
    assert restored["version"] == after["version"]

    # Single-segment restore on locked segment 5 is rejected
    with pytest.raises(service.ScriptSheetError) as exc_info2:
        service.restore_version(
            app, project["id"],
            base_version=after["version"], target_version=1, segment_id=seg5["id"],
        )
    assert exc_info2.value.code == "block_locked"


def test_stale_base_version_merge_and_clash_returns_200_without_overwrite(tmp_path, monkeypatch):
    app, store, _ = _make_app(tmp_path, monkeypatch)
    project = _seed_legacy_script(store)
    s0 = service.read_sheet(app, project["id"], "script")
    base_v = s0["version"]
    seg1 = s0["script"]["segments"][0]
    seg2 = s0["script"]["segments"][1]
    seg3 = s0["script"]["segments"][2]

    # First edit moves version forward (changes seg 1 and seg 3)
    service.save_draft(
        app, project["id"],
        base_version=base_v,
        changes=[
            {"id": seg1["id"], "text": "先改的第 1 段"},
            {"id": seg3["id"], "text": "先改的第 3 段"},
        ],
    )

    # Stale edit to a DIFFERENT segment (seg 2) auto-merges cleanly
    auto_merged = service.save_draft(
        app, project["id"],
        base_version=base_v,
        changes=[{"id": seg2["id"], "text": "旧版本改的第 2 段"}],
    )
    assert auto_merged["clashes"] == []
    assert seg2["id"] in auto_merged["saved"]
    by_id = {s["id"]: s for s in auto_merged["segments"]}
    assert by_id[seg1["id"]]["text"] == "先改的第 1 段"
    assert by_id[seg2["id"]]["text"] == "旧版本改的第 2 段"

    # Register route and verify HTTP-level clash returns 200 and doesn't overwrite store
    registry = Registry()
    script_routes.register(registry)
    ctx = RequestContext(app=app, headers={}, method="POST", path="/api/desk/run/script.draft", params={}, query="")
    version_before_clash = store.get_project(project["id"])["documents"]["script"]["version"]
    status, body = registry.dispatch(ctx, "script.draft", {
        "projectId": project["id"],
        "baseVersion": base_v,
        "changes": [{"id": seg3["id"], "text": "撞上的第 3 段"}],
    })
    assert status == 200
    assert body["ok"] is True
    assert body["data"]["saved"] == []
    assert len(body["data"]["clashes"]) == 1
    clash = body["data"]["clashes"][0]
    assert clash["id"] == seg3["id"]
    assert clash["now"] == "先改的第 3 段"
    assert clash["mine"] == "撞上的第 3 段"
    assert store.get_project(project["id"])["documents"]["script"]["version"] == version_before_clash
    now_segs = segs.split_blocks(store.get_project(project["id"])["documents"]["script"]["blocks"])
    assert next(s for s in now_segs if s["id"] == seg3["id"])["text"] == "先改的第 3 段"


def test_routes_authorization_cost_and_extensions(monkeypatch):
    def make_binding(op):
        spec = {
            "op": op, "authorization": "agent", "cost": False,
            "stoppable": False, "resumable": False,
            "parameters": {"type": "object", "properties": {}},
            "responses": {"200": {"type": "object"}},
        }
        return spec, lambda ctx, name, val: (200, {"ok": True})

    _fake_module(monkeypatch, "studio.script_sheet.desk_sheet", script_bindings=lambda: [make_binding("script.ext.desk")])
    _fake_module(monkeypatch, "studio.speech", script_bindings=lambda: [make_binding("speech.ext")])
    _fake_module(monkeypatch, "studio.direct.music_choice", script_bindings=lambda: [make_binding("music.ext")])
    _fake_module(monkeypatch, "studio.direct.film", script_bindings=lambda: [make_binding("film.ext")])

    registry = Registry()
    script_routes.register(registry)
    ops = {o["op"]: o for o in registry.catalog()["operations"]}

    assert ops["script.show"]["authorization"] == "agent"
    assert ops["script.draft"]["authorization"] == "agent"
    for name in ("script.lock", "script.compare", "script.restore", "script.ref"):
        assert ops[name]["authorization"] == "browser"
    for name in ("script.show", "script.draft", "script.lock", "script.compare", "script.restore", "script.ref"):
        assert ops[name]["cost"] is False
    for ext in ("script.ext.desk", "speech.ext", "music.ext", "film.ext"):
        assert ext in ops


def test_real_studio_registers_script_ops_and_cli_exposure(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(tmp_path / "media"))
    monkeypatch.setenv("MUSIC_LIBRARY_ROOT", str(tmp_path / "music"))
    server = serve(state_dir=tmp_path / "state", host="127.0.0.1", port=0)
    worker = Thread(target=server.serve_forever, args=(0.02,))
    worker.start()
    try:
        status_code, catalog = cli._request(server.server_port, "/api/desk/catalog")
        assert status_code == 200
        ops = {o["op"] for o in catalog["operations"]}
        assert {"script.show", "script.draft", "script.lock", "script.compare", "script.restore", "script.ref"} <= ops
    finally:
        server.shutdown()
        worker.join()
        server.server_close()


def test_unreadable_handoff_returns_503_not_local_only(tmp_path, monkeypatch):
    app, store, _ = _make_app(tmp_path, monkeypatch)
    project = _seed_legacy_script(store)

    def boom(*a, **kw):
        raise OSError("disk unreadable")

    monkeypatch.setattr("studio.direct.handoff_contract.has_delivered_record", boom)
    with pytest.raises(service.ScriptSheetError) as exc_info:
        service.read_sheet(app, project["id"], "script")
    assert exc_info.value.http_status == 503


def test_draft_whole_text_and_compare_and_single_segment_restore(tmp_path, monkeypatch):
    app, store, _ = _make_app(tmp_path, monkeypatch)
    project = _seed_legacy_script(store)
    s0 = service.read_sheet(app, project["id"], "script")
    ids0 = [s["id"] for s in s0["script"]["segments"]]

    # Whole-text draft: change seg 2, insert between 3 and 4
    lines = [
        s0["script"]["segments"][0]["text"],
        "其实是怕：改了三遍还是不敢发。",
        s0["script"]["segments"][2]["text"],
        "新加的一句过渡。",
        s0["script"]["segments"][3]["text"],
        s0["script"]["segments"][4]["text"],
        s0["script"]["segments"][5]["text"],
    ]
    drafted = service.save_draft(
        app, project["id"],
        base_version=s0["version"],
        text="\n".join(lines),
    )
    ids1 = [s["id"] for s in drafted["segments"]]
    assert ids1[0] == ids0[0]
    assert ids1[1] == ids0[1]
    assert ids1[2] == ids0[2]
    assert ids1[3].startswith("sg_")
    assert ids1[4:] == ids0[3:]

    # Compare returns runs without character offsets
    compared = service.compare_versions(app, project["id"], from_version=s0["version"], to_version=drafted["version"])
    row2 = next(r for r in compared["segments"] if r["id"] == ids0[1])
    assert row2["status"] == "changed"
    assert any(r.get("new") is True for r in row2["runs"])

    # Restore only segment 2 back to v2
    restored = service.restore_version(
        app, project["id"],
        base_version=drafted["version"],
        target_version=s0["version"],
        segment_id=ids0[1],
    )
    by_id = {s["id"]: s for s in restored["segments"]}
    assert by_id[ids0[1]]["text"] == s0["script"]["segments"][1]["text"]
    assert ids1[3] in by_id  # inserted segment stays intact

    # Exported text never leaks segment IDs
    exported = _text(store.get_project(project["id"])["documents"]["script"]["blocks"])
    for sid in ids1:
        assert sid not in exported


def test_open_source_prefers_desk_sheet_and_surfaces_broken_module(tmp_path, monkeypatch):
    app, store, _ = _make_app(tmp_path, monkeypatch)
    project = _seed_legacy_script(store)

    class FakeDeskSource:
        def read(self, page="script"):
            return {"projectId": project["id"], "page": page, "source": "desk"}

    _fake_module(monkeypatch, "studio.script_sheet.desk_sheet", open_source=lambda a, pid: FakeDeskSource())
    assert service.open_source(app, project["id"]).read()["source"] == "desk"

    def broken_open(a, pid):
        raise RuntimeError("desk_sheet broken")

    _fake_module(monkeypatch, "studio.script_sheet.desk_sheet", open_source=broken_open)
    with pytest.raises(RuntimeError, match="desk_sheet broken"):
        service.open_source(app, project["id"])


def test_script_draft_schema_rejects_both_or_neither_changes_and_text():
    registry = Registry()
    script_routes.register(registry)
    assert registry.validate("script.draft", {"projectId": "p1", "baseVersion": 1}) is not None
    assert registry.validate("script.draft", {"projectId": "p1", "baseVersion": 1, "changes": [], "text": "x"}) is not None
    assert registry.validate("script.draft", {"projectId": "p1", "baseVersion": 1, "changes": []}) is None
    assert registry.validate("script.draft", {"projectId": "p1", "baseVersion": 1, "text": "正文"}) is None


def test_steps_from_work_status_and_stale_source_fixture(tmp_path, monkeypatch):
    workspace = tmp_path / "media" / "ws-demo"
    workspace.mkdir(parents=True)
    app, store, _ = _make_app(tmp_path, monkeypatch)
    project = store.create_project(title="带过期来源的稿子", platform="抖音", local_workspace=str(workspace))
    # Touch brief so script has stale_sources (TEST-04)
    project = store.patch_document(
        project["id"], "brief", {"brief-goal": "新的目标"},
        selected_block_ids=["brief-goal"], expected_revision=project["revision"],
    )
    assert project["documents"]["script"]["stale_sources"]
    project = store.save_blocks(
        project["id"], "script", _legacy_three_blocks(),
        base_version=project["documents"]["script"]["version"], actor="user", reason="legacy_three_blocks",
    )

    class FakeMediaReview:
        def piece(self, proj):
            return {
                "id": proj["id"], "title": proj["title"], "group_title": "在做的",
                "videos": 3, "photos": 1, "versions": 1, "cover": None,
                "pending": 0, "status": "confirmed",
            }

        def shots(self, pid):
            return {"selected": ["s1"], "confirmed": True, "partial": False, "shots": [], "progress": None}

    app.media_review = FakeMediaReview()
    sheet = service.read_sheet(app, project["id"], "script")
    assert sheet["group"] == "在做的"
    by_key = {s["key"]: s for s in sheet["steps"]}
    assert by_key["script"]["state"] == "done"
    assert by_key["film"]["state"] == "done"
    assert "1 版" in by_key["film"]["note"]



"""Tests for S22: idempotent new segments, `was` checks, `renamed`, `public_clashes`, empty segments, and fuzz."""
from __future__ import annotations

import copy
import json
import random
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.atomic_write import write_text_atomic
from studio.constants import RUN_RECORD_SCHEMA
from studio.desk.registry import Registry
from studio.direct import handoff_contract
from studio.project_store import ProjectStore
from studio.routes import RequestContext, script as script_routes
from studio.script_sheet import desk_port as dp
from studio.script_sheet import desk_sheet, segments as segs, service
from tests import fake_planning_desk as fake

FAKE_SCRIPT = str(Path(fake.__file__).resolve())


def _make_local_app(tmp_path: Path, monkeypatch):
    media_root = tmp_path / "media"
    media_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    monkeypatch.setenv("MUSIC_LIBRARY_ROOT", str(tmp_path / "music"))
    store = ProjectStore(tmp_path / "state")
    app = SimpleNamespace(store=store, desk_hooks=SimpleNamespace(approval_session=None))
    project = store.create_project(title="本地同步测试", platform="抖音")
    store.save_blocks(
        project["id"],
        "script",
        [
            {
                "id": "b1",
                "title": "正文",
                "body": "第一段原文。\n第二段原文。\n第三段原文。",
                "locked": False,
            },
        ],
        base_version=project["documents"]["script"]["version"],
        actor="user",
        reason="seed",
    )
    project = store.get_project(project["id"])
    return app, store, project


def _make_desk_fixture(tmp_path: Path, monkeypatch, *, work_id: str = "w_demo"):
    media_root = tmp_path / "media"
    state_dir = tmp_path / "state"
    ws = media_root / "pieces" / "proj-ws"
    ws.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    monkeypatch.setenv("MUSIC_LIBRARY_ROOT", str(tmp_path / "music"))

    store = ProjectStore(state_dir)
    project = store.create_project(title="策划台同步测试", platform="抖音", local_workspace=str(ws))
    pid = project["id"]
    rev = project["revision"]
    job_id = "job-s22-1"

    mx_identity = {
        "job_id": job_id,
        "work_id": work_id,
        "work_revision": 1,
        "project_id": pid,
        "project_revision": rev,
        "catalog_digest": "cat-s22",
        "confirmation_ref": "conf-s22",
    }
    mx_payload = {"identity": mx_identity, "scope": "test"}
    from scripts.bridge.openclaw_product_contract import video_digest

    digest = video_digest(mx_payload)
    mx = {**mx_payload, "handoff_digest": digest}

    descriptor = {
        "scope": "video_handoff_v1",
        "binding_id": "bind-s22",
        "binding_generation": 1,
        "identity": {
            "jobId": job_id,
            "publicVariantId": work_id,
            "workRevision": 1,
            "photoProjectId": pid,
            "photoProjectRevision": rev,
            "catalogDigest": "cat-s22",
            "confirmationRef": "conf-s22",
        },
        "mxHandoff": mx,
        "shots": [
            {
                "shot": {"shotId": "s1", "startSeconds": 0.0, "endSeconds": 2.0},
                "dialogue": "交稿第一句。",
                "subtitle": "交稿第一句。",
                "camera": "近景",
                "audio": "原声",
                "visual": {"text": "画面"},
            },
        ],
    }
    desc_path = ws / "video-inputs" / job_id / "video.json"
    write_text_atomic(desc_path, json.dumps(descriptor, ensure_ascii=False))

    record = {
        "schema": RUN_RECORD_SCHEMA,
        "job_id": job_id,
        "device_id": "dev-1",
        "project_id": pid,
        "project_revision": rev,
        "project_root_ref": "pieces/proj-ws",
        "workspace_ref": "pieces/proj-ws",
        "binding_id": "bind-s22",
        "binding_generation": 1,
        "confirmation_ref": "conf-s22",
        "input_ref": f"video-inputs/{job_id}/video.json",
        "catalog_digest": "cat-s22",
        "identity": mx_identity,
        "handoff_digest": digest,
        "steps": [],
        "candidate_ref": "cand-1",
        "request_id": "req-s22-1",
        "source_refs": [],
        "delivered_at": "2026-12-25T00:00:00Z",
    }
    rec_path = handoff_contract.run_record_path(handoff_contract.selection_root(media_root), job_id)
    write_text_atomic(rec_path, json.dumps(record, ensure_ascii=False))

    desk_state_path = tmp_path / "desk_state.json"
    desk_state = fake.default_state()
    four_segs = [
        {"id": "p_111111111111", "text": "第一段原文。"},
        {"id": "p_222222222222", "text": "第二段原文。"},
        {"id": "p_333333333333", "text": "第三段原文。"},
        {"id": "p_444444444444", "text": "第四段原文。"},
    ]
    desk_state["works"][work_id]["segments"] = four_segs
    desk_state["works"][work_id]["history"] = {"1": [dict(s) for s in four_segs]}
    fake.write_state(desk_state_path, desk_state)

    app = SimpleNamespace(
        store=store,
        planning_command=[sys.executable, FAKE_SCRIPT, "--state", str(desk_state_path)],
        desk_hooks=SimpleNamespace(approval_session=None),
    )
    return app, store, pid, desk_state_path


def _copy_path(store: ProjectStore, pid: str) -> Path:
    return store.state_dir / "script-copies" / f"{pid}.json"


def _dispatch(app, op: str, payload: dict[str, Any]):
    registry = Registry()
    script_routes.register(registry)
    ctx = RequestContext(app=app, headers={}, method="POST", path=f"/api/desk/run/{op}", params={}, query="")
    return registry.dispatch(ctx, op, payload)


# ---------------------------------------------------------------------------
# 1. Idempotent new segments (local + desk in 3 states)
# ---------------------------------------------------------------------------


def test_local_resubmit_new_segment_three_times_only_one_segment(tmp_path, monkeypatch):
    app, _store, project = _make_local_app(tmp_path, monkeypatch)
    pid = project["id"]
    base_v = project["documents"]["script"]["version"]
    first_id = service.read_sheet(app, pid, "script")["script"]["segments"][0]["id"]

    r1 = service.save_draft(
        app, pid, base_version=base_v,
        changes=[{"after": first_id, "id": "new_local_1", "text": "新加第一遍。"}],
    )
    assert r1["renamed"] == {}
    assert [s["id"] for s in r1["segments"]].count("new_local_1") == 1

    # Resubmit same temp id with updated text against the OLD base_version
    r2 = service.save_draft(
        app, pid, base_version=base_v,
        changes=[{"after": first_id, "id": "new_local_1", "text": "新加第二遍改字。"}],
    )
    assert r2["clashes"] == []
    assert [s["id"] for s in r2["segments"]].count("new_local_1") == 1
    assert next(s for s in r2["segments"] if s["id"] == "new_local_1")["text"] == "新加第二遍改字。"
    assert len(r2["segments"]) == 4

    # Resubmit exact same text a third time -> no-op
    r3 = service.save_draft(
        app, pid, base_version=base_v,
        changes=[{"after": first_id, "id": "new_local_1", "text": "新加第二遍改字。"}],
    )
    assert r3["version"] == r2["version"]
    assert r3["saved"] == []
    assert r3["clashes"] == []
    assert r3["renamed"] == {}
    assert len(r3["segments"]) == 4


def test_desk_resubmit_new_segment_unsent_inflight_and_aliased(tmp_path, monkeypatch):
    app, store, pid, desk_state_path = _make_desk_fixture(tmp_path, monkeypatch)
    service.read_sheet(app, pid, "script")

    # State A: 还没送 (still in mine)
    r1 = service.save_draft(
        app, pid, base_version=1,
        changes=[{"after": "p_111111111111", "id": "new_t1", "text": "待送第一遍。"}],
    )
    r2 = service.save_draft(
        app, pid, base_version=1,
        changes=[{"after": "p_111111111111", "id": "new_t1", "text": "待送第二遍改字。"}],
    )
    r3 = service.save_draft(
        app, pid, base_version=1,
        changes=[{"after": "p_111111111111", "id": "new_t1", "text": "待送第二遍改字。"}],
    )
    for res in (r1, r2, r3):
        assert [s["id"] for s in res["segments"]].count("new_t1") == 1
        assert len(res["segments"]) == 5
    copy_unsent = json.loads(_copy_path(store, pid).read_text(encoding="utf-8"))
    assert len([m for m in copy_unsent["mine"] if m.get("id") == "new_t1"]) == 1
    assert copy_unsent["mine"][0]["text"] == "待送第二遍改字。"
    assert [s["id"] for s in r3["segments"]][1] == "new_t1"

    # Flush so new_t1 gets aliased to a real Planning Desk id
    assert desk_sheet.flush(app, pid, force=True)["status"] == "saved"
    copy_aliased = json.loads(_copy_path(store, pid).read_text(encoding="utf-8"))
    real_id = copy_aliased["aliases"]["new_t1"]
    assert real_id.startswith("p_")

    # State C: 已经换成真编号 (in aliases) — even with an old deleted anchor
    fake.edit_on_desk(desk_state_path, "w_demo", [{"id": "p_111111111111", "drop": True}])
    desk_sheet._refresh_copy(app, pid)
    r4 = service.save_draft(
        app, pid, base_version=1,
        changes=[{"after": "p_111111111111", "id": "new_t1", "text": "待送第二遍改字。"}],
    )
    assert r4["renamed"]["new_t1"] == real_id
    r5 = service.save_draft(
        app, pid, base_version=1,
        changes=[{"after": "p_111111111111", "id": "new_t1", "text": "换号后再改。"}],
    )
    assert r5["renamed"]["new_t1"] == real_id
    assert next(s for s in r5["segments"] if s["id"] == real_id)["text"] == "换号后再改。"
    assert desk_sheet.flush(app, pid, force=True)["status"] == "saved"
    desk_segs = fake.read_state(desk_state_path)["works"]["w_demo"]["segments"]
    matches = [s for s in desk_segs if "待送" in s["text"] or "换号后" in s["text"]]
    assert len(matches) == 1
    assert matches[0]["id"] == real_id
    assert matches[0]["text"] == "换号后再改。"

    # State B: 正在送 (in sending.newTempIds)
    desk_now_ver = fake.read_state(desk_state_path)["works"]["w_demo"]["version"]
    service.save_draft(
        app, pid, base_version=desk_now_ver,
        changes=[{"after": real_id, "id": "new_inflight", "text": "在途初稿。"}],
    )
    copy_data = json.loads(_copy_path(store, pid).read_text(encoding="utf-8"))
    # Simulate an in-flight sending snapshot containing new_inflight
    copy_data["sending"] = {
        "id": "snd_test",
        "baseVersion": int(copy_data["base"]["version"]),
        "baseSegments": list(copy_data["base"]["segments"]),
        "edits": [{"after": real_id, "text": "在途初稿。"}],
        "newTempIds": [{"index": 0, "tempId": "new_inflight"}],
        "mineItems": copy.deepcopy(copy_data["mine"]),
        "startedAt": "2026-12-25T10:00:00+08:00",
    }
    write_text_atomic(_copy_path(store, pid), json.dumps(copy_data, ensure_ascii=False))

    # Resubmit same temp id twice while in flight (first same text, then changed text)
    service.save_draft(
        app, pid, base_version=desk_now_ver,
        changes=[{"after": real_id, "id": "new_inflight", "text": "在途初稿。"}],
    )
    service.save_draft(
        app, pid, base_version=desk_now_ver,
        changes=[{"after": real_id, "id": "new_inflight", "text": "在途改字。"}],
    )
    copy_mid = json.loads(_copy_path(store, pid).read_text(encoding="utf-8"))
    assert len([m for m in copy_mid["mine"] if m.get("id") == "new_inflight"]) == 1

    # Also test when sending.newTempIds has it, NOT in mine (e.g. only in sending)
    copy_mid["mine"] = [m for m in copy_mid["mine"] if m.get("id") != "new_inflight"]
    write_text_atomic(_copy_path(store, pid), json.dumps(copy_mid, ensure_ascii=False))
    service.save_draft(
        app, pid, base_version=desk_now_ver,
        changes=[{"after": real_id, "id": "new_inflight", "text": "仅在途重交。"}],
    )
    copy_only_sending = json.loads(_copy_path(store, pid).read_text(encoding="utf-8"))
    inflight_mine = [m for m in copy_only_sending["mine"] if m.get("id") == "new_inflight"]
    assert len(inflight_mine) == 1
    assert "after" not in inflight_mine[0]

    # Finish the in-flight send via real fake desk save -> complete_send -> flush
    snap = copy_only_sending["sending"]
    res_save = dp.port_for(app).save("w_demo", snap["baseVersion"], snap["edits"])
    desk_sheet._complete_send(
        app, pid, snap,
        is_put=False,
        version=res_save["version"],
        remote_segs=res_save["segments"],
        added=res_save["added"],
        refreshed=None,
        unchanged=False,
        clock=lambda: 100.0,
    )
    assert desk_sheet.flush(app, pid, force=True)["status"] == "saved"
    desk_final = fake.read_state(desk_state_path)["works"]["w_demo"]["segments"]
    inflight_hits = [s for s in desk_final if "在途" in s["text"]]
    assert len(inflight_hits) == 1
    assert inflight_hits[0]["text"] == "仅在途重交。"


# ---------------------------------------------------------------------------
# 2. `was` comparison (local + desk)
# ---------------------------------------------------------------------------


def test_local_was_matches_and_clashes_via_http(tmp_path, monkeypatch):
    app, store, project = _make_local_app(tmp_path, monkeypatch)
    pid = project["id"]
    base_v = project["documents"]["script"]["version"]
    s1, s2, s3 = service.read_sheet(app, pid, "script")["script"]["segments"]

    # Another edit advances version and modifies s1
    service.save_draft(app, pid, base_version=base_v, changes=[{"id": s1["id"], "text": "中间改的第1段。"}])

    # Sending `was` equal to CURRENT text overrides stale base_version cleanly
    st_ok, body_ok = _dispatch(app, "script.draft", {
        "projectId": pid,
        "baseVersion": base_v,
        "changes": [{"id": s1["id"], "text": "带着对的was改。", "was": "中间改的第1段。"}],
    })
    assert st_ok == 200
    assert body_ok["data"]["clashes"] == []
    assert body_ok["data"]["renamed"] == {}
    assert next(s for s in body_ok["data"]["segments"] if s["id"] == s1["id"])["text"] == "带着对的was改。"

    # Sending stale `was` on s1 clashes, while s2 in the same batch saves!
    st_cl, body_cl = _dispatch(app, "script.draft", {
        "projectId": pid,
        "baseVersion": body_ok["data"]["version"],
        "changes": [
            {"id": s1["id"], "text": "旧窗口硬改。", "was": "第一段原文。"},
            {"id": s2["id"], "text": "第2段照存。", "was": "第二段原文。"},
            {"id": s3["id"], "drop": True, "was": "过期的第3段。"},
        ],
    })
    assert st_cl == 200
    data = body_cl["data"]
    assert s2["id"] in data["saved"]
    assert next(s for s in data["segments"] if s["id"] == s1["id"])["text"] == "带着对的was改。"
    assert next(s for s in data["segments"] if s["id"] == s2["id"])["text"] == "第2段照存。"
    # s3 has matching was? No, "过期的第3段。" != "第三段原文。", so NOT deleted!
    assert any(s["id"] == s3["id"] for s in data["segments"])
    clashes = {c["id"]: c for c in data["clashes"]}
    assert set(clashes.keys()) == {s1["id"], s3["id"]}
    assert clashes[s1["id"]]["deskText"] == "带着对的was改。"
    assert clashes[s1["id"]]["hereText"] == "旧窗口硬改。"
    assert clashes[s1["id"]]["no"] == 1
    assert clashes[s1["id"]]["deskAt"] == ""
    assert clashes[s1["id"]]["hereAt"] == ""
    assert clashes[s3["id"]]["deskText"] == "第三段原文。"
    assert clashes[s3["id"]]["hereText"] is None
    assert clashes[s3["id"]]["reason"] == "edited"
    assert store.get_project(pid)["documents"]["script"]["version"] > body_ok["data"]["version"]


def test_desk_was_clashes_with_base_and_keeps_other_window_mine(tmp_path, monkeypatch):
    app, store, pid, desk_state_path = _make_desk_fixture(tmp_path, monkeypatch)
    service.read_sheet(app, pid, "script")

    # Window 1 edits p_333 (still unsent in mine)
    service.save_draft(app, pid, base_version=1, changes=[
        {"id": "p_333333333333", "text": "窗口一先存。","was": "第三段原文。"},
    ])
    # Window 2 edits p_333 with was == base != mine -> Window 2 wins, Window 1 goes to kept
    r_win2 = service.save_draft(app, pid, base_version=1, changes=[
        {"id": "p_333333333333", "text": "窗口二后存。", "was": "第三段原文。"},
    ])
    assert next(s for s in r_win2["segments"] if s["id"] == "p_333333333333")["text"] == "窗口二后存。"
    # Retry Window 2 should not duplicate kept entry
    service.save_draft(app, pid, base_version=1, changes=[
        {"id": "p_333333333333", "text": "窗口二后存。", "was": "第三段原文。"},
    ])
    shown_kept = service.read_sheet(app, pid, "script")
    kept_items = [k for v in shown_kept["versions"] for k in (v.get("kept") or [])]
    assert [k["text"] for k in kept_items] == ["窗口一先存。"]

    # Planning Desk changes p_222, then local copy refreshes base
    fake.edit_on_desk(desk_state_path, "w_demo", [{"id": "p_222222222222", "text": "策划台新字。"}])
    desk_sheet._refresh_copy(app, pid)

    # Batch via HTTP: p_222 has stale `was` -> clash; p_444 has matching `was` -> saved
    st, body = _dispatch(app, "script.draft", {
        "projectId": pid,
        "baseVersion": 2,
        "changes": [
            {"id": "p_222222222222", "text": "这边迟到的字。", "was": "第二段原文。"},
            {"id": "p_444444444444", "text": "第四段照存。", "was": "第四段原文。"},
        ],
    })
    assert st == 200
    assert body["data"]["saved"] == ["p_444444444444"]
    assert len(body["data"]["clashes"]) == 1
    c = body["data"]["clashes"][0]
    assert c["id"] == "p_222222222222"
    assert c["no"] == 2
    assert c["deskText"] == "策划台新字。"
    assert c["hereText"] == "这边迟到的字。"
    assert c["deskAt"] and ":" in c["deskAt"]
    assert c["hereAt"] and ":" in c["hereAt"]
    assert c["reason"] == "changed"
    # Desk text preserved
    assert next(s for s in body["data"]["segments"] if s["id"] == "p_222222222222")["text"] == "策划台新字。"

    # Copy file on disk keeps old internal clash shape
    raw_clash = json.loads(_copy_path(store, pid).read_text(encoding="utf-8"))["clashes"][0]
    assert {"id", "base", "now", "mine", "reason", "anchor", "at"}.issubset(raw_clash.keys())
    assert "deskText" not in raw_clash
    assert "hereText" not in raw_clash
    assert "no" not in raw_clash

    # Verify HTTP script.show returns public clash shape
    st_show, body_show = _dispatch(app, "script.show", {"projectId": pid, "page": "script"})
    assert st_show == 200
    show_clash = body_show["data"]["link"]["clashes"][0]
    assert show_clash["no"] == 2
    assert show_clash["deskText"] == "策划台新字。"
    assert show_clash["hereText"] == "这边迟到的字。"
    assert "renamed" in body_show["data"]["script"]

    # Flush sends p_444 (and p_333), leaving p_222 clashed
    assert desk_sheet.flush(app, pid, force=True)["status"] == "clashes"
    desk_after = {s["id"]: s["text"] for s in fake.read_state(desk_state_path)["works"]["w_demo"]["segments"]}
    assert desk_after["p_222222222222"] == "策划台新字。"
    assert desk_after["p_444444444444"] == "第四段照存。"
    assert desk_after["p_333333333333"] == "窗口二后存。"

    # script.settle also returns `renamed` and unified `clashes`
    st_set, body_set = _dispatch(app, "script.settle", {
        "projectId": pid, "id": "p_222222222222", "keep": "desk",
    })
    assert st_set == 200
    assert body_set["data"]["clashes"] == []
    assert isinstance(body_set["data"]["renamed"], dict)


# ---------------------------------------------------------------------------
# 3. `renamed` across show / draft / lock / restore / settle
# ---------------------------------------------------------------------------


def test_renamed_chain_across_all_endpoints(tmp_path, monkeypatch):
    app, store, pid, _desk_state_path = _make_desk_fixture(tmp_path, monkeypatch)
    service.read_sheet(app, pid, "script")

    service.save_draft(
        app, pid, base_version=1,
        changes=[{"after": "p_111111111111", "id": "new_chain_a", "text": "链式新段。"}],
    )
    assert desk_sheet.flush(app, pid, force=True)["status"] == "saved"
    copy_data = json.loads(_copy_path(store, pid).read_text(encoding="utf-8"))
    final_id = copy_data["aliases"]["new_chain_a"]
    # Inject an intermediate alias: new_old -> new_chain_a -> final_id
    copy_data["aliases"]["new_old"] = "new_chain_a"
    write_text_atomic(_copy_path(store, pid), json.dumps(copy_data, ensure_ascii=False))

    expected = {"new_chain_a": final_id, "new_old": final_id}
    assert service.read_sheet(app, pid, "script")["script"]["renamed"] == expected
    assert service.save_draft(app, pid, base_version=2, changes=[{"id": final_id, "text": "链式改。"}])["renamed"] == expected
    assert service.set_lock(app, pid, base_version=2, segment_id=final_id, locked=True)["renamed"] == expected
    assert service.set_lock(app, pid, base_version=2, segment_id=final_id, locked=False)["renamed"] == expected
    assert service.restore_version(app, pid, base_version=2, target_version=1)["renamed"] == expected


def test_local_renamed_always_empty_dict(tmp_path, monkeypatch):
    app, _store, project = _make_local_app(tmp_path, monkeypatch)
    pid = project["id"]
    base_v = project["documents"]["script"]["version"]
    shown = service.read_sheet(app, pid, "script")
    assert shown["script"]["renamed"] == {}
    sid = shown["script"]["segments"][0]["id"]
    drafted = service.save_draft(app, pid, base_version=base_v, changes=[{"id": sid, "text": "改一改。"}])
    assert drafted["renamed"] == {}
    locked = service.set_lock(app, pid, base_version=drafted["version"], segment_id=sid, locked=True)
    assert locked["renamed"] == {}
    unlocked = service.set_lock(app, pid, base_version=locked["version"], segment_id=sid, locked=False)
    assert unlocked["renamed"] == {}
    restored = service.restore_version(app, pid, base_version=unlocked["version"], target_version=base_v)
    assert restored["renamed"] == {}


# ---------------------------------------------------------------------------
# 4. `public_clashes` formatting
# ---------------------------------------------------------------------------


def test_public_clashes_shape_taipei_time_and_anchor_no():
    segments = [
        {"id": "a", "text": "第一段"},
        {"id": "b", "text": "第二段"},
        {"id": "c", "text": "第三段"},
    ]
    raw = [
        {
            "id": "b",
            "base": "旧",
            "now": "那边",
            "mine": "这边",
            "reason": "changed",
            "anchor": "a",
            "at": "2026-12-25T08:07:00+00:00",  # 16:07 Asia/Taipei
        },
        {
            "id": "gone",
            "base": "被删的",
            "now": None,
            "mine": "我改了",
            "reason": "deleted",
            "anchor": "a",
            "at": None,
        },
        {
            "id": "gone_head",
            "base": "开头被删",
            "now": None,
            "mine": "开头我的",
            "reason": "deleted",
            "anchor": "",
            "at": "",
        },
        {
            "id": "c",
            "base": "原3",
            "now": "那边改了3",
            "mine": None,
            "reason": "edited",
            "anchor": "b",
            "at": "2026-12-25T16:30:00Z",  # 00:30 next day Asia/Taipei
        },
    ]
    out = service.public_clashes(raw, segments)
    assert out[0]["no"] == 2
    assert out[0]["deskText"] == "那边"
    assert out[0]["hereText"] == "这边"
    assert out[0]["deskAt"] == "16:07"
    assert out[0]["hereAt"] == "16:07"
    assert out[0]["reason"] == "changed"

    assert out[1]["no"] == 1
    assert out[1]["deskText"] is None
    assert out[1]["hereText"] == "我改了"
    assert out[1]["deskAt"] == ""
    assert out[1]["hereAt"] == ""

    assert out[2]["no"] == 0
    assert out[2]["deskText"] is None
    assert out[2]["hereText"] == "开头我的"

    assert out[3]["no"] == 3
    assert out[3]["deskText"] == "那边改了3"
    assert out[3]["hereText"] is None
    assert out[3]["deskAt"] == "00:30"


# ---------------------------------------------------------------------------
# 5. Empty segments (skip new, chain after, edit->drop, 422 empty_script)
# ---------------------------------------------------------------------------


def test_empty_segments_local_and_desk(tmp_path, monkeypatch):
    # --- Local ---
    app, _store, project = _make_local_app(tmp_path / "local", monkeypatch)
    pid = project["id"]
    base_v = project["documents"]["script"]["version"]
    s1, s2, s3 = service.read_sheet(app, pid, "script")["script"]["segments"]

    # Empty new segment skipped, chained insert attaches after s1, existing edit to blank drops s2
    r = service.save_draft(app, pid, base_version=base_v, changes=[
        {"after": s1["id"], "id": "new_blank", "text": "   \n\t "},
        {"after": "new_blank", "id": "new_after_blank", "text": "紧跟第一段。"},
        {"id": s2["id"], "text": "   "},
    ])
    ids = [s["id"] for s in r["segments"]]
    assert "new_blank" not in ids
    assert s2["id"] not in ids
    assert ids == [s1["id"], "new_after_blank", s3["id"]]

    # Drop all except one, then blanking the last segment returns 422 empty_script
    r2 = service.save_draft(app, pid, base_version=r["version"], changes=[
        {"id": s1["id"], "drop": True},
        {"id": "new_after_blank", "drop": True},
    ])
    assert len(r2["segments"]) == 1
    st_err, body_err = _dispatch(app, "script.draft", {
        "projectId": pid,
        "baseVersion": r2["version"],
        "changes": [{"id": s3["id"], "text": "   "}],
    })
    assert st_err == 422
    assert body_err["error"]["code"] == "empty_script"
    assert body_err["error"]["message"] == "至少留一段。"

    # --- Desk ---
    d_app, _d_store, d_pid, _desk_state_path = _make_desk_fixture(tmp_path / "desk", monkeypatch)
    service.read_sheet(d_app, d_pid, "script")
    rd = service.save_draft(d_app, d_pid, base_version=1, changes=[
        {"after": "p_111111111111", "id": "new_d_blank", "text": "   "},
        {"after": "new_d_blank", "id": "new_d_real", "text": "紧跟p1。"},
        {"id": "p_222222222222", "text": ""},
    ])
    d_ids = [s["id"] for s in rd["segments"]]
    assert "new_d_blank" not in d_ids
    assert "p_222222222222" not in d_ids
    assert d_ids == ["p_111111111111", "new_d_real", "p_333333333333", "p_444444444444"]

    # Blanking the last remaining segment on Desk returns 422 empty_script
    service.save_draft(d_app, d_pid, base_version=1, changes=[
        {"id": "p_111111111111", "drop": True},
        {"id": "new_d_real", "drop": True},
        {"id": "p_333333333333", "drop": True},
    ])
    with pytest.raises(service.ScriptSheetError) as exc_info:
        service.save_draft(d_app, d_pid, base_version=1, changes=[
            {"id": "p_444444444444", "text": "   "},
        ])
    assert exc_info.value.http_status == 422
    assert exc_info.value.code == "empty_script"
    assert exc_info.value.message == "至少留一段。"


# ---------------------------------------------------------------------------
# 6. 200-round fuzz: two windows + Planning Desk + random retries
# ---------------------------------------------------------------------------


class _InMemoryDeskPort:
    """Fast in-memory DeskPort matching Planning Desk's show/save/409 contract."""

    def __init__(self, initial_segments: list[dict[str, str]]) -> None:
        self.version = 1
        self.segments = [dict(s) for s in initial_segments]
        self.history: dict[int, list[dict[str, str]]] = {1: [dict(s) for s in initial_segments]}
        self.versions: list[dict[str, Any]] = [
            {
                "version": 1,
                "at": "2026-12-25T02:00:00+00:00",
                "editSource": "planning_desk",
                "editSourceName": None,
                "what": "初稿",
                "isFinal": False,
            },
        ]

    def _new_id(self) -> str:
        return f"p_{uuid.uuid4().hex[:12]}"

    def show(self, work_id: str, *, version: int | None = None) -> dict[str, Any]:
        ver = self.version if version is None else version
        segs_out = self.history.get(ver, self.segments)
        return {
            "work": work_id,
            "version": self.version if version is None else ver,
            "segments": [dict(s) for s in segs_out],
            "versions": [dict(v) for v in self.versions],
            "finalVersion": None,
            "refs": [],
            "refsError": None,
            "conversationTurns": [],
            "pendingCandidate": None,
            "nods": [],
            "openUrl": f"https://desk.example/works/{work_id}",
        }

    def save(self, work_id: str, base_version: int, edits: list[dict[str, Any]]) -> dict[str, Any]:
        if int(base_version) != self.version:
            raise dp.DeskChanged("stale")
        cur = [dict(s) for s in self.segments]
        added: list[dict[str, Any]] = []
        changed = False
        for idx, edit in enumerate(edits):
            if edit.get("drop") is True:
                pos = next((i for i, s in enumerate(cur) if s["id"] == edit["id"]), -1)
                if pos >= 0:
                    cur.pop(pos)
                    changed = True
            elif "after" in edit:
                text = str(edit.get("text") or "").strip()
                if not text:
                    continue
                new_id = self._new_id()
                anchor = str(edit.get("after") or "")
                pos = 0 if not anchor else next((i + 1 for i, s in enumerate(cur) if s["id"] == anchor), len(cur))
                cur.insert(pos, {"id": new_id, "text": text})
                added.append({"index": idx, "id": new_id})
                changed = True
            else:
                pos = next((i for i, s in enumerate(cur) if s["id"] == edit["id"]), -1)
                if pos >= 0 and cur[pos]["text"] != str(edit["text"]).strip():
                    cur[pos]["text"] = str(edit["text"]).strip()
                    changed = True
        if not changed:
            return {"work": work_id, "version": self.version, "segments": [dict(s) for s in cur], "added": [], "unchanged": True}
        prev_texts = {s["text"] for s in self.segments}
        self.version += 1
        self.segments = cur
        self.history[self.version] = [dict(s) for s in cur]
        self.versions.append({
            "version": self.version,
            "at": "2026-12-25T02:00:00+00:00",
            "editSource": "studio",
            "editSourceName": None,
            "what": "制作台修改",
            "isFinal": False,
        })
        self.last_written_ver = getattr(self, "last_written_ver", {})
        for s in cur:
            if s["text"] not in prev_texts or s["text"] not in self.last_written_ver:
                self.last_written_ver[s["text"]] = self.version
        return {"work": work_id, "version": self.version, "segments": [dict(s) for s in cur], "added": added, "unchanged": False}

    def desk_edit(self, rng: random.Random, label: str) -> str | None:
        action = rng.choice(["edit", "edit", "insert", "drop"])
        if action == "edit" and self.segments:
            target = rng.choice(self.segments)
            target["text"] = label
        elif action == "insert":
            anchor_idx = rng.randrange(len(self.segments) + 1)
            self.segments.insert(anchor_idx, {"id": self._new_id(), "text": label})
        elif action == "drop" and len(self.segments) > 1:
            self.segments.pop(rng.randrange(len(self.segments)))
            label = None
        else:
            return None
        self.version += 1
        self.history[self.version] = [dict(s) for s in self.segments]
        self.versions.append({
            "version": self.version,
            "at": "2026-12-25T02:00:00+00:00",
            "editSource": "planning_desk",
            "editSourceName": "策划",
            "what": "策划台修改",
            "isFinal": False,
        })
        if label is not None:
            self.last_written_ver = getattr(self, "last_written_ver", {})
            self.last_written_ver[label] = self.version
        return label


def test_same_window_edits_five_times_unsent_no_clash_no_kept(tmp_path, monkeypatch):
    app, store, pid, desk_state_path = _make_desk_fixture(tmp_path, monkeypatch)
    service.read_sheet(app, pid, "script")

    # Existing segment edited 5 times in a row without flushing
    prev = "第二段原文。"
    for i in range(1, 6):
        nxt = f"连改第{i}次。"
        res = service.save_draft(app, pid, base_version=1, changes=[
            {"id": "p_222222222222", "text": nxt, "was": prev},
        ])
        assert res["clashes"] == [], f"edit #{i} falsely clashed: {res['clashes']}"
        prev = nxt
    shown = service.read_sheet(app, pid, "script")
    assert shown["link"]["clashes"] == []
    assert [k for v in shown["versions"] for k in (v.get("kept") or [])] == []

    # Newly added segment edited 5 times in a row without flushing
    service.save_draft(app, pid, base_version=1, changes=[
        {"after": "p_222222222222", "id": "new_five", "text": "新段第1次。"},
    ])
    prev_new = "新段第1次。"
    for i in range(2, 6):
        nxt = f"新段第{i}次。"
        res = service.save_draft(app, pid, base_version=1, changes=[
            {"id": "new_five", "text": nxt, "was": prev_new},
        ])
        assert res["clashes"] == [], f"new seg edit #{i} falsely clashed: {res['clashes']}"
        prev_new = nxt
    shown2 = service.read_sheet(app, pid, "script")
    assert shown2["link"]["clashes"] == []
    assert [k for v in shown2["versions"] for k in (v.get("kept") or [])] == []

    # Flush once -> Planning Desk receives only the 5th sentence for both segments
    assert desk_sheet.flush(app, pid, force=True)["status"] == "saved"
    desk_segs = fake.read_state(desk_state_path)["works"]["w_demo"]["segments"]
    by_id = {s["id"]: s["text"] for s in desk_segs}
    assert by_id["p_222222222222"] == "连改第5次。"
    new_hits = [s for s in desk_segs if "新段第" in s["text"]]
    assert len(new_hits) == 1
    assert new_hits[0]["text"] == "新段第5次。"
    copy_after = json.loads(_copy_path(store, pid).read_text(encoding="utf-8"))
    assert copy_after["kept"] == []
    assert copy_after["clashes"] == []


def test_same_window_edits_five_times_while_second_is_sending(tmp_path, monkeypatch):
    app, store, pid, desk_state_path = _make_desk_fixture(tmp_path, monkeypatch)
    service.read_sheet(app, pid, "script")

    # Edits #1 and #2 on both an existing segment and a new segment
    service.save_draft(app, pid, base_version=1, changes=[
        {"id": "p_333333333333", "text": "在途旧段1。", "was": "第三段原文。"},
        {"after": "p_333333333333", "id": "new_send5", "text": "在途新段1。"},
    ])
    service.save_draft(app, pid, base_version=1, changes=[
        {"id": "p_333333333333", "text": "在途旧段2。", "was": "在途旧段1。"},
        {"id": "new_send5", "text": "在途新段2。", "was": "在途新段1。"},
    ])

    # Snapshot #2 as currently in-flight (`sending`)
    copy_data = json.loads(_copy_path(store, pid).read_text(encoding="utf-8"))
    edits_snap, new_temps_snap = desk_sheet._wire_edits(copy_data)
    snap = {
        "id": "snd_five",
        "baseVersion": int(copy_data["base"]["version"]),
        "baseSegments": list(copy_data["base"]["segments"]),
        "edits": edits_snap,
        "newTempIds": new_temps_snap,
        "mineItems": copy.deepcopy(copy_data["mine"]),
        "startedAt": "2026-12-25T11:00:00+08:00",
    }
    copy_data["sending"] = snap
    write_text_atomic(_copy_path(store, pid), json.dumps(copy_data, ensure_ascii=False))

    # Edits #3, #4, #5 while #2 is sending -> zero clashes, zero kept
    prev_old, prev_new = "在途旧段2。", "在途新段2。"
    for i in (3, 4, 5):
        nxt_old, nxt_new = f"在途旧段{i}。", f"在途新段{i}。"
        res = service.save_draft(app, pid, base_version=1, changes=[
            {"id": "p_333333333333", "text": nxt_old, "was": prev_old},
            {"id": "new_send5", "text": nxt_new, "was": prev_new},
        ])
        assert res["clashes"] == [], f"in-flight edit #{i} falsely clashed: {res['clashes']}"
        prev_old, prev_new = nxt_old, nxt_new

    # Finish in-flight send #2, then flush remaining edits to Planning Desk
    send2 = dp.port_for(app).save("w_demo", snap["baseVersion"], snap["edits"])
    desk_sheet._complete_send(
        app, pid, snap,
        is_put=False,
        version=send2["version"],
        remote_segs=send2["segments"],
        added=send2["added"],
        refreshed=None,
        unchanged=False,
        clock=lambda: 200.0,
    )
    assert desk_sheet.flush(app, pid, force=True)["status"] == "saved"

    desk_segs = fake.read_state(desk_state_path)["works"]["w_demo"]["segments"]
    by_id = {s["id"]: s["text"] for s in desk_segs}
    assert by_id["p_333333333333"] == "在途旧段5。"
    new_hits = [s for s in desk_segs if "在途新段" in s["text"]]
    assert len(new_hits) == 1
    assert new_hits[0]["text"] == "在途新段5。"
    copy_final = json.loads(_copy_path(store, pid).read_text(encoding="utf-8"))
    assert copy_final["clashes"] == []
    assert copy_final["kept"] == []


def test_fuzz_200_rounds_no_desk_edits_never_clashes(tmp_path, monkeypatch):
    app, store, pid, _desk_state_path = _make_desk_fixture(tmp_path, monkeypatch)
    port = _InMemoryDeskPort([
        {"id": "p_111111111111", "text": "静稿一"},
        {"id": "p_222222222222", "text": "静稿二"},
        {"id": "p_333333333333", "text": "静稿三"},
        {"id": "p_444444444444", "text": "静稿四"},
    ])
    monkeypatch.setattr(dp, "port_for", lambda _app: port)
    rng = random.Random(20261226)
    init = service.read_sheet(app, pid, "script")
    view = {s["id"]: s["text"] for s in init["script"]["segments"]}
    ver = init["version"]
    last_req = None
    temp_seq = 0

    for round_idx in range(1, 201):
        op = rng.choices(["edit", "insert", "retry", "drop", "flush", "refresh"], weights=[35, 15, 15, 10, 15, 10], k=1)[0]
        if op == "edit":
            sid = rng.choice(list(view.keys()))
            label = f"单窗{round_idx}"
            req = [{"id": sid, "text": label, "was": view[sid]}]
            last_req = (ver, copy.deepcopy(req))
            res = service.save_draft(app, pid, base_version=ver, changes=req)
            assert res["clashes"] == [], f"round {round_idx}: unexpected clash {res['clashes']}"
            view = {s["id"]: s["text"] for s in res["segments"]}
            ver = res["version"]
        elif op == "insert":
            temp_seq += 1
            anchor = rng.choice(["", *view.keys()])
            req = [{"after": anchor, "id": f"new_s_{temp_seq}", "text": f"单新{round_idx}"}]
            last_req = (ver, copy.deepcopy(req))
            res = service.save_draft(app, pid, base_version=ver, changes=req)
            assert res["clashes"] == [], f"round {round_idx}: unexpected clash {res['clashes']}"
            view = {s["id"]: s["text"] for s in res["segments"]}
            ver = res["version"]
        elif op == "drop" and len(view) > 1:
            sid = rng.choice(list(view.keys()))
            req = [{"id": sid, "drop": True, "was": view[sid]}]
            last_req = (ver, copy.deepcopy(req))
            res = service.save_draft(app, pid, base_version=ver, changes=req)
            assert res["clashes"] == [], f"round {round_idx}: unexpected clash {res['clashes']}"
            view = {s["id"]: s["text"] for s in res["segments"]}
            ver = res["version"]
        elif op == "retry" and last_req is not None:
            r_ver, r_req = last_req
            try:
                res = service.save_draft(app, pid, base_version=r_ver, changes=copy.deepcopy(r_req))
                assert res["clashes"] == [], f"round {round_idx}: unexpected retry clash {res['clashes']}"
            except service.ScriptSheetError as exc:
                assert exc.http_status in (409, 422)
        elif op == "flush":
            res_f = desk_sheet.flush(app, pid, force=True)
            assert res_f["status"] != "clashes", f"round {round_idx}: flush falsely clashed"
            shown = service.read_sheet(app, pid, "script")
            view = {s["id"]: s["text"] for s in shown["script"]["segments"]}
            ver = shown["version"]
        elif op == "refresh":
            desk_sheet._refresh_copy(app, pid)
            shown = service.read_sheet(app, pid, "script")
            assert shown["link"]["clashes"] == [], f"round {round_idx}: refresh falsely clashed"
            view = {s["id"]: s["text"] for s in shown["script"]["segments"]}
            ver = shown["version"]

        shown = service.read_sheet(app, pid, "script")
        assert shown["link"]["clashes"] == [], f"round {round_idx}: clashes must stay empty when desk never moved"
        eff_ids = [s["id"] for s in shown["script"]["segments"]]
        assert len(eff_ids) == len(set(eff_ids))

    copy_data = json.loads(_copy_path(store, pid).read_text(encoding="utf-8"))
    assert copy_data["clashes"] == []


def test_fuzz_200_rounds_two_windows_and_desk_no_dupes_no_lost_text(tmp_path, monkeypatch):
    app, store, pid, _desk_state_path = _make_desk_fixture(tmp_path, monkeypatch)
    port = _InMemoryDeskPort([
        {"id": "p_111111111111", "text": "初始一"},
        {"id": "p_222222222222", "text": "初始二"},
        {"id": "p_333333333333", "text": "初始三"},
        {"id": "p_444444444444", "text": "初始四"},
    ])
    port.last_written_ver = {s["text"]: 1 for s in port.segments}
    monkeypatch.setattr(dp, "port_for", lambda _app: port)

    rng = random.Random(20261225)
    initial_sheet = service.read_sheet(app, pid, "script")
    # Two windows each remember their own view of segments & baseVersion
    windows = [
        {"ver": initial_sheet["version"], "segs": {s["id"]: s["text"] for s in initial_sheet["script"]["segments"]}, "last_req": None},
        {"ver": initial_sheet["version"], "segs": {s["id"]: s["text"] for s in initial_sheet["script"]["segments"]}, "last_req": None},
    ]
    # Track every accepted unique sentence ever submitted by either window or desk
    all_seen_texts: set[str] = {s["text"] for s in port.segments}
    intentionally_replaced: set[str] = set()
    clash_origin_ver: dict[str, int] = {}
    prev_copy_ver = initial_sheet["version"]
    temp_seq = 0

    for round_idx in range(1, 201):
        op = rng.choices(
            ["win0", "win1", "retry0", "retry1", "desk", "flush", "refresh", "settle"],
            weights=[24, 24, 10, 10, 16, 8, 4, 4],
            k=1,
        )[0]

        prev_clash_ids = {c["id"] for c in service.read_sheet(app, pid, "script")["link"]["clashes"]}

        if op in ("win0", "win1"):
            w = windows[0 if op == "win0" else 1]
            cur_ids = list(w["segs"].keys())
            if not cur_ids:
                cur_ids = [""]
            action = rng.choice(["edit", "edit", "insert", "empty_new", "drop"])
            label = f"句{round_idx}_{op}"
            replaced_was: str | None = None
            if action == "edit":
                sid = rng.choice(cur_ids)
                if not sid:
                    continue
                replaced_was = w["segs"][sid]
                req = [{"id": sid, "text": label, "was": replaced_was}]
            elif action == "insert":
                temp_seq += 1
                anchor = rng.choice(["", *cur_ids])
                req = [{"after": anchor, "id": f"new_fz_{temp_seq}", "text": label}]
            elif action == "empty_new":
                temp_seq += 1
                anchor = rng.choice(["", *cur_ids])
                req = [
                    {"after": anchor, "id": f"new_em_{temp_seq}", "text": "   "},
                    {"after": f"new_em_{temp_seq}", "id": f"new_fz_{temp_seq}", "text": label},
                ]
            else:
                sid = rng.choice(cur_ids)
                if not sid:
                    continue
                replaced_was = w["segs"][sid]
                req = [{"id": sid, "drop": True, "was": replaced_was}]
                label = None

            w["last_req"] = (w["ver"], copy.deepcopy(req))
            try:
                res = service.save_draft(app, pid, base_version=w["ver"], changes=req)
            except service.ScriptSheetError as exc:
                assert exc.http_status in (409, 422), f"unexpected error: {exc}"
                continue
            for cl in res["clashes"]:
                if cl["id"] not in prev_clash_ids:
                    clash_origin_ver[cl["id"]] = w["ver"]
            if res["saved"] and replaced_was:
                intentionally_replaced.add(replaced_was)
            if label:
                all_seen_texts.add(label)
            # Window optionally updates its view immediately (simulating normal sync vs stale window)
            if rng.random() < 0.6:
                w["ver"] = res["version"]
                w["segs"] = {s["id"]: s["text"] for s in res["segments"]}

        elif op in ("retry0", "retry1"):
            w = windows[0 if op == "retry0" else 1]
            if w["last_req"] is None:
                continue
            r_ver, r_changes = w["last_req"]
            try:
                res = service.save_draft(app, pid, base_version=r_ver, changes=copy.deepcopy(r_changes))
                for cl in res["clashes"]:
                    if cl["id"] not in prev_clash_ids:
                        clash_origin_ver[cl["id"]] = r_ver
            except service.ScriptSheetError as exc:
                assert exc.http_status in (409, 422), f"unexpected error on retry: {exc}"

        elif op == "desk":
            new_label = port.desk_edit(rng, f"台{round_idx}")
            if new_label:
                all_seen_texts.add(new_label)

        elif op == "flush":
            desk_sheet.flush(app, pid, force=True)
            for cl in service.read_sheet(app, pid, "script")["link"]["clashes"]:
                if cl["id"] not in prev_clash_ids:
                    clash_origin_ver[cl["id"]] = prev_copy_ver

        elif op == "refresh":
            desk_sheet._refresh_copy(app, pid)
            for cl in service.read_sheet(app, pid, "script")["link"]["clashes"]:
                if cl["id"] not in prev_clash_ids:
                    clash_origin_ver[cl["id"]] = prev_copy_ver

        elif op == "settle":
            shown = service.read_sheet(app, pid, "script")
            if shown["link"]["clashes"]:
                cl = rng.choice(shown["link"]["clashes"])
                keep = rng.choice(["desk", "here", "both"])
                desk_sheet.settle(app, pid, segment_id=cl["id"], keep=keep)
                clash_origin_ver.pop(cl["id"], None)

        # Invariant check EVERY round:
        shown = service.read_sheet(app, pid, "script")
        prev_copy_ver = shown["version"]
        eff_ids = [s["id"] for s in shown["script"]["segments"]]
        assert len(eff_ids) == len(set(eff_ids)), f"round {round_idx}: duplicate eff ids {eff_ids}"

        desk_ids = [s["id"] for s in port.segments]
        assert len(desk_ids) == len(set(desk_ids)), f"round {round_idx}: duplicate desk ids {desk_ids}"

        # Every clash's deskText must come from Planning Desk at a version strictly newer than the window/copy sync
        for cl in shown["link"]["clashes"]:
            dt = cl["deskText"]
            if dt is not None:
                assert dt in port.last_written_ver, f"round {round_idx} (op={op}): clash deskText not from desk: {dt!r}"
                assert port.last_written_ver[dt] > clash_origin_ver[cl["id"]], (
                    f"round {round_idx} (op={op}): clash deskText {dt!r} written at v{port.last_written_ver[dt]} "
                    f"<= origin v{clash_origin_ver[cl['id']]}"
                )

        # No duplicate generated labels across segments (catches duplicate inserts with fresh IDs)
        eff_gen_texts = [s["text"] for s in shown["script"]["segments"] if s["text"].startswith(("句", "台"))]
        assert len(eff_gen_texts) == len(set(eff_gen_texts)), f"round {round_idx}: duplicate eff texts {eff_gen_texts}"
        desk_gen_texts = [s["text"] for s in port.segments if s["text"].startswith(("句", "台"))]
        assert len(desk_gen_texts) == len(set(desk_gen_texts)), f"round {round_idx}: duplicate desk texts {desk_gen_texts}"

        # Build union of all surviving/preserved texts
        copy_data = json.loads(_copy_path(store, pid).read_text(encoding="utf-8"))
        preserved: set[str] = set()
        preserved.update(s["text"] for s in shown["script"]["segments"])
        preserved.update(s["text"] for s in port.segments)
        for hist_segs in port.history.values():
            preserved.update(s["text"] for s in hist_segs)
        for cl in copy_data.get("clashes") or []:
            if cl.get("now"):
                preserved.add(str(cl["now"]))
            if cl.get("mine"):
                preserved.add(str(cl["mine"]))
        for k in copy_data.get("kept") or []:
            if k.get("text"):
                preserved.add(str(k["text"]))
        for m in copy_data.get("mine") or []:
            if m.get("text"):
                preserved.add(str(m["text"]))

        preserved_blob = "\n".join(preserved)
        missing = [
            t for t in (all_seen_texts - intentionally_replaced)
            if t not in preserved and t not in preserved_blob
        ]
        assert not missing, f"round {round_idx} (op={op}): lost texts {missing}"

    # Final flush + check no duplicates in Planning Desk
    desk_sheet.flush(app, pid, force=True)
    final_desk_ids = [s["id"] for s in port.segments]
    assert len(final_desk_ids) == len(set(final_desk_ids))
    assert port.version >= 2


def test_desk_refresh_skipped_while_sending_or_stale_never_reports_same_and_catches_up(tmp_path, monkeypatch):
    """Skipped or stale pulls must keep link.state != 'same' and catch up once unblocked."""
    import threading
    import time

    app, store, pid, desk_state_path = _make_desk_fixture(tmp_path, monkeypatch)
    service.read_sheet(app, pid, "script")

    # 1) flush(force=True) with no local edits must pull remote Planning Desk edits.
    fake.edit_on_desk(desk_state_path, "w_demo", [{"id": "p_222222222222", "text": "策划台新改。"}])
    res_pull = desk_sheet.flush(app, pid, force=True)
    assert res_pull["status"] == "idle"
    after_pull = service.read_sheet(app, pid, "script")
    assert after_pull["script"]["segments"][1]["text"] == "策划台新改。"
    assert after_pull["link"]["state"] == "same"

    # 2) Stale (>30s) read schedules background refresh and MUST NOT report 'same' before it finishes.
    entered = threading.Event()
    release = threading.Event()
    orig_show = dp.DeskPort.show

    def gated_show(self, work_id, *, version=None):
        entered.set()
        assert release.wait(5.0)
        return orig_show(self, work_id, version=version)

    fake.edit_on_desk(desk_state_path, "w_demo", [{"id": "p_111111111111", "text": "超过三十秒后的字。"}])
    cpath = _copy_path(store, pid)
    copy_data = json.loads(cpath.read_text(encoding="utf-8"))
    copy_data["lastCheckedAt"] = time.time() - 60.0
    write_text_atomic(cpath, json.dumps(copy_data, ensure_ascii=False, indent=2))

    monkeypatch.setattr(dp.DeskPort, "show", gated_show)
    mid = service.read_sheet(app, pid, "script")
    assert entered.wait(5.0)
    assert mid["link"]["state"] != "same", f"stale read claimed synced while refresh pending: {mid['link']}"

    # 3) Second refresh request while one is in flight is remembered and runs right after.
    desk_sheet._schedule_refresh(app, pid)
    fake.edit_on_desk(desk_state_path, "w_demo", [{"id": "p_333333333333", "text": "排队补拉的字。"}])
    release.set()

    deadline = time.time() + 5.0
    final = service.read_sheet(app, pid, "script")
    while time.time() < deadline:
        final = service.read_sheet(app, pid, "script")
        if (
            final["script"]["segments"][2]["text"] == "排队补拉的字。"
            and final["link"]["state"] == "same"
        ):
            break
        time.sleep(0.05)

    assert final["script"]["segments"][0]["text"] == "超过三十秒后的字。"
    assert final["script"]["segments"][2]["text"] == "排队补拉的字。"
    assert final["link"]["state"] == "same"

    # 4) _refresh_copy encountering base version drift keeps refreshPending=True and catches up.
    monkeypatch.setattr(dp.DeskPort, "show", orig_show)
    real_show = dp.DeskPort.show
    bumped = {"done": False}

    def drift_show(self, work_id, *, version=None):
        shown = real_show(self, work_id, version=version)
        if not bumped["done"]:
            bumped["done"] = True
            with desk_sheet._locked_copy(app, pid):
                cur = desk_sheet._read_copy(app, pid)
                cur["base"]["version"] += 1
                desk_sheet._write_copy(app, pid, cur)
            fake.edit_on_desk(desk_state_path, "w_demo", [{"id": "p_444444444444", "text": "漂移后补拉的字。"}])
        return shown

    monkeypatch.setattr(dp.DeskPort, "show", drift_show)
    desk_sheet._refresh_copy(app, pid)
    after_drift = service.read_sheet(app, pid, "script")
    assert after_drift["script"]["segments"][3]["text"] == "漂移后补拉的字。"
    assert after_drift["link"]["state"] == "same"

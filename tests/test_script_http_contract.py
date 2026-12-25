"""HTTP contract tests for all script, storyboard, and edit-plan Studio routes (S23)."""
from __future__ import annotations

import http.client
import json
import sys
import threading
import time
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from scripts.atomic_write import write_json_atomic, write_text_atomic
from scripts.bridge.openclaw_product_contract import video_digest
from studio.constants import RUN_RECORD_SCHEMA
from studio.desk.sessions import issue_session
from studio.direct import handoff_contract
from studio.project_store import ProjectStore
from studio.server import StudioApplication, register_studio_choice_reader
from tests import fake_planning_desk as fake
from tests._studio_page import approve_ask, browser_headers

FAKE_SCRIPT = str(Path(fake.__file__).resolve())


def _http_json(
    port: int,
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    payload = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    req_headers = {"Content-Type": "application/json", **(headers or {})}
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    try:
        conn.request(method, path, payload, req_headers)
        resp = conn.getresponse()
        raw = resp.read()
        return resp.status, json.loads(raw.decode("utf-8"))
    finally:
        conn.close()


def _wait_until(predicate, *, timeout: float = 5.0, interval: float = 0.02):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(interval)
    raise AssertionError(f"condition not met within {timeout}s; last={last!r}")


@contextmanager
def _live_server(
    state_dir: Path,
    *,
    planning_cmd: list[str] | None = None,
    generate_text=None,
):
    store = ProjectStore(state_dir)
    app = StudioApplication(store)
    app.planning_command = planning_cmd
    app.script_ai_generate = generate_text
    server = ThreadingHTTPServer(("127.0.0.1", 0), app.handler())
    port = server.server_port
    origin = f"http://127.0.0.1:{port}"
    app.video_workflow.origin = origin
    app.server = server
    server.desk_sessions = issue_session(state_dir, origin + "/")
    thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    thread.start()
    try:
        st, boot = _http_json(port, "GET", "/api/bootstrap")
        assert st == 200, boot
        csrf = boot["csrfToken"]
        headers = browser_headers(server, csrf=csrf, app=app)
        yield server, app, store, port, csrf, headers
    finally:
        server.shutdown()
        thread.join(timeout=5)
        register_studio_choice_reader(None)
        if hasattr(app, "roughcut"):
            app.roughcut.close()
        app.review_jobs.close()
        app.video_workflow.close()
        server.server_close()


def _make_local_project(
    tmp_path: Path,
    monkeypatch,
    *,
    lines: list[str] | None = None,
    with_board: bool = False,
) -> tuple[ProjectStore, Path, str]:
    media_root = tmp_path / "media"
    state_dir = tmp_path / "state"
    ws = media_root / "pieces" / "local-ws"
    ws.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    monkeypatch.setenv("MUSIC_LIBRARY_ROOT", str(tmp_path / "music"))
    store = ProjectStore(state_dir)
    project = store.create_project(title="合同测试本机稿", platform="抖音", local_workspace=str(ws))
    pid = project["id"]
    script_lines = lines or [
        "第一段原文。",
        "第二段原文。",
        "第三段原文。",
    ]
    store.save_blocks(
        pid,
        "script",
        [
            {"id": f"sg_a{idx}", "title": "", "body": text, "locked": False}
            for idx, text in enumerate(script_lines, 1)
        ],
        base_version=project["documents"]["script"]["version"],
        actor="user",
        reason="seed",
    )
    if with_board:
        proj = store.get_project(pid)
        store.save_blocks(
            pid,
            "storyboard",
            [
                {
                    "id": "shot_1",
                    "title": "开场特写",
                    "body": "时长：3.0\n画面：人物直视镜头\n旁白：第一段原文。\n屏幕字：\n声音：",
                    "locked": False,
                    "link": {
                        "segments": [{"id": "sg_a1", "digest": "sha256:stale"}],
                        "asset": None,
                        "reshoot": False,
                        "scriptVersion": 1,
                    },
                },
                {
                    "id": "shot_2",
                    "title": "中景镜头",
                    "body": "时长：4.0\n画面：展示桌面\n旁白：第二段原文。\n屏幕字：\n声音：",
                    "locked": False,
                    "link": {
                        "segments": [{"id": "sg_a2", "digest": "sha256:stale"}],
                        "asset": None,
                        "reshoot": False,
                        "scriptVersion": 1,
                    },
                },
            ],
            base_version=proj["documents"]["storyboard"]["version"],
            actor="user",
            reason="seed_board",
        )
    return store, state_dir, pid


def _make_desk_project(
    tmp_path: Path,
    monkeypatch,
    *,
    work_id: str = "w_demo",
    ask_policy: str = "auto",
) -> tuple[ProjectStore, Path, str, Path, list[str], str]:
    media_root = tmp_path / "media"
    state_dir = tmp_path / "state"
    ws = media_root / "pieces" / "desk-ws"
    ws.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    monkeypatch.setenv("MUSIC_LIBRARY_ROOT", str(tmp_path / "music"))

    store = ProjectStore(state_dir)
    project = store.create_project(title="合同测试策划台稿", platform="抖音", local_workspace=str(ws))
    pid = project["id"]
    rev = project["revision"]
    job_id = "job-s23-1"

    mx_identity = {
        "job_id": job_id,
        "work_id": work_id,
        "work_revision": 1,
        "project_id": pid,
        "project_revision": rev,
        "catalog_digest": "cat-s23",
        "confirmation_ref": "conf-s23",
    }
    mx_payload = {"identity": mx_identity, "scope": "test"}
    digest = video_digest(mx_payload)
    mx = {**mx_payload, "handoff_digest": digest}

    segs = [
        {"id": "p_111111111111", "text": "第一段原文。"},
        {"id": "p_222222222222", "text": "第二段原文。"},
        {"id": "p_333333333333", "text": "第三段原文。"},
        {"id": "p_444444444444", "text": "第四段原文。"},
    ]
    descriptor = {
        "scope": "video_handoff_v1",
        "binding_id": "bind-s23",
        "binding_generation": 1,
        "identity": {
            "jobId": job_id,
            "publicVariantId": work_id,
            "workRevision": 1,
            "photoProjectId": pid,
            "photoProjectRevision": rev,
            "catalogDigest": "cat-s23",
            "confirmationRef": "conf-s23",
        },
        "mxHandoff": mx,
        "shots": [
            {
                "shot": {"shotId": f"s{idx}", "startSeconds": idx * 2.0, "endSeconds": (idx + 1) * 2.0},
                "dialogue": s["text"],
                "subtitle": s["text"],
                "camera": "近景",
                "audio": "原声",
                "visual": {"text": f"画面{idx}"},
            }
            for idx, s in enumerate(segs, 1)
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
        "project_root_ref": "pieces/desk-ws",
        "workspace_ref": "pieces/desk-ws",
        "binding_id": "bind-s23",
        "binding_generation": 1,
        "confirmation_ref": "conf-s23",
        "input_ref": f"video-inputs/{job_id}/video.json",
        "catalog_digest": "cat-s23",
        "identity": mx_identity,
        "handoff_digest": digest,
        "steps": [],
        "candidate_ref": "cand-1",
        "request_id": "req-s23-1",
        "source_refs": [],
        "delivered_at": "2026-12-25T00:00:00Z",
    }
    rec_path = handoff_contract.run_record_path(handoff_contract.selection_root(media_root), job_id)
    write_text_atomic(rec_path, json.dumps(record, ensure_ascii=False))

    desk_state_path = tmp_path / "desk_state.json"
    desk_state = fake.default_state()
    desk_state["askPolicy"] = ask_policy
    desk_state["works"][work_id]["title"] = "合同测试策划台稿"
    desk_state["works"][work_id]["segments"] = [dict(s) for s in segs]
    desk_state["works"][work_id]["history"] = {"1": [dict(s) for s in segs]}
    desk_state["works"][work_id]["refs"] = [
        {"id": "r1", "kind": "brief", "title": "选题", "note": "说明", "url": f"https://desk.example/works/{work_id}/brief"}
    ]
    fake.write_state(desk_state_path, desk_state)
    cmd = [sys.executable, FAKE_SCRIPT, "--state", str(desk_state_path)]
    return store, state_dir, pid, desk_state_path, cmd, work_id


def _disk_script_texts(store: ProjectStore, pid: str) -> list[tuple[str, str, bool]]:
    blocks = store.get_project(pid)["documents"]["script"]["blocks"]
    return [(b["id"], b["body"], bool(b.get("locked", False))) for b in blocks]


def _copy_path(store: ProjectStore, pid: str) -> Path:
    return store.state_dir / "script-copies" / f"{pid}.json"


def _asks_path(store: ProjectStore, pid: str) -> Path:
    return store.state_dir / "script-asks" / f"{pid}.json"


# ---------------------------------------------------------------------------
# 1. script.show (local + desk, all 3 pages + omitted page)
# ---------------------------------------------------------------------------


def test_http_show_local_and_desk_pages(tmp_path, monkeypatch):
    _lstore, lstate, lpid = _make_local_project(tmp_path / "local", monkeypatch, with_board=True)
    with _live_server(lstate) as (_, _app, _store, port, _csrf, headers):
        st, body = _http_json(port, "POST", "/api/desk/run/script.show", {"projectId": lpid}, headers)
        assert st == 200 and body["ok"] is True
        d = body["data"]
        assert d["page"] == "script"
        assert d["projectId"] == lpid
        assert d["link"]["state"] == "local_only"
        assert {"version", "tabs", "steps", "script", "ai", "talk", "versions", "refs"} <= set(d)
        assert len(d["script"]["segments"]) == 3

        for page, part_key in (("script", "script"), ("board", "board"), ("plan", "plan")):
            st, body = _http_json(port, "POST", "/api/desk/run/script.show", {"projectId": lpid, "page": page}, headers)
            assert st == 200 and body["ok"] is True, body
            assert body["data"]["page"] == page
            assert isinstance(body["data"][part_key], dict)

    _dstore, dstate, dpid, _dsp, cmd, _wid = _make_desk_project(tmp_path / "desk", monkeypatch)
    with _live_server(dstate, planning_cmd=cmd) as (_, _app, _store, port, _csrf, headers):
        st, body = _http_json(port, "POST", "/api/desk/run/script.show", {"projectId": dpid}, headers)
        assert st == 200 and body["ok"] is True, body
        assert body["data"]["page"] == "script"
        assert body["data"]["link"]["state"] != "local_only"

        for page, part_key in (("script", "script"), ("board", "board"), ("plan", "plan")):
            st, body = _http_json(port, "POST", "/api/desk/run/script.show", {"projectId": dpid, "page": page}, headers)
            assert st == 200 and body["ok"] is True, body
            assert body["data"]["page"] == page
            assert isinstance(body["data"][part_key], dict)


# ---------------------------------------------------------------------------
# 2. script.draft (all change shapes, errors, clashes, empty_script)
# ---------------------------------------------------------------------------


def test_http_draft_change_shapes_and_disk_state(tmp_path, monkeypatch):
    store, state_dir, pid = _make_local_project(tmp_path, monkeypatch)
    with _live_server(state_dir) as (_, _app, _store, port, _csrf, headers):
        st, show = _http_json(port, "POST", "/api/desk/run/script.show", {"projectId": pid}, headers)
        assert st == 200
        v = show["data"]["version"]

        # Edit one segment
        st, r = _http_json(port, "POST", "/api/desk/run/script.draft", {
            "projectId": pid, "baseVersion": v,
            "changes": [{"id": "sg_a1", "text": "改后的第一段。"}],
        }, headers)
        assert st == 200 and r["ok"] is True, r
        v = r["data"]["version"]
        assert {"version", "saved", "clashes", "renamed", "segments", "seconds"} <= set(r["data"])
        assert _disk_script_texts(store, pid)[0][1] == "改后的第一段。"

        # New segment with new_ id at very front (after="")
        st, r = _http_json(port, "POST", "/api/desk/run/script.draft", {
            "projectId": pid, "baseVersion": v,
            "changes": [{"after": "", "id": "new_head_1", "text": "最前面新加。"}],
        }, headers)
        assert st == 200 and r["ok"] is True, r
        v = r["data"]["version"]
        ids = [b[0] for b in _disk_script_texts(store, pid)]
        assert ids[0] == "new_head_1"
        assert _disk_script_texts(store, pid)[0][1] == "最前面新加。"

        # New segment in the middle (without id and with new_ id)
        st, r = _http_json(port, "POST", "/api/desk/run/script.draft", {
            "projectId": pid, "baseVersion": v,
            "changes": [
                {"after": "sg_a1", "id": "new_mid_1", "text": "中间新加。"},
                {"after": "sg_a2", "text": "无编号新段。"},
            ],
        }, headers)
        assert st == 200 and r["ok"] is True, r
        v = r["data"]["version"]
        disk = _disk_script_texts(store, pid)
        disk_ids = [b[0] for b in disk]
        assert disk_ids.index("new_mid_1") == disk_ids.index("sg_a1") + 1
        assert len(disk) == 6

        # Batch: new + edit + drop (with was) + was:null + blank new ignored + clear=delete
        st, r = _http_json(port, "POST", "/api/desk/run/script.draft", {
            "projectId": pid, "baseVersion": v,
            "changes": [
                {"after": "new_mid_1", "id": "new_batch_1", "text": "同批新段。"},
                {"after": "new_mid_1", "id": "new_blank_1", "text": "   "},
                {"id": "sg_a1", "text": "同批改字。", "was": None},
                {"id": "sg_a2", "drop": True, "was": "第二段原文。"},
                {"id": "sg_a3", "text": ""},
            ],
        }, headers)
        assert st == 200 and r["ok"] is True, r
        v = r["data"]["version"]
        disk = _disk_script_texts(store, pid)
        disk_map = {b[0]: b[1] for b in disk}
        assert "new_batch_1" in disk_map
        assert "new_blank_1" not in disk_map
        assert disk_map["sg_a1"] == "同批改字。"
        assert "sg_a2" not in disk_map
        assert "sg_a3" not in disk_map

        # Edit with was=null, drop with was=null
        st, r = _http_json(port, "POST", "/api/desk/run/script.draft", {
            "projectId": pid, "baseVersion": v,
            "changes": [
                {"id": "new_head_1", "text": "头段二次改。", "was": None},
                {"id": "new_batch_1", "drop": True, "was": None},
            ],
        }, headers)
        assert st == 200 and r["ok"] is True, r
        v = r["data"]["version"]
        disk_map = {b[0]: b[1] for b in _disk_script_texts(store, pid)}
        assert disk_map["new_head_1"] == "头段二次改。"
        assert "new_batch_1" not in disk_map

        # Concurrent edit -> 200 with clashes
        stale_v = v
        st, r_other = _http_json(port, "POST", "/api/desk/run/script.draft", {
            "projectId": pid, "baseVersion": v,
            "changes": [{"id": "sg_a1", "text": "别人先改了。"}],
        }, headers)
        assert st == 200
        v = r_other["data"]["version"]

        st, r_clash = _http_json(port, "POST", "/api/desk/run/script.draft", {
            "projectId": pid, "baseVersion": stale_v,
            "changes": [{"id": "sg_a1", "text": "我后改的。", "was": "同批改字。"}],
        }, headers)
        assert st == 200 and r_clash["ok"] is True, r_clash
        assert len(r_clash["data"]["clashes"]) == 1
        assert r_clash["data"]["clashes"][0]["id"] == "sg_a1"
        assert _disk_script_texts(store, pid) and {
            b[0]: b[1] for b in _disk_script_texts(store, pid)
        }["sg_a1"] == "别人先改了。"

        # Delete all segments -> 422 empty_script
        all_ids = [b[0] for b in _disk_script_texts(store, pid)]
        st, r_empty = _http_json(port, "POST", "/api/desk/run/script.draft", {
            "projectId": pid, "baseVersion": v,
            "changes": [{"id": sid, "drop": True} for sid in all_ids],
        }, headers)
        assert st == 422 and r_empty["ok"] is False
        assert r_empty["error"]["code"] == "empty_script"
        assert len(_disk_script_texts(store, pid)) == len(all_ids)


def test_http_draft_rejects_invalid_change_shapes(tmp_path, monkeypatch):
    _store, state_dir, pid = _make_local_project(tmp_path, monkeypatch)
    bad_items = [
        {"id": "sg_a1", "drop": False},
        {"id": "sg_a1", "drop": False, "text": "x"},
        {"id": "sg_a1", "drop": True, "text": "x"},
        {"id": "sg_a1", "drop": True, "after": "sg_a2"},
        {"after": "sg_a1", "text": "x", "drop": True},
        {"after": "sg_a1"},
        {"text": "x"},
        {"drop": True},
        {"id": "sg_a1"},
        {"id": "", "text": "x"},
        {"after": "sg_a1", "id": "", "text": "x"},
        {"id": "sg_a1", "text": "x", "extra": 1},
    ]
    with _live_server(state_dir) as (_, _app, _s, port, _csrf, headers):
        for bad in bad_items:
            st, body = _http_json(port, "POST", "/api/desk/run/script.draft", {
                "projectId": pid, "baseVersion": 2, "changes": [bad],
            }, headers)
            assert st == 400 and body["ok"] is False, (bad, st, body)
            assert body["error"]["code"] == "invalid_parameters", (bad, body)


# ---------------------------------------------------------------------------
# 3. script.lock, script.restore, script.compare, script.ref
# ---------------------------------------------------------------------------


def test_http_lock_restore_compare_and_ref(tmp_path, monkeypatch):
    store, state_dir, pid = _make_local_project(tmp_path, monkeypatch)
    with _live_server(state_dir) as (_, _app, _s, port, _csrf, headers):
        v0 = store.get_project(pid)["documents"]["script"]["version"]

        # Edit to create a newer version for compare & restore
        st, r = _http_json(port, "POST", "/api/desk/run/script.draft", {
            "projectId": pid, "baseVersion": v0,
            "changes": [
                {"id": "sg_a1", "text": "第一段新版。"},
                {"id": "sg_a2", "text": "第二段新版。"},
            ],
        }, headers)
        assert st == 200
        v1 = r["data"]["version"]

        # compare
        st, cmp_body = _http_json(port, "POST", "/api/desk/run/script.compare", {
            "projectId": pid, "fromVersion": v0, "toVersion": v1,
        }, headers)
        assert st == 200 and cmp_body["ok"] is True
        assert cmp_body["data"]["fromVersion"] == v0
        assert cmp_body["data"]["toVersion"] == v1
        assert "segments" in cmp_body["data"] and "diff" in cmp_body["data"]
        assert any(row["status"] == "changed" and row["id"] == "sg_a1" for row in cmp_body["data"]["segments"])

        # lock & unlock
        st, lk = _http_json(port, "POST", "/api/desk/run/script.lock", {
            "projectId": pid, "baseVersion": v1, "segmentId": "sg_a1", "locked": True,
        }, headers)
        assert st == 200 and lk["data"]["locked"] is True
        v2 = lk["data"]["version"]
        assert {b[0]: b[2] for b in _disk_script_texts(store, pid)}["sg_a1"] is True

        st, ulk = _http_json(port, "POST", "/api/desk/run/script.lock", {
            "projectId": pid, "baseVersion": v2, "segmentId": "sg_a1", "locked": False,
        }, headers)
        assert st == 200 and ulk["data"]["locked"] is False
        v3 = ulk["data"]["version"]
        assert {b[0]: b[2] for b in _disk_script_texts(store, pid)}["sg_a1"] is False

        # restore single segment
        st, rs1 = _http_json(port, "POST", "/api/desk/run/script.restore", {
            "projectId": pid, "baseVersion": v3, "targetVersion": v0, "segmentId": "sg_a1",
        }, headers)
        assert st == 200 and rs1["data"]["segmentId"] == "sg_a1"
        v4 = rs1["data"]["version"]
        disk_map = {b[0]: b[1] for b in _disk_script_texts(store, pid)}
        assert disk_map["sg_a1"] == "第一段原文。"
        assert disk_map["sg_a2"] == "第二段新版。"

        # restore whole version
        st, rs_all = _http_json(port, "POST", "/api/desk/run/script.restore", {
            "projectId": pid, "baseVersion": v4, "targetVersion": v0,
        }, headers)
        assert st == 200 and rs_all["data"]["segmentId"] is None
        v5 = rs_all["data"]["version"]
        disk_map = {b[0]: b[1] for b in _disk_script_texts(store, pid)}
        assert disk_map["sg_a2"] == "第二段原文。"

        # ref
        st, ref_body = _http_json(port, "POST", "/api/desk/run/script.ref", {
            "projectId": pid,
            "baseVersion": v5,
            "title": "参考视频",
            "url": "https://example.com/ref-1",
            "kind": "link",
            "platform": "抖音",
            "note": "开头节奏好",
        }, headers)
        assert st == 200 and ref_body["ok"] is True
        assert any(ref["url"] == "https://example.com/ref-1" for ref in ref_body["data"]["refs"])
        assert any(ref["url"] == "https://example.com/ref-1" for ref in store.get_project(pid)["references"])


# ---------------------------------------------------------------------------
# 4. script.settle (all 3 choices) & script.put
# ---------------------------------------------------------------------------


def test_http_settle_three_choices(tmp_path, monkeypatch):
    store, state_dir, pid, desk_state_path, cmd, work_id = _make_desk_project(tmp_path, monkeypatch)
    with _live_server(state_dir, planning_cmd=cmd) as (_, app, _s, port, _csrf, headers):
        st, body = _http_json(port, "POST", "/api/desk/run/script.show", {"projectId": pid}, headers)
        assert st == 200

        # Create clashes on 3 distinct segments
        fake.edit_on_desk(desk_state_path, work_id, [
            {"id": "p_111111111111", "text": "策划台改1。"},
            {"id": "p_222222222222", "text": "策划台改2。"},
            {"id": "p_333333333333", "text": "策划台改3。"},
        ])
        from studio.script_sheet import desk_sheet

        desk_sheet._refresh_copy(app, pid)
        st, dr = _http_json(port, "POST", "/api/desk/run/script.draft", {
            "projectId": pid, "baseVersion": 1,
            "changes": [
                {"id": "p_111111111111", "text": "本机改1。", "was": "第一段原文。"},
                {"id": "p_222222222222", "text": "本机改2。", "was": "第二段原文。"},
                {"id": "p_333333333333", "text": "本机改3。", "was": "第三段原文。"},
            ],
        }, headers)
        assert st == 200 and len(dr["data"]["clashes"]) == 3

        # keep=desk
        st, s1 = _http_json(port, "POST", "/api/desk/run/script.settle", {
            "projectId": pid, "id": "p_111111111111", "keep": "desk",
        }, headers)
        assert st == 200 and s1["ok"] is True
        segs1 = {s["id"]: s["text"] for s in s1["data"]["segments"]}
        assert segs1["p_111111111111"] == "策划台改1。"

        # keep=here
        st, s2 = _http_json(port, "POST", "/api/desk/run/script.settle", {
            "projectId": pid, "id": "p_222222222222", "keep": "here",
        }, headers)
        assert st == 200 and s2["ok"] is True
        segs2 = {s["id"]: s["text"] for s in s2["data"]["segments"]}
        assert segs2["p_222222222222"] == "本机改2。"

        # keep=both
        st, s3 = _http_json(port, "POST", "/api/desk/run/script.settle", {
            "projectId": pid, "id": "p_333333333333", "keep": "both",
        }, headers)
        assert st == 200 and s3["ok"] is True
        segs3 = {s["id"]: s["text"] for s in s3["data"]["segments"]}
        assert "策划台改3。" in segs3["p_333333333333"] and "本机改3。" in segs3["p_333333333333"]

        copy_data = json.loads(_copy_path(store, pid).read_text(encoding="utf-8"))
        assert copy_data["clashes"] == []


def test_http_put_local_script_to_desk(tmp_path, monkeypatch):
    store, state_dir, pid = _make_local_project(tmp_path, monkeypatch)
    desk_state_path = tmp_path / "desk_state.json"
    desk_state = fake.default_state()
    fake.write_state(desk_state_path, desk_state)
    cmd = [sys.executable, FAKE_SCRIPT, "--state", str(desk_state_path)]

    with _live_server(state_dir, planning_cmd=cmd) as (_, _app, _s, port, _csrf, headers):
        st, body = _http_json(port, "POST", "/api/desk/run/script.put", {"projectId": pid}, headers)
        assert st == 200 and body["ok"] is True, body
        assert body["data"]["link"]["state"] != "local_only"
        assert _copy_path(store, pid).is_file()
        dstate = fake.read_state(desk_state_path)
        assert any("works" in c.get("argv", []) and "new" in c.get("argv", []) for c in dstate.get("calls", []))
        work_id = body["data"]["workId"]
        assert [s["text"] for s in dstate["works"][work_id]["segments"]] == [
            "第一段原文。",
            "第二段原文。",
            "第三段原文。",
        ]


# ---------------------------------------------------------------------------
# 5. script.ask, script.stop, script.use (local + desk)
# ---------------------------------------------------------------------------


def test_http_ask_local_quote_running_stop_and_use(tmp_path, monkeypatch):
    store, state_dir, pid = _make_local_project(tmp_path, monkeypatch)
    monkeypatch.setenv("OPENCLAW_CREATIVE_PROVIDER", "codex_cli")

    started = threading.Event()
    release = threading.Event()
    calls: list[int] = []

    def slow_gen(*, system_prompt, user_prompt, model=None, reasoning_effort=None):
        calls.append(1)
        started.set()
        release.wait(timeout=5.0)
        return json.dumps({
            "replacements": {
                "sg_a1": "AI改写后的第一段。",
                "sg_a2": "AI改写后的第二段。",
            },
            "reply": "改好两段。",
        }, ensure_ascii=False)

    with _live_server(state_dir, generate_text=slow_gen) as (server, _app, _s, port, csrf, headers):
        ask_body = {
            "projectId": pid,
            "askId": "ask_s23_1",
            "page": "script",
            "say": "改顺一点",
            "targets": ["sg_a1", "sg_a2"],
            "baseVersion": 2,
        }
        # First call -> 428 quote
        st, pending = _http_json(port, "POST", "/api/desk/run/script.ask", ask_body, headers)
        assert st == 428 and pending["askId"], (st, pending)
        assert len(calls) == 0

        # Approve -> starts job
        d_st, d_body = approve_ask(server, pending["askId"], csrf)
        assert d_st == 200, d_body
        assert started.wait(timeout=5.0)

        # Previous ask still running -> 409 ask_running
        st_busy, busy = _http_json(port, "POST", "/api/desk/run/script.ask", {
            **ask_body, "askId": "ask_s23_busy",
        }, headers)
        assert st_busy == 409 and busy["error"]["code"] == "ask_running", (st_busy, busy)

        # Let first ask finish
        release.set()

        def _done():
            s, r = _http_json(port, "POST", "/api/desk/run/script.show", {"projectId": pid}, headers)
            return r["data"] if s == 200 and r["data"]["ai"]["state"] == "done" else None

        _wait_until(_done)
        assert len(calls) == 1

        # script.use with use=True and use=False
        st_u, used = _http_json(port, "POST", "/api/desk/run/script.use", {
            "projectId": pid,
            "askId": "ask_s23_1",
            "baseVersion": 2,
            "items": [
                {"id": "sg_a1", "use": True},
                {"id": "sg_a2", "use": False},
            ],
        }, headers)
        assert st_u == 200 and used["ok"] is True, used
        assert used["data"]["applied"] == ["sg_a1"]
        disk_map = {b[0]: b[1] for b in _disk_script_texts(store, pid)}
        assert disk_map["sg_a1"] == "AI改写后的第一段。"
        assert disk_map["sg_a2"] == "第二段原文。"

        # script.use missing baseVersion -> 400
        st_nb, no_base = _http_json(port, "POST", "/api/desk/run/script.use", {
            "projectId": pid,
            "askId": "ask_s23_1",
            "items": [{"id": "sg_a1", "use": True}],
        }, headers)
        assert st_nb == 400 and no_base["error"]["code"] == "invalid_parameters"

        # Start another ask and stop it
        started.clear()
        release.clear()
        st2, pending2 = _http_json(port, "POST", "/api/desk/run/script.ask", {
            **ask_body, "askId": "ask_s23_stop", "baseVersion": used["data"]["version"],
        }, headers)
        assert st2 == 428
        assert approve_ask(server, pending2["askId"], csrf)[0] == 200
        assert started.wait(timeout=5.0)

        st_stop, stopped = _http_json(port, "POST", "/api/desk/run/script.stop", {
            "projectId": pid, "askId": "ask_s23_stop",
        }, headers)
        assert st_stop == 200 and stopped["data"]["ai"]["state"] == "stopped"
        release.set()
        asks_disk = json.loads(_asks_path(store, pid).read_text(encoding="utf-8"))
        stopped_rec = next(a for a in asks_disk["asks"] if a["askId"] == "ask_s23_stop")
        assert stopped_rec["stopped"] is True and stopped_rec["state"] == "stopped"


def test_http_ask_desk_skips_local_quote(tmp_path, monkeypatch):
    _store, state_dir, pid, _dsp, cmd, _wid = _make_desk_project(tmp_path, monkeypatch, ask_policy="auto")
    with _live_server(state_dir, planning_cmd=cmd) as (_, _app, _s, port, _csrf, headers):
        st, show = _http_json(port, "POST", "/api/desk/run/script.show", {"projectId": pid}, headers)
        assert st == 200
        st, body = _http_json(port, "POST", "/api/desk/run/script.ask", {
            "projectId": pid,
            "askId": "desk_s23_1",
            "page": "script",
            "say": "更自然一点",
            "targets": ["p_222222222222"],
            "baseVersion": 1,
        }, headers)
        assert st == 200 and body["ok"] is True, (st, body)
        assert body["data"]["ai"]["payer"] == "desk"

        def _done():
            s, r = _http_json(port, "POST", "/api/desk/run/script.show", {"projectId": pid}, headers)
            return r["data"] if s == 200 and r["data"]["ai"]["state"] == "done" else None

        done = _wait_until(_done)
        assert done["ai"]["payer"] == "desk"


# ---------------------------------------------------------------------------
# 6. script.shot, script.follow, script.row
# ---------------------------------------------------------------------------


def test_http_shot_follow_and_row(tmp_path, monkeypatch):
    store, state_dir, pid = _make_local_project(tmp_path, monkeypatch, with_board=True)
    with _live_server(state_dir) as (_, _app, _s, port, _csrf, headers):
        st, show = _http_json(port, "POST", "/api/desk/run/script.show", {"projectId": pid, "page": "board"}, headers)
        assert st == 200
        bv = show["data"]["board"]["version"]

        # script.shot: every writable field + asset object + asset null
        shot_updates = [
            {"title": "新标题"},
            {"visual": "新画面"},
            {"narration": "新旁白"},
            {"screenText": "新屏幕字"},
            {"sound": "环境声"},
            {"seconds": 5.5},
            {"reshoot": True},
            {"asset": {"assetId": "asset-1", "version": 1, "label": "素材一", "startMs": 0, "endMs": 1000}},
            {"asset": None},
        ]
        for change in shot_updates:
            st, body = _http_json(port, "POST", "/api/desk/run/script.shot", {
                "projectId": pid, "shotId": "shot_1", "change": change, "baseVersion": bv,
            }, headers)
            assert st == 200 and body["ok"] is True, (change, st, body)
            bv = body["data"]["version"]

        shot1_disk = next(
            b for b in store.get_project(pid)["documents"]["storyboard"]["blocks"] if b["id"] == "shot_1"
        )
        assert shot1_disk["title"] == "新标题"
        assert "画面：新画面" in shot1_disk["body"]
        assert "旁白：新旁白" in shot1_disk["body"]
        assert "屏幕字：新屏幕字" in shot1_disk["body"]
        assert "声音：环境声" in shot1_disk["body"]
        assert "时长：5.5" in shot1_disk["body"]
        assert shot1_disk["link"]["reshoot"] is True
        assert shot1_disk["link"]["asset"] is None

        # script.follow with shotIds
        st, fl = _http_json(port, "POST", "/api/desk/run/script.follow", {
            "projectId": pid, "shotIds": ["shot_1"], "baseVersion": bv,
        }, headers)
        assert st == 200 and fl["ok"] is True, fl
        bv = fl["data"]["version"]
        assert "旁白：第一段原文。" in next(
            b for b in store.get_project(pid)["documents"]["storyboard"]["blocks"] if b["id"] == "shot_1"
        )["body"]

        # script.row: row + music (trackId & null) + subtitle + cover
        st, pshow = _http_json(port, "POST", "/api/desk/run/script.show", {"projectId": pid, "page": "plan"}, headers)
        assert st == 200
        pv = pshow["data"]["plan"]["version"]

        for payload in (
            {"shotId": "shot_1", "change": {"how": "硬切", "howNote": "节奏快"}},
            {"fact": "music", "change": {"trackId": "a" * 64}},
            {"fact": "music", "change": {"trackId": None}},
            {"fact": "subtitle", "change": {"text": "大号白字"}},
            {"fact": "cover", "change": {"text": "标题居中", "shotId": "shot_1"}},
            {"fact": "cover", "change": {"shotId": None}},
        ):
            st, rbody = _http_json(port, "POST", "/api/desk/run/script.row", {
                "projectId": pid, "baseVersion": pv, **payload,
            }, headers)
            assert st == 200 and rbody["ok"] is True, (payload, st, rbody)
            pv = rbody["data"]["version"]

        edl_blocks = {b["id"]: b for b in store.get_project(pid)["documents"]["edl"]["blocks"]}
        assert edl_blocks["plan-shot_1"]["title"] == "硬切"
        assert edl_blocks["plan-shot_1"]["body"] == "节奏快"
        assert edl_blocks["fact-music"]["link"]["trackId"] is None
        assert edl_blocks["fact-subtitle"]["body"] == "大号白字"
        assert edl_blocks["fact-cover"]["body"] == "标题居中"
        assert edl_blocks["fact-cover"]["link"]["shotId"] is None

    # script.follow with all=True on an empty board
    store2, state_dir2, pid2 = _make_local_project(tmp_path / "empty_board", monkeypatch, with_board=False)
    with _live_server(state_dir2) as (_, _app, _s, port, _csrf, headers):
        st, show2 = _http_json(port, "POST", "/api/desk/run/script.show", {"projectId": pid2, "page": "board"}, headers)
        assert st == 200
        bv2 = show2["data"]["board"]["version"]
        st, fl_all = _http_json(port, "POST", "/api/desk/run/script.follow", {
            "projectId": pid2, "all": True, "baseVersion": bv2,
        }, headers)
        assert st == 200 and fl_all["ok"] is True, fl_all
        assert len(store2.get_project(pid2)["documents"]["storyboard"]["blocks"]) == 3


# ---------------------------------------------------------------------------
# 7. Missing required fields -> 400 (never 500) for every op
# ---------------------------------------------------------------------------


def test_http_missing_required_fields_return_400(tmp_path, monkeypatch):
    _store, state_dir, pid = _make_local_project(tmp_path, monkeypatch, with_board=True)
    cases: list[tuple[str, dict[str, Any]]] = [
        ("script.show", {}),
        ("script.draft", {"projectId": pid}),
        ("script.draft", {"projectId": pid, "baseVersion": 1}),
        ("script.draft", {"projectId": pid, "baseVersion": 1, "changes": [], "text": "x"}),
        ("script.lock", {"projectId": pid, "baseVersion": 1, "segmentId": "sg_a1"}),
        ("script.compare", {"projectId": pid, "fromVersion": 1}),
        ("script.restore", {"projectId": pid, "baseVersion": 1}),
        ("script.ref", {"projectId": pid, "baseVersion": 1, "title": "无链接"}),
        ("script.settle", {"projectId": pid, "id": "p_1"}),
        ("script.put", {}),
        ("script.ask", {"projectId": pid, "askId": "a1", "say": "hi", "targets": ["sg_a1"]}),
        ("script.stop", {"projectId": pid}),
        ("script.use", {"projectId": pid, "askId": "a1", "items": [{"id": "sg_a1", "use": True}]}),
        ("script.shot", {"projectId": pid, "shotId": "shot_1", "change": {"title": "t"}}),
        ("script.follow", {"projectId": pid, "baseVersion": 1}),
        ("script.row", {"projectId": pid, "baseVersion": 1, "change": {"how": "切"}}),
    ]
    with _live_server(state_dir) as (_, _app, _s, port, _csrf, headers):
        for op, body in cases:
            st, resp = _http_json(port, "POST", f"/api/desk/run/{op}", body, headers)
            assert st == 400 and resp["ok"] is False, (op, body, st, resp)
            assert resp["error"]["code"] == "invalid_parameters", (op, body, resp)


# ---------------------------------------------------------------------------
# 8. S23-r2 HTTP contract regressions (items 1, 2, 3, 4)
# ---------------------------------------------------------------------------


def test_http_r2_locked_settle_no_reclash_and_no_swap(tmp_path, monkeypatch):
    store, state_dir, pid, desk_state_path, cmd, work_id = _make_desk_project(tmp_path, monkeypatch)
    with _live_server(state_dir, planning_cmd=cmd) as (_, app, _s, port, _csrf, headers):
        st, body = _http_json(port, "POST", "/api/desk/run/script.show", {"projectId": pid}, headers)
        assert st == 200
        st, lk = _http_json(port, "POST", "/api/desk/run/script.lock", {
            "projectId": pid, "baseVersion": 1, "segmentId": "p_333333333333", "locked": True,
        }, headers)
        assert st == 200 and lk["data"]["locked"] is True

        fake.edit_on_desk(desk_state_path, work_id, [{"id": "p_333333333333", "text": "台-0-3"}])
        from studio.script_sheet import desk_sheet

        desk_sheet._refresh_copy(app, pid)
        st, before = _http_json(port, "POST", "/api/desk/run/script.show", {"projectId": pid}, headers)
        assert st == 200 and len(before["data"]["link"]["clashes"]) == 1
        assert before["data"]["link"]["clashes"][0]["hereText"] == "第三段原文。"
        assert before["data"]["link"]["clashes"][0]["deskText"] == "台-0-3"

        st, settled = _http_json(port, "POST", "/api/desk/run/script.settle", {
            "projectId": pid, "id": "p_333333333333", "keep": "here",
        }, headers)
        assert st == 200 and settled["data"]["clashes"] == []

        for _ in range(3):
            desk_sheet._refresh_copy(app, pid)
            st, shown = _http_json(port, "POST", "/api/desk/run/script.show", {"projectId": pid}, headers)
            assert st == 200
            assert shown["data"]["link"]["clashes"] == []
            seg = next(s for s in shown["data"]["script"]["segments"] if s["id"] == "p_333333333333")
            assert seg["text"] == "第三段原文。"
            assert seg["locked"] is True

        desk_seg = next(
            s for s in fake.read_state(desk_state_path)["works"][work_id]["segments"]
            if s["id"] == "p_333333333333"
        )
        assert desk_seg["text"] == "第三段原文。"


def test_http_r2_duplicate_new_segment_keeps_old_text(tmp_path, monkeypatch):
    store, state_dir, pid, _dsp, cmd, _wid = _make_desk_project(tmp_path, monkeypatch)
    with _live_server(state_dir, planning_cmd=cmd) as (_, app, _s, port, _csrf, headers):
        st, _ = _http_json(port, "POST", "/api/desk/run/script.show", {"projectId": pid}, headers)
        assert st == 200

        # Before flush (still in `mine`)
        st, r1 = _http_json(port, "POST", "/api/desk/run/script.draft", {
            "projectId": pid, "baseVersion": 1,
            "changes": [{"after": "p_111111111111", "id": "new_http_dup", "text": "第一次新段。"}],
        }, headers)
        assert st == 200
        st, r2 = _http_json(port, "POST", "/api/desk/run/script.draft", {
            "projectId": pid, "baseVersion": 1,
            "changes": [{"after": "p_111111111111", "id": "new_http_dup", "text": "第二次新段。"}],
        }, headers)
        assert st == 200
        copy_disk = json.loads(_copy_path(store, pid).read_text(encoding="utf-8"))
        assert any(k["segmentId"] == "new_http_dup" and k["text"] == "第一次新段。" for k in copy_disk["kept"])

        # After flush (aliased to real ID)
        from studio.script_sheet import desk_sheet

        assert desk_sheet.flush(app, pid, force=True)["status"] == "saved"
        copy_flushed = json.loads(_copy_path(store, pid).read_text(encoding="utf-8"))
        real_id = copy_flushed["aliases"]["new_http_dup"]
        st, r3 = _http_json(port, "POST", "/api/desk/run/script.draft", {
            "projectId": pid, "baseVersion": copy_flushed["base"]["version"],
            "changes": [{"after": "p_111111111111", "id": "new_http_dup", "text": "第三次新段。"}],
        }, headers)
        assert st == 200
        copy_after = json.loads(_copy_path(store, pid).read_text(encoding="utf-8"))
        assert any(k["segmentId"] == real_id and k["text"] == "第二次新段。" for k in copy_after["kept"])


def test_http_r2_show_and_compare_write_no_receipts(tmp_path, monkeypatch):
    store, state_dir, pid = _make_local_project(tmp_path, monkeypatch)
    receipts_dir = store.state_dir / "desk-receipts"
    with _live_server(state_dir) as (_, _app, _s, port, _csrf, headers):
        before = len(list(receipts_dir.glob("*.json"))) if receipts_dir.exists() else 0
        for i in range(5):
            st, _ = _http_json(
                port, "POST", "/api/desk/run/script.show",
                {"projectId": pid},
                {**headers, "Idempotency-Key": f"show-key-{i}"},
            )
            assert st == 200
            st, _ = _http_json(
                port, "POST", "/api/desk/run/script.compare",
                {"projectId": pid, "fromVersion": 1, "toVersion": 2},
                {**headers, "Idempotency-Key": f"cmp-key-{i}"},
            )
            assert st == 200
        after = len(list(receipts_dir.glob("*.json"))) if receipts_dir.exists() else 0
        assert after == before


def test_http_r2_board_and_plan_proposals_and_partial_use(tmp_path, monkeypatch):
    store, state_dir, pid = _make_local_project(tmp_path, monkeypatch, with_board=True)
    monkeypatch.setenv("OPENCLAW_CREATIVE_PROVIDER", "codex_cli")

    def gen_for_board(*, system_prompt, user_prompt, model=None, reasoning_effort=None):
        payload = json.loads(user_prompt)
        if payload["document"] == "storyboard":
            return json.dumps({
                "replacements": {
                    "shot_1": "时长：5.5\n画面：人物微笑直视镜头",
                },
                "reply": "改好时长和画面。",
            }, ensure_ascii=False)
        return json.dumps({
            "replacements": {
                "shot_1": "停一拍再切",
                "fact-subtitle": "大号白字加黑边",
                "fact-cover": "用第一镜特写",
            },
            "reply": "改好剪辑方案。",
        }, ensure_ascii=False)

    with _live_server(state_dir, generate_text=gen_for_board) as (server, _app, _s, port, csrf, headers):
        bv = store.get_project(pid)["documents"]["storyboard"]["version"]
        st, pending_b = _http_json(port, "POST", "/api/desk/run/script.ask", {
            "projectId": pid, "askId": "ask_r2_board", "page": "board",
            "say": "节奏更舒服", "targets": ["shot_1"], "baseVersion": bv,
        }, headers)
        assert st == 428
        assert approve_ask(server, pending_b["askId"], csrf)[0] == 200

        def _board_done():
            s, r = _http_json(port, "POST", "/api/desk/run/script.show", {"projectId": pid, "page": "board"}, headers)
            return r["data"] if s == 200 and r["data"]["ai"]["state"] == "done" else None

        bview = _wait_until(_board_done)
        prop = bview["board"]["shots"][0]["proposal"]
        assert prop is not None and prop["askId"] == "ask_r2_board" and prop["moved"] is False
        assert set(prop["fields"]) == {"seconds", "visual"}
        assert prop["fields"]["seconds"] == {"was": 3.0, "text": 5.5}
        assert "runs" not in prop["fields"]["seconds"]
        assert prop["fields"]["visual"]["text"] == "人物微笑直视镜头"

        # Apply -> omitted `旁白：第一段原文。` must remain untouched on disk
        st_u, _ = _http_json(port, "POST", "/api/desk/run/script.use", {
            "projectId": pid, "askId": "ask_r2_board", "baseVersion": bv,
            "items": [{"id": "shot_1", "use": True}],
        }, headers)
        assert st_u == 200
        shot1_disk = next(
            b for b in store.get_project(pid)["documents"]["storyboard"]["blocks"] if b["id"] == "shot_1"
        )
        assert "时长：5.5" in shot1_disk["body"]
        assert "画面：人物微笑直视镜头" in shot1_disk["body"]
        assert "旁白：第一段原文。" in shot1_disk["body"]
        st, bview_after = _http_json(port, "POST", "/api/desk/run/script.show", {"projectId": pid, "page": "board"}, headers)
        assert st == 200 and bview_after["data"]["board"]["shots"][0]["proposal"] is None

        # Plan: row + facts.subtitle + facts.cover
        pv = store.get_project(pid)["documents"]["edl"]["version"]
        st, pending_p = _http_json(port, "POST", "/api/desk/run/script.ask", {
            "projectId": pid, "askId": "ask_r2_plan", "page": "plan",
            "say": "更干脆", "targets": ["shot_1", "fact-subtitle", "fact-cover"], "baseVersion": pv,
        }, headers)
        assert st == 428
        assert approve_ask(server, pending_p["askId"], csrf)[0] == 200

        def _plan_done():
            s, r = _http_json(port, "POST", "/api/desk/run/script.show", {"projectId": pid, "page": "plan"}, headers)
            return r["data"] if s == 200 and r["data"]["ai"]["state"] == "done" else None

        pview = _wait_until(_plan_done)
        assert pview["plan"]["rows"][0]["proposal"]["fields"]["howNote"]["text"] == "停一拍再切"
        assert pview["plan"]["facts"]["subtitle"]["proposal"]["fields"]["text"]["text"] == "大号白字加黑边"
        assert pview["plan"]["facts"]["cover"]["proposal"]["fields"]["text"]["text"] == "用第一镜特写"
        st_up, _ = _http_json(port, "POST", "/api/desk/run/script.use", {
            "projectId": pid, "askId": "ask_r2_plan", "baseVersion": pv,
            "items": [
                {"id": "shot_1", "use": True},
                {"id": "fact-subtitle", "use": True},
                {"id": "fact-cover", "use": False},
            ],
        }, headers)
        assert st_up == 200
        edl_disk = {b["id"]: b for b in store.get_project(pid)["documents"]["edl"]["blocks"]}
        assert edl_disk["plan-shot_1"]["body"] == "停一拍再切"
        assert edl_disk["fact-subtitle"]["body"] == "大号白字加黑边"
        assert "fact-cover" not in edl_disk
        st, pview_after = _http_json(port, "POST", "/api/desk/run/script.show", {"projectId": pid, "page": "plan"}, headers)
        assert st == 200
        assert pview_after["data"]["plan"]["rows"][0]["proposal"] is None
        assert pview_after["data"]["plan"]["facts"]["subtitle"]["proposal"] is None
        assert pview_after["data"]["plan"]["facts"]["cover"]["proposal"] is None

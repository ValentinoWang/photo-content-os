"""Tests for S14: script AI ask/stop/use, three desk replies, local proposal, invented detection, recovery."""
from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.atomic_write import write_json_atomic
from scripts.bridge.openclaw_product_contract import video_digest
from studio import ai_patch
from studio.constants import RUN_RECORD_SCHEMA
from studio.desk import cli
from studio.direct import handoff_contract
from studio.project_store import ProjectStore
from studio.script_sheet import desk_port as dp
from studio.script_sheet import desk_sheet, service
from studio.server import serve
from tests import fake_planning_desk as fake

FAKE_SCRIPT = str(Path(fake.__file__).resolve())


def _http_json(port: int, method: str, path: str, body: dict | None = None, headers: dict | None = None):
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=data,
        method=method,
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def _browser_headers(port: int) -> dict[str, str]:
    status, ctx = _http_json(port, "GET", "/api/desk/session")
    if status == 200 and ctx.get("csrfToken"):
        return {"X-Desk-CSRF": ctx["csrfToken"], "Origin": f"http://127.0.0.1:{port}"}
    return {"Origin": f"http://127.0.0.1:{port}"}


def _make_local_project(tmp_path: Path, monkeypatch, *, lines: list[str] | None = None, with_board: bool = False):
    media_root = tmp_path / "media"
    state_dir = tmp_path / "state"
    ws = media_root / "pieces" / "local-ws"
    ws.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    monkeypatch.setenv("MUSIC_LIBRARY_ROOT", str(tmp_path / "music"))
    store = ProjectStore(state_dir)
    project = store.create_project(title="断更一个月的复盘", platform="抖音", local_workspace=str(ws))
    pid = project["id"]
    script_lines = lines or [
        "断更一个月，我以为是懒。",
        "其实是怕：怕发出去没人看。",
        "后来我翻了后台，最差的那条也有八百人看过。",
        "八百人，坐满一个小剧场。",
    ]
    blocks = [
        {"id": f"sg_a{idx}", "title": "", "body": text, "locked": False}
        for idx, text in enumerate(script_lines, 1)
    ]
    store.save_blocks(
        pid,
        "script",
        blocks,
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
                    "body": "时长：3.0\n画面：人物直视镜头\n旁白：第一镜旁白\n屏幕字：\n声音：",
                    "locked": False,
                },
                {
                    "id": "shot_2",
                    "title": "后台画面",
                    "body": "时长：4.0\n画面：展示数据截图\n旁白：第二镜旁白\n屏幕字：\n声音：",
                    "locked": False,
                },
            ],
            base_version=proj["documents"]["storyboard"]["version"],
            actor="user",
            reason="seed_board",
        )
    return store, state_dir, pid


def _setup_delivered_desk(
    tmp_path: Path,
    monkeypatch,
    *,
    ask_policy: str = "auto",
    daily_cap_cny: str = "5.00",
    daily_spent_cny: str = "0.00",
    segments: list[dict[str, str]] | None = None,
):
    store, state_dir, pid = _make_local_project(tmp_path, monkeypatch)
    media_root = tmp_path / "media"
    ws = media_root / "pieces" / "local-ws"
    project = store.get_project(pid)
    rev = project["revision"]
    work_id = "w_demo"
    device_id = "dev-1"
    job_id = "job-s14-1"

    mx_identity = {
        "job_id": job_id,
        "work_id": work_id,
        "work_revision": 1,
        "project_id": pid,
        "project_revision": rev,
        "catalog_digest": "cat-digest-1",
        "confirmation_ref": "conf-ref-1",
    }
    mx_payload = {"identity": mx_identity, "scope": "test"}
    digest = video_digest(mx_payload)
    mx = {**mx_payload, "handoff_digest": digest}

    segs = segments or [
        {"id": "p_111111111111", "text": "断更一个月，我以为是懒。"},
        {"id": "p_222222222222", "text": "其实是怕：怕发出去没人看。"},
        {"id": "p_333333333333", "text": "后来我翻了后台，最差的那条也有八百人看过。"},
    ]
    descriptor = {
        "scope": "video_handoff_v1",
        "binding_id": "bind-1",
        "binding_generation": 1,
        "identity": {
            "jobId": job_id,
            "publicVariantId": work_id,
            "workRevision": 1,
            "photoProjectId": pid,
            "photoProjectRevision": rev,
            "catalogDigest": "cat-digest-1",
            "confirmationRef": "conf-ref-1",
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
    write_json_atomic(desc_path, descriptor, ensure_ascii=False, indent=2)

    record = {
        "schema": RUN_RECORD_SCHEMA,
        "job_id": job_id,
        "device_id": device_id,
        "project_id": pid,
        "project_revision": rev,
        "project_root_ref": "pieces/local-ws",
        "workspace_ref": "pieces/local-ws",
        "binding_id": "bind-1",
        "binding_generation": 1,
        "confirmation_ref": "conf-ref-1",
        "input_ref": f"video-inputs/{job_id}/video.json",
        "catalog_digest": "cat-digest-1",
        "identity": mx_identity,
        "handoff_digest": digest,
        "steps": [],
        "candidate_ref": "cand-1",
        "request_id": "req-s14-1",
        "source_refs": [],
        "delivered_at": "2026-12-25T00:00:00Z",
    }
    rec_path = handoff_contract.run_record_path(handoff_contract.selection_root(media_root), job_id)
    write_json_atomic(rec_path, record, ensure_ascii=False, indent=2)

    desk_state_path = tmp_path / "fake_desk.json"
    desk_state = fake.default_state()
    desk_state["askPolicy"] = ask_policy
    desk_state["dailyCapCny"] = daily_cap_cny
    desk_state["dailySpentCny"] = daily_spent_cny
    desk_state["works"][work_id]["title"] = "断更一个月的复盘"
    desk_state["works"][work_id]["segments"] = [dict(s) for s in segs]
    desk_state["works"][work_id]["history"] = {"1": [dict(s) for s in segs]}
    desk_state["works"][work_id]["refs"] = [
        {"id": "r1", "kind": "brief", "title": "选题说明", "note": "讲给想做号又不敢发的人。", "url": f"https://desk.example/works/{work_id}/brief"}
    ]
    fake.write_state(desk_state_path, desk_state)
    planning_cmd = [sys.executable, FAKE_SCRIPT, "--state", str(desk_state_path)]
    return store, state_dir, pid, work_id, desk_state_path, planning_cmd


@contextmanager
def _live_app(state_dir: Path, *, planning_cmd: list[str] | None = None, generate_text=None):
    server = serve(state_dir=state_dir, port=0)
    thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    thread.start()
    try:
        port = server.server_port
        app = next(
            cell.cell_contents
            for cell in server.RequestHandlerClass._write_request.__closure__
            if hasattr(cell.cell_contents, "direct_video")
        )
        app.planning_command = planning_cmd
        app.script_ai_generate = generate_text
        session = server.desk_sessions
        cookie = session.exchange(session.link.split("#")[1]).split(";")[0]
        csrf = cli._request(port, "/api/bootstrap")[1]["csrfToken"]
        web_headers = {
            "Origin": session.origin,
            "Cookie": cookie,
            "X-Content-OS-CSRF": csrf,
        }
        yield server, app, port, web_headers
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def _wait_until(predicate, *, timeout: float = 5.0, interval: float = 0.02):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(interval)
    raise AssertionError(f"condition not met within {timeout}s; last={last!r}")


def _revise_call_count(desk_state_path: Path) -> int:
    state = fake.read_state(desk_state_path)
    return sum(
        1 for c in state.get("calls", [])
        if "draft" in c.get("argv", []) and "revise" in c.get("argv", [])
    )


def _show_call_count(desk_state_path: Path) -> int:
    state = fake.read_state(desk_state_path)
    return sum(
        1 for c in state.get("calls", [])
        if "works" in c.get("argv", []) and "show" in c.get("argv", [])
    )


# ---------------------------------------------------------------------------
# 1. ai_patch.generate_proposal & invented detection
# ---------------------------------------------------------------------------


def test_generate_proposal_flags_invented_locally_and_ignores_model_invented():
    captured: dict[str, str] = {}

    def fake_gen(*, system_prompt, user_prompt, model=None, reasoning_effort=None):
        captured["system_prompt"] = system_prompt
        captured["user_prompt"] = user_prompt
        return json.dumps({
            "replacements": {
                "sg_a2": "其实是怕。上周我录好一条，改了九遍，最后没发。",
                "sg_a3": "后来我去翻后台。最差的那条，也有八百个人看完了开头。",
            },
            "reply": "改好了 2 段。",
            # Model falsely claims 八百 is invented and omits 改了九遍 -> MUST be ignored!
            "invented": ["八百"],
        }, ensure_ascii=False)

    res = ai_patch.generate_proposal(
        document_name="script",
        instruction="口语一点，第 2 段加一个具体例子",
        selected_blocks=[
            {"id": "sg_a2", "title": "", "body": "其实是怕：怕发出去没人看。", "locked": False},
            {"id": "sg_a3", "title": "", "body": "后来我翻了后台，最差的那条也有八百人看过。", "locked": False},
        ],
        surrounding_blocks=[
            {"id": "sg_a1", "title": "", "body": "断更一个月，我以为是懒。", "locked": False},
        ],
        project_context={"title": "断更一个月的复盘"},
        reference_texts=["最差那条播放 800"],
        generate_text=fake_gen,
    )

    prompt_payload = json.loads(captured["user_prompt"])
    assert "invented" not in json.dumps(prompt_payload["contract"])
    assert prompt_payload["contract"].get("reply_required") is True
    assert res["reply"] == "改好了 2 段。"
    by_id = {it["id"]: it for it in res["items"]}
    assert "改了九遍" in by_id["sg_a2"]["invented"]
    assert "八百" not in by_id["sg_a2"]["invented"]
    assert by_id["sg_a3"]["invented"] == []


def test_find_invented_checks_numbers_quotes_proper_nouns_against_all_sources():
    sources = [
        "今天聊剪辑心态，最差那条 800 播放。",
        "选题说明：面向新手创作者。",
        "参考笔记：用 Notion 整理脚本。",
        "用户说：加上我昨天熬了 3 小时。",
    ]
    cand = "昨天熬了 3 小时，用 Notion 记了「不要完美主义」，结果花了 15 天读完《创作心理学》和去 ChatGPT 问了 20 次。"
    found = ai_patch.find_invented(cand, sources)
    assert "不要完美主义" in found
    assert any("15" in x for x in found)
    assert "创作心理学" in found
    assert "ChatGPT" in found
    assert any("20" in x for x in found)
    # Grounded tokens MUST NOT be flagged
    assert not any("3" in x for x in found)
    assert "Notion" not in found


def test_generate_proposal_rejects_mismatched_segments_and_missing_reply():
    def bad_missing_seg(**kwargs):
        return json.dumps({"replacements": {"sg_a2": "新字"}, "reply": "好了"}, ensure_ascii=False)

    with pytest.raises(ai_patch.AIPatchError):
        ai_patch.generate_proposal(
            document_name="script",
            instruction="改一下",
            selected_blocks=[
                {"id": "sg_a2", "title": "", "body": "旧字二", "locked": False},
                {"id": "sg_a3", "title": "", "body": "旧字三", "locked": False},
            ],
            surrounding_blocks=[],
            generate_text=bad_missing_seg,
        )

    def bad_missing_reply(**kwargs):
        return json.dumps({"replacements": {"sg_a2": "新字"}}, ensure_ascii=False)

    with pytest.raises(ai_patch.AIPatchError):
        ai_patch.generate_proposal(
            document_name="script",
            instruction="改一下",
            selected_blocks=[{"id": "sg_a2", "title": "", "body": "旧字二", "locked": False}],
            surrounding_blocks=[],
            generate_text=bad_missing_reply,
        )


def test_generate_patch_legacy_unchanged():
    def fake_gen(**kwargs):
        return json.dumps({"replacements": {"sg_a2": "旧接口改字"}}, ensure_ascii=False)

    out = ai_patch.generate_patch(
        document_name="script",
        instruction="改一下",
        selected_blocks=[{"id": "sg_a2", "title": "", "body": "原字", "locked": False}],
        surrounding_blocks=[],
        generate_text=fake_gen,
    )
    assert out == {"sg_a2": "旧接口改字"}


# ---------------------------------------------------------------------------
# 2. Local flow via runtime.py (quote -> 428 -> reject/approve -> stop/use)
# ---------------------------------------------------------------------------


def test_local_ask_requires_approval_blocks_locked_and_runs_once(tmp_path, monkeypatch):
    store, state_dir, pid = _make_local_project(tmp_path, monkeypatch)
    monkeypatch.setenv("OPENCLAW_CREATIVE_PROVIDER", "claude_cli")
    model_calls: list[dict] = []

    def fake_gen(*, system_prompt, user_prompt, model=None, reasoning_effort=None):
        model_calls.append({"user_prompt": user_prompt})
        return json.dumps({
            "replacements": {
                "sg_a2": "其实是怕。上周我录好一条，改了九遍，最后没发。",
                "sg_a3": "后来我去翻后台。最差的那条，也有八百个人看完了开头。",
            },
            "reply": "改好了 2 段。",
            "invented": ["八百"],
        }, ensure_ascii=False)

    with _live_app(state_dir, generate_text=fake_gen) as (_, app, port, web):
        # Lock sg_a1 and verify script.ask rejects BEFORE quote/428 with 0 model calls.
        service.set_lock(app, pid, base_version=2, segment_id="sg_a1", locked=True)
        st, body = _http_json(
            port, "POST", "/api/desk/run/script.ask",
            {"projectId": pid, "askId": "ask_locked", "page": "script", "say": "改开头", "targets": ["sg_a1"], "baseVersion": 2},
            web,
        )
        assert st == 409 and body["error"]["code"] == "block_locked"
        assert len(model_calls) == 0

        # Request ask on unlocked segments -> returns 428 with Codex/Claude Code quota quote.
        ask_body = {
            "projectId": pid,
            "askId": "ask_01",
            "page": "script",
            "say": "口语一点，加例子",
            "targets": ["sg_a2", "sg_a3"],
            "baseVersion": 2,
        }
        st, pending = _http_json(port, "POST", "/api/desk/run/script.ask", ask_body, web)
        assert st == 428, pending
        assert pending["ask"]["calls"] == 1
        assert pending["ask"]["cap"] is None
        assert pending["ask"]["via"] == "Claude Code"
        assert pending["ask"]["billing"] == "quota"
        assert len(model_calls) == 0

        # Reject -> 0 model calls.
        st_rej, rej = _http_json(
            port, "POST", "/api/desk/run/asks.decide",
            {"askId": pending["askId"], "decision": "reject"},
            web,
        )
        assert st_rej == 200 and rej["data"]["state"] == "rejected"
        assert len(model_calls) == 0

        # Fresh ask, switch provider before approve -> 409 ask_changed.
        ask_body2 = {**ask_body, "askId": "ask_02"}
        st2, pending2 = _http_json(port, "POST", "/api/desk/run/script.ask", ask_body2, web)
        assert st2 == 428
        monkeypatch.setenv("OPENCLAW_CREATIVE_PROVIDER", "codex_cli")
        st_chg, chg = _http_json(
            port, "POST", "/api/desk/run/asks.decide",
            {"askId": pending2["askId"], "decision": "approve"},
            web,
        )
        assert st_chg == 409 and chg["error"]["code"] == "ask_changed"
        assert len(model_calls) == 0

        # Fresh ask with codex_cli -> approve -> runs in job thread -> done.
        ask_body3 = {**ask_body, "askId": "ask_03"}
        st3, pending3 = _http_json(port, "POST", "/api/desk/run/script.ask", ask_body3, web)
        assert st3 == 428 and pending3["ask"]["via"] == "Codex"
        st_ok, decided = _http_json(
            port, "POST", "/api/desk/run/asks.decide",
            {"askId": pending3["askId"], "decision": "approve"},
            web,
        )
        assert st_ok == 200, decided

        def check_done():
            s, r = _http_json(port, "POST", "/api/desk/run/script.show", {"projectId": pid, "page": "script"}, web)
            return r["data"] if s == 200 and r["data"]["ai"]["state"] == "done" else None

        sheet = _wait_until(check_done)
        assert len(model_calls) == 1
        assert sheet["ai"]["payer"] == "quota"
        assert sheet["ai"]["via"] == "Codex"
        assert sheet["ai"]["askId"] == "ask_03"
        assert sheet["script"]["affects"] == [2, 3]
        assert sheet["talk"]["now"][0] == {"who": "me", "text": "口语一点，加例子"}
        assert sheet["talk"]["now"][1] == {"who": "ai", "text": "改好了 2 段。"}
        segs = {s["id"]: s for s in sheet["script"]["segments"]}
        assert "改了九遍" in segs["sg_a2"]["proposal"]["invented"]
        assert "八百" not in segs["sg_a3"]["proposal"]["invented"]
        assert segs["sg_a2"]["proposal"]["moved"] is False
        assert any(r.get("new") for r in segs["sg_a2"]["proposal"]["runs"])

        # script.use with BOTH items -> ONE new version (2 -> 3)!
        st_use, used = _http_json(
            port, "POST", "/api/desk/run/script.use",
            {
                "projectId": pid,
                "askId": "ask_03",
                "baseVersion": 2,
                "items": [{"id": "sg_a2", "use": True}, {"id": "sg_a3", "use": True}],
            },
            web,
        )
        assert st_use == 200, used
        assert used["data"]["version"] == 3
        assert set(used["data"]["applied"]) == {"sg_a2", "sg_a3"}
        assert used["data"]["moved"] == []
        after_sheet = service.read_sheet(app, pid, "script")
        assert after_sheet["version"] == 3
        assert after_sheet["script"]["affects"] == []
        assert all(s["proposal"] is None for s in after_sheet["script"]["segments"])


def test_local_ask_use_detects_moved_segment_without_overwriting(tmp_path, monkeypatch):
    store, state_dir, pid = _make_local_project(tmp_path, monkeypatch)
    monkeypatch.setenv("OPENCLAW_CREATIVE_PROVIDER", "codex_cli")

    def fake_gen(**kwargs):
        return json.dumps({
            "replacements": {"sg_a2": "AI 建议的新句子。"},
            "reply": "改好了 1 段。",
        }, ensure_ascii=False)

    with _live_app(state_dir, generate_text=fake_gen) as (_, app, port, web):
        st, pending = _http_json(
            port, "POST", "/api/desk/run/script.ask",
            {"projectId": pid, "askId": "ask_mv", "page": "script", "say": "改第二段", "targets": ["sg_a2"], "baseVersion": 2},
            web,
        )
        assert st == 428
        assert _http_json(
            port, "POST", "/api/desk/run/asks.decide",
            {"askId": pending["askId"], "decision": "approve"},
            web,
        )[0] == 200
        _wait_until(lambda: service.read_sheet(app, pid, "script")["ai"]["state"] == "done")

        # User edits sg_a2 before clicking "用这句".
        service.save_draft(app, pid, base_version=2, changes=[{"id": "sg_a2", "text": "用户后来手改的字。"}])
        before_ver = service.read_sheet(app, pid, "script")["version"]
        assert before_ver == 3

        st_u, res = _http_json(
            port, "POST", "/api/desk/run/script.use",
            {"projectId": pid, "askId": "ask_mv", "baseVersion": before_ver, "items": [{"id": "sg_a2", "use": True}]},
            web,
        )
        assert st_u == 200, res
        assert res["data"]["applied"] == []
        assert len(res["data"]["moved"]) == 1
        mv = res["data"]["moved"][0]
        assert mv["id"] == "sg_a2"
        assert mv["baseText"] == "其实是怕：怕发出去没人看。"
        assert mv["currentText"] == "用户后来手改的字。"
        assert mv["text"] == "AI 建议的新句子。"
        # DB untouched!
        after = service.read_sheet(app, pid, "script")
        assert after["version"] == 3
        seg2 = next(s for s in after["script"]["segments"] if s["id"] == "sg_a2")
        assert seg2["text"] == "用户后来手改的字。"


def test_stop_discards_late_local_result(tmp_path, monkeypatch):
    store, state_dir, pid = _make_local_project(tmp_path, monkeypatch)
    monkeypatch.setenv("OPENCLAW_CREATIVE_PROVIDER", "codex_cli")
    started = threading.Event()
    release = threading.Event()

    def slow_gen(**kwargs):
        started.set()
        release.wait(timeout=5.0)
        return json.dumps({
            "replacements": {"sg_a2": "晚到的改法不应该出现。"},
            "reply": "晚到的回复。",
        }, ensure_ascii=False)

    with _live_app(state_dir, generate_text=slow_gen) as (_, app, port, web):
        st, pending = _http_json(
            port, "POST", "/api/desk/run/script.ask",
            {"projectId": pid, "askId": "ask_stop", "page": "script", "say": "慢慢改", "targets": ["sg_a2"], "baseVersion": 2},
            web,
        )
        assert st == 428
        assert _http_json(
            port, "POST", "/api/desk/run/asks.decide",
            {"askId": pending["askId"], "decision": "approve"},
            web,
        )[0] == 200
        assert started.wait(timeout=5.0)

        st_stop, stopped = _http_json(
            port, "POST", "/api/desk/run/script.stop",
            {"projectId": pid, "askId": "ask_stop"},
            web,
        )
        assert st_stop == 200 and stopped["data"]["ai"]["state"] == "stopped"
        release.set()
        time.sleep(0.25)

        sheet = service.read_sheet(app, pid, "script")
        assert sheet["ai"]["state"] == "stopped"
        assert all(s["proposal"] is None for s in sheet["script"]["segments"])


# ---------------------------------------------------------------------------
# 3. Planning Desk flow: direct done, ask, cap, polling, restart recovery
# ---------------------------------------------------------------------------


def _wait_ai_state(app, pid: str, target_state: str, *, page: str = "script", timeout: float = 5.0):
    def check():
        sheet = service.read_sheet(app, pid, page)
        return sheet if sheet["ai"]["state"] == target_state else None
    return _wait_until(check, timeout=timeout)


def test_desk_direct_done_ask_and_cap_auto_complete(tmp_path, monkeypatch):
    from studio.script_sheet import ai as script_ai

    monkeypatch.setattr(script_ai, "POLL_FAST_SECONDS", 0.05)
    monkeypatch.setattr(script_ai, "POLL_SLOW_SECONDS", 0.05)

    store, state_dir, pid, work_id, desk_state_path, cmd = _setup_delivered_desk(tmp_path, monkeypatch, ask_policy="auto")
    with _live_app(state_dir, planning_cmd=cmd) as (_, app, port, web):
        service.read_sheet(app, pid, "script")

        # 1) Direct done (no 428, includes actual_cny, computes invented locally).
        st, body = _http_json(
            port, "POST", "/api/desk/run/script.ask",
            {"projectId": pid, "askId": "desk_done_1", "page": "script", "say": "口语一点", "targets": ["p_222222222222"], "baseVersion": 1},
            web,
        )
        assert st == 200, body
        sheet = _wait_ai_state(app, pid, "done")
        assert sheet["ai"]["payer"] == "desk"
        assert sheet["ai"]["spentCny"] == "0.02"
        assert _revise_call_count(desk_state_path) == 1

        # 2) Ask policy -> waiting ask with openUrl -> approve on fake desk -> auto transitions to done!
        dstate = fake.read_state(desk_state_path)
        dstate["askPolicy"] = "ask"
        write_json_atomic(desk_state_path, dstate, ensure_ascii=False, indent=2)

        st2, body2 = _http_json(
            port, "POST", "/api/desk/run/script.ask",
            {"projectId": pid, "askId": "desk_ask_2", "page": "script", "say": "再改一点", "targets": ["p_222222222222"], "baseVersion": 1},
            web,
        )
        assert st2 == 200, body2
        ask_sheet = _wait_ai_state(app, pid, "ask")
        assert ask_sheet["ai"]["openUrl"] and "desk.example" in ask_sheet["ai"]["openUrl"]
        assert ask_sheet["ai"]["why"] == "ask_each_time"
        revise_before = _revise_call_count(desk_state_path)

        pending_id = fake.read_state(desk_state_path)["works"][work_id]["nods"][-1]["pending_id"]
        fake.approve_nod(desk_state_path, work_id, pending_id)
        done_sheet = _wait_ai_state(app, pid, "done")
        assert done_sheet["ai"]["spentCny"] == "0.02"
        assert _revise_call_count(desk_state_path) == revise_before

        # 3) Cap policy -> waiting cap with openUrl -> approve on fake desk -> auto transitions to done!
        dstate = fake.read_state(desk_state_path)
        dstate["askPolicy"] = "cap"
        dstate["dailySpentCny"] = "5.00"
        dstate["dailyCapCny"] = "5.00"
        write_json_atomic(desk_state_path, dstate, ensure_ascii=False, indent=2)

        st3, body3 = _http_json(
            port, "POST", "/api/desk/run/script.ask",
            {"projectId": pid, "askId": "desk_cap_3", "page": "script", "say": "到数也改", "targets": ["p_333333333333"], "baseVersion": 1},
            web,
        )
        assert st3 == 200, body3
        cap_sheet = _wait_ai_state(app, pid, "cap")
        assert cap_sheet["ai"]["openUrl"] and "desk.example" in cap_sheet["ai"]["openUrl"]
        assert cap_sheet["ai"]["dayCapCny"] == "5.00"
        assert cap_sheet["ai"]["daySpentCny"] == "5.00"
        revise_before_cap = _revise_call_count(desk_state_path)

        pending_id2 = fake.read_state(desk_state_path)["works"][work_id]["nods"][-1]["pending_id"]
        fake.approve_nod(desk_state_path, work_id, pending_id2)
        done_cap = _wait_ai_state(app, pid, "done")
        assert done_cap["ai"]["spentCny"] == "0.02"
        assert _revise_call_count(desk_state_path) == revise_before_cap


def test_desk_restart_only_polls_and_local_restart_marks_failed(tmp_path, monkeypatch):
    from studio.script_sheet import ai as script_ai

    monkeypatch.setattr(script_ai, "POLL_FAST_SECONDS", 0.05)
    monkeypatch.setattr(script_ai, "POLL_SLOW_SECONDS", 0.05)

    store, state_dir, pid, work_id, desk_state_path, cmd = _setup_delivered_desk(tmp_path, monkeypatch, ask_policy="ask")
    with _live_app(state_dir, planning_cmd=cmd) as (_, app, port, web):
        service.read_sheet(app, pid, "script")
        _http_json(
            port, "POST", "/api/desk/run/script.ask",
            {"projectId": pid, "askId": "desk_reopen", "page": "script", "say": "重开查账", "targets": ["p_222222222222"], "baseVersion": 1},
            web,
        )
        _wait_until(lambda: service.read_sheet(app, pid, "script")["ai"]["state"] == "ask")
        revise_count = _revise_call_count(desk_state_path)
        assert revise_count == 1

        # Simulate restart by stopping active pollers and calling resume_pending.
        script_ai._stop_all_for_tests()
        pending_id = fake.read_state(desk_state_path)["works"][work_id]["nods"][-1]["pending_id"]
        fake.approve_nod(desk_state_path, work_id, pending_id)

        script_ai.resume_pending(app, background=False)
        after = service.read_sheet(app, pid, "script")
        assert after["ai"]["state"] == "done"
        assert _revise_call_count(desk_state_path) == revise_count

    # Local running ask after restart -> failed with exact message, 0 model calls.
    lstore, lstate, lpid = _make_local_project(tmp_path / "loc", monkeypatch)
    local_calls = 0

    def fail_if_called(**kwargs):
        nonlocal local_calls
        local_calls += 1
        raise AssertionError("must not auto-resend on restart")

    ask_file = lstate / "script-asks" / f"{lpid}.json"
    write_json_atomic(
        ask_file,
        {
            "schema": "script_asks_v1",
            "projectId": lpid,
            "asks": [
                {
                    "askId": "local_crashed",
                    "page": "script",
                    "say": "改一段",
                    "targets": ["sg_a2"],
                    "baseVersion": 2,
                    "payer": "quota",
                    "via": "Codex",
                    "state": "running",
                    "why": None,
                    "pendingId": None,
                    "expiresAt": None,
                    "estimateCny": None,
                    "spentCny": None,
                    "dayCapCny": None,
                    "daySpentCny": None,
                    "openUrl": None,
                    "workId": None,
                    "reply": None,
                    "ownerPid": 999999,
                    "createdAt": "2026-12-25T10:00:00+08:00",
                    "createdTs": time.time(),
                    "updatedAt": "2026-12-25T10:00:00+08:00",
                    "items": [{"id": "sg_a2", "baseText": "其实是怕：怕发出去没人看。", "text": None, "invented": [], "used": None, "moved": False, "currentText": None}],
                    "stopped": False,
                    "error": None,
                }
            ],
        },
        ensure_ascii=False,
        indent=2,
    )
    local_app = SimpleNamespace(store=lstore, planning_command=None, script_ai_generate=fail_if_called)
    script_ai.resume_pending(local_app, background=False)
    sheet = service.read_sheet(local_app, lpid, "script")
    assert sheet["ai"]["state"] == "failed"
    assert sheet["ai"]["why"] == "上次没做完，不知道扣没扣额度"
    assert local_calls == 0


def test_poll_interval_schedule_and_7day_expiry():
    from studio.script_sheet import ai as script_ai

    now = 1_000_000.0
    assert script_ai._poll_delay(now, now + 10) == 5.0
    assert script_ai._poll_delay(now, now + 599) == 5.0
    assert script_ai._poll_delay(now, now + 601) == 60.0
    assert script_ai._is_expired(now, None, now + 7 * 86400 + 1) is True
    assert script_ai._is_expired(now, None, now + 7 * 86400 - 1) is False


# ---------------------------------------------------------------------------
# 4. Clashed, pending put, aliases, board/plan pages, desk-away fallback
# ---------------------------------------------------------------------------


def test_desk_clash_blocks_ask_and_use_and_aliases_resolve(tmp_path, monkeypatch):
    from studio.script_sheet import ai as script_ai

    store, state_dir, pid, work_id, desk_state_path, cmd = _setup_delivered_desk(tmp_path, monkeypatch, ask_policy="auto")
    with _live_app(state_dir, planning_cmd=cmd) as (_, app, port, web):
        service.read_sheet(app, pid, "script")
        # Insert a new segment (gets temp ID), flush to desk -> alias recorded.
        ins = service.save_draft(app, pid, base_version=1, changes=[{"after": "p_111111111111", "text": "临时新段。"}])
        temp_id = next(sid for sid in ins["saved"] if sid.startswith("new_"))
        assert desk_sheet.flush(app, pid, force=True)["status"] == "saved"
        copy_data = json.loads((state_dir / "script-copies" / f"{pid}.json").read_text(encoding="utf-8"))
        real_id = copy_data["aliases"][temp_id]

        # Ask using the OLD temp_id -> completes -> use using OLD temp_id resolves via aliases!
        st, body = _http_json(
            port, "POST", "/api/desk/run/script.ask",
            {"projectId": pid, "askId": "desk_alias", "page": "script", "say": "润色", "targets": [temp_id], "baseVersion": 2},
            web,
        )
        assert st == 200, body
        _wait_until(lambda: service.read_sheet(app, pid, "script")["ai"]["state"] == "done")
        st_u, res_u = _http_json(
            port, "POST", "/api/desk/run/script.use",
            {"projectId": pid, "askId": "desk_alias", "baseVersion": 2, "items": [{"id": temp_id, "use": True}]},
            web,
        )
        assert st_u == 200, res_u
        assert real_id in res_u["data"]["applied"]

        # Create a clash on p_222222222222 -> script.ask returns 409 block_clashed.
        copy_data = json.loads((state_dir / "script-copies" / f"{pid}.json").read_text(encoding="utf-8"))
        copy_data["clashes"] = [{"id": "p_222222222222", "base": "旧", "now": "那边", "mine": "这边", "reason": "both_changed"}]
        write_json_atomic(state_dir / "script-copies" / f"{pid}.json", copy_data, ensure_ascii=False, indent=2)
        st_c, body_c = _http_json(
            port, "POST", "/api/desk/run/script.ask",
            {"projectId": pid, "askId": "desk_clash", "page": "script", "say": "改撞了的段", "targets": ["p_222222222222"], "baseVersion": 2},
            web,
        )
        assert st_c == 409 and body_c["error"]["code"] == "block_clashed"


def test_put_pending_uses_local_path_and_board_plan_modules(tmp_path, monkeypatch):
    store, state_dir, pid = _make_local_project(tmp_path, monkeypatch, with_board=True)
    monkeypatch.setenv("OPENCLAW_CREATIVE_PROVIDER", "codex_cli")

    # Simulate putState == "created" (pending put to desk).
    copy_dir = state_dir / "script-copies"
    copy_dir.mkdir(parents=True, exist_ok=True)
    write_json_atomic(
        copy_dir / f"{pid}.json",
        {
            "schema": "desk_script_copy_v1",
            "projectId": pid,
            "workId": "w_pending",
            "putState": "created",
            "base": {"version": 0, "segments": []},
            "mine": [],
            "clashes": [],
            "locks": [],
            "aliases": {},
            "kept": [],
        },
        ensure_ascii=False,
        indent=2,
    )

    def fake_gen(**kwargs):
        return json.dumps({"replacements": {"sg_a2": "本地改的。", "shot_1": "旁白：新第一镜旁白"}, "reply": "改好了。"}, ensure_ascii=False)

    with _live_app(state_dir, generate_text=fake_gen) as (_, app, port, web):
        # putState=created -> local quota 428 path!
        st, pending = _http_json(
            port, "POST", "/api/desk/run/script.ask",
            {"projectId": pid, "askId": "put_local", "page": "script", "say": "改", "targets": ["sg_a2"], "baseVersion": 2},
            web,
        )
        assert st == 428 and pending["ask"]["billing"] == "quota"

        # page=plan -> when edit_plan module is absent -> 422!
        from studio.script_sheet import ai as script_ai

        real_load_page_module = script_ai._load_page_module
        monkeypatch.setattr(
            script_ai,
            "_load_page_module",
            lambda pg: None if pg == "plan" else real_load_page_module(pg),
        )
        st_plan, plan_err = _http_json(
            port, "POST", "/api/desk/run/script.ask",
            {"projectId": pid, "askId": "plan_422", "page": "plan", "say": "改", "targets": ["sg_a2"], "baseVersion": 1},
            web,
        )
        assert st_plan == 422, plan_err
        monkeypatch.setattr(script_ai, "_load_page_module", real_load_page_module)

        # page=board -> uses storyboard.ai_blocks / save_ai!
        def board_gen(**kwargs):
            return json.dumps({"replacements": {"shot_1": "时长：3.0\n画面：人物直视镜头\n旁白：新第一镜旁白\n屏幕字：\n声音："}, "reply": "分镜改好了。"}, ensure_ascii=False)

        app.script_ai_generate = board_gen
        board_ver = store.get_project(pid)["documents"]["storyboard"]["version"]
        st_b, pending_b = _http_json(
            port, "POST", "/api/desk/run/script.ask",
            {"projectId": pid, "askId": "board_01", "page": "board", "say": "改分镜旁白", "targets": ["shot_1"], "baseVersion": board_ver},
            web,
        )
        assert st_b == 428, pending_b
        assert _http_json(
            port, "POST", "/api/desk/run/asks.decide",
            {"askId": pending_b["askId"], "decision": "approve"},
            web,
        )[0] == 200
        _wait_until(lambda: service.read_sheet(app, pid, "board")["ai"]["state"] == "done")
        st_bu, res_bu = _http_json(
            port, "POST", "/api/desk/run/script.use",
            {"projectId": pid, "askId": "board_01", "baseVersion": board_ver, "items": [{"id": "shot_1", "use": True}]},
            web,
        )
        assert st_bu == 200, res_bu
        assert "新第一镜旁白" in store.get_project(pid)["documents"]["storyboard"]["blocks"][0]["body"]


def test_desk_away_falls_back_to_local_quote(tmp_path, monkeypatch):
    store, state_dir, pid, work_id, desk_state_path, cmd = _setup_delivered_desk(tmp_path, monkeypatch, ask_policy="auto")
    monkeypatch.setenv("OPENCLAW_CREATIVE_PROVIDER", "codex_cli")
    with _live_app(state_dir, planning_cmd=cmd) as (_, app, port, web):
        service.read_sheet(app, pid, "script")
        dstate = fake.read_state(desk_state_path)
        dstate["mode"] = "away"
        write_json_atomic(desk_state_path, dstate, ensure_ascii=False, indent=2)
        st, pending = _http_json(
            port, "POST", "/api/desk/run/script.ask",
            {"projectId": pid, "askId": "desk_away_1", "page": "script", "say": "离线改稿", "targets": ["p_222222222222"], "baseVersion": 1},
            web,
        )
        assert st == 428, pending
        assert pending["ask"]["billing"] == "quota"
        assert pending["ask"]["via"] == "Codex"


# ---------------------------------------------------------------------------
# 5. S14-r2 regressions & fixes (items 1-10)
# ---------------------------------------------------------------------------


def test_concurrent_ask_allows_only_one_call_and_ignores_dead_process_record(tmp_path, monkeypatch):
    from studio.desk.sessions import DeskError
    from studio.script_sheet import ai as script_ai
    from studio.script_sheet.service import ScriptSheetError

    store, state_dir, pid = _make_local_project(tmp_path, monkeypatch)
    monkeypatch.setenv("OPENCLAW_CREATIVE_PROVIDER", "codex_cli")
    app = SimpleNamespace(store=store, planning_command=None, script_ai_generate=None)

    started = threading.Event()
    release = threading.Event()
    calls = 0
    calls_lock = threading.Lock()

    def slow_gen(**kwargs):
        nonlocal calls
        with calls_lock:
            calls += 1
        started.set()
        release.wait(timeout=5.0)
        return json.dumps({"replacements": {"sg_a2": "并发改好。"}, "reply": "好了。"}, ensure_ascii=False)

    app.script_ai_generate = slow_gen
    barrier = threading.Barrier(2)
    results: list[tuple[str, object]] = []
    res_lock = threading.Lock()

    def worker(aid: str):
        barrier.wait(timeout=5.0)
        try:
            out = script_ai.ask(
                app, pid, ask_id=aid, page="script", say="改第二段", targets=["sg_a2"], base_version=2,
            )
            with res_lock:
                results.append(("ok", out))
        except Exception as exc:
            with res_lock:
                results.append(("err", exc))

    t1 = threading.Thread(target=worker, args=("race_1",))
    t2 = threading.Thread(target=worker, args=("race_2",))
    t1.start()
    t2.start()
    assert started.wait(timeout=5.0)

    # While active, _quote_ask must also reject a new askId with 409 ask_running.
    with pytest.raises(DeskError) as qexc:
        script_ai._quote_ask(
            app,
            {"projectId": pid, "askId": "race_3", "page": "script", "say": "再改", "targets": ["sg_a2"], "baseVersion": 2},
        )
    assert qexc.value.status == 409
    assert qexc.value.code == "ask_running"
    assert str(qexc.value) == "上一句还在改，先等它，或者停下"

    release.set()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)

    oks = [r for r in results if r[0] == "ok"]
    errs = [r[1] for r in results if r[0] == "err"]
    assert len(oks) == 1
    assert len(errs) == 1
    assert isinstance(errs[0], ScriptSheetError)
    assert errs[0].http_status == 409
    assert errs[0].code == "ask_running"
    assert errs[0].message == "上一句还在改，先等它，或者停下"
    assert calls == 1

    # A stale running record left by a dead process must NOT block a new ask.
    dead_path = state_dir / "script-asks" / f"{pid}.json"
    write_json_atomic(
        dead_path,
        {
            "schema": "script_asks_v1",
            "projectId": pid,
            "asks": [{
                "askId": "dead_prev",
                "page": "script",
                "say": "旧",
                "targets": ["sg_a2"],
                "baseVersion": 2,
                "payer": "quota",
                "via": "Codex",
                "state": "running",
                "ownerPid": 999999,
                "createdAt": "2026-12-25T10:00:00+08:00",
                "createdTs": time.time(),
                "updatedAt": "2026-12-25T10:00:00+08:00",
                "items": [],
                "stopped": False,
            }],
        },
        ensure_ascii=False,
        indent=2,
    )
    release.set()
    after_dead = script_ai.ask(
        app, pid, ask_id="fresh_after_dead", page="script", say="重新问", targets=["sg_a2"], base_version=2,
    )
    assert after_dead["ai"]["state"] == "done"
    assert calls == 2

    # Concurrent desk asks: only 1 revise call.
    dstore, dstate, dpid, _, dpath, dcmd = _setup_delivered_desk(tmp_path / "desk_race", monkeypatch, ask_policy="auto")
    dapp = SimpleNamespace(store=dstore, planning_command=dcmd, script_ai_generate=None)
    service.read_sheet(dapp, dpid, "script")
    dbarrier = threading.Barrier(2)
    dresults: list[tuple[str, object]] = []
    dlock = threading.Lock()

    def dworker(aid: str):
        dbarrier.wait(timeout=5.0)
        try:
            out = script_ai.ask(
                dapp, dpid, ask_id=aid, page="script", say="并发改", targets=["p_222222222222"],
                base_version=1, run_desk_async=False,
            )
            with dlock:
                dresults.append(("ok", out))
        except Exception as exc:
            with dlock:
                dresults.append(("err", exc))

    dt1 = threading.Thread(target=dworker, args=("drace_1",))
    dt2 = threading.Thread(target=dworker, args=("drace_2",))
    dt1.start()
    dt2.start()
    dt1.join(timeout=10.0)
    dt2.join(timeout=10.0)
    assert len([r for r in dresults if r[0] == "ok"]) == 1
    derrs = [r[1] for r in dresults if r[0] == "err"]
    assert len(derrs) == 1 and isinstance(derrs[0], ScriptSheetError) and derrs[0].code == "ask_running"
    assert _revise_call_count(dpath) == 1


def test_running_expiry_says_unknown_charge_while_ask_cap_say_no_charge(tmp_path, monkeypatch):
    from studio.script_sheet import ai as script_ai

    store, state_dir, pid = _make_local_project(tmp_path, monkeypatch)
    app = SimpleNamespace(store=store, planning_command=None, script_ai_generate=None)
    old_ts = time.time() - 8 * 86400

    for st_name, expected in [
        ("ask", "等太久过期了，这次没扣钱。"),
        ("cap", "等太久过期了，这次没扣钱。"),
        ("running", "等太久没回话，扣没扣钱在策划台能看到。"),
    ]:
        aid = f"exp_{st_name}"
        write_json_atomic(
            state_dir / "script-asks" / f"{pid}.json",
            {
                "schema": "script_asks_v1",
                "projectId": pid,
                "asks": [{
                    "askId": aid,
                    "page": "script",
                    "say": "改一下",
                    "targets": ["p_1"],
                    "baseVersion": 1,
                    "payer": "desk",
                    "state": st_name,
                    "pendingId": "pend_1",
                    "workId": "w_demo",
                    "createdTs": old_ts,
                    "expiresAt": None,
                    "items": [],
                    "stopped": False,
                }],
            },
            ensure_ascii=False,
            indent=2,
        )
        assert script_ai._poll_once(app, pid, aid) == "failed"
        sheet = service.read_sheet(app, pid, "script")
        assert sheet["ai"]["why"] == expected


def test_discarded_desk_result_still_records_spent_cny(tmp_path, monkeypatch):
    from studio.script_sheet import ai as script_ai

    store, state_dir, pid = _make_local_project(tmp_path, monkeypatch)
    app = SimpleNamespace(store=store, planning_command=None, script_ai_generate=None)
    write_json_atomic(
        state_dir / "script-asks" / f"{pid}.json",
        {
            "schema": "script_asks_v1",
            "projectId": pid,
            "asks": [{
                "askId": "disc_1",
                "page": "script",
                "say": "改两段",
                "targets": ["p_1", "p_2"],
                "baseVersion": 1,
                "payer": "desk",
                "state": "running",
                "spentCny": None,
                "items": [
                    {"id": "p_1", "baseText": "一", "text": None, "invented": [], "used": None, "moved": False, "currentText": None},
                    {"id": "p_2", "baseText": "二", "text": None, "invented": [], "used": None, "moved": False, "currentText": None},
                ],
                "stopped": False,
            }],
        },
        ensure_ascii=False,
        indent=2,
    )
    updated = script_ai._apply_desk_result(
        app,
        pid,
        "disc_1",
        {"state": "done", "items": [{"id": "p_1", "text": "只回一段"}], "actualCny": "0.07", "reply": "改了"},
        source_texts=[],
    )
    assert updated is not None
    assert updated["state"] == "failed"
    assert updated["spentCny"] == "0.07"


def test_idle_desk_quote_runs_in_background_caches_10min_and_never_blocks_show(tmp_path, monkeypatch):
    from studio.script_sheet import ai as script_ai

    store, state_dir, pid, work_id, _, cmd = _setup_delivered_desk(tmp_path, monkeypatch)
    app = SimpleNamespace(store=store, planning_command=cmd, script_ai_generate=None)
    # Seed desk copy first using real fake desk.
    script_ai._stop_all_for_tests()
    real_port = dp.port_for(app)
    monkeypatch.setattr(dp, "port_for", lambda a: real_port)
    desk_sheet.copy_snapshot(app, pid)
    service.open_source(app, pid)._seed_copy_online()

    quote_calls = 0
    quote_mode = {"mode": "slow_ok"}

    class StubPort:
        def __getattr__(self, name):
            return getattr(real_port, name)

        def quote(self, work, say="", targets=(), base=None):
            nonlocal quote_calls
            quote_calls += 1
            if quote_mode["mode"] == "slow_ok":
                time.sleep(0.8)
                return {
                    "estimateCny": "0.03",
                    "calls": 1,
                    "dailyCapCny": "5.00",
                    "dailySpentCny": "0.12",
                    "autoCostMode": "ask_each_time",
                }
            raise dp.DeskAway("连不上")

    monkeypatch.setattr(dp, "port_for", lambda a: StubPort())
    t0 = time.monotonic()
    sheet = service.read_sheet(app, pid, "script")
    elapsed = time.monotonic() - t0
    assert elapsed < 0.5, f"read_sheet blocked for {elapsed:.2f}s"
    assert sheet["ai"]["state"] == "idle"

    def cached_ready():
        s = service.read_sheet(app, pid, "script")
        return s if s["ai"]["estimateCny"] == "0.03" else None

    cached = _wait_until(cached_ready, timeout=3.0)
    assert cached["ai"]["dayCapCny"] == "5.00"
    assert cached["ai"]["daySpentCny"] == "0.12"
    assert quote_calls == 1

    # Within 10 minutes, reading again must NOT re-quote.
    service.read_sheet(app, pid, "script")
    time.sleep(0.1)
    assert quote_calls == 1

    # After 10 minutes, refresh is triggered again; on failure it stays silent without error.
    ask_path = state_dir / "script-asks" / f"{pid}.json"
    saved = json.loads(ask_path.read_text(encoding="utf-8"))
    saved["quote"]["fetchedTs"] = time.time() - 601
    write_json_atomic(ask_path, saved, ensure_ascii=False, indent=2)
    quote_mode["mode"] = "away"
    service.read_sheet(app, pid, "script")
    _wait_until(lambda: quote_calls == 2, timeout=2.0)

    # Fresh project with failing quote -> leaves estimateCny None and never errors.
    store2, state2, pid2, _, _, cmd2 = _setup_delivered_desk(tmp_path / "fail_q", monkeypatch)
    app2 = SimpleNamespace(store=store2, planning_command=cmd2, script_ai_generate=None)
    real_port2 = dp.port_for(app2)

    class AwayQuotePort:
        def __getattr__(self, name):
            return getattr(real_port2, name)

        def quote(self, *args, **kwargs):
            raise dp.DeskAway("连不上")

    service.open_source(app2, pid2)._seed_copy_online()
    monkeypatch.setattr(dp, "port_for", lambda a: AwayQuotePort())
    s2 = service.read_sheet(app2, pid2, "script")
    assert s2["ai"]["state"] == "idle"
    assert s2["ai"]["estimateCny"] is None


def test_desk_quote_failure_backs_off_5min_in_memory(tmp_path, monkeypatch):
    from studio.script_sheet import ai as script_ai

    store, state_dir, pid, work_id, _, cmd = _setup_delivered_desk(tmp_path, monkeypatch)
    app = SimpleNamespace(store=store, planning_command=cmd, script_ai_generate=None)
    script_ai._stop_all_for_tests()
    real_port = dp.port_for(app)
    service.open_source(app, pid)._seed_copy_online()

    quote_calls = 0
    clock = [time.time()]
    monkeypatch.setattr(script_ai.time, "time", lambda: clock[0])

    class FailingQuotePort:
        def __getattr__(self, name):
            return getattr(real_port, name)

        def quote(self, *args, **kwargs):
            nonlocal quote_calls
            quote_calls += 1
            raise dp.DeskAway("连不上")

    monkeypatch.setattr(dp, "port_for", lambda a: FailingQuotePort())
    skey = script_ai._state_key(state_dir, pid)
    for _ in range(20):
        sheet = service.read_sheet(app, pid, "script")
        assert sheet["ai"]["state"] == "idle"
        assert sheet["ai"]["estimateCny"] is None
        _wait_until(lambda: skey not in script_ai._QUOTE_INFLIGHT, timeout=2.0)
    assert quote_calls == 1

    # Advance fake clock past 5 minutes -> retries once.
    clock[0] += 301.0
    service.read_sheet(app, pid, "script")
    _wait_until(lambda: quote_calls == 2, timeout=2.0)


def test_use_items_idempotent_when_saved_but_ask_record_not_updated(tmp_path, monkeypatch):
    from studio.script_sheet import ai as script_ai

    store, state_dir, pid = _make_local_project(tmp_path, monkeypatch, with_board=True)
    app = SimpleNamespace(store=store, planning_command=None, script_ai_generate=None)
    new_text = "已经存进去的新字。"
    write_json_atomic(
        state_dir / "script-asks" / f"{pid}.json",
        {
            "schema": "script_asks_v1",
            "projectId": pid,
            "asks": [{
                "askId": "idem_1",
                "page": "script",
                "say": "改",
                "targets": ["sg_a2"],
                "baseVersion": 2,
                "payer": "quota",
                "via": "Codex",
                "state": "done",
                "reply": "改好了。",
                "items": [{
                    "id": "sg_a2",
                    "baseText": "其实是怕：怕发出去没人看。",
                    "text": new_text,
                    "invented": [],
                    "used": None,
                    "moved": False,
                    "currentText": None,
                }],
                "stopped": False,
            }],
        },
        ensure_ascii=False,
        indent=2,
    )
    # Simulate crash right after draft save, before script-asks marked used=True.
    saved = service.save_draft(app, pid, base_version=2, changes=[{"id": "sg_a2", "text": new_text}])
    ver_before = saved["version"]
    assert ver_before == 3

    res = script_ai.use_items(app, pid, ask_id="idem_1", items=[{"id": "sg_a2", "use": True}], base_version=2)
    assert res["applied"] == ["sg_a2"]
    assert res["moved"] == []
    assert res["version"] == ver_before
    persisted = json.loads((state_dir / "script-asks" / f"{pid}.json").read_text(encoding="utf-8"))
    assert persisted["asks"][0]["items"][0]["used"] is True


def test_use_items_sends_was_keeps_clashed_unused_and_returns_metadata(tmp_path, monkeypatch):
    from studio.script_sheet import ai as script_ai

    store, state_dir, pid = _make_local_project(tmp_path, monkeypatch)
    app = SimpleNamespace(store=store, planning_command=None, script_ai_generate=None)
    write_json_atomic(
        state_dir / "script-asks" / f"{pid}.json",
        {
            "schema": "script_asks_v1",
            "projectId": pid,
            "asks": [{
                "askId": "was_1",
                "page": "script",
                "say": "改两段",
                "targets": ["sg_a2", "sg_a3"],
                "baseVersion": 2,
                "payer": "quota",
                "via": "Codex",
                "state": "done",
                "reply": "改好了。",
                "items": [
                    {"id": "sg_a2", "baseText": "其实是怕：怕发出去没人看。", "text": "新二段。", "invented": [], "used": None, "moved": False, "currentText": None},
                    {"id": "sg_a3", "baseText": "后来我翻了后台，最差的那条也有八百人看过。", "text": "新三段。", "invented": [], "used": None, "moved": False, "currentText": None},
                ],
                "stopped": False,
            }],
        },
        ensure_ascii=False,
        indent=2,
    )
    captured: dict = {}

    def fake_save_draft(a, p, *, base_version, changes, actor="user", reason="script_draft"):
        captured["changes"] = changes
        return {
            "version": 3,
            "saved": ["sg_a2"],
            "clashes": [{"id": "sg_a3", "no": 3, "deskText": "远端改", "hereText": "新三段。", "reason": "both_changed"}],
            "renamed": {"old_tmp": "real_id"},
            "segments": [{"id": "sg_a2", "no": 2, "text": "新二段。", "locked": False}],
            "seconds": 12.3,
        }

    monkeypatch.setattr(service, "save_draft", fake_save_draft)
    res = script_ai.use_items(
        app, pid, ask_id="was_1",
        items=[{"id": "sg_a2", "use": True}, {"id": "sg_a3", "use": True}],
        base_version=2,
    )
    assert captured["changes"] == [
        {"id": "sg_a2", "text": "新二段。", "was": "其实是怕：怕发出去没人看。"},
        {"id": "sg_a3", "text": "新三段。", "was": "后来我翻了后台，最差的那条也有八百人看过。"},
    ]
    assert res["applied"] == ["sg_a2"]
    assert res["clashes"][0]["id"] == "sg_a3"
    assert res["renamed"] == {"old_tmp": "real_id"}
    assert res["seconds"] == 12.3
    assert res["segments"] == [{"id": "sg_a2", "no": 2, "text": "新二段。", "locked": False}]
    persisted = json.loads((state_dir / "script-asks" / f"{pid}.json").read_text(encoding="utf-8"))
    by_id = {it["id"]: it for it in persisted["asks"][0]["items"]}
    assert by_id["sg_a2"]["used"] is True
    assert by_id["sg_a3"]["used"] is None


def test_run_desk_ask_hides_non_desk_error_details_from_user(tmp_path, monkeypatch):
    from studio.script_sheet import ai as script_ai

    store, state_dir, pid = _make_local_project(tmp_path, monkeypatch)
    app = SimpleNamespace(store=store, planning_command=None, script_ai_generate=None)

    def seed(aid: str):
        write_json_atomic(
            state_dir / "script-asks" / f"{pid}.json",
            {
                "schema": "script_asks_v1",
                "projectId": pid,
                "asks": [{"askId": aid, "page": "script", "say": "x", "targets": ["p_1"], "baseVersion": 1, "payer": "desk", "state": "running", "items": [], "stopped": False}],
            },
            ensure_ascii=False,
            indent=2,
        )

    class BoomPort:
        def revise(self, *args, **kwargs):
            raise RuntimeError("urllib3 raw english socket error")

    seed("err_raw")
    monkeypatch.setattr(dp, "port_for", lambda a: BoomPort())
    script_ai._run_desk_ask(app, pid, "err_raw", "w_demo", 1, "x", ["p_1"], by_hand=True, source_texts=[])
    assert service.read_sheet(app, pid, "script")["ai"]["why"] == "策划台没连上，这次没改成"

    class DeskErrPort:
        def revise(self, *args, **kwargs):
            raise dp.DeskAway("策划台这会儿连不上，稍后再试")

    seed("err_desk")
    monkeypatch.setattr(dp, "port_for", lambda a: DeskErrPort())
    script_ai._run_desk_ask(app, pid, "err_desk", "w_demo", 1, "x", ["p_1"], by_hand=True, source_texts=[])
    assert service.read_sheet(app, pid, "script")["ai"]["why"] == "策划台这会儿连不上，稍后再试"


def test_unreadable_asks_file_shows_failed_not_idle(tmp_path, monkeypatch):
    store, state_dir, pid = _make_local_project(tmp_path, monkeypatch)
    app = SimpleNamespace(store=store, planning_command=None, script_ai_generate=None)
    bad_file = state_dir / "script-asks" / f"{pid}.json"
    bad_file.parent.mkdir(parents=True, exist_ok=True)
    bad_file.write_text("{corrupt json", encoding="utf-8")

    sheet = service.read_sheet(app, pid, "script")
    assert sheet["ai"]["state"] == "failed"
    assert sheet["ai"]["why"] == "改稿记录读不出来，原来的文件留着"
    assert bad_file.read_text(encoding="utf-8") == "{corrupt json"


@pytest.mark.parametrize(
    ("source", "candidate", "expect_invented"),
    [
        ("最差那条播放 800。", "最差那条八百人看过。", False),
        ("最差那条八百人看过。", "最差那条 800 人看过。", False),
        ("播放量 800。", "播放量 0.8 千。", False),
        ("播放八百。", "播放 0.8千。", False),
        ("涨了 1.2 万粉。", "涨了一万二粉。", False),
        ("涨了一万二粉。", "涨了 12000 粉。", False),
        ("涨了 12,000 粉。", "涨了 1.2 万粉。", False),
        ("总播放 2.5 亿。", "总播放二亿五。", False),
        ("定在 3 月 5 日发布。", "三月五号发布。", False),
        ("定在三月十五号开播。", "3 月 15 日开播。", False),
        ("每天 8:30 开播。", "每天八点半开播。", False),
        ("下午三点直播。", "15:00 直播。", False),
        ("8点30分开始。", "8:30 开始。", False),
        ("播放 800。", "我改了九遍才发。", True),
        ("定在 3 月 5 日发布。", "三月六号发布。", True),
        ("每天 8:30 开播。", "每天九点半开播。", True),
        ("涨了 1.2 万粉。", "涨了一万三粉。", True),
    ],
)
def test_find_invented_numeric_date_time_equivalence_pairs(source, candidate, expect_invented):
    found = ai_patch.find_invented(candidate, [source])
    if expect_invented:
        assert found, f"expected invented for {source!r} -> {candidate!r}"
    else:
        assert found == [], f"unexpected invented {found!r} for {source!r} -> {candidate!r}"


def test_local_talk_earlier_shows_last_10_turns_excluding_current(tmp_path, monkeypatch):
    store, state_dir, pid = _make_local_project(tmp_path, monkeypatch)
    app = SimpleNamespace(store=store, planning_command=None, script_ai_generate=None)
    asks = []
    for idx in range(1, 8):
        asks.append({
            "askId": f"talk_{idx}",
            "page": "script",
            "say": f"我第{idx}句",
            "targets": ["sg_a2"],
            "baseVersion": 2,
            "payer": "quota",
            "via": "Codex",
            "state": "done",
            "reply": f"AI第{idx}句",
            "items": [],
            "stopped": False,
        })
    write_json_atomic(
        state_dir / "script-asks" / f"{pid}.json",
        {"schema": "script_asks_v1", "projectId": pid, "asks": asks},
        ensure_ascii=False,
        indent=2,
    )
    sheet = service.read_sheet(app, pid, "script")
    assert sheet["talk"]["now"] == [
        {"who": "me", "text": "我第7句"},
        {"who": "ai", "text": "AI第7句"},
    ]
    assert sheet["talk"]["earlierLabel"] == "之前说过 10 句"
    assert len(sheet["talk"]["earlier"]) == 10
    assert sheet["talk"]["earlier"][0] == {"who": "me", "text": "我第2句"}
    assert sheet["talk"]["earlier"][-1] == {"who": "ai", "text": "AI第6句"}


def _seed_board_and_plan(store: ProjectStore, pid: str) -> None:
    proj = store.get_project(pid)
    store.save_blocks(
        pid,
        "storyboard",
        [
            {
                "id": "shot_1",
                "title": "开场特写",
                "body": "时长：3.0\n画面：拿起相机，挂到脖子上\n旁白：第一段。\n屏幕字：开场\n声音：环境声\n备注：留呼吸感",
                "locked": False,
                "link": {"segments": [], "asset": None, "reshoot": False, "scriptVersion": 1},
            },
            {
                "id": "shot_2",
                "title": "中景镜头",
                "body": "时长：4.0\n画面：桌面平拍\n旁白：第二段。\n屏幕字：\n声音：",
                "locked": False,
                "link": {"segments": [], "asset": None, "reshoot": False, "scriptVersion": 1},
            },
        ],
        base_version=proj["documents"]["storyboard"]["version"],
        actor="user",
        reason="seed_board",
    )
    proj = store.get_project(pid)
    store.save_blocks(
        pid,
        "edl",
        [
            {"id": "plan-shot_1", "title": "硬切", "body": "说完停半拍", "locked": False, "link": {"shotId": "shot_1"}},
            {"id": "fact-subtitle", "title": "字幕", "body": "一行不超过 14 个字", "locked": False},
            {"id": "fact-cover", "title": "封面", "body": "用第 1 镜", "locked": False, "link": {"shotId": "shot_1"}},
        ],
        base_version=proj["documents"]["edl"]["version"],
        actor="user",
        reason="seed_plan",
    )


def test_board_and_plan_proposals_fields_partial_use_states_and_upstream(tmp_path, monkeypatch):
    from studio.script_sheet import ai as script_ai

    store, _state_dir, pid = _make_local_project(tmp_path / "local", monkeypatch)
    _seed_board_and_plan(store, pid)

    # 1. Board: shot_1 changes 2 fields (seconds + visual) and omits narration/screenText/sound/unread;
    #    shot_2 returns unparseable plain text -> lands in visual with invented preserved.
    def gen_board(*, system_prompt, user_prompt, model=None, reasoning_effort=None):
        payload = json.loads(user_prompt)
        selected = [b["id"] for b in payload["selected_blocks"]]
        reps = {}
        if "shot_1" in selected:
            reps["shot_1"] = "时长：4.5\n画面：拿起相机，顺手把手机放到桌上"
        if "shot_2" in selected:
            reps["shot_2"] = "把杯子放在 99 度的桌上"
        return json.dumps({"replacements": reps, "reply": "改好了。"}, ensure_ascii=False)

    app = SimpleNamespace(store=store, planning_command=None, script_ai_generate=gen_board)
    bv = store.get_project(pid)["documents"]["storyboard"]["version"]
    res = script_ai.ask(
        app, pid, ask_id="ask_b1", page="board",
        say="节奏放慢", targets=["shot_1", "shot_2"], base_version=bv, force_local=True,
    )
    assert res["ai"]["state"] == "done"

    sheet = service.read_sheet(app, pid, "board")
    s1, s2 = sheet["board"]["shots"][0], sheet["board"]["shots"][1]
    assert s1["proposal"]["askId"] == "ask_b1"
    assert s1["proposal"]["moved"] is False
    assert set(s1["proposal"]["fields"]) == {"seconds", "visual"}
    assert s1["proposal"]["fields"]["seconds"] == {"was": 3.0, "text": 4.5}
    assert "runs" not in s1["proposal"]["fields"]["seconds"]
    assert s1["proposal"]["fields"]["visual"]["was"] == "拿起相机，挂到脖子上"
    assert s1["proposal"]["fields"]["visual"]["text"] == "拿起相机，顺手把手机放到桌上"
    assert s1["proposal"]["fields"]["visual"]["runs"]

    # Unparseable plain text goes into visual with invented preserved
    assert set(s2["proposal"]["fields"]) == {"visual"}
    assert s2["proposal"]["fields"]["visual"]["text"] == "把杯子放在 99 度的桌上"
    assert s2["proposal"]["invented"]

    # Reject shot_2 -> proposal disappears; use shot_1 -> ONLY seconds & visual change, omitted & unread stay untouched
    script_ai.use_items(
        app, pid, ask_id="ask_b1", base_version=bv,
        items=[{"id": "shot_1", "use": True}, {"id": "shot_2", "use": False}],
    )
    after_board = service.read_sheet(app, pid, "board")
    assert after_board["board"]["shots"][0]["proposal"] is None
    assert after_board["board"]["shots"][1]["proposal"] is None
    shot1_block = next(b for b in store.get_project(pid)["documents"]["storyboard"]["blocks"] if b["id"] == "shot_1")
    assert shot1_block["body"] == (
        "时长：4.5\n画面：拿起相机，顺手把手机放到桌上\n旁白：第一段。\n屏幕字：开场\n声音：环境声\n备注：留呼吸感"
    )

    # 2. Moved & stopped
    bv2 = store.get_project(pid)["documents"]["storyboard"]["version"]
    script_ai.ask(
        app, pid, ask_id="ask_b2", page="board",
        say="再改画面", targets=["shot_2"], base_version=bv2, force_local=True,
    )
    # Wait: generate a change on shot_2, then manually edit shot_2 so moved=True
    from studio.script_tables import storyboard as sb
    sb.write_shot(app, pid, "shot_2", {"visual": "人手先改了"}, base_version=bv2)
    moved_sheet = service.read_sheet(app, pid, "board")
    assert moved_sheet["board"]["shots"][1]["proposal"]["moved"] is True
    script_ai.stop(app, pid, ask_id="ask_b2")
    assert service.read_sheet(app, pid, "board")["board"]["shots"][1]["proposal"] is None

    # 3. Plan: row + facts.subtitle + facts.cover
    def gen_plan(*, system_prompt, user_prompt, model=None, reasoning_effort=None):
        return json.dumps({
            "replacements": {
                "shot_1": "说完停一拍再切",
                "fact-subtitle": "一行不超过 12 个字",
                "fact-cover": "用第 2 镜当封面",
            },
            "reply": "改好了剪辑方案。",
        }, ensure_ascii=False)

    app_p = SimpleNamespace(store=store, planning_command=None, script_ai_generate=gen_plan)
    pv = store.get_project(pid)["documents"]["edl"]["version"]
    script_ai.ask(
        app_p, pid, ask_id="ask_p1", page="plan",
        say="精简一点", targets=["shot_1", "fact-subtitle", "fact-cover"], base_version=pv, force_local=True,
    )
    psheet = service.read_sheet(app_p, pid, "plan")
    assert psheet["plan"]["rows"][0]["proposal"]["fields"]["howNote"]["text"] == "说完停一拍再切"
    assert "how" not in psheet["plan"]["rows"][0]["proposal"]["fields"]
    assert psheet["plan"]["rows"][1]["proposal"] is None
    assert psheet["plan"]["facts"]["subtitle"]["proposal"]["fields"]["text"]["text"] == "一行不超过 12 个字"
    assert psheet["plan"]["facts"]["cover"]["proposal"]["fields"]["text"]["text"] == "用第 2 镜当封面"

    script_ai.use_items(
        app_p, pid, ask_id="ask_p1", base_version=pv,
        items=[
            {"id": "shot_1", "use": True},
            {"id": "fact-subtitle", "use": True},
            {"id": "fact-cover", "use": False},
        ],
    )
    edl_blocks = {b["id"]: b for b in store.get_project(pid)["documents"]["edl"]["blocks"]}
    assert edl_blocks["plan-shot_1"]["title"] == "硬切"  # untouched!
    assert edl_blocks["plan-shot_1"]["body"] == "说完停一拍再切"
    assert edl_blocks["fact-subtitle"]["body"] == "一行不超过 12 个字"
    assert edl_blocks["fact-cover"]["body"] == "用第 1 镜"  # rejected!
    after_plan = service.read_sheet(app_p, pid, "plan")
    assert after_plan["plan"]["rows"][0]["proposal"] is None
    assert after_plan["plan"]["facts"]["subtitle"]["proposal"] is None
    assert after_plan["plan"]["facts"]["cover"]["proposal"] is None

    # 4. Desk/upstream project -> proposal is ALWAYS None on board and plan
    dstore, _dstate, dpid, _wid, _dsp, dcmd = _setup_delivered_desk(tmp_path / "desk", monkeypatch)
    dapp = SimpleNamespace(store=dstore, planning_command=dcmd, script_ai_generate=None)
    write_json_atomic(
        dapp.store.state_dir / "script-asks" / f"{dpid}.json",
        {
            "schema": "script_asks_v1",
            "projectId": dpid,
            "asks": [{
                "askId": "stale_board",
                "page": "board",
                "say": "改",
                "targets": ["s1"],
                "baseVersion": 1,
                "payer": "quota",
                "via": "Codex",
                "state": "done",
                "reply": "ok",
                "stopped": False,
                "items": [{"id": "s1", "baseText": "x", "text": "y", "invented": [], "used": None}],
            }],
        },
        ensure_ascii=False,
        indent=2,
    )
    d_board = service.read_sheet(dapp, dpid, "board")
    assert all(s["proposal"] is None for s in d_board["board"]["shots"])
    d_plan = service.read_sheet(dapp, dpid, "plan")
    assert all(r["proposal"] is None for r in d_plan["plan"]["rows"])
    assert d_plan["plan"]["facts"]["subtitle"]["proposal"] is None
    assert d_plan["plan"]["facts"]["cover"]["proposal"] is None


def test_w1_desk_revise_picks_target_from_full_candidate_and_records_cost_on_void_or_failed(tmp_path, monkeypatch):
    from studio.script_sheet import ai as script_ai

    # 1) Full candidate (all 3 segments) -> picks only targeted segment, ignores others
    store, state_dir, pid, work_id, desk_state_path, cmd = _setup_delivered_desk(
        tmp_path / "pick", monkeypatch, ask_policy="auto"
    )
    with _live_app(state_dir, planning_cmd=cmd) as (_, app, port, web):
        service.read_sheet(app, pid, "script")
        st, body = _http_json(
            port,
            "POST",
            "/api/desk/run/script.ask",
            {
                "projectId": pid,
                "askId": "w1_pick_1",
                "page": "script",
                "say": "更精炼",
                "targets": ["p_222222222222"],
                "baseVersion": 1,
            },
            web,
        )
        assert st == 200, body
        sheet = _wait_ai_state(app, pid, "done")
        assert sheet["ai"]["spentCny"] == "0.02"
        by_id = {seg["id"]: seg for seg in sheet["script"]["segments"]}
        assert by_id["p_222222222222"]["proposal"] is not None
        assert "更精炼" in by_id["p_222222222222"]["proposal"]["text"]
        assert by_id["p_111111111111"]["proposal"] is None
        assert by_id["p_333333333333"]["proposal"] is None

    # 2) Candidate missing target segment -> voided with exact message + spentCny recorded
    store2, state_dir2, pid2, _, desk_state_path2, cmd2 = _setup_delivered_desk(
        tmp_path / "merged", monkeypatch, ask_policy="auto"
    )
    st2_data = fake.read_state(desk_state_path2)
    st2_data["reviseDropTarget"] = True
    fake.write_state(desk_state_path2, st2_data)
    with _live_app(state_dir2, planning_cmd=cmd2) as (_, app2, port2, web2):
        service.read_sheet(app2, pid2, "script")
        st, body = _http_json(
            port2,
            "POST",
            "/api/desk/run/script.ask",
            {
                "projectId": pid2,
                "askId": "w1_merge_1",
                "page": "script",
                "say": "压缩一下",
                "targets": ["p_222222222222"],
                "baseVersion": 1,
            },
            web2,
        )
        assert st == 200, body
        sheet2 = _wait_ai_state(app2, pid2, "failed")
        assert sheet2["ai"]["why"] == "AI 把段落合并或拆开了，对不上原来那几段。候选留在策划台，打开就能看。"
        assert sheet2["ai"]["spentCny"] == "0.02"

    # 3) Candidate readback fails 3 times -> state=failed, exact message, spentCny recorded, paid revise sent once
    store3, state_dir3, pid3, _, desk_state_path3, cmd3 = _setup_delivered_desk(
        tmp_path / "readfail", monkeypatch, ask_policy="auto"
    )
    st3_data = fake.read_state(desk_state_path3)
    st3_data["candidateShowFailRemaining"] = 3
    fake.write_state(desk_state_path3, st3_data)
    with _live_app(state_dir3, planning_cmd=cmd3) as (_, app3, port3, web3):
        service.read_sheet(app3, pid3, "script")
        st, body = _http_json(
            port3,
            "POST",
            "/api/desk/run/script.ask",
            {
                "projectId": pid3,
                "askId": "w1_readfail_1",
                "page": "script",
                "say": "润色一下",
                "targets": ["p_222222222222"],
                "baseVersion": 1,
            },
            web3,
        )
        assert st == 200, body
        sheet3 = _wait_ai_state(app3, pid3, "failed")
        assert sheet3["ai"]["why"] == "AI 改好了，正文暂时没读回来。候选留在策划台，打开就能看。"
        assert sheet3["ai"]["spentCny"] == "0.02"
        assert _revise_call_count(desk_state_path3) == 1

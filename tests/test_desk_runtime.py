"""B12 uses the real HTTP and CLI paths and an isolated device/selection service."""
from contextlib import contextmanager
from threading import Event, Thread

import pytest

from studio.desk import cli, device, jobs
from studio.desk.registry import Registry
from studio.server import serve


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(tmp_path / "media"))
    monkeypatch.setenv("MUSIC_LIBRARY_ROOT", str(tmp_path / "music"))
    monkeypatch.setattr(cli, "_state", lambda: tmp_path / "state")
    return cli._state()


@contextmanager
def studio(root):
    server = serve(state_dir=root, port=0)
    worker = Thread(target=server.serve_forever, args=(0.02,))
    worker.start()
    port = server.server_port
    try:
        session = server.desk_sessions
        cookie = session.exchange(session.link.split("#")[1]).split(";")[0]
        csrf = cli._request(port, "/api/bootstrap")[1]["csrfToken"]

        def post(op, *, web=False, headers=None, **value):
            auth = {"Cookie": cookie, "Origin": session.origin} if web else {}
            return cli._request(port, "/api/desk/run/" + op, body=value,
                                headers={"X-Content-OS-CSRF": csrf, **auth, **(headers or {})})

        yield port, post
    finally:
        server.shutdown()
        worker.join()
        server.server_close()


def test_cli_browser_replay_decline_and_restart(root, monkeypatch):
    started, release, done = Event(), Event(), Event()
    calls = []

    def control(state_dir, *, verb):
        calls.append(verb)
        started.set()
        assert release.wait(5)
        return {"running": True}

    monkeypatch.setattr(device, "control_agent", control)
    jobs.on_done(root, "desk", "test", lambda receipt: done.set())
    with studio(root) as (port, post):
        catalog = cli._request(port, "/api/desk/catalog")[1]["operations"]
        assert catalog[0]["op"] == "shell.context"
        assert {"works.list", "assets.list", "inbox.submit", "jobs.settle"} <= {s["op"] for s in catalog}
        names = {spec["command"] for spec in cli._run(port, ["help"])[1]["data"]["commands"]}
        assert "agent open" in names and "jobs settle" not in names and "asks decide" not in names
        assert post("shell.context", web=True)[1]["data"]["browser"]
        assert post("works.list", headers={"Authorization": "Bearer fake", "X-Desk-Agent": "missing"})[0] == 403
        assert post("not.registered")[0] == 403
        status, pending = cli._run(port, ["agent", "open"])
        assert status == 428 and cli._result(status, pending, port)[0] == 4
        ask_id = pending["askId"]
        assert post("asks.decide", askId=ask_id, decision="approve")[0] == 403
        assert not calls
    with studio(root) as (port, post):
        item = cli._run(port, ["asks", "list"])[1]["data"]["items"][0]
        assert item["actor"] == "agent:mediapilot-desk" and item["askId"] == ask_id
        try:
            status, accepted = post("asks.decide", web=True, askId=ask_id, decision="approve")
            assert status == 200 and started.wait(3)
            assert post("asks.decide", web=True, askId=ask_id, decision="approve")[1] == accepted
            assert not done.is_set()
        finally:
            release.set()
        assert done.wait(5)
        job_id = accepted["data"]["receipt"]["jobId"]
        rejected = cli._run(port, ["agent", "stop"])[1]["askId"]
        assert post("asks.decide", web=True, askId=rejected, decision="reject")[1]["data"]["state"] == "rejected"
        assert cli._run(port, ["agent", "stop"])[0] == 403
    with studio(root) as (port, post):
        assert cli._run(port, ["agent", "open"])[1]["data"]["receipt"]["jobId"] == job_id
        job = cli._run(port, ["jobs", "show", job_id])[1]["data"]
        assert job["state"] == "done" and job["receipt"] == {"running": True}
        assert calls == ["start"]


def test_charge_requires_browser_and_pairing_is_web_only(root, monkeypatch):
    job = jobs.start_job(root, "shots", 1, "one", stepReceipt={"charged": None, "state": "failed"})
    job_id = job["jobId"]
    calls = []
    monkeypatch.setattr(device, "pair_device", lambda *a, **k: calls.append(k["target"]) or {"running": True})
    with studio(root) as (port, post):
        status, waiting = cli._run(port, ["jobs", "show", job_id])
        assert cli._result(status, waiting, port)[0] == 4
        assert "上次有一次调用不知道扣没扣费，接着做可能多花一次" in waiting["waiting"]["say"]
        assert post("jobs.settle", jobId=job_id)[0] == 403
        assert jobs.show_job(root, job_id)["charged"] is None
        assert post("jobs.settle", web=True, jobId=job_id)[0] == 200
        assert jobs.show_job(root, job_id)["charged"] is True
        pair = dict(target="https://example.invalid", deviceGrant="temporary", key="pair")
        assert post("agent.pair", **pair)[0] == 403
        assert post("agent.pair", web=True, **pair)[0] == 200
        assert post("agent.pair", web=True, **pair)[0] == 200
        assert post("agent.pair", web=True, **dict(pair, target="https://other.invalid"))[0] == 409
        assert calls == ["https://example.invalid"]


def test_inbox_revision_is_checked_again_before_submission(root, monkeypatch):
    from studio.server import StudioConfirmationStore

    cards = [{"requestId": "one", "selectionRevision": 1, "cardState": "pending"}]
    monkeypatch.setattr(StudioConfirmationStore, "list_cards", lambda self: cards)
    submissions = []
    monkeypatch.setattr(StudioConfirmationStore, "submit", lambda self, *args: submissions.append(args))
    with studio(root) as (port, post):
        assert cli._run(port, ["inbox", "list"])[1]["data"]["items"] == cards
        status, pending = cli._run(port, ["inbox", "submit", "one", "--selection-revision", "1",
                                          "--title", "临时稿"])
        assert status == 428
        cards[0]["selectionRevision"] = 2
        status, result = post("asks.decide", web=True, askId=pending["askId"], decision="approve")
        assert status == 409 and result["error"]["code"] == "video_identity_stale"
        assert submissions == []


def test_missing_line_and_unknown_response_are_named(monkeypatch, caplog):
    from studio.desk.bootstrap import _install
    from studio.routes import footage

    registry = Registry()
    monkeypatch.setattr(footage, "register", lambda registry: None)
    with pytest.raises(RuntimeError, match="studio.routes.footage"):
        _install(registry)
    spec = dict(op="test.show", authorization="agent", cost=False, stoppable=False, resumable=False,
                parameters={}, responses={"200": {}})
    registry.register("test", spec, lambda *_: (418, {}))
    status, body = registry.dispatch(None, "test.show", {})
    assert status == 500 and body["error"]["code"] == "invalid_response"
    assert "test.show" in caplog.text and "418" in caplog.text


def _raw_http(port, method, path, *, body=None, headers=None):
    import http.client
    import json

    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        data = body if isinstance(body, (bytes, bytearray)) else (
            json.dumps(body).encode("utf-8") if body is not None else None
        )
        hdrs = {"Host": f"127.0.0.1:{port}", **(headers or {})}
        if body is not None and not isinstance(body, (bytes, bytearray)):
            hdrs.setdefault("Content-Type", "application/json")
        conn.request(method, path, data, hdrs)
        resp = conn.getresponse()
        raw = resp.read()
        ctype = resp.getheader("Content-Type") or ""
        parsed = json.loads(raw) if ctype.startswith("application/json") else raw
        return resp.status, parsed
    finally:
        conn.close()


def _setup_review_piece(app, media_root, pid):
    import json
    from scripts.atomic_write import write_text_atomic

    workspace = media_root / "pieces" / pid
    shots_dir = workspace / "ai-analysis" / "shots"
    frame_rel = "ai-analysis/shots/frames/s1.jpg"
    (workspace / frame_rel).parent.mkdir(parents=True, exist_ok=True)
    clip_rel = "scene1/s1.mp4"
    (workspace / clip_rel).parent.mkdir(parents=True, exist_ok=True)
    (workspace / clip_rel).write_bytes(b"synthetic-clip")
    (workspace / frame_rel).write_bytes(b"0123456789")
    write_text_atomic(
        workspace / "ai-analysis" / "media-manifest.json",
        json.dumps({"items": [{
            "media_id": "s1",
            "relative_path": clip_rel,
            "media_type": "video",
            "created_at": "2026-01-01T00:00:00Z",
        }]}),
    )
    shots_doc = {
        "run_status": "complete",
        "hook_candidates": [],
        "shots": [{
            "id": "s1",
            "media_id": "s1",
            "scene": "scene1",
            "kind": "video",
            "source_relative_path": clip_rel,
            "frames": [frame_rel],
            "start_sec": 0.0,
            "end_sec": 2.0,
            "duration_sec": 2.0,
            "status": "selected",
            "model_decision": "精选",
        }],
    }
    write_text_atomic(shots_dir / "shots.json", json.dumps(shots_doc, ensure_ascii=False))
    app.store.connect_workspace(pid, str(workspace))
    return workspace


@contextmanager
def _live_studio(root):
    server = serve(state_dir=root, port=0)
    worker = Thread(target=server.serve_forever, args=(0.02,))
    worker.start()
    port = server.server_port
    app = next(
        cell.cell_contents
        for cell in server.RequestHandlerClass._write_request.__closure__
        if hasattr(cell.cell_contents, "direct_video")
    )
    try:
        session = server.desk_sessions
        cookie = session.exchange(session.link.split("#")[1]).split(";")[0]
        csrf = cli._request(port, "/api/bootstrap")[1]["csrfToken"]
        web = {"Cookie": cookie, "Origin": session.origin, "X-Content-OS-CSRF": csrf}
        local = {"X-Content-OS-CSRF": csrf}
        yield server, app, port, csrf, web, local
    finally:
        server.shutdown()
        worker.join()
        server.server_close()


def _check_legacy_approval_table(specs, table):
    known = {s["operation_id"] for s in specs}
    unknown = set(table) - known
    assert not unknown, f"表里有未登记的旧接口: {sorted(unknown)}"
    unlisted_cost = {
        s["operation_id"] for s in specs
        if s.get("cost") and s["operation_id"] not in table
    }
    assert not unlisted_cost, f"会花钱的旧接口没进表: {sorted(unlisted_cost)}"


def test_browser_spend_requires_quote_approval_and_replays_once(root, monkeypatch):
    from studio.direct.video import DirectVideo

    created_jobs = []

    def fake_create(self, project_id, body):
        job_id = f"job-{len(created_jobs) + 1}"
        created_jobs.append(job_id)
        return {"jobId": job_id, "projectId": project_id, "status": "queued"}

    monkeypatch.setattr(DirectVideo, "create", fake_create)
    with _live_studio(root) as (server, app, port, csrf, web, _):
        status, created = _raw_http(port, "POST", "/api/projects", body={"title": "临时直出作品"}, headers=web)
        assert status == 201
        pid = created["project"]["id"]
        path = f"/api/projects/{pid}/direct/jobs"
        payload = {"script": "第一句。", "style": "浅底"}

        status, pending = _raw_http(port, "POST", path, body=payload, headers=web)
        assert status == 428
        ask = pending["ask"]
        assert ask["op"] == "createDirectJob"
        assert ask["calls"] is None and ask["cap"] is None
        assert isinstance(ask["expiresAt"], (int, float))
        assert created_jobs == []

        status, approved = _raw_http(
            port, "POST", "/api/desk/run/asks.decide",
            body={"askId": pending["askId"], "decision": "approve"}, headers=web,
        )
        assert status == 200 and approved["data"]["state"] == "completed"

        status, first = _raw_http(port, "POST", path, body=payload, headers=web)
        assert status == 201 and first["job"]["jobId"] == "job-1"
        status, replay = _raw_http(port, "POST", path, body=payload, headers=web)
        assert status == 201 and replay == first
        assert created_jobs == ["job-1"]


def test_browser_decide_and_discard_succeed_without_428(root, tmp_path):
    media_root = tmp_path / "media"
    with _live_studio(root) as (server, app, port, csrf, web, _):
        # 1. 删作品 (deleteProjects)
        _, c1 = _raw_http(port, "POST", "/api/projects", body={"title": "待删作品"}, headers=web)
        p1 = c1["project"]
        status, deleted = _raw_http(
            port, "POST", "/api/projects/delete",
            body={"projectIds": [p1["id"]], "expectedRevisions": {p1["id"]: p1["revision"]}, "moveFolders": False},
            headers=web,
        )
        assert status == 200 and deleted["succeeded"] == 1

        # 2. 定精选 (saveReviewDecision with confirm=True)
        _, c2 = _raw_http(port, "POST", "/api/projects", body={"title": "精选作品"}, headers=web)
        p2 = c2["project"]
        _setup_review_piece(app, media_root, p2["id"])
        status, confirmed = _raw_http(
            port, "POST", f"/api/review/pieces/{p2['id']}/decisions",
            body={"expectedVersion": 0, "confirm": True}, headers=web,
        )
        assert status == 200 and confirmed["confirmed"] is True

        # 3. 放进作品 (confirmStudioProjectSelection)
        _, c3 = _raw_http(port, "POST", "/api/projects", body={"title": "归属作品"}, headers=web)
        p3 = c3["project"]
        card = app.project_selection.create_or_update(
            "req-web-1",
            {"title": "交来的稿子", "selectionRevision": 1, "expectedBinding": None},
        ) if hasattr(app.project_selection, "create_or_update") else None
        if card is None:
            cards = [{"requestId": "req-web-1", "selectionRevision": 1, "cardState": "pending", "expectedBinding": None}]
            app.project_selection.list_cards = lambda: cards
            submitted = []
            app.project_selection.submit = lambda rid, dec: submitted.append((rid, dec))
        status, sel = _raw_http(
            port, "POST", "/api/project-selections/req-web-1/confirm",
            body={
                "selection_mode": "existing",
                "project_id": p3["id"],
                "projectId": p3["id"],
                "selectionRevision": 1,
                "expectedBinding": None,
                "confirmed": True,
            },
            headers=web,
        )
        assert status == 200 and sel["ok"] is True


def test_non_browser_decide_and_discard_wait_for_approval(root, tmp_path):
    media_root = tmp_path / "media"
    with _live_studio(root) as (server, app, port, csrf, web, local):
        # 1. deleteProjects
        _, c1 = _raw_http(port, "POST", "/api/projects", body={"title": "待删作品"}, headers=local)
        p1 = c1["project"]
        del_path = "/api/projects/delete"
        del_body = {"projectIds": [p1["id"]], "expectedRevisions": {p1["id"]: p1["revision"]}, "moveFolders": False}
        status, ask1 = _raw_http(port, "POST", del_path, body=del_body, headers=local)
        assert status == 428 and ask1["ask"]["op"] == "deleteProjects"
        assert _raw_http(port, "GET", "/api/projects")[1]["projects"]

        # 2. saveReviewDecision confirm
        _, c2 = _raw_http(port, "POST", "/api/projects", body={"title": "精选作品"}, headers=local)
        p2 = c2["project"]
        _setup_review_piece(app, media_root, p2["id"])
        rev_path = f"/api/review/pieces/{p2['id']}/decisions"
        rev_body = {"expectedVersion": 0, "confirm": True}
        status, ask2 = _raw_http(port, "POST", rev_path, body=rev_body, headers=local)
        assert status == 428 and ask2["ask"]["op"] == "saveReviewDecision"
        assert app.media_review.shots(p2["id"])["confirmed"] is False

        # 3. confirmStudioProjectSelection
        _, c3 = _raw_http(port, "POST", "/api/projects", body={"title": "归属作品"}, headers=local)
        p3 = c3["project"]
        sel_ws = media_root / "pieces" / p3["id"]
        sel_ws.mkdir(parents=True, exist_ok=True)
        (sel_ws / "take.mp4").write_bytes(b"synthetic-take")
        app.store.connect_workspace(p3["id"], str(sel_ws))
        cards = [{"requestId": "req-cli-1", "selectionRevision": 1, "cardState": "pending", "expectedBinding": None}]
        app.project_selection.list_cards = lambda: cards
        submitted = []
        app.project_selection.submit = lambda rid, dec: submitted.append((rid, dec))
        sel_path = "/api/project-selections/req-cli-1/confirm"
        sel_body = {
            "selection_mode": "existing",
            "project_id": p3["id"],
            "projectId": p3["id"],
            "selectionRevision": 1,
            "expectedBinding": None,
            "confirmed": True,
        }
        status, ask3 = _raw_http(port, "POST", sel_path, body=sel_body, headers=local)
        assert status == 428 and ask3["ask"]["op"] == "confirmStudioProjectSelection"
        assert submitted == []

        # expired card must report video_selection_expired, not video_identity_stale
        cards.append({"requestId": "req-expired", "selectionRevision": 1, "cardState": "expired", "expectedBinding": None})
        status, expired = _raw_http(
            port, "POST", "/api/project-selections/req-expired/confirm",
            body={"selection_mode": "existing", "project_id": p3["id"], "confirmed": True}, headers=local,
        )
        assert status == 409 and expired["error"]["code"] == "video_selection_expired"

        # Approve all three in browser, then resend exact requests
        for ask, path, body in (
            (ask1, del_path, del_body),
            (ask2, rev_path, rev_body),
            (ask3, sel_path, sel_body),
        ):
            status, _ = _raw_http(
                port, "POST", "/api/desk/run/asks.decide",
                body={"askId": ask["askId"], "decision": "approve"}, headers=web,
            )
            assert status == 200
            status, done = _raw_http(port, "POST", path, body=body, headers=local)
            assert status == 200 and done["ok"] is True
        assert app.media_review.shots(p2["id"])["confirmed"] is True
        assert len(submitted) == 1


def test_unrestricted_legacy_ops_work_without_web_session(root, tmp_path, monkeypatch):
    from studio.direct.video import DirectVideo
    from test_r276_direct_video import wav

    media_root = tmp_path / "media"
    ws = media_root / "ws-free"
    ws.mkdir(parents=True, exist_ok=True)
    narr_calls = []

    def fake_narration(self, project_id, job_id, stream, length, content_type):
        stream.read(length)
        narr_calls.append((project_id, job_id, length))
        return {"jobId": job_id, "narration": {"status": "ready"}}

    monkeypatch.setattr(DirectVideo, "narration", fake_narration)
    with _live_studio(root) as (server, app, port, csrf, _, local):
        _, c = _raw_http(port, "POST", "/api/projects", body={"title": "不拦测试"}, headers=local)
        p = c["project"]
        pid = p["id"]

        # 连文件夹 (connectProjectWorkspace)
        status, connected = _raw_http(
            port, "POST", f"/api/projects/{pid}/workspace",
            body={"localWorkspace": str(ws), "expectedRevision": p["revision"]}, headers=local,
        )
        assert status == 200
        rev = connected["project"]["revision"]

        # 改字 (mutateProjectDocument patch)
        status, patched = _raw_http(
            port, "POST", f"/api/projects/{pid}/documents/brief/patch",
            body={"selectedBlockIds": ["brief-goal"], "replacements": {"brief-goal": "改一行"}, "expectedRevision": rev}, headers=local,
        )
        assert status == 200

        # 传配音 (uploadDirectNarration, no web session, no X-Content-SHA256)
        data = wav()
        status, narr = _raw_http(
            port, "POST", f"/api/projects/{pid}/direct/jobs/job-1/narration",
            body=data, headers={**local, "Content-Type": "audio/wav", "Content-Length": str(len(data))},
        )
        assert status == 200 and len(narr_calls) == 1

        # 换剪法 (commandRoughcut) without web session does NOT return 428/403
        status, rc = _raw_http(
            port, "POST", f"/api/review/pieces/{pid}/roughcut/commands",
            body={"command": {"type": "select_music"}}, headers=local,
        )
        assert status not in (403, 428)

        # 保存剪辑预设 (saveEditingPreset) is no longer browser-only
        status, preset = _raw_http(
            port, "POST", "/api/review/editing-presets", body={}, headers=local,
        )
        assert status not in (403, 428)

        # 嵌入剪辑器 self-open 从另一端口发来不被多查来源拦下
        status, wf = _raw_http(
            port, "POST", f"/api/projects/{pid}/video-workflow",
            body={"op": "self-open"},
            headers={**local, "Origin": "http://127.0.0.1:49999"},
        )
        assert status not in (403, 428) or wf.get("error", {}).get("code") != "origin_forbidden"


def test_embedded_editor_video_return_treated_as_web(root, monkeypatch):
    received = []
    with _live_studio(root) as (server, app, port, csrf, _, local):
        _, c = _raw_http(port, "POST", "/api/projects", body={"title": "回传作品"}, headers=local)
        pid = c["project"]["id"]
        editor_origin = "http://127.0.0.1:49123"
        app.video_workflow.allowed_origin = lambda origin: origin == editor_origin
        app.video_workflow.receive = lambda p, stream, length, ident: (
            received.append((p, stream.read(length), ident)) or {"status": "ok"}
        )
        payload = b"fake-mp4"
        status, body = _raw_http(
            port, "POST", f"/api/projects/{pid}/video-return",
            body=payload,
            headers={
                **local,
                "Origin": editor_origin,
                "Content-Type": "video/mp4",
                "Content-Length": str(len(payload)),
                "X-Video-Identity": '{"jobId":"j1"}',
            },
        )
        assert status == 200 and body["ok"] is True
        assert received == [(pid, payload, {"jobId": "j1"})]


def test_legacy_approval_table_matches_route_registry():
    from studio import api_contract
    from studio.desk.policy import LEGACY_APPROVAL_KIND, needs_approval

    _check_legacy_approval_table(api_contract.ROUTE_SPECS, LEGACY_APPROVAL_KIND)
    fake_specs = api_contract.ROUTE_SPECS + (
        {"method": "POST", "path": "/api/fake-paid", "operation_id": "fakePaidLegacyOp", "write": True, "cost": True},
    )
    with pytest.raises(AssertionError, match="fakePaidLegacyOp"):
        _check_legacy_approval_table(fake_specs, LEGACY_APPROVAL_KIND)

    for op in (
        "composeDirectVideo", "selectDirectShotVersion", "saveDirectSample",
        "removeDirectSample", "adoptDirectRuleProposal", "rejectDirectRuleProposal",
        "uploadDirectNarration", "reanalyzeMusic", "connectProjectWorkspace",
        "commandRoughcut", "createRoughcutDraft", "openRoughcutDraft",
        "updateProject", "saveEditingPreset",
    ):
        assert needs_approval(op, {"videoEditor": "concat"}, None) is False
    assert needs_approval("runShotSelection", {"action": "stop"}, None) is False
    assert needs_approval("runShotSelection", {"action": "start"}, None) is True
    assert needs_approval("mutateProjectDocument", {}, None, params={"action": "patch"}) is False
    assert needs_approval("mutateProjectDocument", {}, None, params={"action": "ai-patch"}) is True
    assert needs_approval("saveReviewDecision", {"shotId": "s1", "status": "selected"}, None) is False
    assert needs_approval("saveReviewDecision", {"confirm": True}, None) is True


def test_quote_distinguishes_null_from_zero(tmp_path):
    from studio.desk import approvals
    from studio.desk.sessions import DeskError

    base = dict(actor="local", op="createDirectJob", targets=["p1"], digest="abc", revision=1, key="k1")
    null_quote = approvals._quote({**base, "calls": None, "cap": None})
    zero_quote = approvals._quote({**base, "calls": 0, "cap": 0})
    assert null_quote != zero_quote
    approvals.request_ask(tmp_path, **{**base, "calls": None, "cap": None})
    with pytest.raises(DeskError) as caught:
        approvals.request_ask(tmp_path, **{**base, "calls": 0, "cap": 0})
    assert (caught.value.status, caught.value.code) == (409, "ask_changed")
    for bad in ({"calls": True}, {"calls": -1}, {"calls": "0"}, {"cap": False}, {"cap": -0.1}, {"cap": float("nan")}):
        with pytest.raises(DeskError) as caught:
            approvals._quote({**base, "calls": None, "cap": None, **bad})
        assert (caught.value.status, caught.value.code) == (409, "ask_changed")


def _write_scan_photos(tmp_path, scan_id, count, *, color=(20, 60, 120)):
    import io
    from PIL import Image
    from scripts.atomic_write import write_bytes_atomic, write_json_atomic
    from scripts.media import file_sha256, stable_json_hash
    from studio.inbox_manifest import _cache

    base = io.BytesIO()
    Image.new("RGB", (16, 16), color).save(base, "PNG")
    raw = base.getvalue()
    rows = []
    for i in range(1, count + 1):
        name = f"IMG_{i:04d}.jpg"
        path = tmp_path / name
        write_bytes_atomic(path, raw + f"-{i}".encode())
        rows.append({
            "filename": name,
            "extension": ".jpg",
            "media_id": str(i),
            "assetId": str(i),
            "relative_path": name,
            "captured_local": f"2026-05-15T13:{(i // 60) % 60:02d}:{i % 60:02d}",
            "absolute_path": str(path),
            "sha256": file_sha256(path),
            "media_type": "image",
            "nearDuplicateId": f"unique-{i}",
        })
    write_json_atomic(_cache(scan_id + ".json"), {"manifest_version": 1, "items": rows})
    return stable_json_hash(sorted(r["assetId"] for r in rows)), rows


def _wait_job_terminal(port, job_id, headers, *, timeout=10.0):
    import time

    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        status, body = _raw_http(port, "POST", "/api/desk/run/jobs.show", body={"jobId": job_id}, headers=headers)
        assert status == 200, body
        last = body["data"]
        if last["state"] not in ("queued", "running", "stopping"):
            return last
        time.sleep(0.02)
    raise AssertionError(f"job did not finish in time: {last}")


def test_footage_draft_preview_is_free_without_ask_or_receipt(root, tmp_path):
    scan_id = "b" * 64
    batch_id, _ = _write_scan_photos(tmp_path / "media", scan_id, 3)
    with _live_studio(root) as (server, app, port, csrf, web, _):
        asks_dir = root / "asks"
        receipts_dir = root / "desk-receipts"
        before_asks = set(asks_dir.glob("*.json")) if asks_dir.exists() else set()
        before_receipts = set(receipts_dir.glob("*.json")) if receipts_dir.exists() else set()

        status, body = _raw_http(
            port, "POST", "/api/desk/run/footage.draft",
            body={"scanId": scan_id, "batchId": batch_id}, headers=web,
        )
        assert status == 200, body
        assert len(body["data"]["names"]) == 3
        after_asks = set(asks_dir.glob("*.json")) if asks_dir.exists() else set()
        after_receipts = set(receipts_dir.glob("*.json")) if receipts_dir.exists() else set()
        assert after_asks == before_asks
        assert after_receipts == before_receipts


def test_footage_draft_look_quotes_runs_in_background_and_tracks_progress(root, tmp_path):
    from types import SimpleNamespace

    scan_id = "c" * 64
    batch_id, _ = _write_scan_photos(tmp_path / "media", scan_id, 5)
    calls = []
    release = Event()
    entered = Event()

    def analyze(inputs, execution_id):
        calls.append((execution_id, [i["assetId"] for i in inputs]))
        entered.set()
        assert release.wait(5)
        return {
            i["assetId"]: dict(
                picture=f"画面{i['assetId']}", facts="", story="", fit="", tags=[],
                tier="可能有用", tierReason="正常", confidence="high", scene="01 测试",
                segments=[],
            )
            for i in inputs
        }

    with _live_studio(root) as (server, app, port, csrf, web, _):
        app.footage_vision = SimpleNamespace(analyze=analyze, price=lambda n: round(n * 0.02, 2), via="Codex")
        req = {"scanId": scan_id, "batchId": batch_id, "look": True}

        status, pending = _raw_http(port, "POST", "/api/desk/run/footage.draft", body=req, headers=web)
        assert status == 428, pending
        ask = pending["ask"]
        assert ask["op"] == "footage.draft"
        assert ask["frames"] == 5 and ask["calls"] == 1 and ask["cap"] == pytest.approx(0.10)
        assert ask["via"] == "Codex" and isinstance(ask["expiresAt"], (int, float))
        assert calls == []

        status, decided = _raw_http(
            port, "POST", "/api/desk/run/asks.decide",
            body={"askId": pending["askId"], "decision": "approve"}, headers=web,
        )
        assert status == 200, decided
        job_id = decided["data"]["receipt"]["jobId"]
        assert entered.wait(5)

        status, mid = _raw_http(port, "POST", "/api/desk/run/jobs.show", body={"jobId": job_id}, headers=web)
        assert status == 200, mid
        assert mid["data"]["progress"]["done"] == 0
        assert mid["data"]["progress"]["total"] == 5

        release.set()
        final = _wait_job_terminal(port, job_id, web)
        assert final["state"] == "done"
        assert final["progress"]["done"] == 5 and final["progress"]["total"] == 5
        assert len(calls) == ask["calls"]

        # Only one ask file created for the entire flow.
        assert len(list((root / "asks").glob("*.json"))) == 1


def test_footage_draft_stop_midway_keeps_completed_and_requotes_remaining(root, tmp_path):
    from types import SimpleNamespace

    scan_id = "d" * 64
    batch_id, _ = _write_scan_photos(tmp_path / "media", scan_id, 70)
    calls = []
    first_done = Event()
    second_gate = Event()
    stop_requested = Event()

    def analyze(inputs, execution_id):
        ids = [i["assetId"] for i in inputs]
        calls.append(ids)
        if len(calls) == 1:
            first_done.set()
        return {
            i["assetId"]: dict(
                picture=f"已看{i['assetId']}", facts="", story="", fit="", tags=[],
                tier="可能有用", tierReason="正常", confidence="high", scene="01 测试",
                segments=[],
            )
            for i in inputs
        }

    def slow_first_then_gate(inputs, execution_id):
        result = analyze(inputs, execution_id)
        if len(calls) == 1:
            assert second_gate.wait(5)
        return result

    with _live_studio(root) as (server, app, port, csrf, web, _):
        app.footage_vision = SimpleNamespace(
            analyze=slow_first_then_gate, price=lambda n: round(n * 0.01, 2), via="Codex",
        )
        req = {"scanId": scan_id, "batchId": batch_id, "look": True}
        status, pending = _raw_http(port, "POST", "/api/desk/run/footage.draft", body=req, headers=web)
        assert status == 428, pending
        assert pending["ask"]["frames"] == 70 and pending["ask"]["calls"] == 2

        status, decided = _raw_http(
            port, "POST", "/api/desk/run/asks.decide",
            body={"askId": pending["askId"], "decision": "approve"}, headers=web,
        )
        assert status == 200, decided
        job_id = decided["data"]["receipt"]["jobId"]
        assert first_done.wait(5)
        status, stopped = _raw_http(port, "POST", "/api/desk/run/jobs.stop", body={"jobId": job_id}, headers=web)
        assert status == 200, stopped
        stop_requested.set()
        second_gate.set()
        final = _wait_job_terminal(port, job_id, web)
        assert final["state"] == "stopped"
        assert final["progress"]["done"] == 64 and final["progress"]["total"] == 70
        assert len(calls) == 1
        first_seen = set(calls[0])

        # Re-requesting look:true quotes ONLY the remaining 6 frames.
        status, next_ask = _raw_http(port, "POST", "/api/desk/run/footage.draft", body=req, headers=web)
        assert status == 428, next_ask
        assert next_ask["ask"]["frames"] == 6 and next_ask["ask"]["calls"] == 1

        status, next_decided = _raw_http(
            port, "POST", "/api/desk/run/asks.decide",
            body={"askId": next_ask["askId"], "decision": "approve"}, headers=web,
        )
        assert status == 200, next_decided
        next_final = _wait_job_terminal(port, next_decided["data"]["receipt"]["jobId"], web)
        assert next_final["state"] == "done"
        assert next_final["progress"]["done"] == 6 and next_final["progress"]["total"] == 6
        assert len(calls) == 2
        assert not (first_seen & set(calls[1]))
        assert len(calls[1]) == 6


def test_footage_draft_vision_unavailable_returns_503_not_quote_error(root, tmp_path):
    scan_id = "e" * 64
    batch_id, _ = _write_scan_photos(tmp_path / "media", scan_id, 2)
    with _live_studio(root) as (server, app, port, csrf, web, _):
        app.footage_vision = None
        status, body = _raw_http(
            port, "POST", "/api/desk/run/footage.draft",
            body={"scanId": scan_id, "batchId": batch_id, "look": True}, headers=web,
        )
        assert status == 503, body
        assert body["error"]["code"] == "vision_unavailable"
        assert "还没配好看图用的模型" in body["error"]["message"]


def test_agent_footage_draft_look_waits_for_browser_approval(root, tmp_path):
    from types import SimpleNamespace

    scan_id = "f" * 64
    batch_id, _ = _write_scan_photos(tmp_path / "media", scan_id, 2)
    calls = []

    def analyze(inputs, execution_id):
        calls.append([i["assetId"] for i in inputs])
        return {
            i["assetId"]: dict(
                picture="山", facts="", story="", fit="", tags=[],
                tier="可能有用", tierReason="正常", confidence="high", scene="01 测试",
                segments=[],
            )
            for i in inputs
        }

    with _live_studio(root) as (server, app, port, csrf, web, _):
        app.footage_vision = SimpleNamespace(analyze=analyze, price=lambda n: n * 0.01, via="Codex")
        token = server.desk_sessions.agent_token("mediapilot-desk")
        agent_headers = {
            "X-Content-OS-CSRF": csrf,
            "X-Desk-Agent": "mediapilot-desk",
            "Authorization": f"Bearer {token}",
        }
        status, pending = _raw_http(
            port, "POST", "/api/desk/run/footage.draft",
            body={"scanId": scan_id, "batchId": batch_id, "look": True},
            headers=agent_headers,
        )
        assert status == 428, pending
        assert pending["ask"]["frames"] == 2 and pending["ask"]["via"] == "Codex"
        assert calls == []
        asks = _raw_http(port, "POST", "/api/desk/run/asks.list", body={}, headers=agent_headers)[1]["data"]["items"]
        assert any(a["askId"] == pending["askId"] and a["state"] == "pending" for a in asks)
        assert calls == []


def test_footage_draft_legacy_two_step_quote_still_works(root, tmp_path):
    from types import SimpleNamespace

    scan_id = "1" * 64
    batch_id, _ = _write_scan_photos(tmp_path / "media", scan_id, 2)
    calls = []

    def analyze(inputs, execution_id):
        calls.append([i["assetId"] for i in inputs])
        return {
            i["assetId"]: dict(
                picture="湖", facts="", story="", fit="", tags=[],
                tier="可能有用", tierReason="正常", confidence="high", scene="01 测试",
                segments=[],
            )
            for i in inputs
        }

    with _live_studio(root) as (server, app, port, csrf, web, local):
        app.footage_vision = SimpleNamespace(analyze=analyze, price=lambda n: n * 0.01, via="Codex")
        status, offered = _raw_http(
            port, "POST", "/api/desk/run/footage.draft",
            body={"scanId": scan_id, "batchId": batch_id, "quote": {"action": "request"}},
            headers=web,
        )
        assert status == 200, offered
        offer = offered["data"]["quote"]
        assert offer["frames"] == 2 and offer["calls"] == 1 and not calls

        # Non-browser approve must still be denied.
        status, denied_resp = _raw_http(
            port, "POST", "/api/desk/run/footage.draft",
            body={"scanId": scan_id, "batchId": batch_id, "quote": {"action": "approve", "askId": offer["askId"]}},
            headers=local,
        )
        assert status == 403, denied_resp
        assert not calls

        status, done = _raw_http(
            port, "POST", "/api/desk/run/footage.draft",
            body={"scanId": scan_id, "batchId": batch_id, "quote": {"action": "approve", "askId": offer["askId"]}},
            headers=web,
        )
        assert status == 200, done
        assert len(calls) == 1 and not done["data"]["uncertain"]


def test_free_approval_registered_op_browser_direct_agent_428(root):
    with _live_studio(root) as (server, app, port, csrf, web, _):
        spec = dict(
            op="test.free_approval", authorization="approval", cost=False, stoppable=False, resumable=False,
            parameters={"type": "object", "additionalProperties": False, "properties": {}},
            responses={"200": {"type": "object", "required": ["ok", "data"]}},
        )
        ran = []
        assert app.registry.register("test", spec, lambda *_: (ran.append(1) or (200, {"ok": True, "data": {"ok": True}})))[0] == 200
        status, web_resp = _raw_http(port, "POST", "/api/desk/run/test.free_approval", body={}, headers=web)
        assert status == 200, web_resp
        assert ran == [1]

        token = server.desk_sessions.agent_token("mediapilot-desk")
        agent_headers = {
            "X-Content-OS-CSRF": csrf,
            "X-Desk-Agent": "mediapilot-desk",
            "Authorization": f"Bearer {token}",
        }
        status, agent_resp = _raw_http(port, "POST", "/api/desk/run/test.free_approval", body={}, headers=agent_headers)
        assert status == 428, agent_resp
        assert ran == [1]


def test_readonly_ops_skip_desk_receipts_and_static_cost_keeps_503(root):
    import json
    from scripts.atomic_write import write_text_atomic
    from scripts.intake import told_sentence
    from scripts.media import stable_json_hash
    from scripts.media_ops.scan_media_manifest import staging_root

    scan_id = "9" * 64
    sroot = staging_root()
    sroot.mkdir(parents=True, exist_ok=True)
    scan_doc = {"scanId": scan_id, "sourceKind": "local", "items": []}
    plan_id = stable_json_hash([scan_id, None, []])
    write_text_atomic(sroot / f"{scan_id}.json", json.dumps(scan_doc, ensure_ascii=False))
    write_text_atomic(sroot / f"names-{plan_id}.json", json.dumps({
        "planId": plan_id, "scanId": scan_id, "batchId": None, "members": [],
        "names": [], "manual": {}, "analysis": {}, "uncertain": [], "revision": 0, "changedBy": "metadata",
    }, ensure_ascii=False))
    told_sentence.save_target(
        "rd-ask",
        {"scope": "ask", "targetRef": "rd-ask", "revision": 1, "fields": {"place": {"name": "地点", "kind": "place", "value": ""}}},
        state_dir=root / "told_sentence",
    )

    with _live_studio(root) as (server, app, port, csrf, web, _):
        missing_spec = dict(
            op="test.unquoted_paid", authorization="agent", cost=True, stoppable=False, resumable=False,
            parameters={"type": "object", "additionalProperties": False, "properties": {}},
            responses={"200": {"type": "object", "required": ["ok", "data"]}},
        )
        assert app.registry.register("test", missing_spec, lambda *_: (200, {"ok": True, "data": {}}))[0] == 200

        receipts_dir = root / "desk-receipts"
        before = set(receipts_dir.glob("*.json")) if receipts_dir.exists() else set()
        for op_name, body in (
            ("footage.desk", {"scanId": scan_id, "planId": plan_id, "key": "rd-1"}),
            ("footage.clean.list", {"key": "rd-2"}),
            ("footage.tell", {"scope": "ask", "targetRef": "rd-ask", "text": "地点是山路", "key": "rd-3"}),
        ):
            status, resp = _raw_http(port, "POST", f"/api/desk/run/{op_name}", body=body, headers=web)
            assert status == 200, resp
        after = set(receipts_dir.glob("*.json")) if receipts_dir.exists() else set()
        assert after == before

        # footage.tell with allowModel=True and leftover requiring model returns 428 quote before running.
        fake_model = lambda prompt: "{}"
        fake_model.via = "假文字模型"
        fake_model.cap = 0.05
        app.footage_text_model = fake_model
        status, resp = _raw_http(
            port, "POST", "/api/desk/run/footage.tell",
            body={"scope": "ask", "targetRef": "rd-ask", "text": "这里当时有点冷而且风很大", "key": "rd-4", "allowModel": True},
            headers=web,
        )
        assert status == 428 and resp["error"]["code"] == "approval_required", (status, resp)

        # Non-read-only free op with key DOES write a receipt.
        status, resp = _raw_http(
            port, "POST", "/api/desk/run/footage.desk.answer",
            body={"scanId": scan_id, "planId": plan_id, "action": "complete", "key": "rd-5"},
            headers=web,
        )
        assert status == 200, resp
        assert len(set(receipts_dir.glob("*.json")) - before) == 1

        # cost=True with neither static calls/cap nor dynamic quote function MUST still return 503.
        status, resp = _raw_http(port, "POST", "/api/desk/run/test.unquoted_paid", body={}, headers=web)
        assert status == 503 and resp["error"]["code"] == "quote_unavailable"


def test_dynamic_quote_change_and_null_cap_are_enforced(root):
    with _live_studio(root) as (server, app, port, csrf, web, _):
        state = {"via": "Codex", "cap": None, "calls": 2, "frames": 4}

        def handler(ctx, op, value):
            return 200, {"ok": True, "data": {"done": True}}

        handler.quote = lambda app, value: dict(state)
        spec = dict(
            op="test.dynamic_paid", authorization="agent", cost=True, stoppable=False, resumable=False,
            parameters={"type": "object", "additionalProperties": False, "properties": {}},
            responses={"200": {"type": "object", "required": ["ok", "data"]}},
        )
        assert app.registry.register("test", spec, handler)[0] == 200

        status, pending = _raw_http(port, "POST", "/api/desk/run/test.dynamic_paid", body={}, headers=web)
        assert status == 428, pending
        assert pending["ask"]["cap"] is None and pending["ask"]["calls"] == 2
        assert pending["ask"]["frames"] == 4 and pending["ask"]["via"] == "Codex"

        # Switching model source between quote and approval invalidates the approval.
        state["via"] = "Claude"
        status, changed = _raw_http(
            port, "POST", "/api/desk/run/asks.decide",
            body={"askId": pending["askId"], "decision": "approve"}, headers=web,
        )
        assert status == 409 and changed["error"]["code"] == "ask_changed"


def test_footage_draft_look_charge_unknown_requires_resume_and_ack(root, tmp_path):
    from types import SimpleNamespace

    scan_id = "2" * 64
    batch_id, _ = _write_scan_photos(tmp_path / "media", scan_id, 70)
    attempts = []
    fail_second = [True]

    def analyze(inputs, execution_id):
        ids = [i["assetId"] for i in inputs]
        attempts.append(ids)
        if fail_second[0] and len(attempts) == 2:
            raise RuntimeError("drop on chunk 2")
        return {
            i["assetId"]: dict(
                picture=f"续看{i['assetId']}", facts="", story="", fit="", tags=[],
                tier="可能有用", tierReason="正常", confidence="high", scene="01 测试",
                segments=[],
            )
            for i in inputs
        }

    with _live_studio(root) as (server, app, port, csrf, web, _):
        app.footage_vision = SimpleNamespace(analyze=analyze, price=lambda n: round(n * 0.01, 2), via="Codex")
        req = {"scanId": scan_id, "batchId": batch_id, "look": True}
        status, pending = _raw_http(port, "POST", "/api/desk/run/footage.draft", body=req, headers=web)
        assert status == 428, pending
        status, decided = _raw_http(
            port, "POST", "/api/desk/run/asks.decide",
            body={"askId": pending["askId"], "decision": "approve"}, headers=web,
        )
        assert status == 200, decided
        job = _wait_job_terminal(port, decided["data"]["receipt"]["jobId"], web)
        assert job["state"] == "failed" and job["charged"] is None
        assert len(attempts) == 2
        progress_path = root / "asks" / f"{pending['askId']}.progress.json"
        assert progress_path.exists()

        # Plain look:true or resume without ackDoubleCharge stay blocked at 409 charge_unknown.
        fail_second[0] = False
        for blocked in (req, {**req, "resume": True}, {**req, "resume": True, "ackDoubleCharge": False}):
            st, bd = _raw_http(port, "POST", "/api/desk/run/footage.draft", body=blocked, headers=web)
            assert st == 409 and bd["error"]["code"] == "charge_unknown", bd
            assert bd["error"]["reviewRecovery"]["completedCalls"] == 1
        assert len(attempts) == 2

        # With resume:true and ackDoubleCharge:true, resumes remaining chunk on the SAME askId.
        status, resumed = _raw_http(
            port, "POST", "/api/desk/run/footage.draft",
            body={**req, "resume": True, "ackDoubleCharge": True}, headers=web,
        )
        assert status == 200, resumed
        final = _wait_job_terminal(port, resumed["data"]["jobId"], web)
        assert final["state"] == "done" and final["progress"]["done"] == 70
        assert not progress_path.exists()
        assert len(attempts) == 3
        assert len(set(attempts[0]) & set(attempts[2])) == 0
        assert len(list((root / "asks").glob("*.json"))) == 1





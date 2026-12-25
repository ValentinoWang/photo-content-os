"""L29 quote-scope tests: unrelated changes keep approvals; related changes invalidate with 409.

All 8 core tests drive the real approval flow (request -> 428 pending -> decide -> execute)
using synthetic media and fake models that record call counts.
"""
from __future__ import annotations

import copy
import json
import sys
import threading
import time
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
for _p in (str(ROOT), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from direct_video import recipe_library
from direct_video.generate import DirectVideoError
from intake.project_usage import MATERIAL_USAGE_RELPATH
from media import file_sha256
from scripts.atomic_write import write_json_atomic
from studio.desk import jobs
from studio.desk.cli import _request
from studio.desk.sessions import issue_session
from studio.server import serve
from test_direct_music_choice import _PromoComposeMedia, _make_track, _start_api
from test_r276_direct_video import FakeModel
from test_shots_desk_api import (
    _install_fake_vision_site,
    _make_video,
    _read_model_calls,
    _wait_until,
    _write_asset_index_and_usage,
    studio_server,
)
from tests._studio_page import approve_ask


def _wait_desk_job(desk_run, desk_job_id: str, timeout: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout
    last: dict = {}
    while time.monotonic() < deadline:
        code, _, body = desk_run("jobs.show", {"jobId": desk_job_id})
        if code == 200:
            last = body["data"]
            if last.get("state") in {"done", "failed", "stopped", "interrupted"}:
                return last
        time.sleep(0.05)
    raise AssertionError(f"desk job {desk_job_id} did not finish within {timeout}s: {last}")


def _prepare_shots_project(tmp_path: Path, monkeypatch):
    media_root = tmp_path / "media"
    ws = media_root / "proj-shots"
    state_dir = tmp_path / "state"
    ws.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    monkeypatch.setenv("MUSIC_LIBRARY_ROOT", str(tmp_path / "music"))
    _make_video(ws / "travel/clip1.mp4", source_filter="testsrc2=size=640x360:rate=25:duration=3")
    _make_video(ws / "travel/clip2.mp4", source_filter="smptebars=size=640x360:rate=25:duration=3")
    log_path = tmp_path / "model-calls.jsonl"
    shim = _install_fake_vision_site(tmp_path, log_path)
    spawn_env = {
        "PYTHONPATH": str(shim) + os.pathsep + os.environ.get("PYTHONPATH", ""),
        "FAKE_SCRIPTS_DIR": str(SCRIPTS_DIR),
        "FAKE_MODEL_LOG": str(log_path),
    }
    return media_root, ws, state_dir, log_path, spawn_env


def _cut_and_wait(app, post, ws: Path, *, clips: list[tuple[str, str]]):
    project = app.store.create_project(title="挑镜头原名", local_workspace=str(ws))
    pid = project["id"]
    _write_asset_index_and_usage(app, ws, clips)
    st, body = post("shots.draft", web=True, projectId=pid, key="local-cut")
    assert st == 202, body

    def ready():
        s, res = post("shots.show", projectId=pid)
        assert s == 200, res
        data = res["data"]
        if data["stage"] == "ready_to_look":
            return data
        prog = (data.get("review") or {}).get("progress") or {}
        if prog.get("status") == "failed":
            raise AssertionError(f"local cut failed: {prog}")
        return None

    return pid, _wait_until(ready, timeout=90)


def _create_talk_job(api: dict, model: FakeModel) -> dict:
    gen = api["app"].direct_video.generator
    pid = api["pid"]
    job = gen.create(
        pid,
        {"script": "第一句。\n第二句。\n第三句。", "style": "简洁明快"},
        background=False,
    )
    gen.generate(pid, job["jobId"])
    gen._compose(pid, job["jobId"])
    model.calls.clear()
    return gen.read(pid, job["jobId"])


def _create_promo_job(api: dict, track_a: dict, model: FakeModel) -> dict:
    rid = recipe_library.load_index()[0]["id"]
    gen = api["app"].direct_video.generator
    pid = api["pid"]
    job = gen.create(
        pid,
        {
            "kind": "promo",
            "style": "浅底图解",
            "promo": {
                "brief": "介绍产品",
                "trackId": track_a["id"],
                "startBar": 1,
                "fadeOutSeconds": 1,
                "shots": [
                    {"visual": "第一镜", "text": "一", "recipeId": rid, "bars": 2},
                    {"visual": "第二镜", "text": "二", "recipeId": rid, "bars": 2},
                ],
            },
        },
        background=False,
    )
    gen.generate(pid, job["jobId"])
    gen._compose(pid, job["jobId"])
    model.calls.clear()
    return gen.read(pid, job["jobId"])


import os


# ── 1. shots.draft (look) ─────────────────────────────────────────────────────


def test_shots_look_unrelated_change_keeps_approval_and_replays_once(tmp_path, monkeypatch):
    _, ws, state_dir, log_path, spawn_env = _prepare_shots_project(tmp_path, monkeypatch)
    with studio_server(state_dir, spawn_env=spawn_env) as (app, post, _):
        pid, _ = _cut_and_wait(
            app, post, ws,
            clips=[("asset-1", "travel/clip1.mp4"), ("asset-2", "travel/clip2.mp4")],
        )
        assert _read_model_calls(log_path) == []

        st, ask_body = post("shots.draft", web=True, projectId=pid, look=True, key="look-scope-ok")
        assert st == 428, ask_body
        expected_calls = ask_body["ask"]["calls"]
        expected_frames = ask_body["ask"]["frames"]

        # Unrelated: rename project (bumps project.revision), add an unused clip to usage (bumps usage.revision).
        app.store.update_project(pid, {"title": "挑镜头改名后"})
        unused_rel = "travel/unused.mp4"
        _make_video(ws / unused_rel, source_filter="color=c=blue:size=640x360:rate=25:duration=2")
        usage_path = ws / MATERIAL_USAGE_RELPATH
        usage = json.loads(usage_path.read_text(encoding="utf-8"))
        usage["revision"] = int(usage["revision"]) + 1
        usage["items"].append({
            "assetId": "asset-unused",
            "relPath": unused_rel,
            "sha256": file_sha256(ws / unused_rel),
            "size": (ws / unused_rel).stat().st_size,
            "ranges": [],
            "receiptIds": [],
        })
        write_json_atomic(usage_path, usage, fsync=True)

        st, dec = post("asks.decide", web=True, askId=ask_body["askId"], decision="approve")
        assert st == 200, dec
        desk_job_id = dec["data"]["receipt"]["jobId"]

        def done():
            s, jb = post("jobs.show", jobId=desk_job_id)
            assert s == 200, jb
            if jb["data"]["state"] == "done":
                return jb["data"]
            assert jb["data"]["state"] != "failed", jb["data"]
            return None

        _wait_until(done, timeout=90)
        calls = _read_model_calls(log_path)
        assert len(calls) == expected_calls
        assert sum(c["images"] for c in calls) == expected_frames

        # Same key replay returns the completed receipt and never calls the model again.
        st_r, replay = post("shots.draft", web=True, projectId=pid, look=True, key="look-scope-ok")
        assert st_r == 200, replay
        assert replay["data"]["receipt"]["jobId"] == desk_job_id
        assert len(_read_model_calls(log_path)) == expected_calls


def test_shots_look_pending_sheet_change_invalidates_approval(tmp_path, monkeypatch):
    _, ws, state_dir, log_path, spawn_env = _prepare_shots_project(tmp_path, monkeypatch)
    with studio_server(state_dir, spawn_env=spawn_env) as (app, post, _):
        pid, _ = _cut_and_wait(
            app, post, ws,
            clips=[("asset-1", "travel/clip1.mp4"), ("asset-2", "travel/clip2.mp4")],
        )
        st, ask_body = post("shots.draft", web=True, projectId=pid, look=True, key="look-scope-bad")
        assert st == 428, ask_body

        shots_path = ws / "ai-analysis/shots/shots.json"
        doc = json.loads(shots_path.read_text(encoding="utf-8"))
        by_id = {s["id"]: s for s in doc["shots"]}
        pending_sheet = next(
            sh for sh in doc["sheets"]
            if any(not (by_id.get(sid) or {}).get("model_decision") for sid in sh["ids"])
        )
        sheet_file = ws / pending_sheet["path"]
        sheet_file.write_bytes(sheet_file.read_bytes() + b"-changed-image")

        st, dec = post("asks.decide", web=True, askId=ask_body["askId"], decision="approve")
        assert st == 409, dec
        assert _read_model_calls(log_path) == []


# ── 2. direct.draft (single shot rewrite) ─────────────────────────────────────


def test_direct_shot_rewrite_unrelated_change_keeps_approval_and_replays_once(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(tmp_path / "media"))
    model = FakeModel()
    api = _start_api(tmp_path / "state", model=model, media=_PromoComposeMedia())
    try:
        pid = api["pid"]
        gen = api["app"].direct_video.generator
        job = _create_talk_job(api, model)
        jid = job["jobId"]

        st, _, ask_body = api["desk_run"](
            "direct.draft",
            {"projectId": pid, "shot": "01", "instruction": "换个更清晰的配色"},
            key="rw-scope-ok",
        )
        assert st == 428, ask_body
        assert ask_body["ask"]["calls"] == 1
        assert len(model.calls) == 0

        # Unrelated: rename project, modify shot 03 completely, modify shot 02 visual/code/posterRevision
        # (leaving shot 02's dialogue alone since shot 02 is nextDialogue for shot 01), and recompose.
        api["app"].store.update_project(pid, {"title": "直出改名后"})
        root = gen.path(pid, jid)
        (root / "shots/03.html").write_text((root / "shots/03.html").read_text(encoding="utf-8") + "\n<!-- 03 -->", encoding="utf-8")
        (root / "shots/02.html").write_text((root / "shots/02.html").read_text(encoding="utf-8") + "\n<!-- 02 -->", encoding="utf-8")
        cur = gen.read(pid, jid)
        cur["shots"][2]["dialogue"] = "第三镜改过的话"
        cur["shots"][2]["visual"] = "第三镜新画面"
        cur["shots"][2]["posterRevision"] += 1
        cur["shots"][1]["visual"] = "第二镜新画面"
        cur["shots"][1]["posterRevision"] += 1
        gen.save(root, cur, touch_updated_at=True)
        time.sleep(0.02)
        gen._compose(pid, jid)

        d_status, d_body = approve_ask(api["server"], ask_body["askId"], api["csrf"], app=api["app"])
        assert d_status == 200, d_body
        desk_job_id = d_body["data"]["receipt"]["jobId"]
        finished = _wait_desk_job(api["desk_run"], desk_job_id)
        assert finished["state"] == "done", finished
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and (pid, jid) in gen.active:
            time.sleep(0.02)
        assert len(model.calls) == 1

        # Same key replay does not execute a second time.
        st_r, _, replay = api["desk_run"](
            "direct.draft",
            {"projectId": pid, "shot": "01", "instruction": "换个更清晰的配色"},
            key="rw-scope-ok",
        )
        assert st_r == 200, replay
        assert replay["data"]["receipt"]["jobId"] == desk_job_id
        assert len(model.calls) == 1
    finally:
        api["close"]()


def test_direct_shot_rewrite_dialogue_change_invalidates_approval(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(tmp_path / "media"))
    model = FakeModel()
    api = _start_api(tmp_path / "state", model=model, media=_PromoComposeMedia())
    try:
        pid = api["pid"]
        gen = api["app"].direct_video.generator
        job = _create_talk_job(api, model)
        jid = job["jobId"]

        st, _, ask_body = api["desk_run"](
            "direct.draft",
            {"projectId": pid, "shot": "01", "instruction": "把标题放大"},
            key="rw-scope-bad",
        )
        assert st == 428, ask_body

        root = gen.path(pid, jid)
        cur = gen.read(pid, jid)
        cur["shots"][0]["dialogue"] = "被改过的第一镜旁白。"
        gen.save(root, cur, touch_updated_at=True)

        d_status, d_body = approve_ask(api["server"], ask_body["askId"], api["csrf"], app=api["app"])
        assert d_status == 409, d_body
        assert len(model.calls) == 0
    finally:
        api["close"]()


# ── 3. direct.music (change track) ────────────────────────────────────────────


def test_direct_music_unrelated_change_keeps_approval_and_replays_once(tmp_path, monkeypatch):
    media_root = tmp_path / "media"
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    track_a = _make_track(media_root, title="慢歌", freq=440.0, bpm=120, bars=12)
    track_b = _make_track(media_root, title="快歌", freq=880.0, bpm=150, bars=12)
    model = FakeModel()
    api = _start_api(tmp_path / "state", model=model, media=_PromoComposeMedia())
    try:
        pid = api["pid"]
        gen = api["app"].direct_video.generator
        job = _create_promo_job(api, track_a, model)
        jid = job["jobId"]
        old_ts = job["updatedAt"]

        st, _, ask_body = api["desk_run"](
            "direct.music",
            {
                "projectId": pid,
                "jobId": jid,
                "trackId": track_b["id"],
                "startBar": 1,
                "expectedUpdatedAt": old_ts,
            },
            key="music-scope-ok",
        )
        assert st == 428, ask_body
        expected_calls = ask_body["ask"]["calls"]
        assert expected_calls == 2
        assert len(model.calls) == 0

        # Unrelated: rename project and recompose output (bumps updatedAt and output.revision).
        api["app"].store.update_project(pid, {"title": "换歌改名后"})
        time.sleep(0.02)
        gen._compose(pid, jid)
        assert gen.read(pid, jid)["updatedAt"] != old_ts

        d_status, d_body = approve_ask(api["server"], ask_body["askId"], api["csrf"], app=api["app"])
        assert d_status == 200, d_body
        desk_job_id = d_body["data"]["receipt"]["jobId"]
        finished = _wait_desk_job(api["desk_run"], desk_job_id)
        assert finished["state"] == "done", finished
        assert len(model.calls) == expected_calls

        # Same key replay returns completed receipt and does not re-run.
        st_r, _, replay = api["desk_run"](
            "direct.music",
            {
                "projectId": pid,
                "jobId": jid,
                "trackId": track_b["id"],
                "startBar": 1,
                "expectedUpdatedAt": old_ts,
            },
            key="music-scope-ok",
        )
        assert st_r == 200, replay
        assert replay["data"]["receipt"]["jobId"] == desk_job_id
        assert len(model.calls) == expected_calls
    finally:
        api["close"]()


def test_direct_music_rewrite_shot_code_change_invalidates_approval(tmp_path, monkeypatch):
    media_root = tmp_path / "media"
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    track_a = _make_track(media_root, title="慢歌", freq=440.0, bpm=120, bars=12)
    track_b = _make_track(media_root, title="快歌", freq=880.0, bpm=150, bars=12)
    model = FakeModel()
    api = _start_api(tmp_path / "state", model=model, media=_PromoComposeMedia())
    try:
        pid = api["pid"]
        gen = api["app"].direct_video.generator
        job = _create_promo_job(api, track_a, model)
        jid = job["jobId"]

        st, _, ask_body = api["desk_run"](
            "direct.music",
            {
                "projectId": pid,
                "jobId": jid,
                "trackId": track_b["id"],
                "startBar": 1,
                "expectedUpdatedAt": job["updatedAt"],
            },
            key="music-scope-bad",
        )
        assert st == 428, ask_body

        shot_file = gen.path(pid, jid) / "shots" / "01.html"
        shot_file.write_text(shot_file.read_text(encoding="utf-8") + "\n<!-- modified -->", encoding="utf-8")

        d_status, d_body = approve_ask(api["server"], ask_body["askId"], api["csrf"], app=api["app"])
        assert d_status == 409, d_body
        assert len(model.calls) == 0
    finally:
        api["close"]()


def test_direct_music_concurrent_rewrite_shot_edit_rejected(tmp_path, monkeypatch):
    """Pre-commit optimistic check still rejects when another writer modifies a rewritten shot."""
    media_root = tmp_path / "media"
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    track_a = _make_track(media_root, title="慢歌", freq=440.0, bpm=120, bars=12)
    track_b = _make_track(media_root, title="快歌", freq=880.0, bpm=150, bars=12)
    model = FakeModel()
    api = _start_api(tmp_path / "state", model=model, media=_PromoComposeMedia())
    try:
        pid = api["pid"]
        gen = api["app"].direct_video.generator
        job = _create_promo_job(api, track_a, model)
        jid = job["jobId"]
        root = gen.path(pid, jid)
        shot_file = root / "shots" / "01.html"
        orig_rewrite = gen._rewrite_staged_shot
        mutated_once = False

        def mutating_rewrite(*args, **kwargs):
            nonlocal mutated_once
            out = orig_rewrite(*args, **kwargs)
            if not mutated_once:
                mutated_once = True
                shot_file.write_text(shot_file.read_text(encoding="utf-8") + "\n<!-- concurrent -->", encoding="utf-8")
            return out

        monkeypatch.setattr(gen, "_rewrite_staged_shot", mutating_rewrite)
        with pytest.raises(DirectVideoError) as exc:
            gen.change_track(pid, jid, track_b["id"], 1, job["updatedAt"], allow_rewrite=True)
        assert exc.value.code == "context_changed"
        assert gen.read(pid, jid)["promo"]["trackId"] == track_a["id"]
    finally:
        api["close"]()


# ── 4. jobs.resume ────────────────────────────────────────────────────────────


def _start_resume_server(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(tmp_path / "media"))
    monkeypatch.setenv("MUSIC_LIBRARY_ROOT", str(tmp_path / "music"))
    state_dir = tmp_path / "state"
    server = serve(state_dir=state_dir, port=0)
    thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    thread.start()
    app = next(
        cell.cell_contents
        for cell in server.RequestHandlerClass._write_request.__closure__
        if hasattr(cell.cell_contents, "store")
    )
    port = server.server_port
    session = server.desk_sessions
    cookie = session.exchange(session.link.split("#")[1]).split(";")[0]
    csrf = _request(port, "/api/bootstrap")[1]["csrfToken"]

    def post(op: str, *, web: bool = False, **value):
        auth = {"Cookie": cookie, "Origin": session.origin} if web else {}
        return _request(
            port,
            "/api/desk/run/" + op,
            body=value,
            headers={"X-Content-OS-CSRF": csrf, **auth},
        )

    def close():
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()

    return state_dir, app, post, close


def test_jobs_resume_unrelated_change_keeps_approval_and_replays_once(tmp_path, monkeypatch):
    resume_calls: list[str] = []
    state_dir, app, post, close = _start_resume_server(tmp_path, monkeypatch)
    monkeypatch.setitem(
        jobs._resumers,
        "footage",
        lambda ctx, record: (resume_calls.append(record["jobId"]) or {"jobId": record["jobId"], "state": "done"}),
    )
    try:
        proj = app.store.create_project(title="续跑原名")
        stopped = jobs.start_job(
            state_dir, "footage", 1, "stopped-key",
            owner="p1",
            stepReceipt={"step": "sheet-1", "state": "stopped", "charged": False, "resumable": True},
        )
        job_id = stopped["jobId"]

        st, ask_body = post("jobs.resume", jobId=job_id, key="resume-scope-ok")
        assert st == 428, ask_body

        # Unrelated: rename project, wait a bit, run and finish another job.
        app.store.update_project(proj["id"], {"title": "续跑改名后"})
        time.sleep(0.05)
        other = jobs.start_job(
            state_dir, "footage", 1, "other-key",
            stepReceipt={"step": "all", "state": "running", "charged": False},
        )
        jobs.start_job(
            state_dir, "footage", 1, "other-key",
            jobId=other["jobId"],
            stepReceipt={"step": "all", "state": "done", "charged": False},
        )

        st, dec = post("asks.decide", web=True, askId=ask_body["askId"], decision="approve")
        assert st == 200, dec
        desk_job_id = dec["data"]["receipt"]["jobId"]
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            sj, jb = post("jobs.show", jobId=desk_job_id)
            if sj == 200 and jb["data"]["state"] in {"done", "failed"}:
                break
            time.sleep(0.05)
        assert jb["data"]["state"] == "done", jb
        assert resume_calls == [job_id]

        # Same key replay does not execute again.
        st_r, replay = post("jobs.resume", jobId=job_id, key="resume-scope-ok")
        assert st_r == 200, replay
        assert resume_calls == [job_id]

        # charge_unknown must still block.
        unknown = jobs.start_job(
            state_dir, "footage", 1, "unknown-key",
            stepReceipt={"step": "sheet-1", "state": "failed", "charged": None, "resumable": True},
        )
        st_u, body_u = post("jobs.resume", jobId=unknown["jobId"], key="resume-unknown")
        assert st_u == 409, body_u
    finally:
        close()


def test_jobs_resume_job_progressed_invalidates_approval(tmp_path, monkeypatch):
    resume_calls: list[str] = []
    state_dir, _, post, close = _start_resume_server(tmp_path, monkeypatch)
    monkeypatch.setitem(
        jobs._resumers,
        "footage",
        lambda ctx, record: (resume_calls.append(record["jobId"]) or {"jobId": record["jobId"], "state": "done"}),
    )
    try:
        stopped = jobs.start_job(
            state_dir, "footage", 1, "stopped-key-2",
            owner="p1",
            stepReceipt={"step": "sheet-1", "state": "interrupted", "charged": False, "resumable": True},
        )
        job_id = stopped["jobId"]

        st, ask_body = post("jobs.resume", jobId=job_id, key="resume-scope-bad")
        assert st == 428, ask_body

        # Related: the job itself moved forward one step.
        jobs.start_job(
            state_dir, "footage", 1, "stopped-key-2",
            jobId=job_id,
            stepReceipt={"step": "sheet-2", "state": "interrupted", "charged": False, "resumable": True},
        )

        st, dec = post("asks.decide", web=True, askId=ask_body["askId"], decision="approve")
        assert st == 409, dec
        assert resume_calls == []
    finally:
        close()

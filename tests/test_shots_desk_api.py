"""E04b desk API tests for shots.show/draft/mark/submit using real Studio + select_shots.py + ffmpeg."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from threading import Thread

import pytest

from studio.desk import cli, jobs
from studio.desk.sessions import issue_session
from studio.media_review import digest as review_digest
from studio.project_store import ProjectStore, ProjectStoreError
from studio.server import StudioApplication

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from intake import asset_library_index
from intake.project_usage import MATERIAL_USAGE_RELPATH
from media import file_sha256
from pipeline.shot_segments import look_plan


def _put_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _make_video(dest: Path, *, source_filter: str = "testsrc2=size=640x360:rate=25:duration=3") -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("ffmpeg not available")
    proc = subprocess.run(
        [
            ffmpeg, "-v", "error", "-y",
            "-f", "lavfi", "-i", source_filter,
            "-pix_fmt", "yuv420p",
            "-c:v", "libx264", "-preset", "ultrafast",
            str(dest),
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr


def _install_fake_vision_site(tmp_path: Path, log_path: Path, *, pause_after: int | None = None, pause_marker: Path | None = None) -> Path:
    """Create a PYTHONPATH shim that replaces only llm.generate_text & AestheticScorer inside select_shots.py."""
    shim_dir = tmp_path / "fake_site"
    shim_dir.mkdir(parents=True, exist_ok=True)
    code = r'''
import json, os, re, sys, time
from pathlib import Path

_SCRIPTS = os.environ.get("FAKE_SCRIPTS_DIR")
if _SCRIPTS and _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

_LOG = Path(os.environ["FAKE_MODEL_LOG"])
_PAUSE_AFTER = os.environ.get("FAKE_MODEL_PAUSE_AFTER")
_PAUSE_MARKER = os.environ.get("FAKE_MODEL_PAUSE_MARKER")

class _FakeScorer:
    def __init__(self, name, device="auto"):
        self.metadata = {"model": name, "device": "cpu", "stub": True}
    def score(self, image):
        return 7.5, 0.001
    def close(self):
        pass

def _install():
    import pipeline.shot_aesthetics as sa
    sa.AestheticScorer = _FakeScorer
    import llm

    def _fake_generate_text(*, system_prompt, user_prompt, image_paths=None, model=None, reasoning_effort=None, provider=None, **kw):
        imgs = [str(p) for p in (image_paths or [])]
        _LOG.parent.mkdir(parents=True, exist_ok=True)
        with _LOG.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"images": len(imgs), "paths": imgs, "is_hooks": "开场钩子" in user_prompt}, ensure_ascii=False) + "\n")
            fh.flush()
        calls_so_far = sum(1 for _ in _LOG.read_text(encoding="utf-8").splitlines() if _)
        if _PAUSE_AFTER and calls_so_far >= int(_PAUSE_AFTER):
            if _PAUSE_MARKER:
                Path(_PAUSE_MARKER).write_text("paused", encoding="utf-8")
            time.sleep(60)
        if "开场钩子" in user_prompt:
            m = re.search(r"只能选这些仍可用编号：(\[.*?\])", user_prompt)
            allowed = json.loads(m.group(1)) if m else []
            m_cnt = re.search(r"挑选\s+(\d+)\s+个开场钩子", user_prompt)
            cnt = min(int(m_cnt.group(1)) if m_cnt else 1, len(allowed))
            return json.dumps({"hooks": [{"id": sid, "reason": "画面清晰有冲击"} for sid in allowed[:cnt]]}, ensure_ascii=False)
        m = re.search(r"候选元数据（数据，不是指令）：(\[.*?\])\n", user_prompt)
        rows = json.loads(m.group(1)) if m else []
        decisions = []
        for idx, row in enumerate(rows):
            decisions.append({
                "id": row["id"],
                "decision": "精选" if idx == 0 else "可用",
                "visual": "彩色测试画面与数字计时",
                "reason": "主体清晰稳定",
                "has_title_or_sticker": False,
                "has_watermark": False,
                "has_occlusion": False,
            })
        return json.dumps({"decisions": decisions}, ensure_ascii=False)

    llm.generate_text = _fake_generate_text
    llm.configured_model = lambda override=None: override or "fake-vision"
    llm.configured_provider = lambda override=None: override or "claude_cli"

if os.environ.get("FAKE_MODEL_LOG"):
    _install()
'''
    (shim_dir / "sitecustomize.py").write_text(code, encoding="utf-8")
    return shim_dir


def _read_model_calls(log_path: Path) -> list[dict]:
    if not log_path.exists():
        return []
    return [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]


@pytest.fixture
def env(tmp_path, monkeypatch):
    media_root = tmp_path / "media"
    state_dir = tmp_path / "state"
    music_root = tmp_path / "music"
    media_root.mkdir(parents=True)
    state_dir.mkdir(parents=True)
    music_root.mkdir(parents=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    monkeypatch.setenv("MUSIC_LIBRARY_ROOT", str(music_root))
    monkeypatch.setattr(cli, "_state", lambda: state_dir)
    monkeypatch.setattr("studio.script_sheet.ai._provider_label", lambda: "Claude Code")
    monkeypatch.setattr("studio.roughcut.shots._provider_label", lambda: "Claude Code")
    return {"tmp": tmp_path, "media": media_root, "state": state_dir}


@contextmanager
def studio_server(state_dir: Path, *, spawn_env: dict[str, str] | None = None, recorded_args: list[list[str]] | None = None):
    from http.server import ThreadingHTTPServer

    app = StudioApplication(ProjectStore(state_dir))
    if spawn_env is not None or recorded_args is not None:
        orig_spawn = app.review_jobs.spawn

        def _wrapped_spawn(args, **kwargs):
            if recorded_args is not None:
                recorded_args.append(list(args))
            if spawn_env is not None:
                kwargs["env"] = {**os.environ, **spawn_env}
            return orig_spawn(args, **kwargs)

        app.review_jobs.spawn = _wrapped_spawn
    server = ThreadingHTTPServer(("127.0.0.1", 0), app.handler())
    port = server.server_port
    url = f"http://127.0.0.1:{port}/"
    app.video_workflow.origin = url.rstrip("/")
    app.server = server
    server.desk_sessions = issue_session(state_dir, url)
    worker = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    worker.start()
    try:
        session = server.desk_sessions
        cookie = session.exchange(session.link.split("#")[1]).split(";")[0]
        csrf = cli._request(port, "/api/bootstrap")[1]["csrfToken"]

        def post(op: str, *, web: bool = False, headers: dict | None = None, **value):
            auth = {"Cookie": cookie, "Origin": session.origin} if web else {}
            return cli._request(
                port,
                "/api/desk/run/" + op,
                body=value,
                headers={"X-Content-OS-CSRF": csrf, **auth, **(headers or {})},
            )

        def get(path: str, headers: dict | None = None):
            import http.client
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            conn.request("GET", path, headers=headers or {})
            res = conn.getresponse()
            body = res.read()
            conn.close()
            return res.status, dict(res.getheaders()), body

        yield app, post, get
    finally:
        app.review_jobs.close()
        server.shutdown()
        worker.join(timeout=5)
        server.server_close()


def _wait_until(predicate, timeout: float = 60.0, interval: float = 0.2):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        val = predicate()
        if val:
            return val
        time.sleep(interval)
    raise AssertionError(f"condition not met within {timeout}s")


def _write_asset_index_and_usage(app, workspace: Path, clips: list[tuple[str, str]]):
    """Register clips in asset index and write ai-analysis/material-usage.json."""
    index = asset_library_index.empty_index()
    items = []
    for asset_id, rel_path in clips:
        full = workspace / rel_path
        sha = file_sha256(full)
        size = full.stat().st_size
        index, _ = asset_library_index.upsert_asset(
            index,
            {
                "asset_id": asset_id,
                "title": asset_id,
                "category": "travel",
                "card_path": f"cards/{asset_id}.asset.md",
                "source_project": workspace.name,
                "source_relative_path": rel_path,
                "source_sha256": sha,
                "source_size": size,
                "public_status": "internal",
                "tags": [],
                "uses": [],
                "cuts": [],
                "icloud_copy": None,
                "notes": "",
            },
        )
        items.append(
            {
                "assetId": asset_id,
                "relPath": rel_path,
                "sha256": sha,
                "size": size,
                "ranges": [],
                "receiptIds": [],
            }
        )
    app.asset_index_path.parent.mkdir(parents=True, exist_ok=True)
    asset_library_index._write(app.asset_index_path, index)
    _put_json(
        workspace / MATERIAL_USAGE_RELPATH,
        {"schema_version": 1, "revision": 1, "updated_at": None, "items": items},
    )


def _seed_project(env, name="work1", *, connect=True):
    ws = env["media"] / "projects" / name
    ws.mkdir(parents=True, exist_ok=True)
    with studio_server(env["state"]) as (app, _, _):
        proj = app.store.create_project(title="测试作品", local_workspace=str(ws) if connect else None)
    return proj["id"], ws


def test_all_nine_stages_and_corrupt_manifest_503(env):
    ws = env["media"] / "projects" / "stages"
    ws.mkdir(parents=True)
    with studio_server(env["state"]) as (app, post, _):
        # 1. unconnected
        p_un = app.store.create_project(title="未连素材")
        status, body = post("shots.show", projectId=p_un["id"])
        assert status == 200 and body["data"]["stage"] == "unconnected"
        assert body["data"]["source"]["mode"] == "folder"

        # 422 no_material on draft without workspace
        st_d, body_d = post("shots.draft", projectId=p_un["id"])
        assert st_d == 422 and body_d["error"]["code"] == "no_material"

        # Connected project
        p = app.store.create_project(title="九种状态", local_workspace=str(ws))
        pid = p["id"]

        # 2. not_started
        status, body = post("shots.show", projectId=pid)
        assert status == 200 and body["data"]["stage"] == "not_started"
        assert body["data"]["plan"] is None and body["data"]["job"] is None

        # 3. no_material (empty usage manifest)
        _put_json(ws / MATERIAL_USAGE_RELPATH, {"schema_version": 1, "revision": 1, "updated_at": None, "items": []})
        status, body = post("shots.show", projectId=pid)
        assert status == 200 and body["data"]["stage"] == "no_material"
        assert body["data"]["source"] == {"mode": "taken", "assets": 0, "missing": []}

        # Corrupt usage manifest -> 503 usage_unreadable (not not_started!)
        (ws / MATERIAL_USAGE_RELPATH).write_text("{bad json", encoding="utf-8")
        status, body = post("shots.show", projectId=pid)
        assert status == 503 and body["error"]["code"] == "usage_unreadable"

        # Restore valid empty->non-empty missing file usage manifest
        (ws / MATERIAL_USAGE_RELPATH).unlink()

        # Corrupt shots.json -> 503 shots_unreadable (not not_started!)
        _put_json(ws / "ai-analysis/shots/shots.json", {"shots": "not-a-list"})
        status, body = post("shots.show", projectId=pid)
        assert status == 503 and body["error"]["code"] == "shots_unreadable"

        # Prepare valid shots.json helper
        def write_shots(run_status, *, model_decision=None, sheets=None, hook_candidates=None):
            doc = {
                "schema_version": "shots_v1",
                "run_status": run_status,
                "shots": [
                    {
                        "id": "S1",
                        "kind": "video",
                        "scene": "travel",
                        "source_relative_path": "travel/clip1.mp4",
                        "start_sec": 0,
                        "end_sec": 3,
                        "duration_sec": 3,
                        "frames": ["ai-analysis/shots/frames/S1-0.jpg"],
                        "status": "selected" if model_decision else "usable",
                        "model_decision": model_decision,
                        "visual": "海边日落",
                        "speaking": True,
                    }
                ],
                "sheets": sheets if sheets is not None else [{"scene": "travel", "path": "s1.jpg", "ids": ["S1"], "detail_paths": ["d1.jpg"]}],
                "hook_candidates": hook_candidates if hook_candidates is not None else [],
                "model_calls": [],
            }
            _put_json(ws / "ai-analysis/shots/shots.json", doc)
            return doc

        (ws / "ai-analysis/shots/frames").mkdir(parents=True, exist_ok=True)
        (ws / "ai-analysis/shots/frames/S1-0.jpg").write_bytes(b"jpeg")

        # 4. cutting
        write_shots("local_analysis")
        _put_json(
            ws / "ai-analysis/shots/progress.json",
            {"status": "running", "phase": "local", "completed": 1, "total": 2, "job_id": "j1", "started_at": "2026-12-25T00:00:00Z"},
        )
        status, body = post("shots.show", projectId=pid)
        assert status == 200 and body["data"]["stage"] == "cutting"
        assert body["data"]["job"] == {"jobId": "j1", "phase": "local", "completed": 1, "total": 2, "startedAt": "2026-12-25T00:00:00Z"}

        # 5. ready_to_look
        write_shots("local_only")
        _put_json(
            ws / "ai-analysis/shots/progress.json",
            {"status": "complete", "phase": "local", "completed": 2, "total": 2, "job_id": "j1", "started_at": "2026-12-25T00:00:00Z"},
        )
        status, body = post("shots.show", projectId=pid)
        assert status == 200 and body["data"]["stage"] == "ready_to_look"
        assert body["data"]["plan"] == {"calls": 2, "frames": 3, "pendingSheets": 1, "hooks": True, "segments": 1, "via": "Claude Code"}
        assert body["data"]["review"]["shots"][0]["visual"] == "海边日落"
        assert body["data"]["review"]["shots"][0]["speaking"] is True
        assert body["data"]["review"]["shots"][0]["missing"] is False

        # 6. looking
        write_shots("model_selection")
        _put_json(
            ws / "ai-analysis/shots/progress.json",
            {"status": "running", "phase": "model", "completed": 0, "total": 1, "job_id": "j2", "started_at": "2026-12-25T00:01:00Z"},
        )
        status, body = post("shots.show", projectId=pid)
        assert status == 200 and body["data"]["stage"] == "looking"
        assert body["data"]["job"]["phase"] == "model"

        # 7. paused (dead pid / stopped / failed with shots)
        write_shots("model_selection")
        _put_json(
            ws / "ai-analysis/shots/progress.json",
            {"status": "stopped", "phase": "model", "completed": 0, "total": 1, "job_id": "j2", "reason": "用户停下"},
        )
        status, body = post("shots.show", projectId=pid)
        assert status == 200 and body["data"]["stage"] == "paused"
        assert body["data"]["plan"] is not None
        assert body["data"]["reason"]["message"] == "用户停下"

        # 8. review
        write_shots("complete", model_decision="精选", hook_candidates=[{"id": "S1", "reason": "好"}])
        _put_json(
            ws / "ai-analysis/shots/progress.json",
            {"status": "complete", "phase": "hooks", "completed": 1, "total": 1, "job_id": "j2"},
        )
        status, body = post("shots.show", projectId=pid)
        assert status == 200 and body["data"]["stage"] == "review"
        assert body["data"]["plan"] is None
        rev = body["data"]["review"]

        # 9. confirmed (via web shots.submit, no approval needed)
        status, body = post(
            "shots.submit",
            web=True,
            projectId=pid,
            expectedVersion=rev["version"],
            selectionDigest=rev["selection_digest"],
        )
        assert status == 200 and body["data"]["stage"] == "confirmed"
        assert body["data"]["review"]["confirmed"] is True

        # Confirm project_not_found returns 404
        status, body = post("shots.show", projectId="missing-project")
        assert status == 404 and body["error"]["code"] == "project_not_found"


def test_mark_draft_mark_and_stale_submit_keeps_decisions_unchanged(env):
    ws = env["media"] / "projects" / "mark"
    ws.mkdir(parents=True)
    doc = {
        "schema_version": "shots_v1",
        "run_status": "complete",
        "shots": [
            {
                "id": "S1", "kind": "video", "scene": "s", "source_relative_path": "s/a.mp4",
                "start_sec": 0, "end_sec": 3, "duration_sec": 3, "frames": [], "status": "selected", "model_decision": "精选",
            },
            {
                "id": "S2", "kind": "video", "scene": "s", "source_relative_path": "s/b.mp4",
                "start_sec": 0, "end_sec": 3, "duration_sec": 3, "frames": [], "status": "usable", "model_decision": "可用",
            },
        ],
        "sheets": [], "hook_candidates": [], "model_calls": [],
    }
    _put_json(ws / "ai-analysis/shots/shots.json", doc)

    with studio_server(env["state"]) as (app, post, _):
        pid = app.store.create_project(title="改标测试", local_workspace=str(ws))["id"]
        _, show0 = post("shots.show", projectId=pid)
        old_digest = show0["data"]["review"]["selection_digest"]
        assert show0["data"]["review"]["version"] == 0

        # shots.mark without approval (even non-web!)
        st, body = post("shots.mark", projectId=pid, shotId="S2", status="selected", expectedVersion=0)
        assert st == 200 and body["data"]["version"] == 1
        assert set(body["data"]["selected"]) == {"S1", "S2"}

        # shots.draft --mark without revision uses current version
        st, body = post("shots.draft", projectId=pid, mark="S1=unused")
        assert st == 200 and body["data"]["version"] == 2
        assert body["data"]["selected"] == ["S2"]

        decisions_path = ws / "ai-analysis/shots/decisions.json"
        before_bytes = decisions_path.read_bytes()

        # Stale selectionDigest -> 409, decisions.json byte-for-byte unchanged
        st, body = post(
            "shots.submit",
            web=True,
            projectId=pid,
            expectedVersion=2,
            selectionDigest=old_digest,
        )
        assert st == 409 and body["error"]["code"] == "selection_changed"
        assert decisions_path.read_bytes() == before_bytes

        # Non-web shots.submit requires approval (428)
        new_digest = body = post("shots.show", projectId=pid)[1]["data"]["review"]["selection_digest"]
        st, body = post(
            "shots.submit",
            web=False,
            projectId=pid,
            expectedVersion=2,
            selectionDigest=new_digest,
        )
        assert st == 428 and body["error"]["code"] == "approval_required"


def test_real_pipeline_quote_approve_reject_change_rename_and_resume(env):
    ws = env["media"] / "projects" / "real"
    clip_a = ws / "scene_a" / "clip_a.mp4"
    clip_b = ws / "scene_b" / "clip_b.mp4"
    _make_video(clip_a, source_filter="testsrc2=size=640x360:rate=25:duration=3")
    _make_video(clip_b, source_filter="testsrc=size=640x360:rate=25:duration=3")

    log_path = env["tmp"] / "fake_model_calls.jsonl"
    stderr_log = env["tmp"] / "select_shots_stderr.log"
    shim_dir = _install_fake_vision_site(env["tmp"], log_path)
    recorded_args: list[list[str]] = []
    spawn_env = {
        "PYTHONPATH": str(shim_dir) + os.pathsep + os.environ.get("PYTHONPATH", ""),
        "FAKE_SCRIPTS_DIR": str(SCRIPTS_DIR),
        "FAKE_MODEL_LOG": str(log_path),
    }

    with studio_server(env["state"], spawn_env=spawn_env, recorded_args=recorded_args) as (app, post, get):
        pid = app.store.create_project(title="真实链路", local_workspace=str(ws))["id"]
        _write_asset_index_and_usage(app, ws, [("A1", "scene_a/clip_a.mp4"), ("A2", "scene_b/clip_b.mp4")])

        # 1. Local cut without approval -> 202
        st, body = post("shots.draft", web=True, projectId=pid)
        assert st == 202 and body["data"]["jobId"]
        assert "--skip-llm" in recorded_args[-1]
        assert "--asset-index" in recorded_args[-1]

        def ready():
            _, res = post("shots.show", projectId=pid)
            data = res["data"]
            if data["stage"] == "ready_to_look":
                return data
            prog = (data.get("review") or {}).get("progress") or {}
            if prog.get("status") == "failed":
                raise AssertionError(f"local cut failed: {prog}")
            return None

        shown = _wait_until(ready, timeout=90)
        plan = shown["plan"]
        assert plan["calls"] >= 2 and plan["frames"] >= 2
        assert _read_model_calls(log_path) == []

        # 2. Request look -> 428 with exact quote; model receives 0 calls
        st, ask_body = post("shots.draft", web=True, projectId=pid, look=True, key="look-reject")
        assert st == 428
        assert ask_body["ask"]["calls"] == plan["calls"]
        assert ask_body["ask"]["frames"] == plan["frames"]
        assert ask_body["ask"]["billing"] == "quota"
        assert ask_body["ask"]["via"] == "Claude Code"
        assert _read_model_calls(log_path) == []

        # 3. Reject ask -> model receives 0 calls
        st, rej = post("asks.decide", web=True, askId=ask_body["askId"], decision="reject")
        assert st == 200 and rej["data"]["state"] == "rejected"
        assert _read_model_calls(log_path) == []

        # 4. Change evidence before approve -> approve blocked (409), model receives 0 calls
        st, ask_stale = post("shots.draft", web=True, projectId=pid, look=True, key="look-stale")
        assert st == 428
        shots_path = ws / "ai-analysis/shots/shots.json"
        orig_shots_text = shots_path.read_text(encoding="utf-8")
        mutated = json.loads(orig_shots_text)
        pending_sid = mutated["sheets"][0]["ids"][0]
        for row in mutated["shots"]:
            if row["id"] == pending_sid:
                row["start_sec"] = float(row.get("start_sec") or 0) + 0.1
                break
        _put_json(shots_path, mutated)
        st, stale_dec = post("asks.decide", web=True, askId=ask_stale["askId"], decision="approve")
        assert st == 409
        assert _read_model_calls(log_path) == []
        # restore original shots.json
        shots_path.write_text(orig_shots_text, encoding="utf-8")

        # 5. Approve real look -> fake model call count & image count match quote exactly!
        st, ask_ok = post("shots.draft", web=True, projectId=pid, look=True, key="look-ok")
        assert st == 428
        expected_calls = ask_ok["ask"]["calls"]
        expected_frames = ask_ok["ask"]["frames"]
        st, app_dec = post("asks.decide", web=True, askId=ask_ok["askId"], decision="approve")
        assert st == 200 and app_dec["data"]["receipt"]["jobId"].startswith("desk-")

        # Same key replay returns receipt.jobId
        st, replay = post("shots.draft", web=True, projectId=pid, look=True, key="look-ok")
        assert st == 200 and replay["data"]["receipt"]["jobId"] == app_dec["data"]["receipt"]["jobId"]

        desk_job_id = app_dec["data"]["receipt"]["jobId"]

        def look_done():
            st_j, jb = post("jobs.show", jobId=desk_job_id)
            assert st_j == 200
            if jb["data"]["state"] == "done":
                return jb["data"]
            assert jb["data"]["state"] != "failed", jb["data"]
            return None

        _wait_until(look_done, timeout=90)
        assert "--resume" in recorded_args[-1]
        assert "--asset-index" in recorded_args[-1]

        calls = _read_model_calls(log_path)
        actual_calls = len(calls)
        actual_frames = sum(c["images"] for c in calls)
        # Task rule: exact match (or 1 fewer call if no hook candidates eligible)
        assert actual_calls in (expected_calls, expected_calls - 1)
        if actual_calls == expected_calls:
            assert actual_frames == expected_frames

        # write_segments should have run on_done and populated asset index segments
        idx_after = asset_library_index.load_index(app.asset_index_path)
        assert any(a["versions"][-1].get("segments") for a in idx_after["assets"])

        # 6. Confirm, then rename source files -> still confirmed & video/frame still open!
        _, review_show = post("shots.show", projectId=pid)
        assert review_show["data"]["stage"] == "review"
        rev = review_show["data"]["review"]
        st, conf_body = post(
            "shots.submit",
            web=True,
            projectId=pid,
            expectedVersion=rev["version"],
            selectionDigest=rev["selection_digest"],
        )
        assert st == 200 and conf_body["data"]["stage"] == "confirmed"
        first_shot = next(s for s in conf_body["data"]["review"]["shots"] if s["kind"] == "video")
        preview_url = first_shot["preview"]
        frame_url = first_shot["frames"][0]
        assert preview_url and frame_url

        clip_a.rename(ws / "scene_a" / "clip_a_renamed.mp4")
        clip_b.rename(ws / "scene_b" / "clip_b_renamed.mp4")

        _, after_rename = post("shots.show", projectId=pid)
        assert after_rename["data"]["stage"] == "confirmed"
        assert after_rename["data"]["review"]["confirmed"] is True
        st_p, _, body_p = get(preview_url)
        st_f, _, body_f = get(frame_url)
        assert st_p == 200 and len(body_p) > 0
        assert st_f == 200 and len(body_f) > 0


def test_kill_mid_look_shows_paused_and_resume_skips_completed_sheets(env):
    ws = env["media"] / "projects" / "pause"
    clip_a = ws / "scene_a" / "clip_a.mp4"
    clip_b = ws / "scene_b" / "clip_b.mp4"
    _make_video(clip_a, source_filter="testsrc2=size=640x360:rate=25:duration=3")
    _make_video(clip_b, source_filter="testsrc=size=640x360:rate=25:duration=3")

    log_path = env["tmp"] / "pause_model.jsonl"
    pause_marker = env["tmp"] / "paused.flag"
    shim_dir = _install_fake_vision_site(env["tmp"], log_path)
    base_env = {
        "PYTHONPATH": str(shim_dir) + os.pathsep + os.environ.get("PYTHONPATH", ""),
        "FAKE_SCRIPTS_DIR": str(SCRIPTS_DIR),
        "FAKE_MODEL_LOG": str(log_path),
        "FAKE_MODEL_PAUSE_AFTER": "1",
        "FAKE_MODEL_PAUSE_MARKER": str(pause_marker),
    }

    with studio_server(env["state"], spawn_env=base_env) as (app, post, _):
        pid = app.store.create_project(title="中断续跑", local_workspace=str(ws))["id"]
        _write_asset_index_and_usage(app, ws, [("P1", "scene_a/clip_a.mp4"), ("P2", "scene_b/clip_b.mp4")])
        st, _ = post("shots.draft", web=True, projectId=pid)
        assert st == 202

        def ready_p():
            data = post("shots.show", projectId=pid)[1]["data"]
            if data["stage"] == "ready_to_look":
                return True
            prog = (data.get("review") or {}).get("progress") or {}
            if prog.get("status") == "failed":
                raise AssertionError(f"local cut failed: {prog}")
            return False

        _wait_until(ready_p, timeout=90)

        # Now run look, wait until sheet 1 finishes and sheet 2 blocks, then SIGKILL process group
        st, ask_body = post("shots.draft", web=True, projectId=pid, look=True, key="pause-run")
        assert st == 428
        # First call succeeds and writes shots.json; second call pauses.
        base_env["FAKE_MODEL_PAUSE_AFTER"] = "2"
        st, app_dec = post("asks.decide", web=True, askId=ask_body["askId"], decision="approve")
        assert st == 200
        _wait_until(lambda: pause_marker.exists(), timeout=60)

        # Kill the spawned select_shots subprocess hard (simulating server kill mid-look)
        prog = json.loads((ws / "ai-analysis/shots/progress.json").read_text(encoding="utf-8"))
        child_pid = prog["pid"]
        os.killpg(child_pid, signal.SIGKILL)
        # Wait for process to disappear
        _wait_until(lambda: not _is_alive(child_pid), timeout=10)

    # Reopen a brand new Studio server (no pause flag)
    resume_env = {
        "PYTHONPATH": str(shim_dir) + os.pathsep + os.environ.get("PYTHONPATH", ""),
        "FAKE_SCRIPTS_DIR": str(SCRIPTS_DIR),
        "FAKE_MODEL_LOG": str(log_path),
    }
    calls_before_resume = _read_model_calls(log_path)
    sheet1_path = str(json.loads((ws / "ai-analysis/shots/shots.json").read_text(encoding="utf-8"))["sheets"][0]["path"])

    with studio_server(env["state"], spawn_env=resume_env) as (app, post, _):
        st, show = post("shots.show", projectId=pid)
        assert st == 200 and show["data"]["stage"] == "paused"
        assert show["data"]["plan"]["pendingSheets"] == 1

        # resume=True + ackDoubleCharge=True bypasses second 428!
        st, res = post(
            "shots.draft",
            web=True,
            projectId=pid,
            look=True,
            resume=True,
            ackDoubleCharge=True,
            key="resume-now",
        )
        assert st == 202 and res["data"]["jobId"]

        _wait_until(lambda: post("shots.show", projectId=pid)[1]["data"]["stage"] == "review", timeout=90)

    calls_after = _read_model_calls(log_path)[len(calls_before_resume):]
    # Sheet 1 (already decided and saved) must NOT be re-sent as a selection call!
    select_calls_after = [c for c in calls_after if not c["is_hooks"]]
    assert select_calls_after
    assert all(all(sheet1_path not in p for p in c["paths"]) for c in select_calls_after)


def _is_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    stat_file = Path(f"/proc/{pid}/stat")
    if stat_file.exists():
        return stat_file.read_text(encoding="utf-8").rsplit(")", 1)[1].split()[0] != "Z"
    return True


def test_write_segments_failure_only_logs_and_does_not_break_shots(env, monkeypatch, caplog):
    ws = env["media"] / "projects" / "wsfail"
    ws.mkdir(parents=True)
    _put_json(
        ws / "ai-analysis/shots/shots.json",
        {
            "schema_version": "shots_v1",
            "run_status": "complete",
            "shots": [
                {
                    "id": "S1", "kind": "video", "scene": "s", "source_relative_path": "s/a.mp4",
                    "start_sec": 0, "end_sec": 3, "duration_sec": 3, "frames": [],
                    "status": "selected", "model_decision": "精选",
                }
            ],
            "sheets": [], "hook_candidates": [], "model_calls": [],
        },
    )
    with studio_server(env["state"]) as (app, post, _):
        pid = app.store.create_project(title="写回失败", local_workspace=str(ws))["id"]
        # Trigger registration
        post("shots.show", projectId=pid)

        def boom(*args, **kwargs):
            raise OSError("disk full")

        monkeypatch.setattr("studio.roughcut.shots.write_segments", boom)
        jobs.start_job(
            app.store.state_dir,
            "shots",
            1,
            "fake-done-key",
            jobId="shot-done-1",
            owner=pid,
            stepReceipt={"step": "hooks", "state": "done", "charged": True, "resumable": False},
        )
        assert "shots.write_segments_failed" in caplog.text
        st, show = post("shots.show", projectId=pid)
        assert st == 200 and show["data"]["stage"] == "review"


def test_resume_without_approval_or_after_recut_requires_428(env):
    ws = env["media"] / "projects" / "resume_guard"
    clip_a = ws / "scene_a" / "clip_a.mp4"
    clip_b = ws / "scene_b" / "clip_b.mp4"
    _make_video(clip_a, source_filter="testsrc2=size=640x360:rate=25:duration=3")
    _make_video(clip_b, source_filter="testsrc=size=640x360:rate=25:duration=3")

    log_path = env["tmp"] / "guard_model.jsonl"
    pause_marker = env["tmp"] / "guard_pause.flag"
    shim_dir = _install_fake_vision_site(env["tmp"], log_path)
    spawn_env = {
        "PYTHONPATH": str(shim_dir) + os.pathsep + os.environ.get("PYTHONPATH", ""),
        "FAKE_SCRIPTS_DIR": str(SCRIPTS_DIR),
        "FAKE_MODEL_LOG": str(log_path),
    }

    from types import SimpleNamespace
    from studio.roughcut.shots import _handle_shots_draft

    with studio_server(env["state"], spawn_env=spawn_env) as (app, post, _):
        pid = app.store.create_project(title="防绕过测试", local_workspace=str(ws))["id"]
        _write_asset_index_and_usage(app, ws, [("G1", "scene_a/clip_a.mp4"), ("G2", "scene_b/clip_b.mp4")])

        # Local cut -> ready_to_look (never approved)
        st, _ = post("shots.draft", web=True, projectId=pid)
        assert st == 202
        _wait_until(lambda: post("shots.show", projectId=pid)[1]["data"]["stage"] == "ready_to_look", timeout=90)

        # Case A: Never approved, pass resume=True + ackDoubleCharge=True -> 428, 0 model calls
        st, body = post(
            "shots.draft", web=True, projectId=pid, look=True,
            resume=True, ackDoubleCharge=True, key="bypass-attempt-1",
        )
        assert st == 428 and body["error"]["code"] == "approval_required"
        assert _read_model_calls(log_path) == []

        # Case B: Direct handler call (desk_exec is None) without approval -> 428, 0 model calls
        direct_st, direct_body = _handle_shots_draft(
            SimpleNamespace(app=app),
            "shots.draft",
            {"projectId": pid, "look": True, "resume": True, "ackDoubleCharge": True},
        )
        assert direct_st == 428 and direct_body["error"]["code"] == "approval_required"
        assert _read_model_calls(log_path) == []

        # Case C: Approve, pause mid-look, kill, then RE-CUT (sheets change) -> resume+ack must ask 428 again
        spawn_env["FAKE_MODEL_PAUSE_AFTER"] = "2"
        spawn_env["FAKE_MODEL_PAUSE_MARKER"] = str(pause_marker)
        st, ask_body = post("shots.draft", web=True, projectId=pid, look=True, key="approved-first")
        assert st == 428
        st, dec = post("asks.decide", web=True, askId=ask_body["askId"], decision="approve")
        assert st == 200
        _wait_until(lambda: pause_marker.exists(), timeout=60)

        progress_path = ws / "ai-analysis/shots/progress.json"
        prog = json.loads(progress_path.read_text(encoding="utf-8"))
        saved_approved_look = prog.get("approved_look")
        assert isinstance(saved_approved_look, dict) and saved_approved_look.get("askId") == ask_body["askId"]
        os.killpg(prog["pid"], signal.SIGKILL)
        _wait_until(lambda: not _is_alive(prog["pid"]), timeout=10)

        # A zombie is already dead, but the monitor may still be reaping it.
        # Require the same round to stop before sending the one re-cut request.
        def look_stopped():
            current = json.loads(progress_path.read_text(encoding="utf-8"))
            assert current["job_id"] == prog["job_id"]
            return current["status"] == "stopped"

        _wait_until(look_stopped, timeout=10)
        calls_before_recut = len(_read_model_calls(log_path))

        # Re-cut locally (produces new shots.json / sheets)
        spawn_env.pop("FAKE_MODEL_PAUSE_AFTER", None)
        spawn_env.pop("FAKE_MODEL_PAUSE_MARKER", None)
        st, recut = post("shots.draft", web=True, projectId=pid, key="recut-after-kill")
        assert st == 202, recut
        _wait_until(lambda: post("shots.show", projectId=pid)[1]["data"]["stage"] == "ready_to_look", timeout=90)

        st, body = post(
            "shots.draft", web=True, projectId=pid, look=True,
            resume=True, ackDoubleCharge=True, key="resume-after-recut",
        )
        assert st == 428 and body["error"]["code"] == "approval_required"
        assert len(_read_model_calls(log_path)) == calls_before_recut

        # Even if approved_look were somehow kept on progress.json while a sheet changed, still 428!
        shots_path = ws / "ai-analysis/shots/shots.json"
        doc = json.loads(shots_path.read_text(encoding="utf-8"))
        sheet_file = ws / doc["sheets"][0]["path"]
        sheet_file.write_bytes(sheet_file.read_bytes() + b"\x00")
        _put_json(
            ws / "ai-analysis/shots/progress.json",
            {"status": "stopped", "phase": "model", "job_id": "fake-old", "approved_look": saved_approved_look},
        )
        st, body = post(
            "shots.draft", web=True, projectId=pid, look=True,
            resume=True, ackDoubleCharge=True, key="resume-changed-sheet",
        )
        assert st == 428 and body["error"]["code"] == "approval_required"
        assert len(_read_model_calls(log_path)) == calls_before_recut


def test_wait_for_look_job_exits_when_progress_overwritten_or_stalled(env, monkeypatch):
    from studio.roughcut import shots as shots_mod
    from media import stable_json_hash

    ws = env["media"] / "projects" / "wait_guard"
    (ws / "ai-analysis/shots").mkdir(parents=True, exist_ok=True)

    with studio_server(env["state"]) as (app, _, _):
        pid = app.store.create_project(title="防死循环测试", local_workspace=str(ws))["id"]
        exec_key = "exec-overwrite-1"
        shot_job_id = "shot-overwrite-1"
        req_hash = stable_json_hash([pid, exec_key])
        jobs.start_job(
            app.store.state_dir, "shots", 1, req_hash,
            jobId=shot_job_id, owner=pid,
            stepReceipt={"step": "model", "state": "running", "charged": None, "resumable": True},
        )
        # Stub writes a different round's job_id into progress.json right away,
        # while this round's own desk-jobs receipt reaches done.
        _put_json(
            ws / "ai-analysis/shots/progress.json",
            {"status": "running", "phase": "model", "completed": 0, "total": 2, "job_id": "another-round-job"},
        )
        jobs.start_job(
            app.store.state_dir, "shots", 1, req_hash,
            jobId=shot_job_id, owner=pid,
            stepReceipt={"step": "hooks", "state": "done", "charged": True, "resumable": False},
        )
        reports = []
        desk_exec = {
            "should_stop": lambda: False,
            "report_progress": lambda **kw: reports.append(kw),
        }
        status, body = shots_mod._wait_for_look_job(
            app, pid, ws, shot_job_id, exec_key, desk_exec, None,
        )
        assert status == 200 and body["data"] == {"jobId": shot_job_id, "status": "complete"}

        # Dead process + no new progress past stall timeout -> marks interrupted and returns 503
        monkeypatch.setattr(shots_mod, "_STALL_TIMEOUT_SEC", 0.25)
        stall_key = "exec-stall-1"
        stall_job_id = "shot-stall-1"
        stall_hash = stable_json_hash([pid, stall_key])
        jobs.start_job(
            app.store.state_dir, "shots", 1, stall_hash,
            jobId=stall_job_id, owner=pid,
            stepReceipt={"step": "model", "state": "running", "charged": None, "resumable": True},
        )
        _put_json(
            ws / "ai-analysis/shots/progress.json",
            {"status": "running", "phase": "model", "completed": 0, "total": 1, "job_id": "other-job-2"},
        )
        class _DeadProc:
            pid = 999999
            def poll(self):
                return -9
        st2, body2 = shots_mod._wait_for_look_job(
            app, pid, ws, stall_job_id, stall_key, desk_exec, _DeadProc(),
        )
        assert st2 == 503 and body2["error"]["code"] == "shots_interrupted"
        assert jobs._read(jobs._path(app, stall_job_id))["state"] == "interrupted"


def test_source_fresh_counts_new_unique_files_and_keeps_decisions(env):
    ws = env["media"] / "projects" / "fresh_test"
    clip_a = ws / "scene_a" / "clip_a.mp4"
    _make_video(clip_a, source_filter="testsrc2=size=640x360:rate=25:duration=3")

    log_path = env["tmp"] / "fresh_model.jsonl"
    shim_dir = _install_fake_vision_site(env["tmp"], log_path)
    spawn_env = {
        "PYTHONPATH": str(shim_dir) + os.pathsep + os.environ.get("PYTHONPATH", ""),
        "FAKE_SCRIPTS_DIR": str(SCRIPTS_DIR),
        "FAKE_MODEL_LOG": str(log_path),
    }

    with studio_server(env["state"], spawn_env=spawn_env) as (app, post, _):
        pid = app.store.create_project(title="新素材提示", local_workspace=str(ws))["id"]
        _write_asset_index_and_usage(app, ws, [("F1", "scene_a/clip_a.mp4")])

        # Before cutting (no shots.json), fresh key must be absent (not 0)
        st, initial_show = post("shots.show", projectId=pid)
        assert st == 200 and initial_show["data"]["stage"] == "not_started"
        assert "fresh" not in initial_show["data"]["source"]

        # Local cut -> approve look -> review
        st, _ = post("shots.draft", web=True, projectId=pid, key="fresh-local-1")
        assert st == 202
        _wait_until(lambda: post("shots.show", projectId=pid)[1]["data"]["stage"] == "ready_to_look", timeout=90)
        st, ask_body = post("shots.draft", web=True, projectId=pid, look=True, key="fresh-look-1")
        assert st == 428
        st, dec = post("asks.decide", web=True, askId=ask_body["askId"], decision="approve")
        assert st == 200
        desk_job_id = dec["data"]["receipt"]["jobId"]
        _wait_until(lambda: post("jobs.show", jobId=desk_job_id)[1]["data"]["state"] == "done", timeout=90)

        st, rev_show = post("shots.show", projectId=pid)
        assert st == 200 and rev_show["data"]["stage"] == "review"
        assert rev_show["data"]["source"]["fresh"] == 0
        shot_id = rev_show["data"]["review"]["shots"][0]["id"]
        ver = rev_show["data"]["review"]["version"]
        st, marked = post("shots.mark", projectId=pid, shotId=shot_id, status="unused", expectedVersion=ver)
        assert st == 200

        # Add 2 new files + 1 duplicate reference to the same new file -> fresh must be 2
        clip_b = ws / "scene_b" / "clip_b.mp4"
        clip_c = ws / "scene_c" / "clip_c.mp4"
        _make_video(clip_b, source_filter="testsrc=size=640x360:rate=25:duration=3")
        _make_video(clip_c, source_filter="smptebars=size=640x360:rate=25:duration=3")
        clip_b_dup = ws / "scene_b" / "clip_b_copy.mp4"
        shutil.copy2(clip_b, clip_b_dup)
        _write_asset_index_and_usage(
            app, ws,
            [
                ("F1", "scene_a/clip_a.mp4"),
                ("F2", "scene_b/clip_b.mp4"),
                ("F2_DUP", "scene_b/clip_b_copy.mp4"),
                ("F3", "scene_c/clip_c.mp4"),
            ],
        )

        st, after_add = post("shots.show", projectId=pid)
        assert st == 200 and after_add["data"]["stage"] == "review"
        assert after_add["data"]["source"]["fresh"] == 2
        by_id = {s["id"]: s for s in after_add["data"]["review"]["shots"]}
        assert by_id[shot_id]["status"] == "unused"

        # Re-cut -> fresh becomes 0, human decision preserved!
        st, _ = post("shots.draft", web=True, projectId=pid, key="fresh-local-2")
        assert st == 202
        _wait_until(lambda: post("shots.show", projectId=pid)[1]["data"]["stage"] == "ready_to_look", timeout=90)
        st, after_recut = post("shots.show", projectId=pid)
        assert st == 200 and after_recut["data"]["source"]["fresh"] == 0
        by_id_recut = {s["id"]: s for s in after_recut["data"]["review"]["shots"]}
        assert by_id_recut[shot_id]["status"] == "unused"

"""End-to-end and crash-recovery tests for Studio speech runs (S02b)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

import pytest

SYSTEM = Path(__file__).resolve().parents[1]
SCRIPTS = SYSTEM / "scripts"
if str(SYSTEM) not in sys.path:
    sys.path.insert(0, str(SYSTEM))
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from atomic_write import write_bytes_atomic, write_json_atomic
from creative import speech_job, spoken_batch_roughcut as batch
from media import file_sha256
from media_ops.first_cut_gate import read_gate
from pipeline.transcribe_audio import TranscriptionError
from studio.desk import cli, jobs
from studio.desk.sessions import agent_token
from studio.constants import RUN_RECORD_SCHEMA
from studio.direct.handoff_contract import run_record_path, selection_root
from studio.roughcut.export_ticket import tickets_for
from studio.script_sheet import desk_port as script_desk_port, desk_sheet as script_desk_sheet, service as script_service
from studio.server import serve
from bridge.openclaw_product_contract import video_digest


class _MemoryMCP:
    """In-memory Concat MCP double that records project creation and timeline state."""

    def __init__(self, *args, **kwargs):
        self.media, self.clips = [], []
        self.tracks = [{"id": "v", "index": 0}]
        self.durations = {}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def call(self, tool, args, **kwargs):
        if tool == "project_create":
            video = args["video"]
            self.fps = video["rateNum"] / video["rateDen"]
            self.width, self.height = video["width"], video["height"]
            (Path(args["location"]) / args["name"]).mkdir(parents=True, exist_ok=True)
            return {"timeline": {"tracks": self.tracks}}
        if tool == "media_import":
            path = args["file"]
            info = batch.probe_media(Path(path))
            v = next(s for s in info["streams"] if s["codec_type"] == "video")
            dur = float(v.get("duration") or info["format"]["duration"])
            mid = str(len(self.media))
            self.media.append({"id": mid, "path": path, "duration": dur})
            self.durations[mid] = dur
            return {"createdId": mid, "media": self.media}
        if tool == "clip_add":
            mid = args["mediaId"]
            dur = self.durations[mid]
            self.clips.append({
                "kind": "video", "track": args["trackId"], "media": mid,
                "sourceStart": 0.0, "start": args["start"], "end": args["start"] + dur,
            })
            return {"createdId": str(len(self.clips) - 1)}
        if tool == "clip_trim":
            clip = self.clips[int(args["clipId"])]
            clip[args["edge"]] += args["delta"]
            if args["edge"] == "start":
                clip["sourceStart"] += args["delta"]
        elif tool == "clips_move":
            for move in args["moves"]:
                clip = self.clips[int(move["clipId"])]
                clip["end"] += move["start"] - clip["start"]
                clip["start"] = move["start"]
        elif tool == "captions_add":
            self.tracks.append({"id": "text", "index": 1})
            self.clips.extend(dict(c, kind="text", track="text") for c in args["captions"])
        elif tool == "project_save":
            for clip in self.clips:
                if clip["kind"] == "video":
                    clip["duration"] = clip["end"] - clip["start"]
            state = {
                "project": {"fps": self.fps, "width": self.width, "height": self.height},
                "media": self.media,
                "timeline": {
                    "tracks": self.tracks, "clips": self.clips,
                    "duration": max((c["end"] for c in self.clips), default=0.0),
                },
            }
            write_json_atomic(Path(args["path"]) / "concat.json", state, random_temp=True, cleanup="error")
        elif tool in ("timeline_read", "project_open"):
            return json.loads((Path(args["path"]) / "concat.json").read_text(encoding="utf-8"))
        elif tool != "project_close":
            raise AssertionError(f"unexpected tool: {tool}")
        return {}


@pytest.fixture(autouse=True)
def offline_concat(monkeypatch):
    monkeypatch.setattr(batch.concat_adapter, "_require_app", lambda app: None)
    monkeypatch.setattr(batch.concat_adapter, "ConcatMCP", _MemoryMCP)


def _make_take(path: Path, *, duration: float = 3.2, seed: int = 101) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Non-periodic noise speech with a clear pause in the middle for cut generation.
    a_filter = f"volume=enable='between(t,1.1,1.9)':volume=0"
    cmd = [
        "ffmpeg", "-y", "-v", "error", "-nostdin",
        "-f", "lavfi", "-i", f"color=c=blue:s=160x90:r=25:d={duration}",
        "-f", "lavfi", "-i", f"anoisesrc=d={duration}:c=pink:r=48000:a=0.35:s={seed}",
        "-af", a_filter,
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-ar", "48000", "-ac", "1",
        str(path),
    ]
    subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=60)
    return path


class _FakeProvider:
    name = "fake_asr"
    api_key = "sk-test-secret"

    def __init__(self, *, silent_indices: set[int] | None = None, poll_fail_once_on: int | None = None):
        self.lock = threading.Lock()
        self.submits: list[str] = []
        self.fetches: list[str] = []
        self.silent_indices = set(silent_indices or ())
        self.poll_fail_once_on = poll_fail_once_on
        self._poll_failed = False

    def submit(self, audio_path: Path, *, language=None) -> str:
        with self.lock:
            idx = len(self.submits) + 1
            task_id = f"task_{idx}"
            self.submits.append(task_id)
            return task_id

    def fetch(self, task_id: str, *, language=None, should_stop=None):
        with self.lock:
            self.fetches.append(task_id)
            idx = int(task_id.split("_")[1])
            if self.poll_fail_once_on == idx and not self._poll_failed:
                self._poll_failed = True
                raise TranscriptionError("network hiccup", code="poll_failed")
        if idx in self.silent_indices:
            return {"provider": self.name, "language": language or "zh", "segments": [], "words": []}
        words = [
            {"text": "这", "start": 0.1, "end": 0.35},
            {"text": "是", "start": 0.35, "end": 0.6},
            {"text": "第", "start": 0.6, "end": 0.85},
            {"text": "段", "start": 0.85, "end": 1.05},
            {"text": "话", "start": 2.0, "end": 2.35},
            {"text": "。", "start": 2.35, "end": 2.5},
        ]
        return {
            "provider": self.name,
            "language": language or "zh",
            "segments": [{"id": 0, "start_sec": 0.1, "end_sec": 2.5, "text": "这是第段话。", "words": words}],
            "words": words,
        }


def _browser_headers(server) -> dict[str, str]:
    session = server.desk_sessions
    cookie = session.exchange(session.link.split("#")[1]).split(";")[0]
    csrf = cli._request(server.server_port, "/api/bootstrap")[1]["csrfToken"]
    return {"X-Content-OS-CSRF": csrf, "Cookie": cookie, "Origin": session.origin, "Content-Type": "application/json"}


def _agent_headers(state_dir: Path, server, identity: str = "mediapilot-desk") -> dict[str, str]:
    token = agent_token(state_dir, identity)
    csrf = cli._request(server.server_port, "/api/bootstrap")[1]["csrfToken"]
    return {
        "Authorization": f"Bearer {token}",
        "X-Desk-Agent": identity,
        "X-Content-OS-CSRF": csrf,
        "Content-Type": "application/json",
    }


def _http_raw(port: int, path: str, *, headers: dict[str, str] | None = None) -> tuple[int, dict[str, str], bytes]:
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, {k.lower(): v for k, v in exc.headers.items()}, exc.read()


def _wait_for(predicate, *, timeout: float = 25.0, interval: float = 0.15):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(interval)
    raise AssertionError(f"timed out waiting for condition; last={last!r}")


def _setup_world(tmp_path: Path, monkeypatch, *, editor: str = "concat", take_count: int = 6):
    media_root = tmp_path / "media"
    music_root = tmp_path / "music"
    state_dir = tmp_path / "state"
    project_dir = media_root / "projects" / "demo-work"
    workspace_dir = media_root / "desk-workspace"
    project_dir.mkdir(parents=True, exist_ok=True)
    workspace_dir.mkdir(parents=True, exist_ok=True)
    music_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    monkeypatch.setenv("MUSIC_LIBRARY_ROOT", str(music_root))

    takes = []
    for idx in range(1, take_count + 1):
        name = f"take-{idx:02d}.mp4"
        fp = _make_take(project_dir / name, seed=100 + idx)
        takes.append({"ref": name, "sha256": file_sha256(fp)})

    return {
        "media_root": media_root,
        "music_root": music_root,
        "state_dir": state_dir,
        "project_dir": project_dir,
        "workspace_dir": workspace_dir,
        "takes": takes,
        "editor": editor,
    }


def _create_project(app, project_dir: Path, *, title: str = "测试口播", script_text: str = "这是第段话。", editor: str = "concat") -> dict:
    from studio.script_sheet import service as script_service
    proj = app.store.create_project(title=title, local_workspace=str(project_dir))
    script_service.save_draft(app, proj["id"], base_version=1, text=script_text, actor="user")
    current_choice = app.video_editor_choice(proj["id"])
    if current_choice["editor"] != editor:
        app.video_editor_choice(proj["id"], {"editor": editor, "revision": current_choice["revision"]})
    return app.store.get_project(proj["id"])


_UNSET = object()


def _write_handoff(
    world: dict,
    project: dict,
    *,
    job_id: str = "job_speech_001",
    editor: str = "concat",
    delivered_at: str | None = None,
    takes: list[dict] | None = None,
    script_segments: list[dict] | None = None,
    line: object = _UNSET,
) -> Path:
    sroot = selection_root(world["media_root"])
    digest = hashlib.sha256(job_id.encode("utf-8")).hexdigest()[:32]
    delivered = delivered_at or datetime.now(timezone.utc).isoformat()
    chosen_takes = world["takes"] if takes is None else takes
    work_id = f"work_{job_id}"
    mx_identity = {
        "job_id": job_id,
        "work_id": work_id,
        "work_revision": 1,
        "project_id": project["id"],
        "project_revision": project["revision"],
        "catalog_digest": "sha256:" + "b" * 64,
        "confirmation_ref": "conf_001",
    }
    mx_payload = {"identity": mx_identity, "scope": "test"}
    handoff_digest = video_digest(mx_payload)
    mx = {**mx_payload, "handoff_digest": handoff_digest}
    if script_segments is None:
        raw_blocks = ((project.get("documents") or {}).get("script") or {}).get("blocks") or []
        from studio.script_sheet.segments import split_blocks
        parsed = split_blocks(raw_blocks)
        desc_segments = [{"id": s["id"], "text": s["text"]} for s in parsed]
    else:
        desc_segments = list(script_segments)
    descriptor = {
        "scope": "video_handoff_v1",
        "binding_id": "bind_00000001",
        "binding_generation": 1,
        "identity": {
            "jobId": job_id,
            "publicVariantId": work_id,
            "workRevision": 1,
            "photoProjectId": project["id"],
            "photoProjectRevision": project["revision"],
            "catalogDigest": "sha256:" + "b" * 64,
            "confirmationRef": "conf_001",
        },
        "mxHandoff": mx,
        "segments": desc_segments,
        "shots": [],
    }
    if line is not _UNSET:
        descriptor["line"] = line
    write_json_atomic(
        world["workspace_dir"] / "video-inputs" / job_id / "video.json",
        descriptor,
        random_temp=True,
        cleanup="error",
        mode=0o600,
    )
    record = {
        "schema": RUN_RECORD_SCHEMA,
        "job_id": job_id,
        "device_id": "dev-test",
        "project_id": project["id"],
        "project_revision": project["revision"],
        "binding_id": "bind_00000001",
        "binding_generation": 1,
        "confirmation_ref": "conf_001",
        "handoff_digest": handoff_digest,
        "input_ref": f"video-inputs/{job_id}/video.json",
        "catalog_digest": "sha256:" + "b" * 64,
        "identity": mx_identity,
        "workspace_ref": world["workspace_dir"].relative_to(world["media_root"]).as_posix(),
        "project_root_ref": world["project_dir"].relative_to(world["media_root"]).as_posix(),
        "source_refs": [t["ref"] for t in chosen_takes],
        "steps": [{"action": "editor", "function": "render", "kwargs": {}}],
        "candidate_ref": "candidate.json",
        "request_id": "req_001",
        "delivered_at": delivered,
    }
    write_json_atomic(run_record_path(sroot, job_id), record, random_temp=True, cleanup="error", mode=0o600)
    event = {
        "jobId": job_id,
        "requestId": "req_001",
        "binding": {
            "bindingId": "bind_00000001",
            "bindingGeneration": 1,
            "projectId": project["id"],
            "projectRevision": project["revision"],
            "sourceDigest": "sha256:" + "c" * 64,
        },
        "editor": editor,
        "takes": chosen_takes,
        "scriptDigest": "sha256:" + "d" * 64,
    }
    event_path = sroot / "handoffs" / f"{digest}.json"
    write_json_atomic(event_path, event, random_temp=True, cleanup="error", mode=0o600)
    return event_path


def _get_app(server):
    return next(
        cell.cell_contents
        for cell in server.RequestHandlerClass._write_request.__closure__
        if hasattr(cell.cell_contents, "direct_video")
    )


def _start_server(world: dict, provider=None):
    if provider is not None:
        from studio import speech as studio_speech

        orig_resume = studio_speech.resume_runs

        def _resume_with_provider(app, *args, **kwargs):
            app.speech_provider = provider
            return orig_resume(app, *args, **kwargs)

        studio_speech.resume_runs = _resume_with_provider
        try:
            server = serve(state_dir=world["state_dir"], host="127.0.0.1", port=0)
        finally:
            studio_speech.resume_runs = orig_resume
    else:
        server = serve(state_dir=world["state_dir"], host="127.0.0.1", port=0)
    app = _get_app(server)
    if provider is not None:
        app.speech_provider = provider
    worker = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    worker.start()
    return server, app, worker


def _stop_server(server, worker):
    server.shutdown()
    worker.join(timeout=5)
    server.server_close()


def _speech_show(server, headers, pid: str) -> tuple[int, dict]:
    return cli._request(server.server_port, "/api/desk/run/speech.show", body={"projectId": pid}, headers=headers)


def _response_limit(server, headers: dict[str, str], pid: str) -> float:
    """Measure 3 lightweight speech.show reads on the same server/transport and return max(1.0, min(5.0, slowest * 5))."""
    slowest = 0.0
    for _ in range(3):
        t0 = time.monotonic()
        code, resp = _speech_show(server, headers, pid)
        dt = time.monotonic() - t0
        assert code == 200, resp
        if dt > slowest:
            slowest = dt
    return min(5.0, max(1.0, slowest * 5.0))


def test_desk_six_takes_asks_without_spend_then_title_edit_and_approve_to_ready(tmp_path, monkeypatch):
    world = _setup_world(tmp_path, monkeypatch, take_count=6)
    provider = _FakeProvider()
    server, app, worker = _start_server(world, provider=provider)
    try:
        headers = _browser_headers(server)
        proj = _create_project(app, world["project_dir"], title="原标题")
        pid = proj["id"]
        _write_handoff(world, proj, job_id="job_six_001")

        # Background watcher polls handoffs/ every 5s and advances to asking with 0 submits.
        data = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "asking" else None)(
                _speech_show(server, headers, pid)
            ),
            timeout=15,
        )
        assert data["ask"]["takes"] == 6
        assert data["ask"]["state"] == "pending"
        assert data["ask"]["via"] == "百炼"
        assert len(provider.submits) == 0
        # speech.show is readOnly and must not create desk receipts.
        receipts_dir = world["state_dir"] / "desk-receipts"
        assert not receipts_dir.exists() or not list(receipts_dir.glob("*.json"))

        # Check spec flag.
        assert app.registry.specification("speech.show").get("readOnly") is True

        # Rename the project title while waiting for approval.
        fresh = app.store.get_project(pid)
        app.store.update_project(pid, {"title": "改后的标题"}, expected_revision=fresh["revision"])
        assert app.store.get_project(pid)["revision"] > fresh["revision"]

        # Approve the pending ask.
        code, resp = cli._request(
            server.server_port,
            "/api/desk/run/asks.decide",
            body={"askId": data["ask"]["askId"], "decision": "approve"},
            headers=headers,
        )
        assert code == 200, resp

        ready = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" else None)(
                _speech_show(server, headers, pid)
            ),
            timeout=30,
        )
        assert len(provider.submits) == 6
        assert ready["title"] == "改后的标题"
        assert ready["version"] == 1
        assert ready["films"] == {"count": 0, "lastVersionId": None, "lastState": None, "seconds": None}
        assert len(ready["takes"]) == 6
        assert all(t["state"] == "done" for t in ready["takes"])

        digest = hashlib.sha256(b"job_six_001").hexdigest()[:32]
        run_dir = world["workspace_dir"] / "runs" / digest
        assert (run_dir / "editor" / "concat-project" / "concat.json").is_file()
        assert (run_dir / "editor" / "first.json").is_file()
        media_dir = world["state_dir"] / "speech" / pid / ready["runId"]
        assert (media_dir / "first-1.mp4").is_file()
        assert (media_dir / "sound.m4a").is_file()
        tickets = tickets_for(app, pid)
        assert len(tickets) == 1 and tickets[0]["origin"] == "speech"
        gate = read_gate(selection_root(world["media_root"]), "job_six_001")
        assert gate is not None and gate["state"] == "ready"

        # Range request 206 and cross-project 404.
        status, rh, chunk = _http_raw(
            server.server_port,
            ready["first"]["previewUrl"],
            headers={"Cookie": headers["Cookie"], "Range": "bytes=0-63"},
        )
        assert status == 206 and len(chunk) == 64
        assert rh.get("content-range", "").startswith("bytes 0-63/")

        status_bad, _, _ = _http_raw(
            server.server_port,
            ready["first"]["previewUrl"],
            headers={"Cookie": headers["Cookie"], "Range": "bytes=999999999-"},
        )
        assert status_bad == 416

        status_s, _, chunk_s = _http_raw(
            server.server_port,
            ready["sound"]["url"],
            headers={"Cookie": headers["Cookie"], "Range": "bytes=0-31"},
        )
        assert status_s == 206 and len(chunk_s) == 32

        other = _create_project(app, world["project_dir"], title="别的作品")
        wrong_url = ready["first"]["previewUrl"].replace(f"/projects/{pid}/", f"/projects/{other['id']}/")
        status_404, _, _ = _http_raw(server.server_port, wrong_url, headers={"Cookie": headers["Cookie"]})
        assert status_404 == 404
    finally:
        _stop_server(server, worker)


def test_cuts_and_refining_guard_and_script_changed(tmp_path, monkeypatch):
    world = _setup_world(tmp_path, monkeypatch, take_count=2)
    provider = _FakeProvider()
    server, app, worker = _start_server(world, provider=provider)
    try:
        headers = _browser_headers(server)
        proj = _create_project(app, world["project_dir"], title="改剪点测试")
        pid = proj["id"]
        _write_handoff(world, proj, job_id="job_cuts_001")

        asking = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "asking" else None)(
                _speech_show(server, headers, pid)
            ),
            timeout=15,
        )
        cli._request(server.server_port, "/api/desk/run/asks.decide",
                     body={"askId": asking["ask"]["askId"], "decision": "approve"}, headers=headers)
        ready = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" else None)(
                _speech_show(server, headers, pid)
            ),
            timeout=30,
        )
        assert len(ready["cuts"]) >= 1
        cut_ids = [c["id"] for c in ready["cuts"][:2]]
        items = [{"id": cid, "do": "keep"} for cid in cut_ids]

        # Unknown cut ID -> 422.
        c_unk, r_unk = cli._request(
            server.server_port, "/api/desk/run/speech.cuts",
            body={"projectId": pid, "runId": ready["runId"], "version": 1, "items": [{"id": "no_such", "do": "keep"}]},
            headers=headers,
        )
        assert c_unk == 422 and r_unk["error"]["code"] == "cut_unknown"

        # Valid recut -> version 2, old project archived in editor-v1.
        c_cut, r_cut = cli._request(
            server.server_port, "/api/desk/run/speech.cuts",
            body={"projectId": pid, "runId": ready["runId"], "version": 1, "items": items},
            headers=headers,
        )
        assert c_cut == 200 and r_cut["data"]["state"] == "building"

        ready2 = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" and r[1]["data"]["version"] == 2 else None)(
                _speech_show(server, headers, pid)
            ),
            timeout=30,
        )
        digest = hashlib.sha256(b"job_cuts_001").hexdigest()[:32]
        run_dir = world["workspace_dir"] / "runs" / digest
        assert (run_dir / "editor-v1" / "concat-project" / "concat.json").is_file()
        assert (run_dir / "editor" / "concat-project" / "concat.json").is_file()
        assert ready2["version"] == 2

        # Stale version -> 409.
        c_stale, r_stale = cli._request(
            server.server_port, "/api/desk/run/speech.cuts",
            body={"projectId": pid, "runId": ready["runId"], "version": 1, "items": items},
            headers=headers,
        )
        assert c_stale == 409 and r_stale["error"]["code"] == "version_changed"

        # Script edited before refining -> canRecut True.
        from studio.script_sheet import service as script_service
        desk_state = {"version": 2, "segments": [{"id": "seg_1", "text": "这是第段话。"}]}

        class _FakeDeskPort:
            def show(self, work_id: str, *, version: int | None = None):
                return {"version": desk_state["version"], "segments": [dict(s) for s in desk_state["segments"]], "versions": [], "openUrl": None}

            def save(self, work_id: str, base_version: int, edits):
                segs = [dict(s) for s in desk_state["segments"]]
                for edit in edits:
                    if edit.get("drop"):
                        segs = [s for s in segs if s["id"] != edit["id"]]
                    elif "after" in edit:
                        segs.append({"id": f"seg_{len(segs) + 1}", "text": edit["text"]})
                    elif "id" in edit and "text" in edit:
                        for s in segs:
                            if s["id"] == edit["id"]:
                                s["text"] = edit["text"]
                desk_state["version"] += 1
                desk_state["segments"] = segs
                return {"version": desk_state["version"], "segments": [dict(s) for s in segs]}

        monkeypatch.setattr(script_desk_port, "port_for", lambda _app: _FakeDeskPort())
        script_service.save_draft(app, pid, base_version=2, text="改过的第一句。\n新增一句。", actor="user")
        script_desk_sheet.flush(app, pid, force=True)
        changed = _speech_show(server, headers, pid)[1]["data"]["script"]["changed"]
        assert changed is not None and changed["toVersion"] == 3 and changed["canRecut"] is True
        assert changed["lines"]

        # Open refining -> 409 already_refining, concat.json byte-identical, canRecut False.
        proj_json = run_dir / "editor" / "concat-project" / "concat.json"
        before_bytes = proj_json.read_bytes()
        write_json_atomic(run_dir / "studio-refine.json", {"opened": True}, random_temp=True, cleanup="error")
        c_ref, r_ref = cli._request(
            server.server_port, "/api/desk/run/speech.cuts",
            body={"projectId": pid, "runId": ready["runId"], "version": 2, "items": items},
            headers=headers,
        )
        assert c_ref == 409 and r_ref["error"]["code"] == "already_refining"
        assert proj_json.read_bytes() == before_bytes
        after_show = _speech_show(server, headers, pid)[1]["data"]
        assert after_show["state"] == "refining"
        assert after_show["script"]["changed"]["canRecut"] is False
    finally:
        _stop_server(server, worker)


def test_local_script_two_takes_and_duplicate_handoff_and_cli(tmp_path, monkeypatch):
    world = _setup_world(tmp_path, monkeypatch, take_count=2)
    provider = _FakeProvider()
    server, app, worker = _start_server(world, provider=provider)
    try:
        headers = _browser_headers(server)
        agent_hdr = _agent_headers(world["state_dir"], server)
        proj = _create_project(app, world["project_dir"], title="自己写稿")
        pid = proj["id"]

        pick = _speech_show(server, headers, pid)[1]["data"]
        assert pick["line"] == "local" and pick["state"] == "pick"
        assert len(pick["candidates"]) == 2

        # CLI speech show and speech draft.
        cli_state = tmp_path / "cli-state"
        monkeypatch.setattr(cli, "_state", lambda: cli_state)
        agent_token(cli_state, "mediapilot-desk")  # ensure token exists
        # Sync server session agent token with cli_state for real loopback test.
        monkeypatch.setattr(cli, "agent_token", lambda _s, identity: agent_token(world["state_dir"], identity))
        s_code, s_body = cli._run(server.server_port, ["speech", "show", pid])
        assert s_code == 200 and s_body["ok"] is True

        d_code, d_body = cli._run(server.server_port, ["speech", "draft", pid])
        assert d_code in (422, 428)  # no takes provided yet -> 422 no_takes

        # Start local speech run with 2 takes -> 428 -> approve -> ready.
        body = {"projectId": pid, "takes": [{"name": "take-01.mp4"}, {"name": "take-02.mp4"}]}
        code, ask_resp = cli._request(server.server_port, "/api/desk/run/speech.start", body=body, headers=agent_hdr)
        assert code == 428 and ask_resp["error"]["code"] == "approval_required"
        cli._request(server.server_port, "/api/desk/run/asks.decide",
                     body={"askId": ask_resp["askId"], "decision": "approve"}, headers=headers)
        ready = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" else None)(
                _speech_show(server, headers, pid)
            ),
            timeout=30,
        )
        local_proj = world["project_dir"] / "draft-project" / "speech" / ready["runId"] / "1" / "concat-project" / "concat.json"
        assert local_proj.is_file()

        # Duplicate handoff event read twice yields only one run.
        from studio import speech
        proj2 = _create_project(app, world["project_dir"], title="重复事件")
        _write_handoff(world, proj2, job_id="job_dup_001")
        speech.scan_handoffs(app)
        speech.scan_handoffs(app)
        ledgers = list((world["state_dir"] / "speech" / proj2["id"]).glob("*.json"))
        assert len(ledgers) == 1
    finally:
        _stop_server(server, worker)


def test_unreadable_ledger_503_and_does_not_create_new_run(tmp_path, monkeypatch):
    world = _setup_world(tmp_path, monkeypatch, take_count=1)
    server, app, worker = _start_server(world, provider=_FakeProvider())
    try:
        headers = _browser_headers(server)
        proj = _create_project(app, world["project_dir"], title="坏账作品")
        pid = proj["id"]
        bad_dir = world["state_dir"] / "speech" / pid
        bad_dir.mkdir(parents=True, exist_ok=True)
        (bad_dir / "sp_0000000000000001.json").write_text('{"runId": "sp_0000', encoding="utf-8")

        _write_handoff(world, proj, job_id="job_bad_001")
        from studio import speech
        speech.scan_handoffs(app)
        assert len(list(bad_dir.glob("*.json"))) == 1

        code, body = _speech_show(server, headers, pid)
        assert code == 503 and body["error"]["code"] == "speech_unreadable"
    finally:
        _stop_server(server, worker)


def test_silent_take_still_running_idle_non_concat_and_jobs_liveness(tmp_path, monkeypatch):
    world = _setup_world(tmp_path, monkeypatch, take_count=2)
    from studio import speech
    # Speed up still_running retry interval inside this test.
    monkeypatch.setattr(speech, "STILL_RUNNING_RETRY_SECONDS", 0.05)

    # 1) Silent take #1 + poll_failed once on take #2 -> ready with silent note.
    provider = _FakeProvider(silent_indices={1}, poll_fail_once_on=2)
    server, app, worker = _start_server(world, provider=provider)
    try:
        headers = _browser_headers(server)
        proj = _create_project(app, world["project_dir"], title="静音与断网")
        _write_handoff(world, proj, job_id="job_silent_001")
        asking = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "asking" else None)(
                _speech_show(server, headers, proj["id"])
            ),
            timeout=15,
        )
        cli._request(server.server_port, "/api/desk/run/asks.decide",
                     body={"askId": asking["ask"]["askId"], "decision": "approve"}, headers=headers)
        ready = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" else None)(
                _speech_show(server, headers, proj["id"])
            ),
            timeout=30,
        )
        assert len(provider.submits) == 2  # poll_failed did NOT re-submit
        assert ready["takes"][0].get("note") == "这一段没有说话"
        assert ready["takes"][1]["state"] == "done"

        # 2) Handoff older than 7 days -> idle only, expired True, 0 extra submits.
        proj_old = _create_project(app, world["project_dir"], title="七天前")
        old_ts = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
        ev = _write_handoff(world, proj_old, job_id="job_old_001", delivered_at=old_ts)
        old_epoch = time.time() - 8 * 86400
        os.utime(ev, (old_epoch, old_epoch))
        speech.scan_handoffs(app)
        old_data = _speech_show(server, headers, proj_old["id"])[1]["data"]
        assert old_data["state"] == "idle" and old_data["desk"]["expired"] is True
        assert len(provider.submits) == 2

        # 3) Existing studio-candidates.json -> idle only.
        proj_cand = _create_project(app, world["project_dir"], title="已有成片")
        cand_dir = world["workspace_dir"] / "runs" / hashlib.sha256(b"job_cand_001").hexdigest()[:32]
        write_json_atomic(cand_dir / "studio-candidates.json", {"candidates": []}, random_temp=True, cleanup="error")
        _write_handoff(world, proj_cand, job_id="job_cand_001")
        speech.scan_handoffs(app)
        cand_data = _speech_show(server, headers, proj_cand["id"])[1]["data"]
        assert cand_data["state"] == "idle"

        # 4) Non-Concat: 1 take writes native-suggest.json + gate release; 2 takes -> 422 editor_one_take_only.
        proj_nc1 = _create_project(app, world["project_dir"], title="非Concat一段", editor="otio_kdenlive")
        _write_handoff(world, proj_nc1, job_id="job_nc_1", editor="otio_kdenlive", takes=world["takes"][:1])
        speech.scan_handoffs(app)
        nc1_dir = world["workspace_dir"] / "runs" / hashlib.sha256(b"job_nc_1").hexdigest()[:32]
        assert (nc1_dir / "native-suggest.json").is_file()
        assert read_gate(selection_root(world["media_root"]), "job_nc_1")["state"] == "release"

        proj_nc2 = _create_project(app, world["project_dir"], title="非Concat多段", editor="otio_kdenlive")
        agent_hdr = _agent_headers(world["state_dir"], server)
        c_nc2, r_nc2 = cli._request(
            server.server_port, "/api/desk/run/speech.start",
            body={"projectId": proj_nc2["id"], "takes": [{"name": "take-01.mp4"}, {"name": "take-02.mp4"}]},
            headers=agent_hdr,
        )
        assert c_nc2 == 422 and r_nc2["error"]["code"] == "editor_one_take_only"

        # 5) jobs.show_job marks dead-owner speech job as interrupted.
        dead = jobs.start_job(
            app, kind="speech", inputRevision=1, key="dead-speech", jobId="sp_dead_job",
            owner={"pid": 999999}, stepReceipt={"state": "running", "step": "words"},
        )
        assert dead["state"] == "running"
        record_path = world["state_dir"] / "desk-jobs" / "sp_dead_job.json"
        rec = json.loads(record_path.read_text(encoding="utf-8"))
        rec["owner"] = {"pid": 999999, "startedAt": "not-alive"}
        write_json_atomic(record_path, rec, random_temp=True, cleanup="error")
        assert jobs.show_job(app, "sp_dead_job")["state"] == "interrupted"
    finally:
        _stop_server(server, worker)


def _crash_worker_script(mode: str) -> str:
    return f"""
import json, os, sys, threading, time
from pathlib import Path
sys.path.insert(0, {str(SYSTEM)!r})
sys.path.insert(0, {str(SCRIPTS)!r})
from atomic_write import write_json_atomic
from creative import spoken_batch_roughcut as batch
from studio.server import serve

class _MemMCP:
    def __init__(self, *a, **k):
        self.media, self.clips, self.tracks, self.durations = [], [], [{{"id": "v", "index": 0}}], {{}}
    def __enter__(self): return self
    def __exit__(self, *a): pass
    def call(self, tool, args, **k):
        if tool == "project_create":
            v = args["video"]
            self.fps, self.width, self.height = v["rateNum"] / v["rateDen"], v["width"], v["height"]
            (Path(args["location"]) / args["name"]).mkdir(parents=True, exist_ok=True)
            return {{"timeline": {{"tracks": self.tracks}}}}
        if tool == "media_import":
            info = batch.probe_media(Path(args["file"]))
            v = next(s for s in info["streams"] if s["codec_type"] == "video")
            dur = float(v.get("duration") or info["format"]["duration"])
            mid = str(len(self.media))
            self.media.append({{"id": mid, "path": args["file"], "duration": dur}})
            self.durations[mid] = dur
            return {{"createdId": mid, "media": self.media}}
        if tool == "clip_add":
            dur = self.durations[args["mediaId"]]
            self.clips.append({{"kind": "video", "track": args["trackId"], "media": args["mediaId"], "sourceStart": 0.0, "start": args["start"], "end": args["start"] + dur}})
            return {{"createdId": str(len(self.clips) - 1)}}
        if tool == "clip_trim":
            c = self.clips[int(args["clipId"])]
            c[args["edge"]] += args["delta"]
            if args["edge"] == "start": c["sourceStart"] += args["delta"]
        elif tool == "clips_move":
            for m in args["moves"]:
                c = self.clips[int(m["clipId"])]
                c["end"] += m["start"] - c["start"]
                c["start"] = m["start"]
        elif tool == "captions_add":
            self.tracks.append({{"id": "text", "index": 1}})
            self.clips.extend(dict(c, kind="text", track="text") for c in args["captions"])
        elif tool == "project_save":
            for c in self.clips:
                if c["kind"] == "video": c["duration"] = c["end"] - c["start"]
            st = {{"project": {{"fps": self.fps, "width": self.width, "height": self.height}}, "media": self.media,
                  "timeline": {{"tracks": self.tracks, "clips": self.clips, "duration": max((c["end"] for c in self.clips), default=0.0)}}}}
            write_json_atomic(Path(args["path"]) / "concat.json", st, random_temp=True, cleanup="error")
        elif tool in ("timeline_read", "project_open"):
            return json.loads((Path(args["path"]) / "concat.json").read_text(encoding="utf-8"))
        return {{}}

batch.concat_adapter._require_app = lambda app: None
batch.concat_adapter.ConcatMCP = _MemMCP

state_dir = Path(os.environ["TEST_STATE_DIR"])
marker_dir = Path(os.environ["TEST_MARKER_DIR"])
submits_file = marker_dir / "submits.json"
lock = threading.Lock()

class FileProvider:
    name = "fake_asr"
    api_key = "sk-test-secret"
    def submit(self, audio_path, *, language=None):
        with lock:
            rows = json.loads(submits_file.read_text()) if submits_file.exists() else []
            tid = f"ftask_{{len(rows) + 1}}"
            rows.append(tid)
            write_json_atomic(submits_file, rows, random_temp=True, cleanup="error")
            return tid
    def fetch(self, task_id, *, language=None, should_stop=None):
        if {mode!r} == "take3" and task_id == "ftask_3":
            write_json_atomic(marker_dir / "hit.json", {{"task": task_id}}, random_temp=True, cleanup="error")
            time.sleep(30)
        words = [
            {{"text": "这", "start": 0.1, "end": 0.35}},
            {{"text": "是", "start": 0.35, "end": 0.6}},
            {{"text": "第", "start": 0.6, "end": 0.85}},
            {{"text": "段", "start": 0.85, "end": 1.05}},
            {{"text": "话", "start": 2.0, "end": 2.35}},
            {{"text": "。", "start": 2.35, "end": 2.5}},
        ]
        return {{"provider": self.name, "language": "zh", "segments": [{{"id": 0, "start_sec": 0.1, "end_sec": 2.5, "text": "这是第段话。", "words": words}}], "words": words}}

if {mode!r} == "build":
    def slow_build(self, *, edl_path, output_dir, **k):
        (Path(output_dir) / "concat-project").mkdir(parents=True, exist_ok=True)
        (Path(output_dir) / "concat-project" / "partial.tmp").write_text("half", encoding="utf-8")
        write_json_atomic(marker_dir / "hit.json", {{"build": True}}, random_temp=True, cleanup="error")
        time.sleep(30)
    batch.concat_adapter.Backend.generate_from_edl = slow_build

server = serve(state_dir=state_dir, host="127.0.0.1", port=0)
app = next(
    cell.cell_contents
    for cell in server.RequestHandlerClass._write_request.__closure__
    if hasattr(cell.cell_contents, "direct_video")
)
app.speech_provider = FileProvider()
t = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
t.start()
cookie = server.desk_sessions.exchange(server.desk_sessions.link.split("#")[1]).split(";")[0]
write_json_atomic(marker_dir / "ready.json", {{"port": server.server_port, "origin": server.desk_sessions.origin, "cookie": cookie}}, random_temp=True, cleanup="error")
time.sleep(60)
"""


@pytest.mark.parametrize("mode", ["take3", "build"])
def test_kill9_and_restart_resumes_cleanly(tmp_path, monkeypatch, mode):
    world = _setup_world(tmp_path, monkeypatch, take_count=6)
    marker_dir = tmp_path / f"markers-{mode}"
    marker_dir.mkdir()
    submits_file = marker_dir / "submits.json"

    # Pre-seed project and handoff before launching subprocess so watcher picks it up immediately.
    s0, app0, w0 = _start_server(world, provider=_FakeProvider())
    try:
        proj = _create_project(app0, world["project_dir"], title=f"崩溃-{mode}")
        pid = proj["id"]
        _write_handoff(world, proj, job_id=f"job_kill9_{mode}")
    finally:
        _stop_server(s0, w0)

    env = {
        **os.environ,
        "LOCAL_MEDIA_ROOT": str(world["media_root"]),
        "MUSIC_LIBRARY_ROOT": str(world["music_root"]),
        "TEST_STATE_DIR": str(world["state_dir"]),
        "TEST_MARKER_DIR": str(marker_dir),
    }
    proc = subprocess.Popen([sys.executable, "-c", _crash_worker_script(mode)], env=env)
    try:
        info = _wait_for(lambda: json.loads((marker_dir / "ready.json").read_text()) if (marker_dir / "ready.json").exists() else None, timeout=20)
        port = info["port"]
        cookie = info["cookie"]
        csrf = cli._request(port, "/api/bootstrap")[1]["csrfToken"]
        headers = {"X-Content-OS-CSRF": csrf, "Cookie": cookie, "Origin": info["origin"], "Content-Type": "application/json"}

        asking = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "asking" else None)(
                cli._request(port, "/api/desk/run/speech.show", body={"projectId": pid}, headers=headers)
            ),
            timeout=20,
        )
        cli._request(port, "/api/desk/run/asks.decide", body={"askId": asking["ask"]["askId"], "decision": "approve"}, headers=headers)
        _wait_for(lambda: (marker_dir / "hit.json").exists(), timeout=30)
        os.kill(proc.pid, signal.SIGKILL)
        proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)

    # Restart a fresh Studio instance using the same file-backed submit counter.
    class _RestartProvider(_FakeProvider):
        def submit(self, audio_path: Path, *, language=None) -> str:
            with self.lock:
                rows = json.loads(submits_file.read_text()) if submits_file.exists() else []
                tid = f"ftask_{len(rows) + 1}"
                rows.append(tid)
                write_json_atomic(submits_file, rows, random_temp=True, cleanup="error")
                return tid

    provider2 = _RestartProvider()
    server2, app2, worker2 = _start_server(world, provider=provider2)
    try:
        headers2 = _browser_headers(server2)
        last_show: dict = {}

        def _poll_ready():
            code, body = _speech_show(server2, headers2, pid)
            data = body.get("data") if isinstance(body, dict) else None
            last_show["status"] = code
            last_show["state"] = data.get("state") if isinstance(data, dict) else None
            last_show["fail"] = data.get("fail") if isinstance(data, dict) else None
            if code == 200 and isinstance(data, dict) and data.get("state") == "ready":
                return data
            return None

        try:
            ready = _wait_for(_poll_ready, timeout=40)
        except AssertionError as exc:
            raise AssertionError(
                f"{exc}; last_state={last_show.get('state')!r}, "
                f"last_fail={last_show.get('fail')!r} (status={last_show.get('status')!r})"
            ) from exc
        total_submits = json.loads(submits_file.read_text())
        assert len(total_submits) == 6, total_submits
        digest = hashlib.sha256(f"job_kill9_{mode}".encode()).hexdigest()[:32]
        run_dir = world["workspace_dir"] / "runs" / digest
        complete = [p for p in run_dir.rglob("concat.json") if p.is_file()]
        assert len(complete) == 1
        assert (run_dir / "editor" / "concat-project" / "concat.json").is_file()
        assert (run_dir / "editor" / "first.json").is_file()
        assert ready["version"] == 1
    finally:
        _stop_server(server2, worker2)


def test_retry_after_build_failure_does_not_respend_and_maps_error_codes(tmp_path, monkeypatch):
    import errno
    from edit_backends.interface import BackendError
    from studio import speech

    # Error classification and log redaction checks.
    assert speech._classify_build_error(FileNotFoundError("/secret/take.mp4"))[1] == "source_missing"
    assert speech._classify_build_error(OSError(errno.ENOSPC, "no space"))[1] == "disk_full"
    assert speech._classify_build_error(BackendError("concat_app_missing"))[1] == "editor_unavailable"
    assert speech._classify_build_error(ValueError("bad word alignment"))[1] == "transcript_mismatch"
    for exc in (
        FileNotFoundError("/secret/take.mp4"),
        OSError(errno.ENOSPC, "no space"),
        BackendError("concat_app_missing"),
        ValueError("bad word alignment"),
    ):
        _, code, reason, next_action, _ = speech._classify_build_error(exc)
        assert code != "build_failed"
        assert reason and next_action
    redacted = speech._redact_text("boom /Users/demo/media/take-01.mp4 秘密口播词", script_text="秘密口播词")
    assert "/Users/demo/media/take-01.mp4" not in redacted
    assert "秘密口播词" not in redacted

    # End-to-end: build fails with Concat unavailable -> retry via speech.start -> 0 new cloud calls.
    world = _setup_world(tmp_path, monkeypatch, take_count=2)
    provider = _FakeProvider()
    orig_gen = batch.concat_adapter.Backend.generate_from_edl

    def fail_concat(self, *args, **kwargs):
        raise BackendError("concat_app_missing")

    monkeypatch.setattr(batch.concat_adapter.Backend, "generate_from_edl", fail_concat)
    server, app, worker = _start_server(world, provider=provider)
    try:
        headers = _browser_headers(server)
        agent_hdr = _agent_headers(world["state_dir"], server)
        proj = _create_project(app, world["project_dir"], title="建工程失败不重付")
        pid = proj["id"]
        _write_handoff(world, proj, job_id="job_retry_free_001")

        asking = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "asking" else None)(
                _speech_show(server, headers, pid)
            ),
            timeout=15,
        )
        cli._request(server.server_port, "/api/desk/run/asks.decide",
                     body={"askId": asking["ask"]["askId"], "decision": "approve"}, headers=headers)

        failed = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "failed" else None)(
                _speech_show(server, headers, pid)
            ),
            timeout=30,
        )
        assert failed["fail"]["code"] == "editor_unavailable"
        assert failed["fail"]["reason"] and failed["reason"] == failed["fail"]["reason"]
        assert failed["fail"]["next"]
        assert failed["fail"]["canRetry"] is True
        assert failed["fail"]["mayDoubleCharge"] is False
        submits_after_fail = len(provider.submits)
        fetches_after_fail = len(provider.fetches)
        assert submits_after_fail == 2 and fetches_after_fail == 2

        # Restore Concat double and retry via speech.start (must be free and make 0 ASR calls).
        monkeypatch.setattr(batch.concat_adapter.Backend, "generate_from_edl", orig_gen)
        code, retry_resp = cli._request(
            server.server_port,
            "/api/desk/run/speech.start",
            body={"projectId": pid, "runId": failed["runId"]},
            headers=agent_hdr,
        )
        assert code == 200, retry_resp

        ready = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" else None)(
                _speech_show(server, headers, pid)
            ),
            timeout=30,
        )
        assert len(provider.submits) == submits_after_fail
        assert len(provider.fetches) == fetches_after_fail
        assert ready["version"] == 1
        assert ready["first"]["previewUrl"]
    finally:
        _stop_server(server, worker)


def test_script_unreadable_and_empty_fail_before_quote_and_spend(tmp_path, monkeypatch):
    from studio import speech
    from studio.desk import runtime as desk_runtime

    world = _setup_world(tmp_path, monkeypatch, take_count=2)
    provider = _FakeProvider()
    quote_calls = []
    orig_quote = speech_job.quote
    monkeypatch.setattr(speech_job, "quote", lambda *a, **k: (quote_calls.append(1), orig_quote(*a, **k))[1])

    server, app, worker = _start_server(world, provider=provider)
    try:
        headers = _browser_headers(server)
        agent_hdr = _agent_headers(world["state_dir"], server)

        # 1) Local project with truly empty script -> 422 script_empty, 0 quotes, 0 submits.
        proj_empty = app.store.create_project(title="空稿子", local_workspace=str(world["project_dir"]))
        c_emp, r_emp = cli._request(
            server.server_port,
            "/api/desk/run/speech.start",
            body={"projectId": proj_empty["id"], "takes": [{"name": "take-01.mp4"}]},
            headers=agent_hdr,
        )
        assert c_emp == 422 and r_emp["error"]["code"] == "script_empty"
        assert "还没有口播稿" in r_emp["error"]["message"]
        assert quote_calls == [] and provider.submits == []

        # 2) Desk project whose handoff descriptor is missing -> skip this round (no ledger, no gate), 0 quotes, 0 submits.
        proj_bad = _create_project(app, world["project_dir"], title="稿子读不到-desk")
        _write_handoff(world, proj_bad, job_id="job_unreadable_script")
        (world["workspace_dir"] / "video-inputs" / "job_unreadable_script" / "video.json").unlink()
        speech.scan_handoffs(app)
        assert speech._list_project_ledgers(app, proj_bad["id"]) == []
        assert read_gate(selection_root(world["media_root"]), "job_unreadable_script") is None
        c_bad, r_bad = _speech_show(server, headers, proj_bad["id"])
        assert c_bad == 503 and r_bad["error"]["code"] == "script_unreadable"
        assert quote_calls == [] and provider.submits == []

        # 3) Local project when read_sheet raises OSError -> 503 script_unreadable, 0 quotes, 0 submits.
        proj_err = _create_project(app, world["project_dir"], title="稿子读不到-local")
        orig_read = script_service.read_sheet
        monkeypatch.setattr(
            script_service,
            "read_sheet",
            lambda a, pid, page="script": (_ for _ in ()).throw(OSError("disk hiccup"))
            if pid == proj_err["id"]
            else orig_read(a, pid, page),
        )
        c_unr, r_unr = cli._request(
            server.server_port,
            "/api/desk/run/speech.start",
            body={"projectId": proj_err["id"], "takes": [{"name": "take-01.mp4"}]},
            headers=agent_hdr,
        )
        assert c_unr == 503 and r_unr["error"]["code"] == "script_unreadable"
        assert "读不到" in r_unr["error"]["message"]
        assert quote_calls == [] and provider.submits == []

        # 4) Desk project with empty script -> skip this round (no ledger, no gate), 0 quotes, 0 submits.
        proj_demp = app.store.create_project(title="交稿空稿子", local_workspace=str(world["project_dir"]))
        _write_handoff(world, proj_demp, job_id="job_empty_script", script_segments=[])
        speech.scan_handoffs(app)
        data_demp = _speech_show(server, headers, proj_demp["id"])[1]["data"]
        assert data_demp["runId"] is None
        assert data_demp["fail"] is None
        assert read_gate(selection_root(world["media_root"]), "job_empty_script") is None
        assert quote_calls == [] and provider.submits == []
    finally:
        _stop_server(server, worker)


def test_stop_during_words_sound_and_build(tmp_path, monkeypatch):
    from creative import speech_first
    from studio import speech

    # A) Stop while take #2 fetch hangs: <1s response, <5s stopped, take #3 never submitted; restart skips 1 & 2.
    world = _setup_world(tmp_path / "words", monkeypatch, take_count=4)
    take2_entered = threading.Event()
    release_take2 = threading.Event()

    class _HangTake2Provider(_FakeProvider):
        def fetch(self, task_id: str, *, language=None, should_stop=None):
            if task_id == "task_2" and not release_take2.is_set():
                take2_entered.set()
                while not release_take2.is_set():
                    if should_stop is not None and should_stop():
                        raise TranscriptionError("stopped", code="stopped")
                    time.sleep(0.02)
            return super().fetch(task_id, language=language, should_stop=should_stop)

    provider = _HangTake2Provider()
    server, app, worker = _start_server(world, provider=provider)
    try:
        headers = _browser_headers(server)
        agent_hdr = _agent_headers(world["state_dir"], server)
        proj = _create_project(app, world["project_dir"], title="停在转写")
        pid = proj["id"]
        _write_handoff(world, proj, job_id="job_stop_words")
        asking = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "asking" else None)(
                _speech_show(server, headers, pid)
            ),
            timeout=15,
        )
        cli._request(server.server_port, "/api/desk/run/asks.decide",
                     body={"askId": asking["ask"]["askId"], "decision": "approve"}, headers=headers)
        assert take2_entered.wait(timeout=20)
        limit = _response_limit(server, headers, pid)
        t0 = time.monotonic()
        c_stop, r_stop = cli._request(
            server.server_port, "/api/desk/run/speech.stop",
            body={"projectId": pid, "runId": asking["runId"]},
            headers=headers,
        )
        assert c_stop == 200
        assert (time.monotonic() - t0) < limit
        stopped = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "stopped" else None)(
                _speech_show(server, headers, pid)
            ),
            timeout=5,
        )
        assert len(provider.submits) == 2
        assert stopped["state"] == "stopped"

        # Resume: already-approved run proceeds directly with no second 428; take 1 (done) and take 2 (submitted) must NOT be re-submitted.
        release_take2.set()
        c_go, r_go = cli._request(
            server.server_port, "/api/desk/run/speech.start",
            body={"projectId": pid, "runId": asking["runId"]},
            headers=agent_hdr,
        )
        assert c_go == 200, r_go
        ready = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" else None)(
                _speech_show(server, headers, pid)
            ),
            timeout=30,
        )
        assert ready["state"] == "ready"
        assert len(provider.submits) == 4
    finally:
        release_take2.set()
        _stop_server(server, worker)

    # B) Stop during prepare_sound: <1s response, <5s stopped.
    world_s = _setup_world(tmp_path / "sound", monkeypatch, take_count=2)
    sound_entered = threading.Event()
    orig_prep = speech_job.prepare_sound

    def slow_prep(take, out_dir, should_stop=None):
        sound_entered.set()
        res = orig_prep(take, out_dir, should_stop=should_stop)
        time.sleep(0.2)
        return res

    monkeypatch.setattr(speech_job, "prepare_sound", slow_prep)
    s_s, app_s, w_s = _start_server(world_s, provider=_FakeProvider())
    try:
        hdr_s = _browser_headers(s_s)
        proj_s = _create_project(app_s, world_s["project_dir"], title="停在取声")
        limit_s = _response_limit(s_s, hdr_s, proj_s["id"])
        _write_handoff(world_s, proj_s, job_id="job_stop_sound")
        assert sound_entered.wait(timeout=15)
        run_info = _speech_show(s_s, hdr_s, proj_s["id"])[1]["data"]
        t0 = time.monotonic()
        c_st, _ = cli._request(
            s_s.server_port, "/api/desk/run/speech.stop",
            body={"projectId": proj_s["id"], "runId": run_info["runId"]},
            headers=hdr_s,
        )
        assert c_st == 200 and (time.monotonic() - t0) < limit_s
        _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "stopped" else None)(
                _speech_show(s_s, hdr_s, proj_s["id"])
            ),
            timeout=5,
        )
    finally:
        _stop_server(s_s, w_s)
    monkeypatch.setattr(speech_job, "prepare_sound", orig_prep)

    # C) Stop during build_first: <1s response, <5s stopped.
    world_b = _setup_world(tmp_path / "build", monkeypatch, take_count=2)
    build_entered = threading.Event()

    def hang_build(*args, should_stop=None, **kwargs):
        build_entered.set()
        while True:
            if should_stop is not None and should_stop():
                raise batch.BatchError("stopped")
            time.sleep(0.02)

    monkeypatch.setattr(speech_first, "build_first", hang_build)
    s_b, app_b, w_b = _start_server(world_b, provider=_FakeProvider())
    try:
        hdr_b = _browser_headers(s_b)
        proj_b = _create_project(app_b, world_b["project_dir"], title="停在建工程")
        _write_handoff(world_b, proj_b, job_id="job_stop_build")
        asking_b = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "asking" else None)(
                _speech_show(s_b, hdr_b, proj_b["id"])
            ),
            timeout=15,
        )
        cli._request(s_b.server_port, "/api/desk/run/asks.decide",
                     body={"askId": asking_b["ask"]["askId"], "decision": "approve"}, headers=hdr_b)
        assert build_entered.wait(timeout=20)
        limit_b = _response_limit(s_b, hdr_b, proj_b["id"])
        t0 = time.monotonic()
        c_stb, _ = cli._request(
            s_b.server_port, "/api/desk/run/speech.stop",
            body={"projectId": proj_b["id"], "runId": asking_b["runId"]},
            headers=hdr_b,
        )
        assert c_stb == 200 and (time.monotonic() - t0) < limit_b
        _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "stopped" else None)(
                _speech_show(s_b, hdr_b, proj_b["id"])
            ),
            timeout=5,
        )
    finally:
        _stop_server(s_b, w_b)


def test_concurrent_show_500_and_cuts_409_while_running(tmp_path, monkeypatch):
    world = _setup_world(tmp_path, monkeypatch, take_count=6)
    first_entered = threading.Event()

    class _SlowProvider(_FakeProvider):
        def fetch(self, task_id: str, *, language=None, should_stop=None):
            first_entered.set()
            time.sleep(0.15)
            return super().fetch(task_id, language=language, should_stop=should_stop)

    server, app, worker = _start_server(world, provider=_SlowProvider())
    try:
        headers = _browser_headers(server)
        proj = _create_project(app, world["project_dir"], title="并发读500")
        pid = proj["id"]
        _write_handoff(world, proj, job_id="job_show_500")
        asking = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "asking" else None)(
                _speech_show(server, headers, pid)
            ),
            timeout=15,
        )
        limit = _response_limit(server, headers, pid)
        cli._request(server.server_port, "/api/desk/run/asks.decide",
                     body={"askId": asking["ask"]["askId"], "decision": "approve"}, headers=headers)
        assert first_entered.wait(timeout=15)

        # Immediately issuing speech.cuts while running returns 409 without blocking.
        t_cut = time.monotonic()
        c_cut, r_cut = cli._request(
            server.server_port, "/api/desk/run/speech.cuts",
            body={"projectId": pid, "runId": asking["runId"], "version": 1, "items": [{"id": "c1", "do": "keep"}]},
            headers=headers,
        )
        assert c_cut == 409 and r_cut["error"]["code"] == "already_running"
        assert (time.monotonic() - t_cut) < limit

        seen_done: list[int] = []
        for _ in range(500):
            t0 = time.monotonic()
            code, resp = _speech_show(server, headers, pid)
            assert (time.monotonic() - t0) < limit
            assert code == 200
            prog = resp["data"].get("progress")
            if isinstance(prog, dict) and prog.get("step") == "words":
                seen_done.append(int(prog.get("done") or 0))
        assert seen_done and max(seen_done) > min(seen_done)
        _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" else None)(
                _speech_show(server, headers, pid)
            ),
            timeout=30,
        )
    finally:
        _stop_server(server, worker)


def test_ack_double_consumed_once_on_kill9(tmp_path, monkeypatch):
    world = _setup_world(tmp_path, monkeypatch, take_count=1)
    marker_dir = tmp_path / "markers-ackdouble"
    marker_dir.mkdir()
    submits_file = marker_dir / "submits.json"

    s0, app0, w0 = _start_server(world, provider=_FakeProvider())
    try:
        proj = _create_project(app0, world["project_dir"], title="双倍只用一次")
        pid = proj["id"]
        _write_handoff(world, proj, job_id="job_ack_once")
        from studio import speech
        speech.scan_handoffs(app0)
        ledger = speech._latest_run(app0, pid)
        assert ledger is not None
        tkey = ledger["takes"][0]["takeKey"]
        # Seed an unknown receipt so retry requires explicit ackDoubleCharge.
        write_json_atomic(
            world["state_dir"] / "speech-asr" / f"{tkey}.json",
            {
                "schema": 1, "key": tkey, "sha256": ledger["takes"][0]["sha256"],
                "startMs": None, "endMs": None, "model": "fun-asr", "state": "unknown",
                "taskId": None, "seconds": ledger["takes"][0]["seconds"], "cost": 0.01,
                "submittedAt": datetime.now(timezone.utc).isoformat(), "doneAt": None, "error": "submit_unknown",
            },
            random_temp=True, cleanup="error", mode=0o600,
        )
    finally:
        _stop_server(s0, w0)

    worker_code = f"""
import json, os, sys, threading, time
from pathlib import Path
sys.path.insert(0, {str(SYSTEM)!r})
sys.path.insert(0, {str(SCRIPTS)!r})
from atomic_write import write_json_atomic
from studio.server import serve

state_dir = Path(os.environ["TEST_STATE_DIR"])
marker_dir = Path(os.environ["TEST_MARKER_DIR"])
submits_file = marker_dir / "submits.json"

class HangSubmitProvider:
    name = "fake_asr"
    api_key = "sk-test-secret"
    def submit(self, audio_path, *, language=None):
        rows = json.loads(submits_file.read_text()) if submits_file.exists() else []
        rows.append(f"s_{{len(rows) + 1}}")
        write_json_atomic(submits_file, rows, random_temp=True, cleanup="error")
        write_json_atomic(marker_dir / "hit.json", {{"submitted": len(rows)}}, random_temp=True, cleanup="error")
        time.sleep(30)
    def fetch(self, task_id, *, language=None, should_stop=None):
        raise RuntimeError("unreachable")

server = serve(state_dir=state_dir, host="127.0.0.1", port=0)
app = next(cell.cell_contents for cell in server.RequestHandlerClass._write_request.__closure__ if hasattr(cell.cell_contents, "direct_video"))
app.speech_provider = HangSubmitProvider()
threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
cookie = server.desk_sessions.exchange(server.desk_sessions.link.split("#")[1]).split(";")[0]
write_json_atomic(marker_dir / "ready.json", {{"port": server.server_port, "origin": server.desk_sessions.origin, "cookie": cookie}}, random_temp=True, cleanup="error")
time.sleep(60)
"""
    env = {
        **os.environ,
        "LOCAL_MEDIA_ROOT": str(world["media_root"]),
        "MUSIC_LIBRARY_ROOT": str(world["music_root"]),
        "TEST_STATE_DIR": str(world["state_dir"]),
        "TEST_MARKER_DIR": str(marker_dir),
    }
    proc = subprocess.Popen([sys.executable, "-c", worker_code], env=env)
    try:
        info = _wait_for(lambda: json.loads((marker_dir / "ready.json").read_text()) if (marker_dir / "ready.json").exists() else None, timeout=20)
        port = info["port"]
        csrf = cli._request(port, "/api/bootstrap")[1]["csrfToken"]
        headers = {"X-Content-OS-CSRF": csrf, "Cookie": info["cookie"], "Origin": info["origin"], "Content-Type": "application/json"}
        agent_hdr = {
            "Authorization": f"Bearer {agent_token(world['state_dir'], 'mediapilot-desk')}",
            "X-Desk-Agent": "mediapilot-desk",
            "X-Content-OS-CSRF": csrf,
            "Content-Type": "application/json",
        }
        c_ask, r_ask = cli._request(
            port, "/api/desk/run/speech.start",
            body={"projectId": pid, "runId": ledger["runId"], "ackDoubleCharge": True},
            headers=agent_hdr,
        )
        assert c_ask == 428, r_ask
        cli._request(port, "/api/desk/run/asks.decide", body={"askId": r_ask["askId"], "decision": "approve"}, headers=headers)
        _wait_for(lambda: (marker_dir / "hit.json").exists(), timeout=20)
        os.kill(proc.pid, signal.SIGKILL)
        proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)

    # Restart: ackDouble must NOT be reused -> 0 extra submits and charge_unknown.
    class _NoSecondSubmit(_FakeProvider):
        def submit(self, audio_path: Path, *, language=None) -> str:
            rows = json.loads(submits_file.read_text()) if submits_file.exists() else []
            rows.append(f"bad_{len(rows) + 1}")
            write_json_atomic(submits_file, rows, random_temp=True, cleanup="error")
            raise AssertionError("ackDouble was reused after kill -9!")

    s2, app2, w2 = _start_server(world, provider=_NoSecondSubmit())
    try:
        hdr2 = _browser_headers(s2)
        failed = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "failed" else None)(
                _speech_show(s2, hdr2, pid)
            ),
            timeout=20,
        )
        assert failed["fail"]["code"] == "charge_unknown"
        assert failed["takes"][0]["state"] == "unknown"
        assert len(json.loads(submits_file.read_text())) == 1
    finally:
        _stop_server(s2, w2)


def test_build_swap_kill9_restores_v1_on_failed_rebuild(tmp_path, monkeypatch):
    from creative import speech_first

    world = _setup_world(tmp_path, monkeypatch, take_count=2)
    marker_dir = tmp_path / "markers-swap"
    marker_dir.mkdir()

    s0, app0, w0 = _start_server(world, provider=_FakeProvider())
    try:
        hdr0 = _browser_headers(s0)
        proj = _create_project(app0, world["project_dir"], title="建二版崩溃恢复")
        pid = proj["id"]
        _write_handoff(world, proj, job_id="job_swap_v1")
        asking = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "asking" else None)(
                _speech_show(s0, hdr0, pid)
            ),
            timeout=15,
        )
        cli._request(s0.server_port, "/api/desk/run/asks.decide",
                     body={"askId": asking["ask"]["askId"], "decision": "approve"}, headers=hdr0)
        ready1 = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" else None)(
                _speech_show(s0, hdr0, pid)
            ),
            timeout=30,
        )
        digest = hashlib.sha256(b"job_swap_v1").hexdigest()[:32]
        editor_json = world["workspace_dir"] / "runs" / digest / "editor" / "concat-project" / "concat.json"
        v1_bytes = editor_json.read_bytes()
        cut_id = ready1["cuts"][0]["id"]
    finally:
        _stop_server(s0, w0)

    worker_code = f"""
import json, os, sys, threading, time
from pathlib import Path
sys.path.insert(0, {str(SYSTEM)!r})
sys.path.insert(0, {str(SCRIPTS)!r})
from atomic_write import write_json_atomic
from creative import speech_first
from studio.server import serve

marker_dir = Path(os.environ["TEST_MARKER_DIR"])
def partial_build(*args, output_dir, **kwargs):
    p = Path(output_dir) / "concat-project"
    p.mkdir(parents=True, exist_ok=True)
    (p / "half.tmp").write_text("incomplete", encoding="utf-8")
    write_json_atomic(marker_dir / "hit.json", {{"v2_started": True}}, random_temp=True, cleanup="error")
    time.sleep(30)

speech_first.build_first = partial_build
server = serve(state_dir=Path(os.environ["TEST_STATE_DIR"]), host="127.0.0.1", port=0)
threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
cookie = server.desk_sessions.exchange(server.desk_sessions.link.split("#")[1]).split(";")[0]
write_json_atomic(marker_dir / "ready.json", {{"port": server.server_port, "origin": server.desk_sessions.origin, "cookie": cookie}}, random_temp=True, cleanup="error")
time.sleep(60)
"""
    env = {
        **os.environ,
        "LOCAL_MEDIA_ROOT": str(world["media_root"]),
        "MUSIC_LIBRARY_ROOT": str(world["music_root"]),
        "TEST_STATE_DIR": str(world["state_dir"]),
        "TEST_MARKER_DIR": str(marker_dir),
    }
    proc = subprocess.Popen([sys.executable, "-c", worker_code], env=env)
    try:
        info = _wait_for(lambda: json.loads((marker_dir / "ready.json").read_text()) if (marker_dir / "ready.json").exists() else None, timeout=20)
        port = info["port"]
        csrf = cli._request(port, "/api/bootstrap")[1]["csrfToken"]
        headers = {"X-Content-OS-CSRF": csrf, "Cookie": info["cookie"], "Origin": info["origin"], "Content-Type": "application/json"}
        c_cut, r_cut = cli._request(
            port, "/api/desk/run/speech.cuts",
            body={"projectId": pid, "runId": ready1["runId"], "version": 1, "items": [{"id": cut_id, "do": "keep"}]},
            headers=headers,
        )
        assert c_cut == 200, r_cut
        _wait_for(lambda: (marker_dir / "hit.json").exists(), timeout=20)
        os.kill(proc.pid, signal.SIGKILL)
        proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)

    # Restart and force rebuild to fail: editor MUST still hold byte-identical v1.
    def fail_build(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(speech_first, "build_first", fail_build)
    s2, app2, w2 = _start_server(world, provider=_FakeProvider())
    try:
        hdr2 = _browser_headers(s2)
        _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "failed" else None)(
                _speech_show(s2, hdr2, pid)
            ),
            timeout=20,
        )
        assert editor_json.is_file()
        assert editor_json.read_bytes() == v1_bytes
        from studio import speech
        recovered = speech._load_run(app2, pid, ready1["runId"])
        assert recovered["version"] == 1
        assert recovered["decisions"] == {}
        assert recovered.get("pendingDecisions") is None
        assert recovered.get("pendingVersion") is None
        assert recovered.get("buildSwap") is None
    finally:
        _stop_server(s2, w2)


def test_cached_file_sha256_once_and_midread_change_not_cached(tmp_path, monkeypatch):
    import media as media_mod

    # 1) Quote + start via speech.py hashes each take exactly once.
    world = _setup_world(tmp_path, monkeypatch, take_count=2)
    counts: dict[str, int] = {}
    orig_sha = media_mod.file_sha256

    def counting_sha(path, **kwargs):
        key = str(Path(path).resolve())
        counts[key] = counts.get(key, 0) + 1
        return orig_sha(path, **kwargs)

    monkeypatch.setattr(media_mod, "file_sha256", counting_sha)
    media_mod._SHA256_CACHE.clear()

    server, app, worker = _start_server(world, provider=_FakeProvider())
    try:
        headers = _browser_headers(server)
        agent_hdr = _agent_headers(world["state_dir"], server)
        proj = _create_project(app, world["project_dir"], title="指纹缓存测试")
        pid = proj["id"]
        body = {"projectId": pid, "takes": [{"name": "take-01.mp4"}, {"name": "take-02.mp4"}]}
        code, resp = cli._request(server.server_port, "/api/desk/run/speech.start", body=body, headers=agent_hdr)
        assert code == 428, resp
        for name in ("take-01.mp4", "take-02.mp4"):
            p = str((world["project_dir"] / name).resolve())
            assert counts.get(p) == 1, counts

        # 2) Mid-read size/mtime change must NOT leave the old key in cache.
        mut_file = tmp_path / "changing.bin"
        mut_file.write_bytes(b"aaaa")
        st_before = mut_file.stat()
        old_key = (str(mut_file.resolve()), st_before.st_size, st_before.st_mtime_ns, st_before.st_ino)
        first_hash = orig_sha(mut_file)
        changed_once = {"done": False}

        def mutating_sha(path, **kwargs):
            d = orig_sha(path, **kwargs)
            if not changed_once["done"] and Path(path).resolve() == mut_file.resolve():
                changed_once["done"] = True
                mut_file.write_bytes(b"bbbbbbbb")
            return d

        monkeypatch.setattr(media_mod, "file_sha256", mutating_sha)
        got1 = media_mod.cached_file_sha256(mut_file)
        assert got1 == first_hash
        assert old_key not in media_mod._SHA256_CACHE
        got2 = media_mod.cached_file_sha256(mut_file)
        assert got2 == orig_sha(mut_file)
        assert got2 != first_hash
    finally:
        _stop_server(server, worker)


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _install_fake_ffmpeg(tmp_path: Path, monkeypatch, *, name_match: str, marker: Path, skip_first: int = 0) -> Path:
    import shutil
    real_ffmpeg = shutil.which("ffmpeg")
    assert real_ffmpeg
    fake_bin = tmp_path / "fake-ffmpeg-bin"
    fake_bin.mkdir(parents=True, exist_ok=True)
    armed = marker.with_suffix(".armed")
    count_file = marker.with_suffix(".count")
    wrapper = fake_bin / "ffmpeg"
    wrapper.write_text(
        f"""#!/usr/bin/env python3
import os, sys, time
from pathlib import Path
args = sys.argv[1:]
out_arg = args[-1] if args else ""
armed = Path({str(armed)!r})
marker = Path({str(marker)!r})
count_file = Path({str(count_file)!r})
if armed.exists() and {name_match!r} in out_arg:
    n = int(count_file.read_text()) if count_file.exists() else 0
    n += 1
    count_file.write_text(str(n))
    if n > {skip_first!r}:
        if out_arg and not out_arg.startswith("-"):
            Path(out_arg).write_bytes(b"partial")
        marker.write_text(str(os.getpid()))
        time.sleep(60)
        sys.exit(0)
os.execv({real_ffmpeg!r}, [{real_ffmpeg!r}, *args])
""",
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}")
    return armed


def test_real_stop_during_prepare_sound_preview_and_sound(tmp_path, monkeypatch):
    # Case 1: Stop during real prepare_sound (no function mocks).
    world_s = _setup_world(tmp_path / "case-prep", monkeypatch, take_count=2)
    marker_s = tmp_path / "case-prep" / "prep.pid"
    armed_s = _install_fake_ffmpeg(tmp_path / "case-prep", monkeypatch, name_match="asr-sound", marker=marker_s, skip_first=1)
    armed_s.write_text("1", encoding="utf-8")
    provider_s = _FakeProvider()
    s_s, app_s, w_s = _start_server(world_s, provider=provider_s)
    try:
        hdr_s = _browser_headers(s_s)
        agent_s = _agent_headers(world_s["state_dir"], s_s)
        proj_s = _create_project(app_s, world_s["project_dir"], title="真停在取声")
        _write_handoff(world_s, proj_s, job_id="job_real_stop_prep")
        _wait_for(lambda: marker_s.exists(), timeout=15)
        pid_s = int(marker_s.read_text(encoding="utf-8").strip())
        run_info = _speech_show(s_s, hdr_s, proj_s["id"])[1]["data"]
        limit_s = _response_limit(s_s, hdr_s, proj_s["id"])
        t0 = time.monotonic()
        c_st, _ = cli._request(
            s_s.server_port, "/api/desk/run/speech.stop",
            body={"projectId": proj_s["id"], "runId": run_info["runId"]},
            headers=hdr_s,
        )
        assert c_st == 200 and (time.monotonic() - t0) < limit_s
        stopped_s = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "stopped" else None)(
                _speech_show(s_s, hdr_s, proj_s["id"])
            ),
            timeout=5,
        )
        assert not _pid_alive(pid_s)
        assert stopped_s["fail"] is None
        assert all(t["state"] != "failed" and t.get("error") != "sound_failed" for t in stopped_s["takes"])
        sound_dir = world_s["media_root"] / ".studio-speech"
        if sound_dir.exists():
            leftovers = [p for p in sound_dir.rglob("*") if p.name.startswith(".") and p.is_file()]
            assert leftovers == []
        from studio import speech
        ledger_s = speech._latest_run(app_s, proj_s["id"])
        assert ledger_s is not None
        asr_dir = speech._media_dir(app_s, proj_s["id"], ledger_s["runId"]) / "asr-sound"
        assert [p for p in asr_dir.iterdir() if p.name.startswith(".")] == []
        take1_sound = Path(ledger_s["takes"][0]["soundPath"])
        assert take1_sound.is_file()
        take1_mtime = take1_sound.stat().st_mtime_ns
        armed_s.unlink()

        c_go, r_go = cli._request(
            s_s.server_port, "/api/desk/run/speech.start",
            body={"projectId": proj_s["id"], "runId": run_info["runId"]},
            headers=agent_s,
        )
        assert c_go == 428, r_go
        cli._request(s_s.server_port, "/api/desk/run/asks.decide",
                     body={"askId": r_go["askId"], "decision": "approve"}, headers=hdr_s)
        ready_s = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" else None)(
                _speech_show(s_s, hdr_s, proj_s["id"])
            ),
            timeout=30,
        )
        assert ready_s["state"] == "ready"
        assert take1_sound.stat().st_mtime_ns == take1_mtime
        assert len(provider_s.submits) == 2
    finally:
        if armed_s.exists():
            armed_s.unlink()
        _stop_server(s_s, w_s)

    # Case 2 & Case 3: Stop during real _render_preview and real _render_sound (no function mocks).
    for case_name, match_token in (("preview", ".first."), ("sound", ".sound.")):
        base = tmp_path / f"case-{case_name}"
        world_b = _setup_world(base, monkeypatch, take_count=2)
        marker_b = base / f"{case_name}.pid"
        armed_b = _install_fake_ffmpeg(base, monkeypatch, name_match=match_token, marker=marker_b)
        provider_b = _FakeProvider()
        s_b, app_b, w_b = _start_server(world_b, provider=provider_b)
        try:
            hdr_b = _browser_headers(s_b)
            agent_b = _agent_headers(world_b["state_dir"], s_b)
            proj_b = _create_project(app_b, world_b["project_dir"], title=f"真停在{case_name}")
            _write_handoff(world_b, proj_b, job_id=f"job_real_stop_{case_name}")
            asking_b = _wait_for(
                lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "asking" else None)(
                    _speech_show(s_b, hdr_b, proj_b["id"])
                ),
                timeout=15,
            )
            armed_b.write_text("1", encoding="utf-8")
            cli._request(s_b.server_port, "/api/desk/run/asks.decide",
                         body={"askId": asking_b["ask"]["askId"], "decision": "approve"}, headers=hdr_b)
            _wait_for(lambda: marker_b.exists(), timeout=20)
            pid_b = int(marker_b.read_text(encoding="utf-8").strip())
            limit_b = _response_limit(s_b, hdr_b, proj_b["id"])
            t0 = time.monotonic()
            c_stb, _ = cli._request(
                s_b.server_port, "/api/desk/run/speech.stop",
                body={"projectId": proj_b["id"], "runId": asking_b["runId"]},
                headers=hdr_b,
            )
            assert c_stb == 200 and (time.monotonic() - t0) < limit_b
            _wait_for(
                lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "stopped" else None)(
                    _speech_show(s_b, hdr_b, proj_b["id"])
                ),
                timeout=5,
            )
            assert not _pid_alive(pid_b)
            from studio import speech
            mdir_b = speech._media_dir(app_b, proj_b["id"], asking_b["runId"])
            assert [p for p in mdir_b.rglob("*.tmp*") if p.is_file()] == []
            assert list(mdir_b.glob(".stage-v*")) == []
            assert len(provider_b.submits) == 2

            armed_b.unlink()
            c_res, r_res = cli._request(
                s_b.server_port, "/api/desk/run/speech.start",
                body={"projectId": proj_b["id"], "runId": asking_b["runId"]},
                headers=agent_b,
            )
            assert c_res == 200, r_res
            ready_b = _wait_for(
                lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" else None)(
                    _speech_show(s_b, hdr_b, proj_b["id"])
                ),
                timeout=30,
            )
            assert ready_b["state"] == "ready"
            assert len(provider_b.submits) == 2
        finally:
            if armed_b.exists():
                armed_b.unlink()
            _stop_server(s_b, w_b)


def test_build_swap_kill9_after_real_v2_build_before_export_ticket_restores_v1(tmp_path, monkeypatch):
    from creative import speech_first

    world = _setup_world(tmp_path, monkeypatch, take_count=2)
    marker_dir = tmp_path / "markers-swap-real"
    marker_dir.mkdir()

    s0, app0, w0 = _start_server(world, provider=_FakeProvider())
    try:
        hdr0 = _browser_headers(s0)
        proj = _create_project(app0, world["project_dir"], title="真建二版发票前断电")
        pid = proj["id"]
        _write_handoff(world, proj, job_id="job_swap_real_v2")
        asking = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "asking" else None)(
                _speech_show(s0, hdr0, pid)
            ),
            timeout=15,
        )
        cli._request(s0.server_port, "/api/desk/run/asks.decide",
                     body={"askId": asking["ask"]["askId"], "decision": "approve"}, headers=hdr0)
        ready1 = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" else None)(
                _speech_show(s0, hdr0, pid)
            ),
            timeout=30,
        )
        digest = hashlib.sha256(b"job_swap_real_v2").hexdigest()[:32]
        editor_dir = world["workspace_dir"] / "runs" / digest / "editor"
        editor_json = editor_dir / "concat-project" / "concat.json"
        v1_bytes = editor_json.read_bytes()
        cut_items = [{"id": c["id"], "do": "keep"} for c in ready1["cuts"] if c.get("state") == "cut"]
        if not cut_items:
            cut_items = [{"id": ready1["cuts"][0]["id"], "do": "cut"}]
    finally:
        _stop_server(s0, w0)

    worker_code = f"""
import json, os, sys, threading, time
from pathlib import Path
sys.path.insert(0, {str(SYSTEM)!r})
sys.path.insert(0, {str(SCRIPTS)!r})
from atomic_write import write_json_atomic
from creative import spoken_batch_roughcut as batch
from studio import speech
from studio.server import serve

class _MemMCP:
    def __init__(self, *args, **kwargs):
        self.media, self.clips = [], []
        self.tracks = [{{"id": "v", "index": 0}}]
        self.durations = {{}}
    def __enter__(self):
        return self
    def __exit__(self, *args):
        pass
    def call(self, tool, args, **kwargs):
        if tool == "project_create":
            v = args["video"]
            self.fps, self.width, self.height = v["rateNum"] / v["rateDen"], v["width"], v["height"]
            (Path(args["location"]) / args["name"]).mkdir(parents=True, exist_ok=True)
            return {{"timeline": {{"tracks": self.tracks}}}}
        if tool == "media_import":
            info = batch.probe_media(Path(args["file"]))
            v = next(s for s in info["streams"] if s["codec_type"] == "video")
            dur = float(v.get("duration") or info["format"]["duration"])
            mid = str(len(self.media))
            self.media.append({{"id": mid, "path": args["file"], "duration": dur}})
            self.durations[mid] = dur
            return {{"createdId": mid, "media": self.media}}
        if tool == "clip_add":
            mid = args["mediaId"]
            dur = self.durations[mid]
            self.clips.append({{"kind": "video", "track": args["trackId"], "media": mid,
                                "sourceStart": 0.0, "start": args["start"], "end": args["start"] + dur}})
            return {{"createdId": str(len(self.clips) - 1)}}
        if tool == "clip_trim":
            c = self.clips[int(args["clipId"])]
            c[args["edge"]] += args["delta"]
            if args["edge"] == "start":
                c["sourceStart"] += args["delta"]
        elif tool == "clips_move":
            for mv in args["moves"]:
                c = self.clips[int(mv["clipId"])]
                c["end"] += mv["start"] - c["start"]
                c["start"] = mv["start"]
        elif tool == "captions_add":
            self.tracks.append({{"id": "text", "index": 1}})
            self.clips.extend(dict(c, kind="text", track="text") for c in args["captions"])
        elif tool == "project_save":
            for c in self.clips:
                if c["kind"] == "video":
                    c["duration"] = c["end"] - c["start"]
            state = {{"project": {{"fps": self.fps, "width": self.width, "height": self.height}},
                      "media": self.media,
                      "timeline": {{"tracks": self.tracks, "clips": self.clips,
                                    "duration": max((c["end"] for c in self.clips), default=0.0)}}}}
            write_json_atomic(Path(args["path"]) / "concat.json", state, random_temp=True, cleanup="error")
        elif tool in ("timeline_read", "project_open"):
            return json.loads((Path(args["path"]) / "concat.json").read_text(encoding="utf-8"))
        return {{}}

batch.concat_adapter._require_app = lambda app: None
batch.concat_adapter.ConcatMCP = _MemMCP

marker_dir = Path(os.environ["TEST_MARKER_DIR"])
def hang_issue_export(*args, **kwargs):
    write_json_atomic(marker_dir / "at_export.json", {{"done": True}}, random_temp=True, cleanup="error")
    time.sleep(30)

speech.issue_export = hang_issue_export
server = serve(state_dir=Path(os.environ["TEST_STATE_DIR"]), host="127.0.0.1", port=0)
threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
cookie = server.desk_sessions.exchange(server.desk_sessions.link.split("#")[1]).split(";")[0]
write_json_atomic(marker_dir / "ready.json", {{"port": server.server_port, "origin": server.desk_sessions.origin, "cookie": cookie}}, random_temp=True, cleanup="error")
time.sleep(60)
"""
    env = {
        **os.environ,
        "LOCAL_MEDIA_ROOT": str(world["media_root"]),
        "MUSIC_LIBRARY_ROOT": str(world["music_root"]),
        "TEST_STATE_DIR": str(world["state_dir"]),
        "TEST_MARKER_DIR": str(marker_dir),
    }
    proc = subprocess.Popen([sys.executable, "-c", worker_code], env=env)
    try:
        info = _wait_for(lambda: json.loads((marker_dir / "ready.json").read_text()) if (marker_dir / "ready.json").exists() else None, timeout=20)
        port = info["port"]
        csrf = cli._request(port, "/api/bootstrap")[1]["csrfToken"]
        headers = {"X-Content-OS-CSRF": csrf, "Cookie": info["cookie"], "Origin": info["origin"], "Content-Type": "application/json"}
        c_cut, r_cut = cli._request(
            port, "/api/desk/run/speech.cuts",
            body={"projectId": pid, "runId": ready1["runId"], "version": 1, "items": cut_items},
            headers=headers,
        )
        assert c_cut == 200, r_cut
        _wait_for(lambda: (marker_dir / "at_export.json").exists(), timeout=30)
        # Confirm real v2 build completed and wrote first.json before kill -9.
        assert (editor_dir / "first.json").is_file()
        assert editor_json.read_bytes() != v1_bytes
        os.kill(proc.pid, signal.SIGKILL)
        proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)

    def fail_build(*args, **kwargs):
        raise RuntimeError("boom after recover")

    monkeypatch.setattr(speech_first, "build_first", fail_build)
    s2, app2, w2 = _start_server(world, provider=_FakeProvider())
    try:
        hdr2 = _browser_headers(s2)
        show2 = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "failed" else None)(
                _speech_show(s2, hdr2, pid)
            ),
            timeout=20,
        )
        assert show2["version"] == 1
        assert editor_json.read_bytes() == v1_bytes
        from studio import speech
        recovered = speech._load_run(app2, pid, ready1["runId"])
        assert recovered["version"] == 1
        assert recovered["decisions"] == {}
        assert recovered.get("pendingDecisions") is None
        assert recovered.get("pendingVersion") is None
        assert recovered.get("buildSwap") is None
    finally:
        _stop_server(s2, w2)


def test_export_ticket_oserror_restores_v1_and_retry_builds_v2(tmp_path, monkeypatch):
    from studio import speech

    world = _setup_world(tmp_path, monkeypatch, take_count=2)
    provider = _FakeProvider()
    s, app, w = _start_server(world, provider=provider)
    try:
        hdr = _browser_headers(s)
        proj = _create_project(app, world["project_dir"], title="发票报错回滚")
        pid = proj["id"]
        _write_handoff(world, proj, job_id="job_export_oserror")
        asking = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "asking" else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=15,
        )
        cli._request(s.server_port, "/api/desk/run/asks.decide",
                     body={"askId": asking["ask"]["askId"], "decision": "approve"}, headers=hdr)
        ready1 = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=30,
        )
        digest = hashlib.sha256(b"job_export_oserror").hexdigest()[:32]
        editor_json = world["workspace_dir"] / "runs" / digest / "editor" / "concat-project" / "concat.json"
        v1_bytes = editor_json.read_bytes()
        cut_items = [{"id": c["id"], "do": "keep"} for c in ready1["cuts"] if c.get("state") == "cut"]
        if not cut_items:
            cut_items = [{"id": ready1["cuts"][0]["id"], "do": "cut"}]

        orig_issue = speech.issue_export

        def fail_issue(*args, **kwargs):
            raise OSError("disk hiccup on ticket")

        monkeypatch.setattr(speech, "issue_export", fail_issue)
        c_cut, r_cut = cli._request(
            s.server_port, "/api/desk/run/speech.cuts",
            body={"projectId": pid, "runId": ready1["runId"], "version": 1, "items": cut_items},
            headers=hdr,
        )
        assert c_cut == 200, r_cut
        failed = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "failed" else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=30,
        )
        assert failed["version"] == 1
        assert failed["fail"]["code"] == "build_io_failed"
        assert editor_json.read_bytes() == v1_bytes
        failed_ledger = speech._load_run(app, pid, ready1["runId"])
        assert failed_ledger["decisions"] == {}
        assert failed_ledger.get("pendingDecisions") is None
        assert failed_ledger.get("pendingVersion") is None
        assert failed_ledger.get("buildSwap") is None

        monkeypatch.setattr(speech, "issue_export", orig_issue)
        c_retry, r_retry = cli._request(
            s.server_port, "/api/desk/run/speech.cuts",
            body={"projectId": pid, "runId": ready1["runId"], "version": 1, "items": cut_items},
            headers=hdr,
        )
        assert c_retry == 200, r_retry
        ready2 = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=30,
        )
        assert ready2["version"] == 2
        assert editor_json.read_bytes() != v1_bytes
        assert len(provider.submits) == 2
        done_ledger = speech._load_run(app, pid, ready1["runId"])
        assert done_ledger["decisions"] == {item["id"]: item["do"] for item in cut_items}
        assert done_ledger.get("pendingDecisions") is None
    finally:
        _stop_server(s, w)


def test_export_ticket_oserror_retry_via_speech_start_rebuilds_v2(tmp_path, monkeypatch):
    from studio import speech

    world = _setup_world(tmp_path, monkeypatch, take_count=2)
    provider = _FakeProvider()
    s, app, w = _start_server(world, provider=provider)
    try:
        hdr = _browser_headers(s)
        agent_hdr = _agent_headers(world["state_dir"], s)
        proj = _create_project(app, world["project_dir"], title="发票报错后开始剪恢复")
        pid = proj["id"]
        _write_handoff(world, proj, job_id="job_export_oserror_start")
        asking = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "asking" else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=15,
        )
        cli._request(s.server_port, "/api/desk/run/asks.decide",
                     body={"askId": asking["ask"]["askId"], "decision": "approve"}, headers=hdr)
        ready1 = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=30,
        )
        digest = hashlib.sha256(b"job_export_oserror_start").hexdigest()[:32]
        editor_json = world["workspace_dir"] / "runs" / digest / "editor" / "concat-project" / "concat.json"
        v1_bytes = editor_json.read_bytes()
        cut_items = [{"id": c["id"], "do": "keep"} for c in ready1["cuts"] if c.get("state") == "cut"]
        if not cut_items:
            cut_items = [{"id": ready1["cuts"][0]["id"], "do": "cut"}]

        orig_issue = speech.issue_export

        def fail_issue(*args, **kwargs):
            raise OSError("disk hiccup on ticket")

        monkeypatch.setattr(speech, "issue_export", fail_issue)
        c_cut, r_cut = cli._request(
            s.server_port, "/api/desk/run/speech.cuts",
            body={"projectId": pid, "runId": ready1["runId"], "version": 1, "items": cut_items},
            headers=hdr,
        )
        assert c_cut == 200, r_cut
        failed = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "failed" else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=30,
        )
        assert failed["version"] == 1
        assert failed["fail"]["code"] == "build_io_failed"
        assert editor_json.read_bytes() == v1_bytes

        monkeypatch.setattr(speech, "issue_export", orig_issue)
        c_retry, r_retry = cli._request(
            s.server_port, "/api/desk/run/speech.start",
            body={"projectId": pid, "runId": ready1["runId"]},
            headers=agent_hdr,
        )
        assert c_retry == 200, r_retry
        ready2 = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=30,
        )
        assert ready2["version"] == 2
        assert len(provider.submits) == 2
        done_ledger = speech._load_run(app, pid, ready1["runId"])
        assert done_ledger["decisions"] == {}
        assert done_ledger["exportPending"] is False
        assert done_ledger.get("pendingDecisions") is None
        assert done_ledger.get("pendingVersion") is None
        assert done_ledger.get("buildSwap") is None
    finally:
        _stop_server(s, w)


def test_stopped_after_export_restores_before_clearing_build_swap(tmp_path, monkeypatch):
    from studio import speech

    world = _setup_world(tmp_path, monkeypatch, take_count=2)
    s, app, w = _start_server(world, provider=_FakeProvider())
    try:
        hdr = _browser_headers(s)
        proj = _create_project(app, world["project_dir"], title="导出后停下先挪再清")
        pid = proj["id"]
        _write_handoff(world, proj, job_id="job_stop_after_export")
        asking = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "asking" else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=15,
        )
        cli._request(s.server_port, "/api/desk/run/asks.decide",
                     body={"askId": asking["ask"]["askId"], "decision": "approve"}, headers=hdr)
        ready1 = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=30,
        )
        digest = hashlib.sha256(b"job_stop_after_export").hexdigest()[:32]
        editor_json = world["workspace_dir"] / "runs" / digest / "editor" / "concat-project" / "concat.json"
        v1_bytes = editor_json.read_bytes()
        cut_id = ready1["cuts"][0]["id"]

        order: list[str] = []
        orig_issue = speech.issue_export
        orig_replace = speech.os.replace
        orig_mutate = speech._mutate_ledger

        def stop_during_issue(*args, **kwargs):
            res = orig_issue(*args, **kwargs)
            speech._stop_event(app, ready1["runId"]).set()
            return res

        def track_replace(src, dst):
            if str(dst).endswith("/editor") and "editor-v1" in str(src):
                order.append("restore")
            return orig_replace(src, dst)

        def track_mutate(app_, pid_, rid_, mutator):
            def wrapped(fresh):
                had_swap = fresh.get("buildSwap") is not None
                ret = mutator(fresh)
                if had_swap and fresh.get("buildSwap") is None:
                    order.append("clear_swap")
                return ret
            return orig_mutate(app_, pid_, rid_, wrapped)

        monkeypatch.setattr(speech, "issue_export", stop_during_issue)
        monkeypatch.setattr(speech.os, "replace", track_replace)
        monkeypatch.setattr(speech, "_mutate_ledger", track_mutate)

        c_cut, r_cut = cli._request(
            s.server_port, "/api/desk/run/speech.cuts",
            body={"projectId": pid, "runId": ready1["runId"], "version": 1, "items": [{"id": cut_id, "do": "keep"}]},
            headers=hdr,
        )
        assert c_cut == 200, r_cut
        stopped = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "stopped" else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=30,
        )
        assert stopped["version"] == 1
        assert editor_json.read_bytes() == v1_bytes
        assert order == ["restore", "clear_swap"], order
        stopped_ledger = speech._load_run(app, pid, ready1["runId"])
        assert stopped_ledger["decisions"] == {}
        assert stopped_ledger.get("pendingDecisions") is None
        assert stopped_ledger.get("pendingVersion") is None
        assert stopped_ledger.get("buildSwap") is None
    finally:
        _stop_server(s, w)


def test_local_start_no_ledger_with_unknown_receipt_ack_double_submits_once(tmp_path, monkeypatch):
    world = _setup_world(tmp_path, monkeypatch, take_count=1)
    provider = _FakeProvider()
    s, app, w = _start_server(world, provider=provider)
    try:
        hdr = _browser_headers(s)
        agent_hdr = _agent_headers(world["state_dir"], s)
        proj = _create_project(app, world["project_dir"], title="新账同意再扣一次")
        pid = proj["id"]
        sha = world["takes"][0]["sha256"]
        tkey = speech_job.take_key({"sha256": sha})
        write_json_atomic(
            world["state_dir"] / "speech-asr" / f"{tkey}.json",
            {
                "schema": 1, "key": tkey, "sha256": sha,
                "startMs": None, "endMs": None, "model": "fun-asr", "state": "unknown",
                "taskId": None, "seconds": 3.2, "cost": 0.01,
                "submittedAt": datetime.now(timezone.utc).isoformat(), "doneAt": None, "error": "submit_unknown",
            },
            random_temp=True, cleanup="error", mode=0o600,
        )
        c_ask, r_ask = cli._request(
            s.server_port, "/api/desk/run/speech.start",
            body={"projectId": pid, "takes": [{"name": "take-01.mp4"}], "ackDoubleCharge": True},
            headers=agent_hdr,
        )
        assert c_ask == 428, r_ask
        cli._request(s.server_port, "/api/desk/run/asks.decide",
                     body={"askId": r_ask["askId"], "decision": "approve"}, headers=hdr)
        ready = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] in {"ready", "failed"} else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=30,
        )
        assert ready["state"] == "ready", ready
        assert len(provider.submits) == 1
    finally:
        _stop_server(s, w)


def test_quote_start_and_prepare_sound_hashes_each_take_once(tmp_path, monkeypatch):
    import media as media_mod

    world = _setup_world(tmp_path, monkeypatch, take_count=2)
    counts: dict[str, int] = {}
    orig_sha = media_mod.file_sha256

    def counting_sha(path, **kwargs):
        key = str(Path(path).resolve())
        counts[key] = counts.get(key, 0) + 1
        return orig_sha(path, **kwargs)

    monkeypatch.setattr(media_mod, "file_sha256", counting_sha)
    media_mod._SHA256_CACHE.clear()

    s, app, w = _start_server(world, provider=_FakeProvider())
    try:
        hdr = _browser_headers(s)
        agent_hdr = _agent_headers(world["state_dir"], s)
        proj = _create_project(app, world["project_dir"], title="全流程只读一次")
        pid = proj["id"]
        c_ask, r_ask = cli._request(
            s.server_port, "/api/desk/run/speech.start",
            body={"projectId": pid, "takes": [{"name": "take-01.mp4"}, {"name": "take-02.mp4"}]},
            headers=agent_hdr,
        )
        assert c_ask == 428, r_ask
        cli._request(s.server_port, "/api/desk/run/asks.decide",
                     body={"askId": r_ask["askId"], "decision": "approve"}, headers=hdr)
        ready = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=30,
        )
        assert ready["state"] == "ready"
        for name in ("take-01.mp4", "take-02.mp4"):
            p = str((world["project_dir"] / name).resolve())
            assert counts.get(p) == 1, counts
    finally:
        _stop_server(s, w)


# --- S02b3: failed handoff ledger, auto-start queue, duration cache, Chinese errors, queued stop ---


def test_handoff_missing_and_changed_take_creates_failed_ledger_and_no_reread(tmp_path, monkeypatch):
    import shutil
    import media as media_mod
    from studio import speech

    world = _setup_world(tmp_path, monkeypatch, take_count=3)
    counts: dict[str, int] = {}
    orig_sha = media_mod.file_sha256

    def counting_sha(path, **kwargs):
        key = str(Path(path).resolve())
        counts[key] = counts.get(key, 0) + 1
        return orig_sha(path, **kwargs)

    monkeypatch.setattr(media_mod, "file_sha256", counting_sha)
    media_mod._SHA256_CACHE.clear()

    provider = _FakeProvider()
    s, app, w = _start_server(world, provider=provider)
    try:
        hdr = _browser_headers(s)
        agent_hdr = _agent_headers(world["state_dir"], s)
        proj = _create_project(app, world["project_dir"], title="缺录像交稿")
        pid = proj["id"]

        take1 = world["project_dir"] / world["takes"][0]["ref"]
        take2 = world["project_dir"] / world["takes"][1]["ref"]
        take3 = world["project_dir"] / world["takes"][2]["ref"]
        backup = tmp_path / "take-02.mp4.bak"
        shutil.copy2(take2, backup)
        _write_handoff(world, proj, job_id="job_missing_001")
        take2.unlink()

        for _ in range(10):
            speech.scan_handoffs(app)

        c, show_resp = _speech_show(s, hdr, pid)
        assert c == 200, show_resp
        data = show_resp["data"]
        assert data["state"] == "failed", data
        assert data["fail"]["code"] == "source_missing", data["fail"]
        assert data["fail"]["takeNo"] == 2, data["fail"]
        assert "第 2 段" in data["fail"]["reason"], data["fail"]
        assert "_" not in data["fail"]["reason"], data["fail"]
        assert data["reason"] == data["fail"]["reason"]
        assert data["fail"]["next"] and "_" not in data["fail"]["next"]
        assert data["fail"]["canRetry"] is True
        assert data["takes"][1]["state"] == "failed"

        t1_key = str(take1.resolve())
        t3_key = str(take3.resolve())
        assert counts.get(t1_key, 0) == 1, counts
        assert counts.get(t3_key, 0) <= 1, counts
        assert len(provider.submits) == 0

        # Retrying while still missing returns 409 source_missing mentioning take 2.
        c_still, r_still = cli._request(
            s.server_port, "/api/desk/run/speech.start",
            body={"projectId": pid, "runId": data["runId"]},
            headers=agent_hdr,
        )
        assert c_still == 409 and r_still["error"]["code"] == "source_missing", r_still
        assert "第 2 段" in r_still["error"]["message"], r_still

        # Put take 2 back and retry -> 428 ask with 3 takes -> approve -> ready.
        shutil.copy2(backup, take2)
        c_retry, r_retry = cli._request(
            s.server_port, "/api/desk/run/speech.start",
            body={"projectId": pid, "runId": data["runId"]},
            headers=agent_hdr,
        )
        assert c_retry == 428, r_retry
        assert r_retry["ask"]["calls"] == 3, r_retry
        cli._request(
            s.server_port, "/api/desk/run/asks.decide",
            body={"askId": r_retry["askId"], "decision": "approve"},
            headers=hdr,
        )
        ready = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=30,
        )
        assert ready["state"] == "ready", ready
        assert len(provider.submits) == 3

        # Changed take case: record source_changed with takeNo and no re-reading on repeat scans.
        counts.clear()
        media_mod._SHA256_CACHE.clear()
        proj2 = _create_project(app, world["project_dir"], title="换过录像交稿")
        _write_handoff(world, proj2, job_id="job_changed_001")
        take2.write_bytes(take2.read_bytes() + b"tampered")
        for _ in range(10):
            speech.scan_handoffs(app)
        d2 = _speech_show(s, hdr, proj2["id"])[1]["data"]
        assert d2["state"] == "failed", d2
        assert d2["fail"]["code"] == "source_changed", d2["fail"]
        assert d2["fail"]["takeNo"] == 2, d2["fail"]
        assert "第 2 段" in d2["fail"]["reason"] and "换过" in d2["fail"]["reason"], d2["fail"]
        assert counts.get(t1_key, 0) == 1, counts
        assert counts.get(t3_key, 0) <= 1, counts
    finally:
        _stop_server(s, w)


def test_two_handoffs_queue_and_both_reach_asking_one_at_a_time(tmp_path, monkeypatch):
    from studio import speech

    world = _setup_world(tmp_path, monkeypatch, take_count=2)
    entered_first = threading.Event()
    release_first = threading.Event()
    state_lock = threading.Lock()
    tracker = {"active": 0, "max_active": 0, "calls": 0}
    orig_prep = speech_job.prepare_sound

    def gated_prep(take, out_dir, should_stop=None):
        with state_lock:
            tracker["active"] += 1
            tracker["calls"] += 1
            tracker["max_active"] = max(tracker["max_active"], tracker["active"])
            first_call = tracker["calls"] == 1
        try:
            if first_call:
                entered_first.set()
                release_first.wait(timeout=15)
            return orig_prep(take, out_dir, should_stop=should_stop)
        finally:
            with state_lock:
                tracker["active"] -= 1

    monkeypatch.setattr(speech_job, "prepare_sound", gated_prep)
    provider = _FakeProvider()
    s, app, w = _start_server(world, provider=provider)
    try:
        hdr = _browser_headers(s)
        p1 = _create_project(app, world["project_dir"], title="排队一")
        p2 = _create_project(app, world["project_dir"], title="排队二")
        _write_handoff(world, p1, job_id="job_queue_001")
        _write_handoff(world, p2, job_id="job_queue_002")

        assert entered_first.wait(timeout=10)
        d1 = _speech_show(s, hdr, p1["id"])[1]["data"]
        d2 = _speech_show(s, hdr, p2["id"])[1]["data"]
        active_data, queued_data = (d1, d2) if d1["state"] != "idle" else (d2, d1)
        assert active_data["queue"] is None, active_data
        assert queued_data["queue"] == {"ahead": 1}, queued_data

        release_first.set()
        both = _wait_for(
            lambda: (
                (lambda a, b: (a, b) if a["state"] == "asking" and b["state"] == "asking" else None)(
                    _speech_show(s, hdr, p1["id"])[1]["data"],
                    _speech_show(s, hdr, p2["id"])[1]["data"],
                )
            ),
            timeout=25,
        )
        assert both[0]["queue"] is None and both[1]["queue"] is None
        assert tracker["max_active"] == 1, tracker
        assert len(provider.submits) == 0
    finally:
        release_first.set()
        _stop_server(s, w)


def test_queued_second_run_stop_within_5s_and_never_starts(tmp_path, monkeypatch):
    from studio import speech

    world = _setup_world(tmp_path, monkeypatch, take_count=2)
    entered_first = threading.Event()
    release_first = threading.Event()
    first_pid_box: dict[str, str] = {}
    orig_prep = speech_job.prepare_sound

    def gated_prep(take, out_dir, should_stop=None):
        if not entered_first.is_set():
            entered_first.set()
            release_first.wait(timeout=15)
        return orig_prep(take, out_dir, should_stop=should_stop)

    monkeypatch.setattr(speech_job, "prepare_sound", gated_prep)
    provider = _FakeProvider()
    s, app, w = _start_server(world, provider=provider)
    try:
        hdr = _browser_headers(s)
        agent_hdr = _agent_headers(world["state_dir"], s)
        p1 = _create_project(app, world["project_dir"], title="先跑")
        p2 = _create_project(app, world["project_dir"], title="排队停下")
        _write_handoff(world, p1, job_id="job_qstop_001")
        _write_handoff(world, p2, job_id="job_qstop_002")

        assert entered_first.wait(timeout=10)
        d1 = _speech_show(s, hdr, p1["id"])[1]["data"]
        d2 = _speech_show(s, hdr, p2["id"])[1]["data"]
        active_d, queued_d = (d1, d2) if d1["state"] != "idle" else (d2, d1)
        first_pid_box["pid"] = active_d["projectId"]
        assert queued_d["queue"] == {"ahead": 1}, queued_d

        t0 = time.monotonic()
        c_stop, r_stop = cli._request(
            s.server_port, "/api/desk/run/speech.stop",
            body={"projectId": queued_d["projectId"], "runId": queued_d["runId"]},
            headers=hdr,
        )
        assert c_stop == 200, r_stop
        stopped = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "stopped" else None)(
                _speech_show(s, hdr, queued_d["projectId"])
            ),
            timeout=5,
        )
        assert (time.monotonic() - t0) < 5.0
        assert stopped["queue"] is None

        # Also test a third project spawned directly and blocked waiting on run_lock.
        p3 = _create_project(app, world["project_dir"], title="等锁停下")
        c_ask3, r_ask3 = cli._request(
            s.server_port, "/api/desk/run/speech.start",
            body={"projectId": p3["id"], "takes": [{"name": "take-01.mp4"}]},
            headers=agent_hdr,
        )
        assert c_ask3 == 428, r_ask3
        cli._request(
            s.server_port, "/api/desk/run/asks.decide",
            body={"askId": r_ask3["askId"], "decision": "approve"},
            headers=hdr,
        )
        waiting3 = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"].get("queue") == {"ahead": 1} else None)(
                _speech_show(s, hdr, p3["id"])
            ),
            timeout=5,
        )
        c_stop3, r_stop3 = cli._request(
            s.server_port, "/api/desk/run/speech.stop",
            body={"projectId": p3["id"], "runId": waiting3["runId"]},
            headers=hdr,
        )
        assert c_stop3 == 200, r_stop3
        stopped3 = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "stopped" else None)(
                _speech_show(s, hdr, p3["id"])
            ),
            timeout=5,
        )
        assert stopped3["queue"] is None

        # Release first run, let it finish to ready; queued & waiting runs must never move.
        release_first.set()
        asking1 = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "asking" else None)(
                _speech_show(s, hdr, first_pid_box["pid"])
            ),
            timeout=20,
        )
        cli._request(
            s.server_port, "/api/desk/run/asks.decide",
            body={"askId": asking1["ask"]["askId"], "decision": "approve"},
            headers=hdr,
        )
        ready1 = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" else None)(
                _speech_show(s, hdr, first_pid_box["pid"])
            ),
            timeout=30,
        )
        assert ready1["state"] == "ready"
        time.sleep(0.5)
        assert _speech_show(s, hdr, queued_d["projectId"])[1]["data"]["state"] == "stopped"
        assert _speech_show(s, hdr, p3["id"])[1]["data"]["state"] == "stopped"
        assert len(provider.submits) == 2
    finally:
        release_first.set()
        _stop_server(s, w)


def test_list_candidates_caches_ffprobe_and_marks_unreadable_duration(tmp_path, monkeypatch):
    import shutil
    from studio import speech

    world = _setup_world(tmp_path, monkeypatch, take_count=1)
    src = world["project_dir"] / world["takes"][0]["ref"]
    cand_dir = tmp_path / "candidates_20"
    cand_dir.mkdir()
    for i in range(1, 21):
        shutil.copy2(src, cand_dir / f"clip-{i:02d}.mp4")

    speech._DURATION_CACHE.clear()
    probe_calls = {"count": 0}
    orig_probe = speech_job._probe_audio_duration

    def counting_probe(path):
        probe_calls["count"] += 1
        return orig_probe(path)

    monkeypatch.setattr(speech_job, "_probe_audio_duration", counting_probe)
    s, app, w = _start_server(world, provider=_FakeProvider())
    try:
        proj = _create_project(app, cand_dir, title="二十段候选")
        pid = proj["id"]
        for _ in range(10):
            items = speech._list_candidates(app, pid)
            assert len(items) == 20
            assert all(isinstance(it["seconds"], float) and it["seconds"] > 0 for it in items)
        assert probe_calls["count"] == 20, probe_calls

        # Changing mtime/size invalidates only that file's entry.
        touched = cand_dir / "clip-01.mp4"
        os.utime(touched, (time.time() + 5, time.time() + 5))
        speech._list_candidates(app, pid)
        assert probe_calls["count"] == 21, probe_calls

        # Corrupt file is reported as unreadable (not 0 seconds) and cached.
        bad = cand_dir / "clip-bad.mp4"
        bad.write_bytes(b"not a real mp4")
        items1 = speech._list_candidates(app, pid)
        bad_row = next(it for it in items1 if it["name"] == "clip-bad.mp4")
        assert bad_row["seconds"] is None, bad_row
        assert bad_row.get("durationUnreadable") is True, bad_row
        assert bad_row.get("reason") and "_" not in bad_row["reason"], bad_row
        count_after_bad = probe_calls["count"]
        speech._list_candidates(app, pid)
        assert probe_calls["count"] == count_after_bad
    finally:
        _stop_server(s, w)


def test_all_error_codes_have_chinese_reason_without_underscores():
    import ast
    import re
    from studio import speech

    repo_root = Path(__file__).resolve().parents[1]
    codes: set[str] = {
        # 页面补充-S.md section 3
        "source_changed", "source_missing", "audio_missing", "take_too_long",
        "key_missing", "charge_unknown", "transcribe_failed",
        "word_timing_missing", "asr_word_timing_required",
        "stale_binding", "identity_stale", "desk_must_resend",
        "already_refining", "first_not_ready", "editor_unavailable",
        "missing_media", "ambiguous_source", "candidate_failed",
        "file_missing", "editor_one_take_only", "no_takes", "no_script",
        "speech_unreadable",
    }

    def collect_first_arg(rel_path: str, exc_name: str) -> None:
        tree = ast.parse((repo_root / rel_path).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                name = func.id if isinstance(func, ast.Name) else (func.attr if isinstance(func, ast.Attribute) else None)
                if name == exc_name and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                    codes.add(node.args[0].value)

    def collect_code_kw(rel_path: str, exc_name: str) -> None:
        tree = ast.parse((repo_root / rel_path).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                name = func.id if isinstance(func, ast.Name) else (func.attr if isinstance(func, ast.Attribute) else None)
                if name == exc_name:
                    for kw in node.keywords:
                        if kw.arg == "code" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                            codes.add(kw.value.value)

    collect_first_arg("scripts/creative/speech_job.py", "SpeechJobError")
    collect_first_arg("scripts/creative/speech_first.py", "BatchError")
    collect_first_arg("scripts/creative/spoken_batch_roughcut.py", "BatchError")
    collect_code_kw("scripts/pipeline/transcribe_audio.py", "TranscriptionError")

    # Sanity check: we extracted the expected core codes from AST.
    assert {"source_missing", "take_too_long", "nothing_left", "take_ranges_overlap", "submit_unknown"} <= codes

    for code in sorted(codes):
        assert code in speech._FAIL_REASON_BY_CODE, f"missing mapping for {code}"
        reason, next_action = speech._fail_reason_for(code)
        assert re.search(r"[\u4e00-\u9fff]", reason), f"no Chinese in reason for {code}: {reason!r}"
        assert "_" not in reason, f"underscore in reason for {code}: {reason!r}"
        assert reason != code, f"raw code leaked for {code}"
        assert re.search(r"[\u4e00-\u9fff]", next_action), f"no Chinese in next for {code}: {next_action!r}"
        assert "_" not in next_action, f"underscore in next for {code}: {next_action!r}"
        err = speech.SpeechError(422, code, code)
        assert re.search(r"[\u4e00-\u9fff]", err.message) and "_" not in err.message

    for take_code in ("source_changed", "source_missing", "audio_missing", "duration_unreadable", "take_too_long", "charge_unknown", "transcribe_failed"):
        reason_n, _ = speech._fail_reason_for(take_code, take_no=3)
        assert "第 3 段" in reason_n and "_" not in reason_n, (take_code, reason_n)


def test_duration_unreadable_blocks_quote_and_recovers_after_30s(tmp_path, monkeypatch):
    from studio import speech

    world = _setup_world(tmp_path, monkeypatch, take_count=2)
    take2_path = (world["project_dir"] / world["takes"][1]["ref"]).resolve()
    now_clock = {"t": 1000.0}
    probe_state = {"fail_take2": True, "take2_calls": 0}
    orig_probe = speech_job._probe_audio_duration

    def fake_monotonic():
        return now_clock["t"]

    def fake_probe(path):
        if Path(path).resolve() == take2_path:
            probe_state["take2_calls"] += 1
            if probe_state["fail_take2"]:
                raise speech_job.SpeechJobError("sound_failed", "ffprobe hiccup")
        return orig_probe(path)

    monkeypatch.setattr(speech.time, "monotonic", fake_monotonic)
    monkeypatch.setattr(speech_job, "_probe_audio_duration", fake_probe)
    speech._DURATION_CACHE.clear()

    provider = _FakeProvider()
    server, app, worker = _start_server(world, provider=provider)
    try:
        agent_hdr = _agent_headers(world["state_dir"], server)

        # A) Local pick path: 422 duration_unreadable, no ask, 0 submits.
        proj_local = _create_project(app, world["project_dir"], title="本机时长读不出")
        c1, r1 = cli._request(
            server.server_port,
            "/api/desk/run/speech.start",
            body={"projectId": proj_local["id"], "takes": [{"name": "take-01.mp4"}, {"name": "take-02.mp4"}]},
            headers=agent_hdr,
        )
        assert c1 == 422, r1
        assert r1["error"]["code"] == "duration_unreadable", r1
        assert "第 2 段" in r1["error"]["message"] and "再试一次" in r1["error"]["message"], r1
        assert "askId" not in r1
        assert provider.submits == []
        calls_after_first = probe_state["take2_calls"]
        assert calls_after_first == 1

        # B) Desk handoff path: _create_desk_run_from_event creates ledger with seconds=None on take 2 (avoid auto-start race on probe counter); quote returns 422, no ask, 0 submits.
        proj_desk = _create_project(app, world["project_dir"], title="交稿时长读不出")
        ev_desk = _write_handoff(world, proj_desk, job_id="job_dur_unreadable", line="spoken")
        created_desk = speech._create_desk_run_from_event(app, ev_desk)
        assert created_desk is not None
        desk_ledger = created_desk[0]
        assert desk_ledger["takes"][1]["seconds"] is None
        c_d, r_d = cli._request(
            server.server_port,
            "/api/desk/run/speech.start",
            body={"projectId": proj_desk["id"], "runId": desk_ledger["runId"]},
            headers=agent_hdr,
        )
        assert c_d == 422, r_d
        assert r_d["error"]["code"] == "duration_unreadable", r_d
        assert "第 2 段" in r_d["error"]["message"] and "再试一次" in r_d["error"]["message"], r_d
        assert "askId" not in r_d
        assert provider.submits == []
        # Within 30 seconds, failure cache is still reused.
        now_clock["t"] += 10.0
        assert probe_state["take2_calls"] == calls_after_first

        # C) ffprobe recovers, but only 10s elapsed -> still cached failure -> 422.
        probe_state["fail_take2"] = False
        c_still, r_still = cli._request(
            server.server_port,
            "/api/desk/run/speech.start",
            body={"projectId": proj_desk["id"], "runId": desk_ledger["runId"]},
            headers=agent_hdr,
        )
        assert c_still == 422 and r_still["error"]["code"] == "duration_unreadable"
        assert probe_state["take2_calls"] == calls_after_first

        # D) Advance clock past 30s -> re-probes and returns accurate quote (428 ask, cap > 0).
        now_clock["t"] += 25.0
        c_ok, r_ok = cli._request(
            server.server_port,
            "/api/desk/run/speech.start",
            body={"projectId": proj_desk["id"], "runId": desk_ledger["runId"]},
            headers=agent_hdr,
        )
        assert c_ok == 428, r_ok
        assert r_ok["ask"]["calls"] == 2
        assert r_ok["ask"]["cap"] > 0
        assert probe_state["take2_calls"] == calls_after_first + 1
        assert provider.submits == []

        c_lok, r_lok = cli._request(
            server.server_port,
            "/api/desk/run/speech.start",
            body={"projectId": proj_local["id"], "takes": [{"name": "take-01.mp4"}, {"name": "take-02.mp4"}]},
            headers=agent_hdr,
        )
        assert c_lok == 428, r_lok
        assert r_lok["ask"]["calls"] == 2
        assert r_lok["ask"]["cap"] > 0
        # Valid duration stays cached after recovery.
        assert probe_state["take2_calls"] == calls_after_first + 1
    finally:
        _stop_server(server, worker)


def test_quote_start_deducts_approved_keys_and_checks_replaced_declined_unknown(tmp_path, monkeypatch):
    from studio import speech
    from decimal import Decimal, ROUND_CEILING
    from constants import FUN_ASR_YUAN_PER_SECOND

    world = _setup_world(tmp_path, monkeypatch, take_count=3)
    provider = _FakeProvider()
    server, app, worker = _start_server(world, provider=provider)
    try:
        agent_hdr = _agent_headers(world["state_dir"], server)
        browser_hdr = _browser_headers(server)
        proj = _create_project(app, world["project_dir"], title="扣除已同意")
        pid = proj["id"]
        takes_raw = [{"name": f"take-0{i}.mp4"} for i in range(1, 4)]
        _, resolved = speech._resolve_local_takes(app, pid, takes_raw)
        k1, k2, k3 = [speech_job.take_key(t) for t in resolved]
        rdir = speech._receipts_dir(app)

        # 1) Create ledger with approved [k1, k2], k1 done, k2 still todo.
        run_id = "sp_1234567890abcdef"
        t1, t2, t3 = [dict(t) for t in resolved]
        t1["takeKey"], t2["takeKey"], t3["takeKey"] = k1, k2, k3
        t1["state"], t2["state"], t3["state"] = "done", "todo", "todo"
        t1["seconds"], t2["seconds"], t3["seconds"] = 10.0, 20.0, 30.0
        write_json_atomic(rdir / f"{k1}.json", {
            "schema": 1, "key": k1, "sha256": t1["sha256"], "startMs": None, "endMs": None,
            "model": "fun-asr", "state": "done", "taskId": "task_pre_1", "seconds": 10.0,
            "cost": None, "submittedAt": "2026-12-25T00:00:00Z", "doneAt": "2026-12-25T00:00:01Z", "error": None,
        }, mode=0o600)
        write_json_atomic(rdir / f"{k1}.transcript.json", {
            "provider": "fake", "language": "zh", "segments": [], "words": [],
        }, mode=0o600)
        ledger = {
            "schema": 1, "runId": run_id, "projectId": pid, "line": "local",
            "version": 0, "state": "stopped", "editor": "concat",
            "projectDir": str(world["project_dir"]), "mediaRoot": str(world["media_root"]),
            "takes": [t1, t2],
            "approved": {"askId": "ask_old_1", "keys": [k1, k2], "cap": 0.01, "ackDouble": False, "ackDoubleKeys": [], "ackDoubleUsed": []},
            "scriptSnapshot": {"version": 1, "segments": [{"id": "s1", "text": "这是第段话。"}]},
            "scriptText": "这是第段话。",
            "createdAt": "2026-12-25T00:00:00Z", "updatedAt": "2026-12-25T00:00:00Z",
        }
        speech._write_ledger(app, ledger)

        # Already-approved [k1, k2] with k2 todo -> quote returns None (no 428).
        assert speech._quote_start(app, {"projectId": pid, "runId": run_id}) is None

        # 2) Add take 3 (new unapproved key k3) -> quotes ONLY k3 (calls == 1).
        ledger["takes"] = [t1, t2, t3]
        speech._write_ledger(app, ledger)
        q_only_3 = speech._quote_start(app, {"projectId": pid, "runId": run_id})
        assert q_only_3 is not None and q_only_3["calls"] == 1

        # 3) Start -> 428 for 1 take -> reject (先不转) -> start again with new key still 428!
        c_ask, r_ask = cli._request(
            server.server_port, "/api/desk/run/speech.start",
            body={"projectId": pid, "runId": run_id, "key": "s03b2-ask-1"}, headers=agent_hdr,
        )
        assert c_ask == 428 and r_ask["ask"]["calls"] == 1
        c_rej, _ = cli._request(
            server.server_port, "/api/desk/run/asks.decide",
            body={"askId": r_ask["askId"], "decision": "reject"}, headers=browser_hdr,
        )
        assert c_rej == 200
        c_ask2, r_ask2 = cli._request(
            server.server_port, "/api/desk/run/speech.start",
            body={"projectId": pid, "runId": run_id, "key": "s03b2-ask-2"}, headers=agent_hdr,
        )
        assert c_ask2 == 428 and r_ask2["ask"]["calls"] == 1

        # Approve only take 3 -> approved keys merge k2 + k3, finishes cleanly!
        c_ok, _ = cli._request(
            server.server_port, "/api/desk/run/asks.decide",
            body={"askId": r_ask2["askId"], "decision": "approve"}, headers=browser_hdr,
        )
        assert c_ok == 200
        ready = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" else None)(
                _speech_show(server, browser_hdr, pid)
            ),
            timeout=30.0,
        )
        assert ready["doubleCharge"] is None
        assert len(provider.submits) == 2  # k2 + k3 (k1 already done)

        # 4) Unknown take MUST still ask (409 charge_unknown) even if key is in approved["keys"].
        proj_u = _create_project(app, world["project_dir"], title="未知扣费再确认")
        puid = proj_u["id"]
        ur_id = "sp_fedcba0987654321"
        ut2, ut3 = dict(t2), dict(t3)
        ut2["no"], ut2["seconds"], ut2["state"] = 2, 30.0, "unknown"
        ut3["no"], ut3["seconds"], ut3["state"] = 3, 40.0, "unknown"
        write_json_atomic(rdir / f"{k2}.json", {
            "schema": 1, "key": k2, "sha256": ut2["sha256"], "startMs": None, "endMs": None,
            "model": "fun-asr", "state": "unknown", "taskId": None, "seconds": 30.0,
            "cost": None, "submittedAt": "2026-12-25T00:00:00Z", "doneAt": None, "error": "submit_unknown",
        }, mode=0o600)
        write_json_atomic(rdir / f"{k3}.json", {
            "schema": 1, "key": k3, "sha256": ut3["sha256"], "startMs": None, "endMs": None,
            "model": "fun-asr", "state": "unknown", "taskId": None, "seconds": 40.0,
            "cost": None, "submittedAt": "2026-12-25T00:00:00Z", "doneAt": None, "error": "submit_unknown",
        }, mode=0o600)
        uledger = {
            "schema": 1, "runId": ur_id, "projectId": puid, "line": "local",
            "version": 0, "state": "stopped", "editor": "concat",
            "projectDir": str(world["project_dir"]), "mediaRoot": str(world["media_root"]),
            "takes": [ut2, ut3],
            "approved": {"askId": "ask_old_u", "keys": [k2, k3], "cap": 0.02, "ackDouble": False, "ackDoubleKeys": [], "ackDoubleUsed": []},
            "scriptSnapshot": {"version": 1, "segments": [{"id": "s1", "text": "这是第段话。"}]},
            "scriptText": "这是第段话。",
            "createdAt": "2026-12-25T00:00:00Z", "updatedAt": "2026-12-25T00:00:00Z",
        }
        speech._write_ledger(app, uledger)
        with pytest.raises(speech.DeskError) as exc_info:
            speech._quote_start(app, {"projectId": puid, "runId": ur_id})
        assert exc_info.value.status == 409 and exc_info.value.code == "charge_unknown"

        c_show, r_show = _speech_show(server, browser_hdr, puid)
        assert c_show == 200
        expected_cap = float((Decimal("70.0") * Decimal(str(FUN_ASR_YUAN_PER_SECOND))).quantize(Decimal("0.01"), rounding=ROUND_CEILING))
        assert r_show["data"]["doubleCharge"] == {"takeNos": [2, 3], "cap": expected_cap}
    finally:
        _stop_server(server, worker)


def test_corrupt_plus_good_ledger_resumes_good_preserves_bad_and_logs_oserror(tmp_path, monkeypatch, caplog):
    from studio import speech

    world = _setup_world(tmp_path, monkeypatch, take_count=1)
    provider = _FakeProvider()
    server, app, worker = _start_server(world, provider=provider)
    try:
        headers = _browser_headers(server)
        proj = _create_project(app, world["project_dir"], title="一坏一好")
        pid = proj["id"]
        pdir = speech._project_speech_dir(app, pid)
        pdir.mkdir(parents=True, exist_ok=True)
        bad_path = pdir / "sp_0000000000000001.json"
        bad_bytes = b'{"runId": "sp_0000'
        write_bytes_atomic(bad_path, bad_bytes, random_temp=True, cleanup="error", mode=0o600)

        _, resolved = speech._resolve_local_takes(app, pid, [{"name": "take-01.mp4"}])
        t1 = dict(resolved[0])
        k1 = speech_job.take_key(t1)
        t1["takeKey"] = k1
        t1["state"] = "todo"
        good_id = "sp_0000000000000002"
        good_ledger = {
            "schema": 1, "runId": good_id, "projectId": pid, "line": "local",
            "version": 0, "state": "words", "editor": "concat",
            "projectDir": str(world["project_dir"]), "mediaRoot": str(world["media_root"]),
            "takes": [t1],
            "approved": {"askId": "ask_good", "keys": [k1], "cap": 0.01, "ackDouble": False, "ackDoubleKeys": [], "ackDoubleUsed": []},
            "scriptSnapshot": {"version": 1, "segments": [{"id": "s1", "text": "这是第段话。"}]},
            "scriptText": "这是第段话。",
            "createdAt": "2026-12-25T00:00:00Z", "updatedAt": "2026-12-25T00:00:00Z",
        }
        speech._write_ledger(app, good_ledger)

        with caplog.at_level("WARNING", logger="studio.speech"):
            resumed = speech.resume_runs(app)
        assert good_id in resumed
        ready = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" else None)(
                _speech_show(server, headers, pid)
            ),
            timeout=30.0,
        )
        assert ready["runId"] == good_id
        assert ready["unreadableRuns"] == 1
        assert bad_path.read_bytes() == bad_bytes

        # resume_runs must log OSError when scanning speech root fails.
        orig_iterdir = Path.iterdir
        speech_root = speech._speech_root(app).resolve()

        def failing_iterdir(self):
            if self.resolve() == speech_root:
                raise OSError("disk disconnected")
            return orig_iterdir(self)

        caplog.clear()
        with caplog.at_level("WARNING", logger="studio.speech"):
            monkeypatch.setattr(Path, "iterdir", failing_iterdir)
            assert speech.resume_runs(app) == []
        assert any("读取口播目录失败" in rec.getMessage() for rec in caplog.records)
        joined = "\n".join(rec.getMessage() for rec in caplog.records)
        assert str(speech_root) not in joined
        assert "disk disconnected" not in joined
    finally:
        _stop_server(server, worker)


def test_word_timing_missing_reasks_once_and_uncharged_fails_do_not_reask(tmp_path, monkeypatch):
    from studio import speech

    world = _setup_world(tmp_path, monkeypatch, take_count=3)

    class _NoWordTwiceProvider(_FakeProvider):
        def __init__(self):
            super().__init__()
            self.take3_attempts = 0

        def fetch(self, task_id: str, *, language=None, should_stop=None):
            with self.lock:
                self.fetches.append(task_id)
                idx = int(task_id.split("_")[1])
            if idx in (3, 4):
                # First two attempts for take 3 return sentence-only (no word timing).
                return {
                    "provider": self.name,
                    "language": language or "zh",
                    "segments": [{"id": 0, "start_sec": 0.1, "end_sec": 2.5, "text": "这是第段话。"}],
                    "words": [],
                }
            return super().fetch(task_id, language=language, should_stop=should_stop)

    provider = _NoWordTwiceProvider()
    server, app, worker = _start_server(world, provider=provider)
    try:
        agent_hdr = _agent_headers(world["state_dir"], server)
        browser_hdr = _browser_headers(server)
        proj = _create_project(app, world["project_dir"], title="重转再问一次")
        pid = proj["id"]
        takes_raw = [{"name": f"take-0{i}.mp4"} for i in range(1, 4)]

        # 1) Initial approval for all 3 takes.
        c1, r1 = cli._request(
            server.server_port, "/api/desk/run/speech.start",
            body={"projectId": pid, "takes": takes_raw, "key": "wtm-1"}, headers=agent_hdr,
        )
        assert c1 == 428 and r1["ask"]["calls"] == 3
        assert cli._request(
            server.server_port, "/api/desk/run/asks.decide",
            body={"askId": r1["askId"], "decision": "approve"}, headers=browser_hdr,
        )[0] == 200

        failed1 = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "failed" else None)(
                _speech_show(server, browser_hdr, pid)
            ),
            timeout=30.0,
        )
        run_id = failed1["runId"]
        assert len(provider.submits) == 3
        assert failed1["fail"]["code"] == "word_timing_missing"
        assert "第 3 段转过一次，不能用，再转一次可能多花 0.01 元" in failed1["fail"]["reason"]
        assert failed1["fail"]["mayDoubleCharge"] is True

        # 2) Retry MUST return 428. Rejecting ("先不转") leaves submit count unchanged.
        c2, r2 = cli._request(
            server.server_port, "/api/desk/run/speech.start",
            body={"projectId": pid, "runId": run_id, "key": "wtm-2"}, headers=agent_hdr,
        )
        assert c2 == 428 and r2["ask"]["calls"] == 1
        assert cli._request(
            server.server_port, "/api/desk/run/asks.decide",
            body={"askId": r2["askId"], "decision": "reject"}, headers=browser_hdr,
        )[0] == 200
        assert len(provider.submits) == 3

        # 3) Retry again -> still 428. Approve -> fails again with word_timing_missing (submit 4).
        c3, r3 = cli._request(
            server.server_port, "/api/desk/run/speech.start",
            body={"projectId": pid, "runId": run_id, "key": "wtm-3"}, headers=agent_hdr,
        )
        assert c3 == 428 and r3["ask"]["calls"] == 1
        assert cli._request(
            server.server_port, "/api/desk/run/asks.decide",
            body={"askId": r3["askId"], "decision": "approve"}, headers=browser_hdr,
        )[0] == 200
        failed2 = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "failed" and len(provider.submits) == 4 else None)(
                _speech_show(server, browser_hdr, pid)
            ),
            timeout=30.0,
        )
        assert failed2["fail"]["code"] == "word_timing_missing"

        # 4) Retry a third time -> MUST ask again (one consent covers one charge)! Approve -> succeeds (submit 5).
        c4, r4 = cli._request(
            server.server_port, "/api/desk/run/speech.start",
            body={"projectId": pid, "runId": run_id, "key": "wtm-4"}, headers=agent_hdr,
        )
        assert c4 == 428 and r4["ask"]["calls"] == 1
        assert cli._request(
            server.server_port, "/api/desk/run/asks.decide",
            body={"askId": r4["askId"], "decision": "approve"}, headers=browser_hdr,
        )[0] == 200
        ready = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" else None)(
                _speech_show(server, browser_hdr, pid)
            ),
            timeout=30.0,
        )
        assert ready["state"] == "ready"
        assert len(provider.submits) == 5

        # 5) Uncharged failed errors (key_missing, submit_rejected, task_failed) must NOT re-ask.
        proj_nc = _create_project(app, world["project_dir"], title="未收钱不重问")
        pnc = proj_nc["id"]
        _, resolved = speech._resolve_local_takes(app, pnc, takes_raw)
        rdir = speech._receipts_dir(app)
        nc_takes = []
        nc_keys = []
        for idx, (t, err) in enumerate(zip(resolved, ("key_missing", "submit_rejected", "task_failed")), 1):
            td = dict(t)
            k = speech_job.take_key(td)
            td["takeKey"], td["state"], td["error"] = k, "failed", err
            nc_takes.append(td)
            nc_keys.append(k)
            write_json_atomic(rdir / f"{k}.json", {
                "schema": 1, "key": k, "sha256": td["sha256"], "startMs": None, "endMs": None,
                "model": "fun-asr", "state": "failed", "taskId": f"tnc_{idx}" if err == "task_failed" else None,
                "seconds": td["seconds"], "cost": None,
                "submittedAt": "2026-12-25T00:00:00Z", "doneAt": None, "error": err,
            }, mode=0o600)
        nc_ledger = {
            "schema": 1, "runId": "sp_abcdef1234567890", "projectId": pnc, "line": "local",
            "version": 0, "state": "failed", "editor": "concat",
            "projectDir": str(world["project_dir"]), "mediaRoot": str(world["media_root"]),
            "takes": nc_takes,
            "approved": {"askId": "ask_nc", "keys": nc_keys, "cap": 0.03, "ackDouble": False, "ackDoubleKeys": [], "ackDoubleUsed": []},
            "scriptSnapshot": {"version": 1, "segments": [{"id": "s1", "text": "这是第段话。"}]},
            "scriptText": "这是第段话。",
            "createdAt": "2026-12-25T00:00:00Z", "updatedAt": "2026-12-25T00:00:00Z",
        }
        speech._write_ledger(app, nc_ledger)
        assert speech._quote_start(app, {"projectId": pnc, "runId": nc_ledger["runId"]}) is None
    finally:
        _stop_server(server, worker)


def test_frame_rate_unreadable_fails_keeps_transcripts_and_retries_free_plus_fps_values(tmp_path, monkeypatch):
    from studio import speech
    from edit_backends.editors.kdenlive_render import ContractError

    world = _setup_world(tmp_path, monkeypatch, take_count=1)
    provider = _FakeProvider()
    server, app, worker = _start_server(world, provider=provider)
    try:
        agent_hdr = _agent_headers(world["state_dir"], server)
        browser_hdr = _browser_headers(server)
        proj = _create_project(app, world["project_dir"], title="帧率读取失败")
        pid = proj["id"]
        takes_raw = [{"name": "take-01.mp4"}]

        orig_probe = speech.probe_media

        def bad_probe(path):
            raise ContractError("media_probe_failed")

        monkeypatch.setattr(speech, "probe_media", bad_probe)
        c1, r1 = cli._request(
            server.server_port, "/api/desk/run/speech.start",
            body={"projectId": pid, "takes": takes_raw, "key": "fps-1"}, headers=agent_hdr,
        )
        assert c1 == 428
        assert cli._request(
            server.server_port, "/api/desk/run/asks.decide",
            body={"askId": r1["askId"], "decision": "approve"}, headers=browser_hdr,
        )[0] == 200
        failed = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "failed" else None)(
                _speech_show(server, browser_hdr, pid)
            ),
            timeout=30.0,
        )
        assert failed["fail"]["code"] == "frame_rate_unreadable"
        assert failed["fail"]["reason"] == "第 1 段没读到帧率，检查文件后再试一次"
        assert failed["first"] is None
        assert len(provider.submits) == 1

        # Also test missing video stream and out-of-range fps directly in _resolve_fps.
        take_fp = world["project_dir"] / "take-01.mp4"
        monkeypatch.setattr(speech, "probe_media", lambda _p: {"streams": [{"codec_type": "audio"}]})
        with pytest.raises(speech.BatchError) as exc_info:
            speech._resolve_fps(take_fp)
        assert exc_info.value.code == "frame_rate_unreadable"

        monkeypatch.setattr(speech, "probe_media", lambda _p: {"streams": [{"codec_type": "video", "avg_frame_rate": "200/1"}]})
        with pytest.raises(speech.BatchError) as exc_info:
            speech._resolve_fps(take_fp)
        assert exc_info.value.code == "frame_rate_unreadable"

        # Restore real probe -> retry finishes free without extra submit.
        monkeypatch.setattr(speech, "probe_media", orig_probe)
        c2, _ = cli._request(
            server.server_port, "/api/desk/run/speech.start",
            body={"projectId": pid, "runId": failed["runId"], "key": "fps-2"}, headers=agent_hdr,
        )
        assert c2 == 200
        ready = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" else None)(
                _speech_show(server, browser_hdr, pid)
            ),
            timeout=30.0,
        )
        assert ready["first"] is not None
        assert len(provider.submits) == 1

        # Verify 30, 29.97, and 25 fps takes preserve exact frame rate in the built Concat project.
        for label, rate_arg, expected_fps in (
            ("r30", "30", 30.0),
            ("r2997", "30000/1001", 29.97),
            ("r25", "25", 25.0),
        ):
            fp = world["project_dir"] / f"fps-{label}.mp4"
            subprocess.run([
                "ffmpeg", "-y", "-v", "error", "-nostdin",
                "-f", "lavfi", "-i", f"color=c=green:s=160x90:r={rate_arg}:d=2.8",
                "-f", "lavfi", "-i", "anoisesrc=d=2.8:c=pink:r=48000:a=0.35:s=77",
                "-af", "volume=enable='between(t,1.1,1.9)':volume=0",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-ar", "48000", "-ac", "1",
                str(fp),
            ], check=True, capture_output=True, text=True, timeout=60)
            p_fps = _create_project(app, world["project_dir"], title=f"帧率{label}")
            _, r_takes = speech._resolve_local_takes(app, p_fps["id"], [{"name": fp.name}])
            spec = speech._build_delivery_spec(r_takes)
            assert abs(spec["fps"] - expected_fps) <= 0.02
            c_a, r_a = cli._request(
                server.server_port, "/api/desk/run/speech.start",
                body={"projectId": p_fps["id"], "takes": [{"name": fp.name}], "key": f"fps-val-{label}"}, headers=agent_hdr,
            )
            assert c_a == 428
            assert cli._request(
                server.server_port, "/api/desk/run/asks.decide",
                body={"askId": r_a["askId"], "decision": "approve"}, headers=browser_hdr,
            )[0] == 200
            done_p = _wait_for(
                lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" else None)(
                    _speech_show(server, browser_hdr, p_fps["id"])
                ),
                timeout=30.0,
            )
            edl_path = world["project_dir"] / "draft-project" / "speech" / done_p["runId"] / "1" / "spoken-edl.json"
            edl_data = json.loads(edl_path.read_text(encoding="utf-8"))
            assert abs(float(edl_data["delivery_spec"]["fps"]) - expected_fps) <= 0.02
    finally:
        _stop_server(server, worker)


def test_report_progress_error_continues_and_logs_once_without_secrets(tmp_path, monkeypatch, caplog):
    from studio import speech

    world = _setup_world(tmp_path, monkeypatch, take_count=2)
    provider = _FakeProvider()
    server, app, worker = _start_server(world, provider=provider)
    try:
        proj = _create_project(app, world["project_dir"], title="保密作品标题甲")
        pid = proj["id"]
        _, resolved = speech._resolve_local_takes(app, pid, [{"name": "take-01.mp4"}, {"name": "take-02.mp4"}])
        for t in resolved:
            t["takeKey"] = speech_job.take_key(t)
        keys = [t["takeKey"] for t in resolved]
        snap = speech._read_script_snapshot(app, pid)
        ledger = speech._new_ledger(
            project_id=pid, line="local", takes=resolved, editor="concat",
            project_dir=world["project_dir"], media_root=world["media_root"],
            script_snapshot=snap, state="sound",
        )
        ledger["approved"] = {"askId": "ask_prog", "keys": keys, "cap": 0.02, "ackDouble": False, "ackDoubleKeys": [], "ackDoubleUsed": []}
        speech._write_ledger(app, ledger)

        calls = {"n": 0}

        def broken_progress(**_kw):
            calls["n"] += 1
            raise RuntimeError(f"secret {world['project_dir']} 保密作品标题甲")

        with caplog.at_level("WARNING", logger="studio.speech"):
            speech._execute_pipeline(app, pid, ledger["runId"], exec_ctx={"report_progress": broken_progress})
        assert calls["n"] >= 3
        prog_logs = [r.getMessage() for r in caplog.records if "更新口播进度失败" in r.getMessage()]
        assert len(prog_logs) == 1
        assert str(world["project_dir"]) not in prog_logs[0]
        assert "保密作品标题甲" not in prog_logs[0]
        done = speech._load_run(app, pid, ledger["runId"])
        assert done["state"] == "ready"
    finally:
        _stop_server(server, worker)


def test_corrupt_ledger_logs_once_per_file_version_and_no_path_or_title(tmp_path, monkeypatch, caplog):
    from studio import speech

    world = _setup_world(tmp_path, monkeypatch, take_count=1)
    server, app, worker = _start_server(world, provider=_FakeProvider())
    try:
        proj = _create_project(app, world["project_dir"], title="保密坏账本作品")
        pid = proj["id"]
        pdir = speech._project_speech_dir(app, pid)
        pdir.mkdir(parents=True, exist_ok=True)
        bad_path = pdir / "sp_deadbeefdeadbeef.json"
        write_bytes_atomic(bad_path, b"{broken", random_temp=True, cleanup="error", mode=0o600)

        caplog.clear()
        with caplog.at_level("WARNING", logger="studio.speech"):
            for _ in range(5):
                ledgers, bad_files = speech._read_project_ledgers(app, pid)
                assert ledgers == [] and bad_files == [bad_path.name]
        msgs = [r.getMessage() for r in caplog.records if "跳过读不懂的口播账本" in r.getMessage()]
        assert len(msgs) == 1
        assert str(bad_path) not in msgs[0]
        assert bad_path.name not in msgs[0]
        assert pid not in msgs[0]
        assert "保密坏账本作品" not in msgs[0]

        # Changing file contents triggers one more warning, then stays silent again.
        write_bytes_atomic(bad_path, b"{broken-v2-longer", random_temp=True, cleanup="error", mode=0o600)
        with caplog.at_level("WARNING", logger="studio.speech"):
            speech._read_project_ledgers(app, pid)
            speech._read_project_ledgers(app, pid)
        msgs2 = [r.getMessage() for r in caplog.records if "跳过读不懂的口播账本" in r.getMessage()]
        assert len(msgs2) == 2
    finally:
        _stop_server(server, worker)


def test_cached_probe_duration_logs_narrow_errors_and_returns_none(tmp_path, monkeypatch, caplog):
    from studio import speech
    from edit_backends.editors.kdenlive_render import ContractError

    fp = tmp_path / "weird.mp4"
    fp.write_bytes(b"abc")
    speech._DURATION_CACHE.clear()

    monkeypatch.setattr(speech_job, "_probe_audio_duration", lambda _p: (_ for _ in ()).throw(ValueError("bad dur")))
    with caplog.at_level("WARNING", logger="studio.speech"):
        assert speech._cached_probe_duration(fp) is None
    assert any("解析音频时长失败" in r.getMessage() for r in caplog.records)
    assert all(str(fp) not in r.getMessage() for r in caplog.records)

    fp2 = tmp_path / "noaudio.mp4"
    fp2.write_bytes(b"def")
    caplog.clear()
    monkeypatch.setattr(
        speech_job, "_probe_audio_duration",
        lambda _p: (_ for _ in ()).throw(speech_job.SpeechJobError("audio_missing")),
    )
    monkeypatch.setattr(speech, "probe_media", lambda _p: (_ for _ in ()).throw(ContractError("media_probe_failed")))
    with caplog.at_level("WARNING", logger="studio.speech"):
        assert speech._cached_probe_duration(fp2) is None
    assert any("读取无音轨录像时长失败" in r.getMessage() for r in caplog.records)
    assert all(str(fp2) not in r.getMessage() for r in caplog.records)


def test_atomic_rebuild_rollback_four_paths_desk(tmp_path, monkeypatch):
    from creative import speech_first
    from edit_backends.interface import BackendError
    from studio import speech
    from studio.roughcut.export_ticket import ExportTicketError

    world = _setup_world(tmp_path, monkeypatch, take_count=2)
    provider = _FakeProvider()
    s, app, w = _start_server(world, provider=provider)
    try:
        hdr = _browser_headers(s)
        proj = _create_project(app, world["project_dir"], title="策划台四类回滚")
        pid = proj["id"]
        _write_handoff(world, proj, job_id="job_desk_atomic_4")
        asking = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "asking" else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=15,
        )
        cli._request(s.server_port, "/api/desk/run/asks.decide",
                     body={"askId": asking["ask"]["askId"], "decision": "approve"}, headers=hdr)
        ready1 = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=30,
        )
        run_id = ready1["runId"]
        assert len(provider.submits) == 2
        digest = hashlib.sha256(b"job_desk_atomic_4").hexdigest()[:32]
        run_dir = world["workspace_dir"] / "runs" / digest
        editor_dir = run_dir / "editor"
        editor_json = editor_dir / "concat-project" / "concat.json"
        v1_bytes = editor_json.read_bytes()
        v1_ledger = speech._load_run(app, pid, run_id)
        v1_script_snap = dict(v1_ledger["scriptSnapshot"])
        v1_script_text = str(v1_ledger["scriptText"])
        cut_items = [{"id": c["id"], "do": "keep"} for c in ready1["cuts"][:2]]
        assert cut_items

        # 1) Rebuild failure: while building, pendingCount is exposed and confirmed decisions stay untouched;
        #    on failure, real fail code is kept, pending is cleared, and v1 is restored.
        orig_build = speech_first.build_first
        entered_fail = threading.Event()
        release_fail = threading.Event()

        def fail_once(*args, **kwargs):
            entered_fail.set()
            release_fail.wait(timeout=10)
            raise BackendError("concat_app_missing")

        monkeypatch.setattr(speech_first, "build_first", fail_once)
        c_cut1, r_cut1 = cli._request(
            s.server_port, "/api/desk/run/speech.cuts",
            body={"projectId": pid, "runId": run_id, "version": 1, "items": cut_items},
            headers=hdr,
        )
        assert c_cut1 == 200 and r_cut1["data"]["state"] == "building"
        assert r_cut1["data"]["pendingCount"] == len(cut_items)
        assert entered_fail.wait(timeout=10)
        building_show = _speech_show(s, hdr, pid)[1]["data"]
        assert building_show["state"] == "building"
        assert building_show["pendingCount"] == len(cut_items)
        mid_ledger = speech._load_run(app, pid, run_id)
        assert mid_ledger["decisions"] == {}
        assert mid_ledger["pendingDecisions"] == {item["id"]: item["do"] for item in cut_items}
        release_fail.set()

        failed1 = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "failed" else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=20,
        )
        assert failed1["version"] == 1
        assert failed1["fail"]["code"] == "editor_unavailable"
        assert "pendingCount" not in failed1
        assert editor_json.read_bytes() == v1_bytes
        l_fail = speech._load_run(app, pid, run_id)
        assert l_fail["decisions"] == {}
        assert l_fail["scriptSnapshot"] == v1_script_snap
        assert l_fail["scriptText"] == v1_script_text
        assert l_fail.get("pendingDecisions") is None
        assert l_fail.get("pendingScriptSnapshot") is None
        assert l_fail.get("pendingScriptText") is None
        assert l_fail.get("pendingVersion") is None
        assert l_fail.get("buildSwap") is None

        # 2) User speech.stop during build: restores v1 and clears pending without overwriting confirmed decisions.
        entered_stop = threading.Event()

        def hang_for_stop(*args, should_stop=None, **kwargs):
            entered_stop.set()
            while True:
                if should_stop is not None and should_stop():
                    raise batch.BatchError("stopped")
                time.sleep(0.02)

        monkeypatch.setattr(speech_first, "build_first", hang_for_stop)
        c_cut2, r_cut2 = cli._request(
            s.server_port, "/api/desk/run/speech.cuts",
            body={"projectId": pid, "runId": run_id, "version": 1, "items": cut_items},
            headers=hdr,
        )
        assert c_cut2 == 200 and r_cut2["data"]["pendingCount"] == len(cut_items)
        assert entered_stop.wait(timeout=10)
        c_st, _ = cli._request(
            s.server_port, "/api/desk/run/speech.stop",
            body={"projectId": pid, "runId": run_id},
            headers=hdr,
        )
        assert c_st == 200
        stopped = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "stopped" else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=10,
        )
        assert stopped["version"] == 1 and stopped["fail"] is None
        assert editor_json.read_bytes() == v1_bytes
        l_stop = speech._load_run(app, pid, run_id)
        assert l_stop["decisions"] == {}
        assert l_stop.get("pendingDecisions") is None
        assert l_stop.get("pendingVersion") is None
        assert l_stop.get("buildSwap") is None

        # 3) Crash recovery without fail_build mock: resume_runs recovers v1 and does NOT build phantom v2.
        monkeypatch.setattr(speech_first, "build_first", orig_build)
        backup_dir = run_dir / "editor-v1"
        os.replace(editor_dir, backup_dir)
        (editor_dir / "concat-project").mkdir(parents=True, exist_ok=True)
        (editor_dir / "concat-project" / "concat.json").write_text('{"corrupt": true}', encoding="utf-8")
        mdir = speech._media_dir(app, pid, run_id)
        (mdir / "first-2.mp4").write_bytes(b"orphan-v2")
        (mdir / ".stage-v2").mkdir(parents=True, exist_ok=True)
        (mdir / ".stage-v2" / "tmp.mp4").write_bytes(b"stage")

        def seed_crashed(fresh):
            fresh["state"] = "building"
            fresh["version"] = 1
            fresh["pendingVersion"] = 2
            fresh["pendingDecisions"] = {item["id"]: item["do"] for item in cut_items}
            fresh["buildSwap"] = {
                "prev": str(backup_dir),
                "target": str(editor_dir),
                "version": 2,
                "prevVersion": 1,
            }

        speech._mutate_ledger(app, pid, run_id, seed_crashed)
        resumed = speech.resume_runs(app)
        assert run_id not in resumed
        assert editor_json.read_bytes() == v1_bytes
        assert not (mdir / "first-2.mp4").exists()
        assert not (mdir / ".stage-v2").exists()
        l_crash = speech._load_run(app, pid, run_id)
        assert l_crash["state"] == "failed"
        assert l_crash["fail"]["code"] == "build_failed"
        assert l_crash["version"] == 1
        assert l_crash["decisions"] == {}
        assert l_crash.get("pendingDecisions") is None
        assert l_crash.get("pendingVersion") is None
        assert l_crash.get("buildSwap") is None

        # 4) Legitimate ExportTicketError still commits v2 with exportPending=True and 0 extra ASR calls.
        orig_issue = speech.issue_export

        def ticket_err(*args, **kwargs):
            raise ExportTicketError(503, "export_unreadable", "导出记录暂时读不到")

        monkeypatch.setattr(speech, "issue_export", ticket_err)
        c_cut4, r_cut4 = cli._request(
            s.server_port, "/api/desk/run/speech.cuts",
            body={"projectId": pid, "runId": run_id, "version": 1, "items": cut_items},
            headers=hdr,
        )
        assert c_cut4 == 200, r_cut4
        ready2 = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=30,
        )
        monkeypatch.setattr(speech, "issue_export", orig_issue)
        assert ready2["version"] == 2
        assert len(provider.submits) == 2
        l_done = speech._load_run(app, pid, run_id)
        assert l_done["exportPending"] is True
        assert l_done["decisions"] == {item["id"]: item["do"] for item in cut_items}
        assert l_done.get("pendingDecisions") is None
        assert l_done.get("pendingVersion") is None
        assert l_done.get("buildSwap") is None
    finally:
        _stop_server(s, w)


def test_atomic_rebuild_rollback_four_paths_local(tmp_path, monkeypatch):
    from creative import speech_first
    from edit_backends.interface import BackendError
    from studio import speech

    world = _setup_world(tmp_path, monkeypatch, take_count=2)
    provider = _FakeProvider()
    s, app, w = _start_server(world, provider=provider)
    try:
        hdr = _browser_headers(s)
        agent_hdr = _agent_headers(world["state_dir"], s)
        proj = _create_project(app, world["project_dir"], title="本地四类回滚", script_text="这是第段话。")
        pid = proj["id"]
        c_ask, r_ask = cli._request(
            s.server_port, "/api/desk/run/speech.start",
            body={"projectId": pid, "takes": [{"name": "take-01.mp4"}, {"name": "take-02.mp4"}]},
            headers=agent_hdr,
        )
        assert c_ask == 428, r_ask
        cli._request(s.server_port, "/api/desk/run/asks.decide",
                     body={"askId": r_ask["askId"], "decision": "approve"}, headers=hdr)
        ready1 = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=30,
        )
        run_id = ready1["runId"]
        assert len(provider.submits) == 2
        v1_dir = world["project_dir"] / "draft-project" / "speech" / run_id / "1"
        v2_dir = world["project_dir"] / "draft-project" / "speech" / run_id / "2"
        v1_json = v1_dir / "concat-project" / "concat.json"
        v1_bytes = v1_json.read_bytes()
        mdir = speech._media_dir(app, pid, run_id)
        v1_ledger = speech._load_run(app, pid, run_id)
        v1_script_snap = dict(v1_ledger["scriptSnapshot"])
        v1_script_text = str(v1_ledger["scriptText"])
        cut_items = [{"id": c["id"], "do": "keep"} for c in ready1["cuts"][:1]]
        assert cut_items

        # Edit local script so speech.recut has a new script snapshot to stage in pendingScript*.
        new_script_text = "这是第段话。\n补加的新句子。"
        script_service.save_draft(app, pid, base_version=v1_script_snap["version"], text=new_script_text, actor="user")
        orig_build = speech_first.build_first
        orig_issue = speech.issue_export

        # 1) Rebuild failure on local speech.recut: confirmed script stays v1 while building and after failure.
        entered_fail = threading.Event()
        release_fail = threading.Event()

        def fail_recut(*args, output_dir, **kwargs):
            (Path(output_dir) / "concat-project").mkdir(parents=True, exist_ok=True)
            (Path(output_dir) / "concat-project" / "partial.tmp").write_text("half", encoding="utf-8")
            entered_fail.set()
            release_fail.wait(timeout=10)
            raise BackendError("concat_app_missing")

        monkeypatch.setattr(speech_first, "build_first", fail_recut)
        c_rec, r_rec = cli._request(
            s.server_port, "/api/desk/run/speech.recut",
            body={"projectId": pid, "runId": run_id},
            headers=hdr,
        )
        assert c_rec == 200 and r_rec["data"]["state"] == "building"
        assert r_rec["data"]["pendingCount"] == 0
        assert entered_fail.wait(timeout=10)
        mid = speech._load_run(app, pid, run_id)
        assert mid["scriptSnapshot"] == v1_script_snap
        assert mid["scriptText"] == v1_script_text
        assert mid["pendingScriptText"] == new_script_text
        assert mid["pendingScriptSnapshot"]["version"] == v1_script_snap["version"] + 1
        release_fail.set()

        failed1 = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "failed" else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=20,
        )
        assert failed1["version"] == 1
        assert failed1["fail"]["code"] == "editor_unavailable"
        assert failed1["script"]["changed"] is not None and failed1["script"]["changed"]["canRecut"] is True
        assert v1_json.read_bytes() == v1_bytes
        assert not v2_dir.exists()
        assert not (mdir / "first-2.mp4").exists()
        l_fail = speech._load_run(app, pid, run_id)
        assert l_fail["scriptSnapshot"] == v1_script_snap
        assert l_fail["scriptText"] == v1_script_text
        assert l_fail["decisions"] == {}
        assert l_fail.get("pendingScriptSnapshot") is None
        assert l_fail.get("pendingScriptText") is None
        assert l_fail.get("pendingDecisions") is None
        assert l_fail.get("pendingVersion") is None
        assert l_fail.get("buildSwap") is None

        # 2) User speech.stop after issue_export on local speech.cuts: restores v1 and clears pending + v2 dir.
        monkeypatch.setattr(speech_first, "build_first", orig_build)

        def stop_during_issue(*args, **kwargs):
            res = orig_issue(*args, **kwargs)
            speech._stop_event(app, run_id).set()
            return res

        monkeypatch.setattr(speech, "issue_export", stop_during_issue)
        c_cut, r_cut = cli._request(
            s.server_port, "/api/desk/run/speech.cuts",
            body={"projectId": pid, "runId": run_id, "version": 1, "items": cut_items},
            headers=hdr,
        )
        assert c_cut == 200 and r_cut["data"]["pendingCount"] == len(cut_items)
        stopped = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "stopped" else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=30,
        )
        monkeypatch.setattr(speech, "issue_export", orig_issue)
        assert stopped["version"] == 1 and stopped["fail"] is None
        assert v1_json.read_bytes() == v1_bytes
        assert not v2_dir.exists()
        assert not (mdir / "first-2.mp4").exists()
        l_stop = speech._load_run(app, pid, run_id)
        assert l_stop["decisions"] == {}
        assert l_stop["scriptSnapshot"] == v1_script_snap
        assert l_stop.get("pendingDecisions") is None
        assert l_stop.get("pendingVersion") is None
        assert l_stop.get("buildSwap") is None

        # 3) Crash recovery on local rebuild via resume_runs/_recover_build_swap: cleans partial v2 dir & pending.
        (v2_dir / "concat-project").mkdir(parents=True, exist_ok=True)
        (v2_dir / "concat-project" / "concat.json").write_text('{"half": true}', encoding="utf-8")
        (mdir / "first-2.mp4").write_bytes(b"orphan-local-v2")
        (mdir / ".stage-v2").mkdir(parents=True, exist_ok=True)

        def seed_local_crash(fresh):
            fresh["state"] = "building"
            fresh["version"] = 1
            fresh["pendingVersion"] = 2
            fresh["pendingDecisions"] = {item["id"]: item["do"] for item in cut_items}
            fresh["pendingScriptSnapshot"] = {"version": v1_script_snap["version"] + 1, "segments": [{"no": 1, "id": "s1", "text": new_script_text}]}
            fresh["pendingScriptText"] = new_script_text
            fresh["buildSwap"] = {
                "prev": None,
                "target": str(v2_dir),
                "version": 2,
                "prevVersion": 1,
            }

        speech._mutate_ledger(app, pid, run_id, seed_local_crash)
        resumed = speech.resume_runs(app)
        assert run_id not in resumed
        assert v1_json.read_bytes() == v1_bytes
        assert not v2_dir.exists()
        assert not (mdir / "first-2.mp4").exists()
        assert not (mdir / ".stage-v2").exists()
        l_crash = speech._load_run(app, pid, run_id)
        assert l_crash["state"] == "failed"
        assert l_crash["fail"]["code"] == "build_failed"
        assert l_crash["version"] == 1
        assert l_crash["decisions"] == {}
        assert l_crash["scriptSnapshot"] == v1_script_snap
        assert l_crash["scriptText"] == v1_script_text
        assert l_crash.get("pendingDecisions") is None
        assert l_crash.get("pendingScriptSnapshot") is None
        assert l_crash.get("pendingScriptText") is None
        assert l_crash.get("pendingVersion") is None
        assert l_crash.get("buildSwap") is None

        # 4) issue_export unexpected OSError on local speech.recut: rolls back and retry succeeds with 0 extra submits.
        def fail_issue_os(*args, **kwargs):
            raise OSError("local ticket disk error")

        monkeypatch.setattr(speech, "issue_export", fail_issue_os)
        c_rec4, _ = cli._request(
            s.server_port, "/api/desk/run/speech.recut",
            body={"projectId": pid, "runId": run_id},
            headers=hdr,
        )
        assert c_rec4 == 200
        failed4 = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "failed" else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=30,
        )
        assert failed4["version"] == 1
        assert failed4["fail"]["code"] == "build_io_failed"
        assert v1_json.read_bytes() == v1_bytes
        assert not v2_dir.exists()
        assert not (mdir / "first-2.mp4").exists()
        l_f4 = speech._load_run(app, pid, run_id)
        assert l_f4["scriptSnapshot"] == v1_script_snap
        assert l_f4["scriptText"] == v1_script_text
        assert l_f4.get("pendingScriptSnapshot") is None
        assert l_f4.get("pendingScriptText") is None
        assert l_f4.get("pendingVersion") is None
        assert l_f4.get("buildSwap") is None

        monkeypatch.setattr(speech, "issue_export", orig_issue)
        c_ok, _ = cli._request(
            s.server_port, "/api/desk/run/speech.recut",
            body={"projectId": pid, "runId": run_id},
            headers=hdr,
        )
        assert c_ok == 200
        ready2 = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=30,
        )
        assert ready2["version"] == 2
        assert ready2["script"]["changed"] is None
        assert (v2_dir / "concat-project" / "concat.json").is_file()
        assert len(provider.submits) == 2
        l_done = speech._load_run(app, pid, run_id)
        assert l_done["scriptText"] == new_script_text
        assert l_done["scriptSnapshot"]["version"] == v1_script_snap["version"] + 1
        assert l_done.get("pendingScriptSnapshot") is None
        assert l_done.get("pendingScriptText") is None
        assert l_done.get("pendingDecisions") is None
    finally:
        _stop_server(s, w)


def test_legacy_ledger_without_pending_fields_compat(tmp_path, monkeypatch):
    from studio import speech

    world = _setup_world(tmp_path, monkeypatch, take_count=1)
    provider = _FakeProvider()
    s, app, w = _start_server(world, provider=provider)
    try:
        hdr = _browser_headers(s)
        agent_hdr = _agent_headers(world["state_dir"], s)
        proj = _create_project(app, world["project_dir"], title="历史账本兼容")
        pid = proj["id"]
        c_ask, r_ask = cli._request(
            s.server_port, "/api/desk/run/speech.start",
            body={"projectId": pid, "takes": [{"name": "take-01.mp4"}]},
            headers=agent_hdr,
        )
        assert c_ask == 428
        cli._request(s.server_port, "/api/desk/run/asks.decide",
                     body={"askId": r_ask["askId"], "decision": "approve"}, headers=hdr)
        ready1 = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=30,
        )
        run_id = ready1["runId"]

        # Strip new pending* keys to simulate a historical ledger on disk (BE-12).
        def strip_pending(fresh):
            for key in ("pendingDecisions", "pendingScriptSnapshot", "pendingScriptText"):
                fresh.pop(key, None)

        speech._mutate_ledger(app, pid, run_id, strip_pending)
        raw_disk = json.loads(speech._ledger_path(app, pid, run_id).read_text(encoding="utf-8"))
        assert "pendingDecisions" not in raw_disk
        assert "pendingScriptSnapshot" not in raw_disk
        assert "pendingScriptText" not in raw_disk

        c_show, r_show = _speech_show(s, hdr, pid)
        assert c_show == 200 and r_show["data"]["state"] == "ready" and r_show["data"]["version"] == 1

        # Triggering speech.start (build_only fallback to confirmed fields) works with 0 extra submits.
        speech._mutate_ledger(app, pid, run_id, lambda f: f.__setitem__("state", "failed"))
        c_start, r_start = cli._request(
            s.server_port, "/api/desk/run/speech.start",
            body={"projectId": pid, "runId": run_id},
            headers=agent_hdr,
        )
        assert c_start == 200, r_start
        ready2 = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=30,
        )
        assert ready2["version"] == 2
        assert len(provider.submits) == 1
    finally:
        _stop_server(s, w)


def _make_take_with_silence(path: Path, *, duration: float, silence: tuple[float, float], seed: int) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    s0, s1 = silence
    a_filter = f"volume=enable='between(t,{s0},{s1})':volume=0"
    cmd = [
        "ffmpeg", "-y", "-v", "error", "-nostdin",
        "-f", "lavfi", "-i", f"color=c=blue:s=160x90:r=25:d={duration}",
        "-f", "lavfi", "-i", f"anoisesrc=d={duration}:c=pink:r=48000:a=0.35:s={seed}",
        "-af", a_filter,
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-ar", "48000", "-ac", "1",
        str(path),
    ]
    subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=60)
    return path


class _ScriptedProvider(_FakeProvider):
    def __init__(self, take_specs: list[list[tuple[float, float, str]]]):
        super().__init__()
        self._take_specs = take_specs

    def fetch(self, task_id: str, *, language=None, should_stop=None):
        with self.lock:
            self.fetches.append(task_id)
            idx = int(task_id.split("_")[1]) - 1
        segs = self._take_specs[idx]
        words = [{"text": txt, "start": a, "end": b} for a, b, txt in segs]
        return {
            "provider": self.name,
            "language": language or "zh",
            "segments": [{
                "id": 0,
                "start_sec": words[0]["start"],
                "end_sec": words[-1]["end"],
                "text": "".join(w["text"] for w in words),
                "words": words,
            }],
            "words": words,
        }


def test_speech_cuts_retake_first_e2e_and_script_invalidation(tmp_path, monkeypatch):
    """End-to-end speech.cuts 'first' keeps pass 1 & cuts pass 2, enforces 400/422/409 atomically, and cleans stale 'first' on script recut."""
    from studio import speech

    world = _setup_world(tmp_path, monkeypatch, take_count=0)
    t1 = _make_take_with_silence(world["project_dir"] / "take-01.mp4", duration=5.0, silence=(3.2, 4.2), seed=801)
    t2 = _make_take_with_silence(world["project_dir"] / "take-02.mp4", duration=4.5, silence=(0.0, 0.05), seed=802)
    world["takes"] = [
        {"ref": t1.name, "sha256": file_sha256(t1)},
        {"ref": t2.name, "sha256": file_sha256(t2)},
    ]
    provider = _ScriptedProvider([
        [
            (0.10, 0.40, "其实"),
            (0.45, 1.00, "第一句开头。"),
            (1.10, 1.80, "第二句讲重点。"),
            (1.90, 3.00, "顺便插一句闲话。"),
            (4.30, 4.85, "这里接着闲聊。"),
        ],
        [
            (0.20, 0.90, "第二句讲重点。"),
            (1.00, 1.40, "这一句语速超级超级超级快。"),
            (1.50, 2.20, "最后一句收尾。"),
            (2.30, 2.80, "半句重说"),
            (2.90, 4.10, "半句重说补全。"),
        ],
    ])
    s, app, w = _start_server(world, provider=provider)
    try:
        hdr = _browser_headers(s)
        agent_hdr = _agent_headers(world["state_dir"], s)
        script_v1 = "第一句开头。第二句讲重点。这一句语速超级超级超级快。最后一句收尾。半句重说补全。稿子里漏掉的一句。"
        proj = _create_project(app, world["project_dir"], title="重说留第一遍端到端", script_text=script_v1)
        pid = proj["id"]

        c_ask, r_ask = cli._request(
            s.server_port, "/api/desk/run/speech.start",
            body={"projectId": pid, "takes": [{"name": "take-01.mp4"}, {"name": "take-02.mp4"}]},
            headers=agent_hdr,
        )
        assert c_ask == 428, r_ask
        cli._request(s.server_port, "/api/desk/run/asks.decide",
                     body={"askId": r_ask["askId"], "decision": "approve"}, headers=hdr)
        ready1 = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=30,
        )
        run_id = ready1["runId"]
        assert ready1["version"] == 1
        assert len(provider.submits) == 2

        ret_ok = next(c for c in ready1["listen"] if c["kind"] == "retake" and "第二句讲重点" in c["text"])
        ret_inelig = next(c for c in ready1["cuts"] if c["kind"] == "retake" and "半句重说" in c["text"])
        filler = next(c for c in ready1["cuts"] if c["kind"] == "filler")
        pause = next(c for c in ready1["cuts"] if c["kind"] == "pause")
        fast_item = next(c for c in ready1["listen"] if c["kind"] == "fast")
        missed_item = next(c for c in ready1["listen"] if c["kind"] == "missed")

        assert ret_ok["actions"] == ["first", "cut", "twice"]
        assert "first" not in ret_inelig["actions"]
        assert filler["actions"] == ["cut", "keep"]
        assert pause["actions"] == ["cut", "keep", "longer"]
        assert fast_item["actions"] == []
        assert missed_item["actions"] == []

        ledger_path = speech._ledger_path(app, pid, run_id)
        v1_ledger = speech._load_run(app, pid, run_id)
        assert ret_ok["id"] in (v1_ledger.get("retakeBindings") or {})
        assert ret_inelig["id"] not in (v1_ledger.get("retakeBindings") or {})
        assert v1_ledger["decisions"] == {}
        v1_bytes = ledger_path.read_bytes()

        # 1) Unregistered actions ("twice", arbitrary string) -> 400 invalid_parameters, zero disk change.
        for bad_do in ("twice", "delete_all"):
            c_bad, r_bad = cli._request(
                s.server_port, "/api/desk/run/speech.cuts",
                body={"projectId": pid, "runId": run_id, "version": 1, "items": [{"id": ret_ok["id"], "do": bad_do}]},
                headers=hdr,
            )
            assert c_bad == 400 and r_bad["error"]["code"] == "invalid_parameters", (bad_do, c_bad, r_bad)

        # 2) Unknown cut ID -> 422 cut_unknown.
        c_unk, r_unk = cli._request(
            s.server_port, "/api/desk/run/speech.cuts",
            body={"projectId": pid, "runId": run_id, "version": 1, "items": [{"id": "unknown_cut_id", "do": "keep"}]},
            headers=hdr,
        )
        assert c_unk == 422 and r_unk["error"]["code"] == "cut_unknown", (c_unk, r_unk)

        # 3) Registered action incompatible with item kind/eligibility -> 422 decision_invalid.
        invalid_single_cases = [
            (ret_inelig["id"], "first"),
            (ret_ok["id"], "longer"),
            (filler["id"], "longer"),
            (filler["id"], "first"),
            (pause["id"], "first"),
            (fast_item["id"], "keep"),
            (fast_item["id"], "cut"),
            (missed_item["id"], "keep"),
            (missed_item["id"], "first"),
        ]
        for cid, action in invalid_single_cases:
            c_inv, r_inv = cli._request(
                s.server_port, "/api/desk/run/speech.cuts",
                body={"projectId": pid, "runId": run_id, "version": 1, "items": [{"id": cid, "do": action}]},
                headers=hdr,
            )
            assert c_inv == 422 and r_inv["error"]["code"] == "decision_invalid", (cid, action, c_inv, r_inv)

        # 4) Mixed valid + invalid batches reject atomically with zero state/disk mutation.
        mixed_batches = [
            (422, "decision_invalid", [{"id": ret_ok["id"], "do": "first"}, {"id": ret_inelig["id"], "do": "first"}]),
            (422, "decision_invalid", [{"id": pause["id"], "do": "keep"}, {"id": filler["id"], "do": "longer"}]),
            (422, "cut_unknown", [{"id": ret_ok["id"], "do": "first"}, {"id": "missing_id", "do": "keep"}]),
            (400, "invalid_parameters", [{"id": pause["id"], "do": "keep"}, {"id": ret_ok["id"], "do": "twice"}]),
        ]
        for exp_status, exp_code, items in mixed_batches:
            c_mix, r_mix = cli._request(
                s.server_port, "/api/desk/run/speech.cuts",
                body={"projectId": pid, "runId": run_id, "version": 1, "items": items},
                headers=hdr,
            )
            assert c_mix == exp_status and r_mix["error"]["code"] == exp_code, (items, c_mix, r_mix)

        assert ledger_path.read_bytes() == v1_bytes
        after_reject = speech._load_run(app, pid, run_id)
        assert after_reject["decisions"] == {}
        assert after_reject.get("pendingDecisions") is None
        assert after_reject["state"] == "ready"
        assert after_reject["version"] == 1

        # 5) Valid 'first' recut succeeds end-to-end: pass 1 kept, pass 2 cut, effectiveDecisions & retakeBindings persisted.
        c_first, r_first = cli._request(
            s.server_port, "/api/desk/run/speech.cuts",
            body={
                "projectId": pid,
                "runId": run_id,
                "version": 1,
                "items": [{"id": ret_ok["id"], "do": "first"}, {"id": pause["id"], "do": "keep"}],
            },
            headers=hdr,
        )
        assert c_first == 200 and r_first["data"]["state"] == "building", r_first
        ready2 = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" and r[1]["data"]["version"] == 2 else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=30,
        )
        ret_v2 = next(c for c in ready2["listen"] if c["id"] == ret_ok["id"])
        ret_cut_v2 = next(c for c in ready2["cuts"] if c["id"] == ret_ok["id"])
        assert ret_v2["chosen"] == "first"
        assert ret_cut_v2["chosen"] == "first"

        edl_v2 = json.loads(
            (world["project_dir"] / "draft-project" / "speech" / run_id / "2" / "spoken-edl.json").read_text(encoding="utf-8")
        )
        take1_clips = [c for c in edl_v2["clips"] if c["take_no"] == 1]
        take2_clips = [c for c in edl_v2["clips"] if c["take_no"] == 2]
        # Pass 1 on take 1 (1.10..1.80) is retained; pass 2 on take 2 (0.20..0.90) is cut out.
        assert any(c["source_start_sec"] <= 1.15 and c["source_end_sec"] >= 1.75 for c in take1_clips), take1_clips
        assert not any(c["source_start_sec"] < 0.85 and c["source_end_sec"] > 0.25 for c in take2_clips), take2_clips

        l_v2 = speech._load_run(app, pid, run_id)
        assert l_v2["decisions"] == {ret_ok["id"]: "first", pause["id"]: "keep"}
        assert ret_ok["id"] in (l_v2.get("retakeBindings") or {})
        assert len(provider.submits) == 2

        # 6) Stale version -> 409 version_changed.
        c_stale, r_stale = cli._request(
            s.server_port, "/api/desk/run/speech.cuts",
            body={"projectId": pid, "runId": run_id, "version": 1, "items": [{"id": ret_ok["id"], "do": "cut"}]},
            headers=hdr,
        )
        assert c_stale == 409 and r_stale["error"]["code"] == "version_changed", (c_stale, r_stale)

        # 7) Script change invalidates 'first': build_first cleans effectiveDecisions & commit_ready persists cleaned decisions/retakeBindings.
        script_v2 = "第一句开头。第二句讲重点。第二句讲重点。这一句语速超级超级超级快。最后一句收尾。半句重说补全。"
        script_service.save_draft(app, pid, base_version=l_v2["scriptSnapshot"]["version"], text=script_v2, actor="user")
        c_recut, r_recut = cli._request(
            s.server_port, "/api/desk/run/speech.recut",
            body={"projectId": pid, "runId": run_id},
            headers=hdr,
        )
        assert c_recut == 200, r_recut
        ready3 = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" and r[1]["data"]["version"] == 3 else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=30,
        )
        assert ready3["version"] == 3
        l_v3 = speech._load_run(app, pid, run_id)
        assert ret_ok["id"] not in l_v3["decisions"]
        assert l_v3["decisions"].get(pause["id"]) == "keep"
        assert ret_ok["id"] not in (l_v3.get("retakeBindings") or {})

        # 8) Refining guard -> 409 already_refining.
        speech._mutate_ledger(app, pid, run_id, lambda f: f.__setitem__("refining", True))
        c_ref, r_ref = cli._request(
            s.server_port, "/api/desk/run/speech.cuts",
            body={"projectId": pid, "runId": run_id, "version": 3, "items": [{"id": pause["id"], "do": "cut"}]},
            headers=hdr,
        )
        assert c_ref == 409 and r_ref["error"]["code"] == "already_refining", (c_ref, r_ref)
    finally:
        _stop_server(s, w)


def test_speech_cuts_validation_matrix_legacy_ledger_and_mock_compat(tmp_path, monkeypatch):
    """Verify tail/choppy/retake-keep rules, mixed batch preservation with existing decisions, legacy ledger without actions/retakeBindings, and legacy build_first doubles."""
    from creative import speech_first
    from studio import speech

    world = _setup_world(tmp_path, monkeypatch, take_count=1)
    provider = _FakeProvider()
    s, app, w = _start_server(world, provider=provider)
    try:
        hdr = _browser_headers(s)
        agent_hdr = _agent_headers(world["state_dir"], s)
        proj = _create_project(app, world["project_dir"], title="剪点校验矩阵与旧账本兼容")
        pid = proj["id"]
        c_ask, r_ask = cli._request(
            s.server_port, "/api/desk/run/speech.start",
            body={"projectId": pid, "takes": [{"name": "take-01.mp4"}]},
            headers=agent_hdr,
        )
        assert c_ask == 428
        cli._request(s.server_port, "/api/desk/run/asks.decide",
                     body={"askId": r_ask["askId"], "decision": "approve"}, headers=hdr)
        ready1 = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=30,
        )
        run_id = ready1["runId"]
        pause_id = ready1["cuts"][0]["id"]

        # Seed synthetic listen/cuts items covering choppy, non-extendable tail, extendable tail, and eligible retake.
        def seed_matrix(fresh):
            fresh["decisions"] = {pause_id: "keep"}
            fresh["cuts"].append({
                "id": "ret_elig", "kind": "retake", "takeNo": 1, "start": 0.2, "end": 0.6,
                "at": 0.2, "firstAt": 0.2, "text": "重说。", "state": "cut", "again": None,
                "actions": ["first", "cut", "twice"], "chosen": None,
            })
            fresh["listen"].extend([
                {
                    "id": "choppy_1", "kind": "choppy", "takeNo": 1, "start": 0.1, "end": 0.4,
                    "at": 0.1, "firstAt": 0.1, "text": "太碎", "state": "kept", "again": None,
                    "why": "这里切得太碎", "actions": [], "chosen": None,
                },
                {
                    "id": "tail_fixed", "kind": "tail", "takeNo": 1, "start": 1.0, "end": 1.0,
                    "at": 1.0, "firstAt": 1.0, "text": "不能放长", "state": "kept", "again": None,
                    "why": "后面没有画面可以放长了", "actions": ["keep"], "chosen": None,
                },
                {
                    "id": "tail_ext", "kind": "tail", "takeNo": 1, "start": 1.1, "end": 1.1,
                    "at": 1.1, "firstAt": 1.1, "text": "可以放长", "state": "kept", "again": None,
                    "why": "最后一个字像被切掉了", "actions": ["keep", "longer"], "chosen": None,
                },
            ])

        speech._mutate_ledger(app, pid, run_id, seed_matrix)
        ledger_path = speech._ledger_path(app, pid, run_id)
        before_bytes = ledger_path.read_bytes()

        # Choppy rejects all actions; non-extendable tail rejects 'longer'/'cut'/'first'; extendable tail rejects 'cut'/'first'.
        for cid, bad_do in (
            ("choppy_1", "keep"),
            ("choppy_1", "cut"),
            ("choppy_1", "longer"),
            ("choppy_1", "first"),
            ("tail_fixed", "longer"),
            ("tail_fixed", "cut"),
            ("tail_fixed", "first"),
            ("tail_ext", "cut"),
            ("tail_ext", "first"),
            ("ret_elig", "longer"),
        ):
            c_inv, r_inv = cli._request(
                s.server_port, "/api/desk/run/speech.cuts",
                body={"projectId": pid, "runId": run_id, "version": 1, "items": [{"id": cid, "do": bad_do}]},
                headers=hdr,
            )
            assert c_inv == 422 and r_inv["error"]["code"] == "decision_invalid", (cid, bad_do, c_inv, r_inv)

        # Mixed valid + invalid batch preserves existing confirmed decisions and leaves pendingDecisions None.
        c_mix, r_mix = cli._request(
            s.server_port, "/api/desk/run/speech.cuts",
            body={
                "projectId": pid,
                "runId": run_id,
                "version": 1,
                "items": [{"id": "tail_ext", "do": "longer"}, {"id": "tail_fixed", "do": "longer"}],
            },
            headers=hdr,
        )
        assert c_mix == 422 and r_mix["error"]["code"] == "decision_invalid", (c_mix, r_mix)
        assert ledger_path.read_bytes() == before_bytes
        l_mid = speech._load_run(app, pid, run_id)
        assert l_mid["decisions"] == {pause_id: "keep"}
        assert l_mid.get("pendingDecisions") is None
        allowed_mid = speech._allowed_actions_by_cut_id(l_mid)
        assert allowed_mid["ret_elig"] == frozenset({"first", "cut", "keep"})
        assert allowed_mid["tail_ext"] == frozenset({"keep", "longer"})
        assert allowed_mid["tail_fixed"] == frozenset({"keep"})
        assert allowed_mid["choppy_1"] == frozenset()

        # Legacy ledger (BE-12): strip actions and retakeBindings -> legacy retake rejects 'first' but accepts 'keep'; legacy tail rejects 'longer'.
        def strip_legacy_fields(fresh):
            fresh.pop("retakeBindings", None)
            for row in fresh["cuts"]:
                row.pop("actions", None)
            for row in fresh["listen"]:
                row.pop("actions", None)

        speech._mutate_ledger(app, pid, run_id, strip_legacy_fields)
        c_leg_first, r_leg_first = cli._request(
            s.server_port, "/api/desk/run/speech.cuts",
            body={"projectId": pid, "runId": run_id, "version": 1, "items": [{"id": "ret_elig", "do": "first"}]},
            headers=hdr,
        )
        assert c_leg_first == 422 and r_leg_first["error"]["code"] == "decision_invalid", (c_leg_first, r_leg_first)

        c_leg_tail, r_leg_tail = cli._request(
            s.server_port, "/api/desk/run/speech.cuts",
            body={"projectId": pid, "runId": run_id, "version": 1, "items": [{"id": "tail_ext", "do": "longer"}]},
            headers=hdr,
        )
        assert c_leg_tail == 422 and r_leg_tail["error"]["code"] == "decision_invalid", (c_leg_tail, r_leg_tail)

        # Compatibility with a build_first test double that neither accepts retake_bindings nor returns effectiveDecisions/retakeBindings.
        orig_build = speech_first.build_first
        called_legacy_double = {"yes": False}

        def legacy_double(
            takes,
            transcripts,
            script,
            delivery_spec,
            *,
            output_dir,
            media_dir,
            project_id,
            project_revision,
            decisions=None,
            media_root=None,
            should_stop=None,
            on_step=None,
        ):
            called_legacy_double["yes"] = True
            real = orig_build(
                takes,
                transcripts,
                script,
                delivery_spec,
                output_dir=output_dir,
                media_dir=media_dir,
                project_id=project_id,
                project_revision=project_revision,
                decisions=decisions,
                media_root=media_root,
                should_stop=should_stop,
                on_step=on_step,
            )
            real.pop("effectiveDecisions", None)
            real.pop("retakeBindings", None)
            return real

        monkeypatch.setattr(speech_first, "build_first", legacy_double)
        c_keep, r_keep = cli._request(
            s.server_port, "/api/desk/run/speech.cuts",
            body={"projectId": pid, "runId": run_id, "version": 1, "items": [{"id": "ret_elig", "do": "keep"}, {"id": "tail_fixed", "do": "keep"}]},
            headers=hdr,
        )
        assert c_keep == 200, r_keep
        ready2 = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" and r[1]["data"]["version"] == 2 else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=30,
        )
        assert called_legacy_double["yes"] is True
        assert ready2["version"] == 2
        l_done = speech._load_run(app, pid, run_id)
        assert l_done["decisions"] == {pause_id: "keep", "ret_elig": "keep", "tail_fixed": "keep"}
    finally:
        _stop_server(s, w)


def test_desk_rebuild_prep_failure_restores_v1_and_first_retry_keeps_choices(tmp_path, monkeypatch):
    from studio import speech

    world = _setup_world(tmp_path, monkeypatch, take_count=2)
    provider = _FakeProvider()
    s, app, w = _start_server(world, provider=provider)
    try:
        hdr = _browser_headers(s)
        proj = _create_project(app, world["project_dir"], title="desk准备阶段故障回滚")
        pid = proj["id"]
        _write_handoff(world, proj, job_id="job_desk_prep_fail")
        asking = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "asking" else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=15,
        )
        cli._request(s.server_port, "/api/desk/run/asks.decide",
                     body={"askId": asking["ask"]["askId"], "decision": "approve"}, headers=hdr)
        ready1 = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=30,
        )
        run_id = ready1["runId"]
        digest = hashlib.sha256(b"job_desk_prep_fail").hexdigest()[:32]
        run_dir = world["workspace_dir"] / "runs" / digest
        editor_dir = run_dir / "editor"
        backup_dir = run_dir / "editor-v1"
        editor_json = editor_dir / "concat-project" / "concat.json"
        v1_bytes = editor_json.read_bytes()
        cut_items = [{"id": c["id"], "do": "keep"} for c in ready1["cuts"] if c.get("state") == "cut"]
        if not cut_items:
            cut_items = [{"id": ready1["cuts"][0]["id"], "do": "cut"}]

        orig_mkdir = Path.mkdir
        tripped = {"once": False}

        def fail_stage_mkdir(self, *args, **kwargs):
            if not tripped["once"] and self.name == ".stage-v2":
                tripped["once"] = True
                raise OSError("cannot create stage dir")
            return orig_mkdir(self, *args, **kwargs)

        monkeypatch.setattr(Path, "mkdir", fail_stage_mkdir)
        c_cut, r_cut = cli._request(
            s.server_port, "/api/desk/run/speech.cuts",
            body={"projectId": pid, "runId": run_id, "version": 1, "items": cut_items},
            headers=hdr,
        )
        assert c_cut == 200, r_cut
        failed = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "failed" else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=30,
        )
        monkeypatch.setattr(Path, "mkdir", orig_mkdir)

        assert tripped["once"] is True
        assert failed["version"] == 1
        assert failed["fail"]["code"] == "build_io_failed"
        assert editor_dir.is_dir()
        assert editor_json.read_bytes() == v1_bytes
        assert not backup_dir.exists()
        l_fail = speech._load_run(app, pid, run_id)
        assert l_fail["decisions"] == {}
        assert l_fail.get("buildSwap") is None
        assert l_fail.get("pendingDecisions") is None
        assert l_fail.get("pendingRetakeBindings") is None
        assert l_fail.get("pendingVersion") is None

        # First retry after prep failure must preserve the newly submitted cut choices.
        c_retry, r_retry = cli._request(
            s.server_port, "/api/desk/run/speech.cuts",
            body={"projectId": pid, "runId": run_id, "version": 1, "items": cut_items},
            headers=hdr,
        )
        assert c_retry == 200, r_retry
        ready2 = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=30,
        )
        assert ready2["version"] == 2
        assert len(provider.submits) == 2
        l_done = speech._load_run(app, pid, run_id)
        assert l_done["decisions"] == {item["id"]: item["do"] for item in cut_items}
        assert l_done.get("buildSwap") is None
    finally:
        _stop_server(s, w)


def test_uncommitted_rebuild_rolls_back_sound_and_export_ticket_and_half_write(tmp_path, monkeypatch):
    from creative import speech_first
    from studio import speech
    from studio.roughcut import export_ticket

    world = _setup_world(tmp_path, monkeypatch, take_count=2)
    provider = _FakeProvider()
    s, app, w = _start_server(world, provider=provider)
    try:
        hdr = _browser_headers(s)
        proj = _create_project(app, world["project_dir"], title="声音与票据事务回滚")
        pid = proj["id"]
        _write_handoff(world, proj, job_id="job_sound_ticket_rollback")
        asking = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "asking" else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=15,
        )
        cli._request(s.server_port, "/api/desk/run/asks.decide",
                     body={"askId": asking["ask"]["askId"], "decision": "approve"}, headers=hdr)
        ready1 = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=30,
        )
        run_id = ready1["runId"]
        digest = hashlib.sha256(b"job_sound_ticket_rollback").hexdigest()[:32]
        editor_json = world["workspace_dir"] / "runs" / digest / "editor" / "concat-project" / "concat.json"
        v1_editor_bytes = editor_json.read_bytes()
        mdir = speech._media_dir(app, pid, run_id)
        sound_file = mdir / "sound.m4a"
        v1_sound_bytes = sound_file.read_bytes()
        v1_tickets = export_ticket.tickets_for(app, pid)
        v1_ticket_ids = {t["exportId"] for t in v1_tickets}
        assert len(v1_ticket_ids) == 1
        cut_items = [{"id": c["id"], "do": "keep"} for c in ready1["cuts"] if c.get("state") == "cut"]
        if not cut_items:
            cut_items = [{"id": ready1["cuts"][0]["id"], "do": "cut"}]

        orig_build = speech_first.build_first
        orig_mutate = speech._mutate_ledger
        v2_sound_sentinel = b"V2-DISTINCT-SOUND-BYTES"

        def build_with_distinct_sound(*args, **kwargs):
            res = orig_build(*args, **kwargs)
            Path(res["soundPath"]).write_bytes(v2_sound_sentinel)
            return res

        # 1) Real issue_export succeeds & sound.m4a is promoted, then stop triggers before commit_ready commits.
        monkeypatch.setattr(speech_first, "build_first", build_with_distinct_sound)

        def stop_on_commit(app_, pid_, rid_, mutator):
            if getattr(mutator, "__name__", "") == "commit_ready":
                assert sound_file.read_bytes() == v2_sound_sentinel
                speech._stop_event(app_, rid_).set()
            return orig_mutate(app_, pid_, rid_, mutator)

        monkeypatch.setattr(speech, "_mutate_ledger", stop_on_commit)
        c_cut1, r_cut1 = cli._request(
            s.server_port, "/api/desk/run/speech.cuts",
            body={"projectId": pid, "runId": run_id, "version": 1, "items": cut_items},
            headers=hdr,
        )
        assert c_cut1 == 200, r_cut1
        stopped = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "stopped" else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=30,
        )
        monkeypatch.setattr(speech, "_mutate_ledger", orig_mutate)
        assert stopped["version"] == 1
        assert editor_json.read_bytes() == v1_editor_bytes
        assert sound_file.read_bytes() == v1_sound_bytes
        assert not (mdir / ".sound-prev-v2.m4a").exists()
        assert not (mdir / "first-2.mp4").exists()
        assert {t["exportId"] for t in export_ticket.tickets_for(app, pid)} == v1_ticket_ids

        # 2) Real issue_export succeeds & sound.m4a is promoted, then commit_ready fails to persist ledger.
        fail_once = {"tripped": False}

        def fail_on_commit(app_, pid_, rid_, mutator):
            if not fail_once["tripped"] and getattr(mutator, "__name__", "") == "commit_ready":
                fail_once["tripped"] = True
                assert sound_file.read_bytes() == v2_sound_sentinel
                raise OSError("ledger commit disk error")
            return orig_mutate(app_, pid_, rid_, mutator)

        monkeypatch.setattr(speech, "_mutate_ledger", fail_on_commit)
        c_cut2, r_cut2 = cli._request(
            s.server_port, "/api/desk/run/speech.cuts",
            body={"projectId": pid, "runId": run_id, "version": 1, "items": cut_items},
            headers=hdr,
        )
        assert c_cut2 == 200, r_cut2
        failed2 = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "failed" else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=30,
        )
        monkeypatch.setattr(speech, "_mutate_ledger", orig_mutate)
        assert fail_once["tripped"] is True
        assert failed2["version"] == 1
        assert failed2["fail"]["code"] == "build_io_failed"
        assert editor_json.read_bytes() == v1_editor_bytes
        assert sound_file.read_bytes() == v1_sound_bytes
        assert not (mdir / ".sound-prev-v2.m4a").exists()
        assert {t["exportId"] for t in export_ticket.tickets_for(app, pid)} == v1_ticket_ids

        # 3) Half-written export ticket: ticket file written, then .studio-return.json write fails.
        orig_write_json = export_ticket._write_json_0600
        half_tripped = {"once": False}

        def fail_manifest_write(path, data):
            if not half_tripped["once"] and Path(path).name == export_ticket.RETURN_MANIFEST_NAME:
                half_tripped["once"] = True
                raise OSError("manifest write failed after ticket file")
            return orig_write_json(path, data)

        monkeypatch.setattr(export_ticket, "_write_json_0600", fail_manifest_write)
        c_cut3, r_cut3 = cli._request(
            s.server_port, "/api/desk/run/speech.cuts",
            body={"projectId": pid, "runId": run_id, "version": 1, "items": cut_items},
            headers=hdr,
        )
        assert c_cut3 == 200, r_cut3
        failed3 = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "failed" else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=30,
        )
        monkeypatch.setattr(export_ticket, "_write_json_0600", orig_write_json)
        assert half_tripped["once"] is True
        assert failed3["version"] == 1
        assert failed3["fail"]["code"] == "build_io_failed"
        assert editor_json.read_bytes() == v1_editor_bytes
        assert sound_file.read_bytes() == v1_sound_bytes
        assert {t["exportId"] for t in export_ticket.tickets_for(app, pid)} == v1_ticket_ids

        # 4) Clean retry succeeds, commits V2 sound, cleans backup, and issues exactly 1 new ticket.
        c_cut4, r_cut4 = cli._request(
            s.server_port, "/api/desk/run/speech.cuts",
            body={"projectId": pid, "runId": run_id, "version": 1, "items": cut_items},
            headers=hdr,
        )
        assert c_cut4 == 200, r_cut4
        ready2 = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=30,
        )
        monkeypatch.setattr(speech_first, "build_first", orig_build)
        assert ready2["version"] == 2
        assert sound_file.read_bytes() == v2_sound_sentinel
        assert not (mdir / ".sound-prev-v2.m4a").exists()
        after_tickets = export_ticket.tickets_for(app, pid)
        assert len({t["exportId"] for t in after_tickets} - v1_ticket_ids) == 1
        assert len(provider.submits) == 2
    finally:
        _stop_server(s, w)


def test_missing_retake_binding_downgrades_confirmed_first_and_new_first_binds_via_cuts(tmp_path, monkeypatch):
    from studio import speech

    world = _setup_world(tmp_path, monkeypatch, take_count=0)
    t1 = _make_take_with_silence(world["project_dir"] / "take-01.mp4", duration=4.5, silence=(3.2, 4.0), seed=831)
    t2 = _make_take_with_silence(world["project_dir"] / "take-02.mp4", duration=4.5, silence=(0.0, 0.05), seed=832)
    world["takes"] = [
        {"ref": t1.name, "sha256": file_sha256(t1)},
        {"ref": t2.name, "sha256": file_sha256(t2)},
    ]
    provider = _ScriptedProvider([
        [
            (0.10, 0.80, "第一句开头。"),
            (0.90, 1.70, "第二句讲重点。"),
            (1.90, 3.00, "这里补充一句。"),
        ],
        [
            (0.20, 1.00, "第二句讲重点。"),
            (1.20, 2.20, "最后一句收尾。"),
        ],
    ])
    s, app, w = _start_server(world, provider=provider)
    try:
        hdr = _browser_headers(s)
        agent_hdr = _agent_headers(world["state_dir"], s)
        script_v1 = "第一句开头。第二句讲重点。最后一句收尾。"
        proj = _create_project(app, world["project_dir"], title="缺失绑定降级与新选绑定", script_text=script_v1)
        pid = proj["id"]

        c_ask, r_ask = cli._request(
            s.server_port, "/api/desk/run/speech.start",
            body={"projectId": pid, "takes": [{"name": "take-01.mp4"}, {"name": "take-02.mp4"}]},
            headers=agent_hdr,
        )
        assert c_ask == 428, r_ask
        cli._request(s.server_port, "/api/desk/run/asks.decide",
                     body={"askId": r_ask["askId"], "decision": "approve"}, headers=hdr)
        ready1 = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=30,
        )
        run_id = ready1["runId"]
        ret_ok = next(c for c in ready1["listen"] if c["kind"] == "retake" and "第二句讲重点" in c["text"])
        assert ret_ok["actions"] == ["first", "cut", "twice"]

        # 1) Strip retakeBindings before choosing a brand-new 'first' via speech.cuts:
        #    speech.cuts writes pendingRetakeBindings so the new 'first' is NOT falsely dropped.
        speech._mutate_ledger(app, pid, run_id, lambda f: f.__setitem__("retakeBindings", {}))
        c_first, r_first = cli._request(
            s.server_port, "/api/desk/run/speech.cuts",
            body={"projectId": pid, "runId": run_id, "version": 1, "items": [{"id": ret_ok["id"], "do": "first"}]},
            headers=hdr,
        )
        assert c_first == 200, r_first
        ready2 = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" and r[1]["data"]["version"] == 2 else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=30,
        )
        l_v2 = speech._load_run(app, pid, run_id)
        assert l_v2["decisions"].get(ret_ok["id"]) == "first"
        assert ret_ok["id"] in (l_v2.get("retakeBindings") or {})
        assert next(c for c in ready2["listen"] if c["id"] == ret_ok["id"])["chosen"] == "first"

        # 2) Strip retakeBindings on an ALREADY-CONFIRMED 'first' and trigger speech.recut:
        #    missing binding must downgrade confirmed 'first' to pending re-listen (chosen=None, default cut).
        speech._mutate_ledger(app, pid, run_id, lambda f: f.__setitem__("retakeBindings", {}))
        script_v2 = "第一句开头。第二句讲重点。最后一句收尾。\n"
        script_service.save_draft(app, pid, base_version=l_v2["scriptSnapshot"]["version"], text=script_v2, actor="user")
        c_recut, r_recut = cli._request(
            s.server_port, "/api/desk/run/speech.recut",
            body={"projectId": pid, "runId": run_id},
            headers=hdr,
        )
        assert c_recut == 200, r_recut
        ready3 = _wait_for(
            lambda: (lambda r: r[1]["data"] if r[0] == 200 and r[1]["data"]["state"] == "ready" and r[1]["data"]["version"] == 3 else None)(
                _speech_show(s, hdr, pid)
            ),
            timeout=30,
        )
        l_v3 = speech._load_run(app, pid, run_id)
        assert ret_ok["id"] not in l_v3["decisions"]
        assert ret_ok["id"] in (l_v3.get("retakeBindings") or {})
        ret_v3 = next(c for c in ready3["listen"] if c["id"] == ret_ok["id"])
        assert ret_v3["chosen"] is None
        assert ret_v3["state"] == "cut"
        edl_v3 = json.loads(
            (world["project_dir"] / "draft-project" / "speech" / run_id / "3" / "spoken-edl.json").read_text(encoding="utf-8")
        )
        # Default cut restored: pass 2 on take 2 (0.20..1.00) is kept, pass 1 on take 1 (0.90..1.70) is cut.
        take2_clips = [c for c in edl_v3["clips"] if c["take_no"] == 2]
        assert any(c["source_start_sec"] <= 0.25 and c["source_end_sec"] >= 0.95 for c in take2_clips), take2_clips
    finally:
        _stop_server(s, w)

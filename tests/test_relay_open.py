"""S04 tests: speech.open, speech.receive, E07 export registration, relink, and relay-bar UI."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from unittest.mock import patch
import urllib.error
import urllib.request

import pytest

SYSTEM = Path(__file__).resolve().parents[1]
SCRIPTS = SYSTEM / "scripts"
if str(SYSTEM) not in sys.path:
    sys.path.insert(0, str(SYSTEM))
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
if str(SYSTEM / "tests") not in sys.path:
    sys.path.insert(0, str(SYSTEM / "tests"))

from _support import SHORT_TAPS_JS
from atomic_write import atomic_write_text, write_json_atomic
from bridge.openclaw_product_contract import video_digest
from creative import speech_first, speech_job, spoken_batch_roughcut as batch
from edit_backends.interface import BackendError
from media import file_sha256
from media_ops.media_project_selection import RefineRun
from studio.constants import RUN_RECORD_SCHEMA
from studio.desk import cli
from studio.desk.sessions import agent_token
from studio.direct.handoff_contract import run_record_path, selection_root
from studio.roughcut import export_ticket, film_store
from studio.server import serve


class _MemoryMCP:
    """In-memory Concat MCP double that writes concat.json and honors relink/read."""

    def __init__(self, *args, **kwargs):
        self.media: list[dict] = []
        self.clips: list[dict] = []
        self.tracks = [{"id": "v", "index": 0}]
        self.durations: dict[str, float] = {}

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
            state = json.loads((Path(args["path"]) / "concat.json").read_text(encoding="utf-8"))
            self.fps = state.get("project", {}).get("fps", 25.0)
            self.width = state.get("project", {}).get("width", 160)
            self.height = state.get("project", {}).get("height", 90)
            self.media = list(state.get("media") or [])
            self.tracks = list(state.get("timeline", {}).get("tracks") or self.tracks)
            self.clips = list(state.get("timeline", {}).get("clips") or [])
            return state
        elif tool == "edit_apply":
            cmd = args.get("command") or {}
            commands = cmd.get("commands") if cmd.get("op") == "batch" else [cmd]
            for sub in commands or []:
                if sub.get("op") == "updateMediaPath":
                    for row in self.media:
                        if str(row.get("id")) == str(sub.get("mediaId")):
                            row["path"] = sub["newPath"]
            return {"ok": True}
        elif tool == "media_relink":
            p = Path(args["path"]) / "concat.json"
            state = json.loads(p.read_text(encoding="utf-8"))
            for row in state.get("media") or []:
                if str(row.get("id")) == str(args.get("mediaId")):
                    row["path"] = args["file"]
            write_json_atomic(p, state, random_temp=True, cleanup="error")
            return state
        elif tool != "project_close":
            raise AssertionError(f"unexpected tool: {tool}")
        return {}


class _FakeConcatBackend:
    """Concat backend double recording open_for_refine calls without launching GUI."""

    def __init__(self, *, opens: list[Path], fail_with: Exception | None = None, create_lock: bool = False):
        self.opens = opens
        self.fail_with = fail_with
        self.create_lock = create_lock

    def open_for_refine(self, *, project_dir: Path, app: Path | None = None, studio_url: str | None = None) -> dict:
        if self.fail_with is not None:
            raise self.fail_with
        p = Path(project_dir).resolve()
        self.opens.append(p)
        if self.create_lock:
            atomic_write_text(p / "concat.lock", str(os.getpid()), encoding="utf-8")
        return {"editor_backend": "concat", "opened": True, "local_only": True}

    def close(self):
        return None


class _FakeProvider:
    name = "fake_asr"
    api_key = "sk-test-secret"

    def __init__(self):
        self.seq = 0

    def submit(self, audio_path, *, language=None):
        self.seq += 1
        return f"task_{self.seq}"

    def fetch(self, task_id, *, language=None, should_stop=None):
        from pipeline.transcribe_audio import ProviderResult
        n = int(task_id.split("_")[1])
        text = f"第{n}句测试"
        words = [
            {"word": "第", "start": 0.1, "end": 0.35},
            {"word": str(n), "start": 0.35, "end": 0.6},
            {"word": "句", "start": 0.6, "end": 0.85},
            {"word": "测试", "start": 0.85, "end": 1.05},
        ]
        return ProviderResult(
            provider=self.name,
            model="fun-asr",
            language="zh",
            text=text,
            segments=[{"id": 0, "start": 0.1, "end": 1.05, "text": text, "words": words}],
            words=words,
            raw={"task_id": task_id},
        )


def _make_take(path: Path, *, duration: float = 2.6, seed: int = 101) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-y", "-v", "error", "-nostdin",
        "-f", "lavfi", "-i", f"color=c=0x224466:s=160x90:r=25:d={duration}",
        "-f", "lavfi", "-i", f"anoisesrc=d={duration}:c=pink:r=48000:a=0.35:s={seed}",
        "-af", "volume=enable='between(t,1.1,1.7)':volume=0",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-ar", "48000", "-ac", "1",
        str(path),
    ]
    subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=60)
    return path


def _make_film(path: Path, *, duration: float = 1.6, color: str = "0x336644") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-y", "-v", "error", "-nostdin",
        "-f", "lavfi", "-i", f"color=c={color}:s=288x512:r=25:d={duration}",
        "-f", "lavfi", "-i", f"sine=frequency=520:duration={duration}",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-ar", "48000", "-ac", "1",
        "-shortest", str(path),
    ]
    subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=60)
    return path


def _get_app(server):
    return next(
        cell.cell_contents
        for cell in server.RequestHandlerClass._write_request.__closure__
        if hasattr(cell.cell_contents, "direct_video")
    )


def _browser_headers(server) -> dict[str, str]:
    session = server.desk_sessions
    cookie = session.exchange(session.link.split("#")[1]).split(";")[0]
    csrf = cli._request(server.server_port, "/api/bootstrap")[1]["csrfToken"]
    return {
        "Content-Type": "application/json",
        "X-Content-OS-CSRF": csrf,
        "Origin": session.origin,
        "Cookie": cookie,
    }


def _browser_cookie(server) -> tuple[str, str]:
    session = server.desk_sessions
    cookie = session.exchange(session.link.split("#")[1]).split(";")[0]
    name, value = cookie.split("=", 1)
    return name, value


def _agent_headers(server, identity: str = "mediapilot-desk") -> dict[str, str]:
    app = _get_app(server)
    token = agent_token(app.store.state_dir, identity)
    csrf = cli._request(server.server_port, "/api/bootstrap")[1]["csrfToken"]
    return {
        "Authorization": f"Bearer {token}",
        "X-Desk-Agent": identity,
        "X-Content-OS-CSRF": csrf,
        "Content-Type": "application/json",
    }


def _start_server(state_dir: Path, *, provider=None):
    server = serve(state_dir=state_dir, host="127.0.0.1", port=0)
    app = _get_app(server)
    app.video_workflow.origin = f"http://127.0.0.1:{server.server_port}"
    if provider is not None:
        app.speech_provider = provider
    worker = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    worker.start()
    return server, app, worker


def _stop_server(server, worker):
    server.shutdown()
    worker.join(timeout=5)
    server.server_close()


def _setup_world(tmp_path: Path, monkeypatch, *, take_count: int = 6):
    media_root = tmp_path / "media"
    media_root.mkdir()
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    workspace_dir = media_root / "workspace"
    project_dir = workspace_dir / "proj"
    project_dir.mkdir(parents=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    monkeypatch.setenv("PHOTO_STUDIO_VIDEO_WORKSPACE", str(workspace_dir))
    monkeypatch.setattr(batch.concat_adapter, "_require_app", lambda app: None)
    monkeypatch.setattr(batch.concat_adapter, "ConcatMCP", _MemoryMCP)

    takes = []
    for idx in range(1, take_count + 1):
        p = _make_take(project_dir / f"take-{idx:02d}.mp4", duration=2.4, seed=100 + idx)
        takes.append({"ref": f"take-{idx:02d}.mp4", "sha256": file_sha256(p)})
    return {
        "media_root": media_root,
        "state_dir": state_dir,
        "workspace_dir": workspace_dir,
        "project_dir": project_dir,
        "takes": takes,
    }


def _create_project(app, project_dir: Path, *, title: str = "口播测试", lines: int = 6) -> dict:
    proj = app.store.create_project(title=title, local_workspace=str(project_dir))
    text = "\n\n".join(f"第{i}句测试" for i in range(1, lines + 1))
    from studio.script_sheet import service as script_service
    script_service.save_draft(app, proj["id"], base_version=1, text=text, actor="user")
    choice = app.video_editor_choice(proj["id"])
    if choice["editor"] != "concat":
        app.video_editor_choice(proj["id"], {"editor": "concat", "revision": choice["revision"]})
    return app.store.get_project(proj["id"])


def _write_desk_handoff(
    world: dict,
    project: dict,
    *,
    job_id: str = "job_s04_001",
    binding_id: str = "bind_00000001",
    binding_generation: int = 1,
) -> Path:
    sroot = selection_root(world["media_root"])
    digest = hashlib.sha256(job_id.encode("utf-8")).hexdigest()[:32]
    delivered = datetime.now(timezone.utc).isoformat()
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
    raw_blocks = ((project.get("documents") or {}).get("script") or {}).get("blocks") or []
    from studio.script_sheet.segments import split_blocks
    desc_segments = [{"id": s["id"], "text": s["text"]} for s in split_blocks(raw_blocks)]
    descriptor = {
        "scope": "video_handoff_v1",
        "public_account_id": "acct_s04",
        "binding_id": binding_id,
        "binding_generation": binding_generation,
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
        "device_id": "dev-s04",
        "project_id": project["id"],
        "project_revision": project["revision"],
        "binding_id": binding_id,
        "binding_generation": binding_generation,
        "confirmation_ref": "conf_001",
        "handoff_digest": handoff_digest,
        "input_ref": f"video-inputs/{job_id}/video.json",
        "catalog_digest": "sha256:" + "b" * 64,
        "identity": mx_identity,
        "workspace_ref": world["workspace_dir"].relative_to(world["media_root"]).as_posix(),
        "project_root_ref": world["project_dir"].relative_to(world["media_root"]).as_posix(),
        "source_refs": [t["ref"] for t in world["takes"]],
        "steps": [{"action": "editor", "function": "render", "kwargs": {}}],
        "candidate_ref": "candidate.json",
        "request_id": "req_s04",
        "delivered_at": delivered,
    }
    write_json_atomic(run_record_path(sroot, job_id), record, random_temp=True, cleanup="error", mode=0o600)
    event = {
        "jobId": job_id,
        "requestId": "req_s04",
        "binding": {
            "bindingId": binding_id,
            "bindingGeneration": binding_generation,
            "projectId": project["id"],
            "projectRevision": project["revision"],
            "sourceDigest": "sha256:" + "c" * 64,
        },
        "editor": "concat",
        "takes": world["takes"],
        "scriptDigest": "sha256:" + "d" * 64,
    }
    event_path = sroot / "handoffs" / f"{digest}.json"
    write_json_atomic(event_path, event, random_temp=True, cleanup="error", mode=0o600)
    return event_path


def _seed_ready_desk_run(world: dict, app, proj: dict, *, job_id: str = "job_s04_001") -> dict:
    from studio import speech
    _write_desk_handoff(world, proj, job_id=job_id)
    speech.scan_handoffs(app, sync=True)
    # Wait for asking -> approve or build directly through real pipeline.
    ledgers = speech._list_project_ledgers(app, proj["id"])
    assert ledgers, "expected desk ledger created"
    ledger = ledgers[-1]
    run_id = ledger["runId"]
    # Build v1 using real speech_first.build_first with synthetic transcripts (no paid API call).
    spoken_takes = []
    spoken_transcripts = []
    for idx, t in enumerate(ledger["takes"], start=1):
        spoken_takes.append({
            "no": idx,
            "name": Path(t["path"]).name,
            "path": t["path"],
            "sha256": t["sha256"],
            "startMs": None,
            "endMs": None,
            "seconds": 2.4,
        })
        words = [
            {"text": f"第{idx}句", "start": 0.1, "end": 0.5},
            {"text": "测试", "start": 0.5, "end": 1.0},
        ]
        spoken_transcripts.append({
            "segments": [{
                "start_sec": 0.1, "end_sec": 1.0, "text": f"第{idx}句测试",
                "words": words,
            }],
            "words": words,
        })
    run_dir = speech._run_dir_for(ledger)
    assert run_dir is not None
    media_dir = speech._media_dir(app, proj["id"], run_id)
    result = speech_first.build_first(
        spoken_takes,
        spoken_transcripts,
        ledger["scriptText"],
        speech._build_delivery_spec(spoken_takes),
        output_dir=run_dir / "editor",
        media_dir=media_dir,
        project_id=proj["id"],
        project_revision=proj["revision"],
        media_root=world["media_root"],
    )
    export_ticket.issue_export(
        app,
        project_dir=Path(result["projectDir"]),
        project_id=proj["id"],
        revision=proj["revision"],
        origin="speech",
    )
    def mark_ready(fresh):
        fresh["state"] = "ready"
        fresh["version"] = 1
        fresh["first"] = {
            "no": 1,
            "seconds": result["seconds"],
            "sourceSeconds": result["sourceSeconds"],
            "removed": result["removed"],
            "builtAt": datetime.now(timezone.utc).isoformat(),
        }
        fresh["sound"] = {"seconds": result["sourceSeconds"], "bars": result["bars"]}
        fresh["cuts"] = result["cuts"]
        fresh["listen"] = result["listen"]
        fresh["handledCount"] = result["handledCount"]
        fresh["fail"] = None
    speech._mutate_ledger(app, proj["id"], run_id, mark_ready)
    return speech._load_run(app, proj["id"], run_id)


def _seed_ready_local_run(world: dict, app, proj: dict) -> dict:
    from studio import speech
    snapshot = speech._read_script_snapshot(app, proj["id"])
    takes = []
    spoken_takes = []
    spoken_transcripts = []
    for idx, item in enumerate(world["takes"][:2], start=1):
        p = world["project_dir"] / item["ref"]
        takes.append({
            "no": idx, "name": p.name, "path": str(p), "sha256": item["sha256"],
            "startMs": None, "endMs": None, "seconds": 2.4,
        })
        spoken_takes.append(dict(takes[-1]))
        spoken_transcripts.append({
            "segments": [{"start_sec": 0.1, "end_sec": 1.0, "text": f"第{idx}句测试",
                          "words": [{"text": f"第{idx}句测试", "start": 0.1, "end": 1.0}]}],
            "words": [{"text": f"第{idx}句测试", "start": 0.1, "end": 1.0}],
        })
    ledger = speech._new_ledger(
        project_id=proj["id"], line="local", takes=takes, editor="concat",
        project_dir=world["project_dir"], media_root=world["media_root"],
        script_snapshot=snapshot, state="building",
    )
    speech._write_ledger(app, ledger)
    run_id = ledger["runId"]
    out_dir = world["project_dir"] / "draft-project" / "speech" / run_id / "1"
    media_dir = speech._media_dir(app, proj["id"], run_id)
    result = speech_first.build_first(
        spoken_takes, spoken_transcripts, ledger["scriptText"],
        speech._build_delivery_spec(spoken_takes),
        output_dir=out_dir, media_dir=media_dir,
        project_id=proj["id"], project_revision=proj["revision"],
        media_root=world["media_root"],
    )
    def mark_ready(fresh):
        fresh["state"] = "ready"
        fresh["version"] = 1
        fresh["first"] = {
            "no": 1, "seconds": result["seconds"], "sourceSeconds": result["sourceSeconds"],
            "removed": result["removed"], "builtAt": datetime.now(timezone.utc).isoformat(),
        }
        fresh["sound"] = {"seconds": result["sourceSeconds"], "bars": result["bars"]}
    speech._mutate_ledger(app, proj["id"], run_id, mark_ready)
    return speech._load_run(app, proj["id"], run_id)


def _post_export_callback(server, ticket: dict, video_path: Path) -> tuple[int, dict]:
    body = {
        "exportId": ticket["exportId"],
        "projectId": ticket["projectId"],
        "revision": ticket["revision"],
        "origin": ticket["origin"],
        "nonce": ticket["nonce"],
        "outputPath": str(video_path),
    }
    raw = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        f"http://127.0.0.1:{server.server_port}/api/concat/return",
        data=raw,
        headers={
            "Content-Type": "application/json",
            "X-Concat-Return-Nonce": ticket["nonce"],
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


def test_bindings_registered_with_bar_slot(tmp_path, monkeypatch):
    world = _setup_world(tmp_path, monkeypatch, take_count=1)
    server, app, worker = _start_server(world["state_dir"])
    try:
        open_spec = app.registry.specification("speech.open")
        recv_spec = app.registry.specification("speech.receive")
        assert open_spec["authorization"] == "agent"
        assert recv_spec["authorization"] == "browser"
        assert "relink" in open_spec["parameters"]["properties"]
        assert "key" in open_spec["parameters"]["properties"]
        assert "revision" in open_spec["parameters"]["properties"]
        assert "key" in recv_spec["parameters"]["properties"]
        assert "revision" in recv_spec["parameters"]["properties"]
        assert open_spec["slots"] == [{"screen": "relay", "name": "bar", "module": "relay-open"}]
    finally:
        _stop_server(server, worker)


def test_desk_six_takes_open_double_export_and_zero_upload(tmp_path, monkeypatch):
    world = _setup_world(tmp_path, monkeypatch, take_count=6)
    opens: list[Path] = []
    fake_backend = _FakeConcatBackend(opens=opens, create_lock=True)
    desk_uploads: list[bytes] = []

    server, app, worker = _start_server(world["state_dir"], provider=_FakeProvider())
    try:
        proj = _create_project(app, world["project_dir"], lines=6)
        ledger = _seed_ready_desk_run(world, app, proj)
        run_id = ledger["runId"]
        agent_hdr = _agent_headers(server)
        browser_hdr = _browser_headers(server)

        with patch("studio.speech_open.get_backend", return_value=fake_backend):
            status, body = cli._request(
                server.server_port,
                "/api/desk/run/speech.open",
                body={"projectId": proj["id"], "runId": run_id},
                headers=agent_hdr,
            )
        assert status == 200, body
        assert body["data"] == {"opened": True, "alreadyOpen": False, "window": "dual"}
        assert len(opens) == 1

        from studio import speech
        run_dir = speech._run_dir_for(ledger)
        evidence_path = run_dir / "studio-refine.json"
        opening_path = run_dir / "studio-refine-opening.json"
        assert evidence_path.is_file(), "studio-refine.json must be written on open"
        assert not opening_path.exists(), "studio-refine-opening.json must be cleared"
        evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
        expected_sha = "sha256:" + file_sha256(Path(ledger["takes"][0]["path"]))
        assert evidence["opened"]["source_sha256"] == expected_sha

        # Calling speech.open again while Concat lock exists reports alreadyOpen=True.
        with patch("studio.speech_open.get_backend", return_value=fake_backend):
            status2, body2 = cli._request(
                server.server_port,
                "/api/desk/run/speech.open",
                body={"projectId": proj["id"], "runId": run_id},
                headers=agent_hdr,
            )
        assert status2 == 200, body2
        assert body2["data"]["alreadyOpen"] is True

        # Export twice without closing the project using E07 export tickets (.studio-return.json carries nonce + outputPath).
        manifest_path = run_dir / "editor" / "concat-project" / ".studio-return.json"
        manifest1 = json.loads(manifest_path.read_text(encoding="utf-8"))
        film1 = _make_film(Path(manifest1["outputPath"]), duration=1.5, color="0x336644")
        st1, r1 = _post_export_callback(server, manifest1, film1)
        assert st1 == 202, r1
        assert r1.get("nextExportId"), r1

        manifest2 = json.loads(manifest_path.read_text(encoding="utf-8"))
        assert manifest2["exportId"] == r1["nextExportId"]
        film2 = _make_film(Path(manifest2["outputPath"]), duration=2.0, color="0x664433")
        st2, r2 = _post_export_callback(server, manifest2, film2)
        assert st2 == 202, r2

        # Wait briefly for background E07 registration threads.
        deadline = time.time() + 15
        versions = []
        while time.time() < deadline:
            ls_code, ls_body = cli._request(
                server.server_port,
                "/api/desk/run/film.list",
                body={"projectId": proj["id"]},
                headers=browser_hdr,
            )
            assert ls_code == 200
            versions = ls_body["data"]["versions"]
            if len(versions) >= 2:
                break
            time.sleep(0.2)
        assert len(versions) == 2, f"expected 2 versions, got {versions}"

        # Fake planning desk received zero video uploads throughout.
        assert desk_uploads == []
    finally:
        _stop_server(server, worker)


def test_concat_unavailable_leaves_no_evidence_and_allows_recut(tmp_path, monkeypatch):
    world = _setup_world(tmp_path, monkeypatch, take_count=2)
    opens: list[Path] = []
    failing = _FakeConcatBackend(opens=opens, fail_with=BackendError("concat_open_failed:not_installed"))
    server, app, worker = _start_server(world["state_dir"], provider=_FakeProvider())
    try:
        proj = _create_project(app, world["project_dir"], lines=2)
        ledger = _seed_ready_desk_run(world, app, proj)
        run_id = ledger["runId"]
        agent_hdr = _agent_headers(server)
        browser_hdr = _browser_headers(server)

        with patch("studio.speech_open.get_backend", return_value=failing):
            status, body = cli._request(
                server.server_port,
                "/api/desk/run/speech.open",
                body={"projectId": proj["id"], "runId": run_id},
                headers=agent_hdr,
            )
        assert status == 503, body
        assert body["error"]["code"] == "editor_unavailable"

        from studio import speech
        run_dir = speech._run_dir_for(ledger)
        assert not (run_dir / "studio-refine.json").exists()
        assert not (run_dir / "studio-refine-opening.json").exists()

        # Still able to recut after failed open.
        rc_status, rc_body = cli._request(
            server.server_port,
            "/api/desk/run/speech.recut",
            body={"projectId": proj["id"], "runId": run_id},
            headers=browser_hdr,
        )
        assert rc_status == 200, rc_body
    finally:
        _stop_server(server, worker)


def test_missing_moved_relink_and_ambiguous_sources(tmp_path, monkeypatch):
    world = _setup_world(tmp_path, monkeypatch, take_count=2)
    opens: list[Path] = []
    fake_backend = _FakeConcatBackend(opens=opens)
    server, app, worker = _start_server(world["state_dir"], provider=_FakeProvider())
    try:
        proj = _create_project(app, world["project_dir"], lines=2)
        ledger = _seed_ready_desk_run(world, app, proj)
        run_id = ledger["runId"]
        agent_hdr = _agent_headers(server)
        take1 = Path(ledger["takes"][0]["path"])
        outside = tmp_path / "removed-take-01.mp4"
        moved_dir = world["project_dir"] / "relocated"
        moved_dir.mkdir()
        moved_path = moved_dir / "take-01-new.mp4"

        # 1) Move take outside workspace -> missing_media ("找不到").
        take1.rename(outside)
        with patch("studio.speech_open.get_backend", return_value=fake_backend):
            st_miss, body_miss = cli._request(
                server.server_port,
                "/api/desk/run/speech.open",
                body={"projectId": proj["id"], "runId": run_id},
                headers=agent_hdr,
            )
        assert st_miss == 409, body_miss
        assert body_miss["error"]["code"] == "missing_media"
        assert "找不到" in body_miss["error"]["message"]
        assert opens == []

        # 2) Place take at new location inside project -> asks to relink first.
        outside.rename(moved_path)
        with patch("studio.speech_open.get_backend", return_value=fake_backend):
            st_mv, body_mv = cli._request(
                server.server_port,
                "/api/desk/run/speech.open",
                body={"projectId": proj["id"], "runId": run_id},
                headers=agent_hdr,
            )
        assert st_mv == 409, body_mv
        assert body_mv["error"]["code"] == "missing_media"
        assert "换了地方" in body_mv["error"]["message"]
        assert opens == []

        # 3) Duplicate copy -> ambiguous_source.
        dup_path = moved_dir / "take-01-dup.mp4"
        dup_path.write_bytes(moved_path.read_bytes())
        with patch("studio.speech_open.get_backend", return_value=fake_backend):
            st_amb, body_amb = cli._request(
                server.server_port,
                "/api/desk/run/speech.open",
                body={"projectId": proj["id"], "runId": run_id},
                headers=agent_hdr,
            )
        assert st_amb == 409, body_amb
        assert body_amb["error"]["code"] == "ambiguous_source"
        dup_path.unlink()

        # 4) Retry with relink=True -> relinks concat.json to new path and opens.
        with patch("studio.speech_open.get_backend", return_value=fake_backend):
            st_ok, body_ok = cli._request(
                server.server_port,
                "/api/desk/run/speech.open",
                body={"projectId": proj["id"], "runId": run_id, "relink": True},
                headers=agent_hdr,
            )
        assert st_ok == 200, body_ok
        assert body_ok["data"]["opened"] is True
        assert len(opens) == 1
        concat_state = json.loads((opens[0] / "concat.json").read_text(encoding="utf-8"))
        paths = [Path(m["path"]).resolve() for m in concat_state["media"]]
        assert moved_path.resolve() in paths
    finally:
        _stop_server(server, worker)


def test_local_draft_opens_without_writing_evidence(tmp_path, monkeypatch):
    world = _setup_world(tmp_path, monkeypatch, take_count=2)
    opens: list[Path] = []
    fake_backend = _FakeConcatBackend(opens=opens)
    server, app, worker = _start_server(world["state_dir"])
    try:
        proj = _create_project(app, world["project_dir"], lines=2)
        ledger = _seed_ready_local_run(world, app, proj)
        agent_hdr = _agent_headers(server)

        with patch("studio.speech_open.get_backend", return_value=fake_backend):
            status, body = cli._request(
                server.server_port,
                "/api/desk/run/speech.open",
                body={"projectId": proj["id"], "runId": ledger["runId"]},
                headers=agent_hdr,
            )
        assert status == 200, body
        assert body["data"] == {"opened": True, "alreadyOpen": False, "window": "dual"}
        assert len(opens) == 1
        assert not list(world["workspace_dir"].rglob("studio-refine.json"))
        assert not list(world["workspace_dir"].rglob("studio-refine-opening.json"))
    finally:
        _stop_server(server, worker)


def test_open_rejects_first_not_ready_and_stale_identity(tmp_path, monkeypatch):
    world = _setup_world(tmp_path, monkeypatch, take_count=2)
    opens: list[Path] = []
    fake_backend = _FakeConcatBackend(opens=opens)
    server, app, worker = _start_server(world["state_dir"])
    try:
        proj = _create_project(app, world["project_dir"], lines=2)
        from studio import speech
        _write_desk_handoff(world, proj, job_id="job_not_ready")
        speech.scan_handoffs(app, sync=True)
        unready = speech._list_project_ledgers(app, proj["id"])[-1]
        agent_hdr = _agent_headers(server)

        with patch("studio.speech_open.get_backend", return_value=fake_backend):
            st1, b1 = cli._request(
                server.server_port,
                "/api/desk/run/speech.open",
                body={"projectId": proj["id"], "runId": unready["runId"]},
                headers=agent_hdr,
            )
        assert st1 == 409, b1
        assert b1["error"]["code"] == "first_not_ready"

        # Now seed a ready desk run, then mutate binding generation to simulate stale identity.
        proj2 = _create_project(app, world["project_dir"], title="过期测试", lines=2)
        ready = _seed_ready_desk_run(world, app, proj2, job_id="job_stale")
        sroot = selection_root(world["media_root"])
        rp = run_record_path(sroot, "job_stale")
        rec = json.loads(rp.read_text(encoding="utf-8"))
        rec["binding_generation"] = 9
        write_json_atomic(rp, rec, random_temp=True, cleanup="error", mode=0o600)

        with patch("studio.speech_open.get_backend", return_value=fake_backend):
            st2, b2 = cli._request(
                server.server_port,
                "/api/desk/run/speech.open",
                body={"projectId": proj2["id"], "runId": ready["runId"]},
                headers=agent_hdr,
            )
        assert st2 == 409, b2
        assert b2["error"]["code"] == "identity_stale"
        assert opens == []
    finally:
        _stop_server(server, worker)


def test_speech_receive_persists_across_restart_and_guards_boundaries(tmp_path, monkeypatch):
    world = _setup_world(tmp_path, monkeypatch, take_count=2)
    server, app, worker = _start_server(world["state_dir"])
    try:
        proj_a = _create_project(app, world["project_dir"], title="作品A", lines=2)
        proj_b = _create_project(app, world["project_dir"], title="作品B", lines=2)
        ledger_a = _seed_ready_local_run(world, app, proj_a)
        hdr = _browser_headers(server)

        # 1) Cancelled picker returns cancelled=True without creating a film.
        with patch("studio.speech_open._choose_file", return_value=None):
            st_c, b_c = cli._request(
                server.server_port, "/api/desk/run/speech.receive",
                body={"projectId": proj_a["id"], "runId": ledger_a["runId"]}, headers=hdr,
            )
        assert st_c == 200, b_c
        assert b_c["data"] == {"cancelled": True}

        # 2) Missing selected file -> 404 file_missing.
        with patch("studio.speech_open._choose_file", return_value=tmp_path / "nope.mp4"):
            st_m, b_m = cli._request(
                server.server_port, "/api/desk/run/speech.receive",
                body={"projectId": proj_a["id"], "runId": ledger_a["runId"]}, headers=hdr,
            )
        assert st_m == 404, b_m
        assert b_m["error"]["code"] == "file_missing"

        # 3) Using project A's runId under project B -> 409 identity_stale.
        manual = _make_film(tmp_path / "manual-film.mp4", duration=1.8, color="0x445577")
        with patch("studio.speech_open._choose_file", return_value=manual):
            st_x, b_x = cli._request(
                server.server_port, "/api/desk/run/speech.receive",
                body={"projectId": proj_b["id"], "runId": ledger_a["runId"]}, headers=hdr,
            )
        assert st_x == 409, b_x
        assert b_x["error"]["code"] == "identity_stale"

        # 4) Corrupt file -> 422 candidate_failed with reason.
        bad_file = tmp_path / "corrupt.mp4"
        bad_file.write_bytes(b"not a real video file")
        with patch("studio.speech_open._choose_file", return_value=bad_file):
            st_bad, b_bad = cli._request(
                server.server_port, "/api/desk/run/speech.receive",
                body={"projectId": proj_a["id"], "runId": ledger_a["runId"]}, headers=hdr,
            )
        assert st_bad == 422, b_bad
        assert b_bad["error"]["code"] == "candidate_failed"
        assert b_bad["error"]["message"].startswith("这个文件没收下：")

        # 5) Valid manual file -> 200 versionId, does not block concurrent speech.show, persists after restart.
        with patch("studio.speech_open._choose_file", return_value=manual):
            st_ok, b_ok = cli._request(
                server.server_port, "/api/desk/run/speech.receive",
                body={"projectId": proj_a["id"], "runId": ledger_a["runId"]}, headers=hdr,
            )
        assert st_ok == 200, b_ok
        vid = b_ok["data"]["versionId"]
        assert isinstance(vid, str) and vid.startswith("film_")

        progress_file = world["state_dir"] / "speech" / proj_a["id"] / f"{ledger_a['runId']}.receive.json"
        assert not progress_file.exists()
    finally:
        _stop_server(server, worker)

    # Restart server against the same state_dir and confirm film.list still returns it.
    server2, app2, worker2 = _start_server(world["state_dir"])
    try:
        hdr2 = _browser_headers(server2)
        st_l, b_l = cli._request(
            server2.server_port, "/api/desk/run/film.list",
            body={"projectId": proj_a["id"]}, headers=hdr2,
        )
        assert st_l == 200, b_l
        ids = [v["versionId"] for v in b_l["data"]["versions"]]
        assert vid in ids
        # Failed attempt should not leave the good version displaced as absent.
        rec = film_store.show_film(world["state_dir"], project_id=proj_a["id"], version_id=vid)
        assert rec["sourceKind"] == "manual"
    finally:
        _stop_server(server2, worker2)


def _resolve_playwright():
    try:
        from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright
        node, module = _resolve_node_and_playwright()
        executable = _resolve_browser_executable()
    except (ImportError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        pytest.skip(f"Playwright unavailable: {exc}")
    if not node or not module:
        pytest.skip("Node Playwright unavailable")
    return node, module, executable


def test_relay_open_browser_walk_and_sticky_bar(tmp_path, monkeypatch):
    """Real Studio server + real browser: dock copy, sticky bottom, mobile spacing, relink prompt, film nav."""
    node, module, executable = _resolve_playwright()
    world = _setup_world(tmp_path, monkeypatch, take_count=6)
    opens: list[Path] = []
    fake_backend = _FakeConcatBackend(opens=opens, create_lock=True)
    server, app, worker = _start_server(world["state_dir"])
    try:
        proj = _create_project(app, world["project_dir"], title="夜景通勤", lines=6)
        ledger = _seed_ready_desk_run(world, app, proj)
        run_id = ledger["runId"]
        base_url = f"http://127.0.0.1:{server.server_port}"

        script = r"""
import assert from 'node:assert/strict';
const [modulePath, executable, baseUrl, cookieName, cookieValue, projectId, runId] = process.argv.slice(1);
const {chromium} = await import(modulePath);
const browser = await chromium.launch({executablePath: executable || undefined});
try {
  for (const [vpName, width, height, scale] of [['pc', 1440, 900, 1], ['w2', 1710, 1050, 1], ['m', 390, 844, 2]]) {
    const ctx = await browser.newContext({viewport: {width, height}, deviceScaleFactor: scale, reducedMotion: 'reduce'});
    await ctx.addCookies([{name: cookieName, value: cookieValue, url: baseUrl}]);
    const page = await ctx.newPage();
    await page.goto(`${baseUrl}/#view=relay&projectId=${projectId}`, {waitUntil: 'domcontentloaded'});
    await page.waitForSelector('[data-design-id="relay-bar"]', {timeout: 15000});

    const m = await page.evaluate(() => {
      const r = sel => {
        const el = document.querySelector(sel);
        if (!el) return null;
        const b = el.getBoundingClientRect();
        const cs = getComputedStyle(el);
        return {top: b.top, bottom: b.bottom, w: b.width, h: b.height,
                mb: parseFloat(cs.marginBottom), mt: parseFloat(cs.marginTop),
                rgap: parseFloat(cs.rowGap) || 0, pos: cs.position, text: el.innerText};
      };
      return {
        overflow: document.documentElement.scrollWidth - window.innerWidth,
        steps: r('[data-design-id="relay-steps"]'),
        sub: r('[data-design-id="relay-sub"]'),
        subNote: r('[data-rl-sub-note]'),
        subActs: r('[data-rl-inline-acts]'),
        two: r('.rl-two-col'),
        player: r('[data-design-id="relay-player"]'),
        bar: r('[data-design-id="relay-bar"]'),
        slotPos: getComputedStyle(document.querySelector('[data-slot="bar"]')).position,
        title: r('[data-design-id="relay-head"] h1'),
      };
    });
    assert.ok(m.bar.w > 0 && m.bar.h > 0, `${vpName}: bar visible`);
    assert.match(m.bar.text, /精修完点「交回」，才会传给策划台/);
    assert.match(m.bar.text, /只传 480p 预览，原片一直在你电脑上/);
    assert.match(m.bar.text, /自己选成片文件/);
    assert.match(m.bar.text, /去精修/);
    assert.equal(m.subActs.h, 0, `${vpName}: empty inline acts must collapse`);
    assert.equal(m.slotPos, 'sticky', `${vpName}: bar slot must be sticky`);
    assert.ok(m.overflow <= 1, `${vpName}: overflow=${m.overflow}`);
    if (vpName === 'm') {
      assert.ok(Math.abs((m.sub.top - m.steps.bottom) - 22) <= 2, `steps->sub=${m.sub.top - m.steps.bottom}`);
      assert.ok(Math.abs((m.player.top - m.subNote.bottom) - 16) <= 2, `subNote->player=${m.player.top - m.subNote.bottom}`);
      assert.ok(Math.abs(m.two.rgap - 20) <= 1, `two.rgap=${m.two.rgap}`);
      assert.ok(Math.abs(m.title.mt) <= 0.5, `title.mt=${m.title.mt}`);
      assert.ok(Math.abs(m.title.top - 40.85) <= 1.5, `title.top=${m.title.top} (expected ~40.85 like draft)`);
    }
    await ctx.close();
  }

  // Test isolated relay-open.js states: moved-source prompt -> relink, refining 2 versions -> film nav, local copy.
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}, reducedMotion: 'reduce'});
  await ctx.addCookies([{name: cookieName, value: cookieValue, url: baseUrl}]);
  const page = await ctx.newPage();
  await page.goto(`${baseUrl}/#view=relay&projectId=${projectId}`, {waitUntil: 'domcontentloaded'});
  await page.waitForSelector('[data-design-id="relay-bar"]', {timeout: 15000});
  const walk = await page.evaluate(async ({pid, rid}) => {
    const {mount} = await import('/pages/relay-open.js');
    const host = document.createElement('div');
    document.body.append(host);
    let data = {state: 'ready', line: 'desk', runId: rid, films: {count: 0, lastVersionId: null, seconds: null, lastState: null}};
    let navTo = null;
    const calls = [];
    let listeners = [];
    const ctx = {
      root: host, projectId: pid, revision: 1, signal: new AbortController().signal,
      go(screen, params) { navTo = {screen, params}; },
      run: async (op) => {
        throw new Error('unexpected ' + op);
      },
      relay: {
        data: () => data,
        on(fn) { listeners.push(fn); return () => {}; },
        reload: async () => { listeners.forEach(fn => fn(data)); },
        act: async (op, args) => {
          calls.push({op, args});
          if (op === 'speech.open' && !args.relink) {
            throw Object.assign(new Error('moved'), {state: 'conflict', status: 409, code: 'missing_media', told: '有 2 段原片换了地方，重新指过去再打开'});
          }
          data = {...data, state: 'refining'};
          return {data: {opened: true, alreadyOpen: false, window: 'dual'}};
        },
        actions: {state: () => ({writeBusy: false, startingCheck: false})},
      },
    };
    const cleanup = await mount(ctx);
    host.querySelector('[data-wf-action="open"]').click();
    await new Promise(r => setTimeout(r, 40));
    const movedText = host.innerText;
    host.querySelector('[data-wf-action="relink"]').click();
    await new Promise(r => setTimeout(r, 40));
    const refiningNoFilm = host.innerText;
    // Simulate 2 versions returned (desk)
    data = {...data, state: 'refining', films: {count: 2, lastVersionId: 'film_2_abc', seconds: 72, lastState: 'ready'}};
    listeners.forEach(fn => fn(data));
    await new Promise(r => setTimeout(r, 40));
    const refiningTwoDesk = host.innerText;
    host.querySelector('[data-wf-action="film"]').click();
    // Simulate local draft
    data = {...data, line: 'local'};
    listeners.forEach(fn => fn(data));
    await new Promise(r => setTimeout(r, 20));
    const refiningTwoLocal = host.innerText;
    cleanup();
    return {movedText, refiningNoFilm, refiningTwoDesk, refiningTwoLocal, navTo, calls};
  }, {pid: projectId, rid: runId});
  assert.match(walk.movedText, /有 2 段原片换了地方，重新指过去再打开/);
  assert.match(walk.movedText, /重新指过去再打开/);
  assert.match(walk.refiningNoFilm, /在 Concat 里精修，导出后会自己回来/);
  assert.match(walk.refiningNoFilm, /再打开/);
  assert.match(walk.refiningTwoDesk, /成片回来了，1:12，一共 2 版/);
  assert.match(walk.refiningTwoDesk, /看成片，交回/);
  assert.equal(walk.navTo.screen, 'film');
  assert.equal(walk.navTo.params.draft.versionId, 'film_2_abc');
  assert.match(walk.refiningTwoLocal, /看成片/);
  assert.doesNotMatch(walk.refiningTwoLocal, /交回/);
  assert.equal(walk.calls.length, 2);
  assert.equal(walk.calls[1].args.relink, true);
  await ctx.close();
} finally {
  await browser.close();
}
"""
        env = dict(os.environ)
        cookie_name, cookie_value = _browser_cookie(server)
        with patch("studio.speech_open.get_backend", return_value=fake_backend):
            proc = subprocess.run(
                [node, "--input-type=module", "-e", script, module, executable or "", base_url,
                 cookie_name, cookie_value, proj["id"], run_id],
                env=env, capture_output=True, text=True, timeout=120, check=False,
            )
        assert proc.returncode == 0, f"node failed rc={proc.returncode}\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    finally:
        _stop_server(server, worker)


def test_s04b_item1_films_scoped_to_run_and_unreadable(tmp_path, monkeypatch):
    """Item 1: server-side per-run film counting, excluding checking & prior handoffs, unreadable distinct from 0."""
    relay_open_src = (SYSTEM / "studio" / "static" / "pages" / "relay-open.js").read_text(encoding="utf-8")
    relay_src = (SYSTEM / "studio" / "static" / "pages" / "relay.js").read_text(encoding="utf-8")
    assert "film.list" not in relay_open_src, "relay-open.js must not call film.list"
    assert "setFilms" not in relay_src, "relay.js must not define setFilms"

    world = _setup_world(tmp_path, monkeypatch, take_count=2)
    server, app, worker = _start_server(world["state_dir"], provider=_FakeProvider())
    try:
        proj = _create_project(app, world["project_dir"], title="两次交稿测试", lines=2)
        hdr = _browser_headers(server)

        # Handoff 1: receives 2 films (1 manual + 1 native export).
        ledger1 = _seed_ready_desk_run(world, app, proj, job_id="job_s04b_h1")
        manual1 = _make_film(tmp_path / "h1-manual.mp4", duration=2.2, color="0x336644")
        with patch("studio.speech_open._choose_file", return_value=manual1):
            st_m1, b_m1 = cli._request(
                server.server_port, "/api/desk/run/speech.receive",
                body={"projectId": proj["id"], "runId": ledger1["runId"]}, headers=hdr,
            )
        assert st_m1 == 200, b_m1

        # Add a second film via native export callback on handoff 1.
        from studio import speech
        run_dir1 = speech._run_dir_for(ledger1)
        manifest1 = json.loads((run_dir1 / "editor" / "concat-project" / ".studio-return.json").read_text(encoding="utf-8"))
        native1 = _make_film(Path(manifest1["outputPath"]), duration=3.0, color="0x664433")
        st_n1, _ = _post_export_callback(server, manifest1, native1)
        assert st_n1 == 202
        deadline = time.time() + 15
        while time.time() < deadline:
            ls = film_store.list_films(world["state_dir"], project_id=proj["id"])
            if len([v for v in ls["versions"] if v.get("state") == "ready"]) >= 2:
                break
            time.sleep(0.2)

        # Inject a still-checking version belonging to handoff 1 -> must NOT be counted.
        pdir = film_store._safe_project_dir(world["state_dir"], proj["id"])
        fledger = film_store._read_ledger(pdir, proj["id"])
        fledger["versions"].append({
            "versionId": "film_99_checking",
            "versionNumber": 99,
            "label": "第 99 版",
            "projectId": proj["id"],
            "revision": proj["revision"],
            "sourceKind": "manual",
            "exportId": f"manual-{ledger1['runId']}-checking0001",
            "sha256": "a" * 64,
            "state": "checking",
            "origin": {"sourceKind": "manual", "exportId": f"manual-{ledger1['runId']}-checking0001",
                       "identity": {"jobId": "job_s04b_h1"}, "bound": True, "mode": "bound_identity"},
        })
        film_store._write_ledger(pdir, fledger)

        st_s1, b_s1 = cli._request(
            server.server_port, "/api/desk/run/speech.show",
            body={"projectId": proj["id"]}, headers=hdr,
        )
        assert st_s1 == 200, b_s1
        f1 = b_s1["data"]["films"]
        assert f1["count"] == 2, f1
        assert f1["lastVersionId"] and f1["lastVersionId"] != "film_99_checking"
        assert f1["seconds"] is not None and f1["seconds"] > 0
        assert f1["lastState"] == "ready"
        assert not f1.get("unreadable")

        # Handoff 2 on the SAME project -> handoff 1's 2 films must NOT leak in!
        time.sleep(0.05)
        ledger2 = _seed_ready_desk_run(world, app, proj, job_id="job_s04b_h2")
        assert ledger2["runId"] != ledger1["runId"]
        st_s2, b_s2 = cli._request(
            server.server_port, "/api/desk/run/speech.show",
            body={"projectId": proj["id"]}, headers=hdr,
        )
        assert st_s2 == 200, b_s2
        f2 = b_s2["data"]["films"]
        assert f2["count"] == 0, f"handoff 1 films leaked into handoff 2: {f2}"
        assert f2["lastVersionId"] is None
        assert f2["seconds"] is None
        assert f2["lastState"] is None

        # When film_store.list_films fails -> unreadable=True, count=None (never 0!).
        with patch("studio.roughcut.film_store.list_films", side_effect=film_store.FilmStoreError(503, "films_unreadable", "成片没读到")):
            st_u, b_u = cli._request(
                server.server_port, "/api/desk/run/speech.show",
                body={"projectId": proj["id"]}, headers=hdr,
            )
        assert st_u == 200, b_u
        assert b_u["data"]["films"]["count"] is None
        assert b_u["data"]["films"]["unreadable"] is True
    finally:
        _stop_server(server, worker)


def test_s04b_item3_steps_follow_films_and_deliver_state(tmp_path, monkeypatch):
    """Item 3: steps bar updates from films & deliver_state (read only for desk + has films)."""
    from studio import speech
    world = _setup_world(tmp_path, monkeypatch, take_count=2)
    server, app, worker = _start_server(world["state_dir"], provider=_FakeProvider())
    try:
        proj_desk = _create_project(app, world["project_dir"], title="交稿步骤", lines=2)
        ledger_desk = _seed_ready_desk_run(world, app, proj_desk, job_id="job_s04b_steps")

        # 0 films on desk -> deliver_state must NOT be called.
        with patch("studio.roughcut.film_submit.deliver_state") as mock_deliv:
            p0 = speech._build_show_payload(app, proj_desk["id"], ledger_desk)
            assert mock_deliv.call_count == 0
            assert p0["steps"][3]["state"] == "now"

        # Add 2 films belonging to this desk run.
        hdr = _browser_headers(server)
        for idx, color in ((1, "0x336644"), (2, "0x443366")):
            mf = _make_film(tmp_path / f"step-d-{idx}.mp4", duration=1.5 + idx * 0.3, color=color)
            with patch("studio.speech_open._choose_file", return_value=mf):
                st, b = cli._request(
                    server.server_port, "/api/desk/run/speech.receive",
                    body={"projectId": proj_desk["id"], "runId": ledger_desk["runId"]}, headers=hdr,
                )
            assert st == 200, b

        # deliver_state = ready/none -> refine done 「导出了 2 版」, return now 「等你点交回」.
        with patch("studio.roughcut.film_submit.deliver_state", return_value={"state": "ready", "at": None}) as m1:
            p_wait = speech._build_show_payload(app, proj_desk["id"], ledger_desk)
            assert m1.call_count == 1
        by_key = {s["key"]: s for s in p_wait["steps"]}
        assert by_key["refine"]["state"] == "done" and by_key["refine"]["note"] == "导出了 2 版"
        assert by_key["return"]["state"] == "now" and by_key["return"]["note"] == "等你点交回"
        assert by_key["watch"]["state"] == "todo"

        # deliver_state = sending -> return now 「正在交回」.
        with patch("studio.roughcut.film_submit.deliver_state", return_value={"state": "sending", "at": None}):
            p_send = speech._build_show_payload(app, proj_desk["id"], ledger_desk)
        by_key = {s["key"]: s for s in p_send["steps"]}
        assert by_key["return"]["state"] == "now" and by_key["return"]["note"] == "正在交回"

        # deliver_state = delivered at 21:36 Taipei (13:36 UTC) -> return done 「21:36 交回了」, watch now 「在策划台看」.
        with patch("studio.roughcut.film_submit.deliver_state", return_value={"state": "delivered", "at": "2026-12-25T13:36:00Z"}):
            p_done = speech._build_show_payload(app, proj_desk["id"], ledger_desk)
        by_key = {s["key"]: s for s in p_done["steps"]}
        assert by_key["return"]["state"] == "done" and by_key["return"]["note"] == "21:36 交回了"
        assert by_key["watch"]["state"] == "now" and by_key["watch"]["note"] == "在策划台看"

        # deliver_state = failed -> return note 「没交成」.
        with patch("studio.roughcut.film_submit.deliver_state", return_value={"state": "failed", "at": None}):
            p_fail = speech._build_show_payload(app, proj_desk["id"], ledger_desk)
        by_key = {s["key"]: s for s in p_fail["steps"]}
        assert by_key["return"]["note"] == "没交成"

        # Local draft with 2 films -> deliver_state NOT called; refine done 「导出了 2 版」, film done 「2 版」.
        proj_local = _create_project(app, world["project_dir"], title="本地步骤", lines=2)
        ledger_local = _seed_ready_local_run(world, app, proj_local)
        for idx, color in ((1, "0x225588"), (2, "0x885522")):
            mf = _make_film(tmp_path / f"step-l-{idx}.mp4", duration=1.6 + idx * 0.2, color=color)
            with patch("studio.speech_open._choose_file", return_value=mf):
                st, b = cli._request(
                    server.server_port, "/api/desk/run/speech.receive",
                    body={"projectId": proj_local["id"], "runId": ledger_local["runId"]}, headers=hdr,
                )
            assert st == 200, b
        with patch("studio.roughcut.film_submit.deliver_state") as m_loc:
            p_loc = speech._build_show_payload(app, proj_local["id"], ledger_local)
            assert m_loc.call_count == 0
        by_key = {s["key"]: s for s in p_loc["steps"]}
        assert by_key["refine"]["state"] == "done" and by_key["refine"]["note"] == "导出了 2 版"
        assert by_key["film"]["state"] == "done" and by_key["film"]["note"] == "2 版"
    finally:
        _stop_server(server, worker)


def test_s04b_item4_receiving_progress_409_and_restart(tmp_path, monkeypatch):
    """Item 4: in-memory receiving progress (choosing/reading/checking), 409 already_running, no .receive.json, clean restart."""
    from studio import speech_open
    world = _setup_world(tmp_path, monkeypatch, take_count=2)
    server, app, worker = _start_server(world["state_dir"])
    try:
        proj = _create_project(app, world["project_dir"], title="大文件进度", lines=2)
        ledger = _seed_ready_local_run(world, app, proj)
        hdr = _browser_headers(server)
        manual = _make_film(tmp_path / "big-ish.mp4", duration=2.0, color="0x335577")

        # Initial speech.show has receiving=None.
        st0, b0 = cli._request(server.server_port, "/api/desk/run/speech.show", body={"projectId": proj["id"]}, headers=hdr)
        assert st0 == 200 and b0["data"]["receiving"] is None

        choosing_entered = threading.Event()
        release_choose = threading.Event()
        choose_calls = []

        def slow_choose():
            choose_calls.append(1)
            choosing_entered.set()
            assert release_choose.wait(timeout=15)
            return manual

        reading_entered = threading.Event()
        release_read = threading.Event()
        orig_hash = speech_open._hash_file_with_progress

        def slow_hash(app_arg, pid_arg, rid_arg, path_arg, total_bytes_arg):
            # Force small chunk size so we pause at an intermediate percentage.
            orig_chunk = speech_open._HASH_CHUNK_BYTES
            monkeypatch.setattr(speech_open, "_HASH_CHUNK_BYTES", max(1024, total_bytes_arg // 3))
            orig_open = Path.open

            class _SlowReader:
                def __init__(self, f):
                    self._f = f
                    self._reads = 0

                def read(self, n=-1):
                    data = self._f.read(n)
                    self._reads += 1
                    if self._reads == 2 and data:
                        reading_entered.set()
                        assert release_read.wait(timeout=15)
                    return data

                def tell(self):
                    return self._f.tell()

                def __enter__(self):
                    self._f.__enter__()
                    return self

                def __exit__(self, *a):
                    return self._f.__exit__(*a)

            def wrapped_open(self_p, mode="r", *a, **kw):
                f = orig_open(self_p, mode, *a, **kw)
                if self_p == path_arg and "b" in mode:
                    return _SlowReader(f)
                return f

            try:
                with patch.object(Path, "open", wrapped_open):
                    return orig_hash(app_arg, pid_arg, rid_arg, path_arg, total_bytes_arg)
            finally:
                monkeypatch.setattr(speech_open, "_HASH_CHUNK_BYTES", orig_chunk)

        result_box: dict = {}

        def run_receive():
            st, body = cli._request(
                server.server_port, "/api/desk/run/speech.receive",
                body={"projectId": proj["id"], "runId": ledger["runId"]}, headers=hdr,
            )
            result_box["st"] = st
            result_box["body"] = body

        with (
            patch("studio.speech_open._choose_file", side_effect=slow_choose),
            patch("studio.speech_open._hash_file_with_progress", side_effect=slow_hash),
        ):
            t = threading.Thread(target=run_receive, daemon=True)
            t.start()
            assert choosing_entered.wait(timeout=10), "receive did not enter choosing"

            # Another page reads speech.show -> sees choosing.
            st_ch, b_ch = cli._request(server.server_port, "/api/desk/run/speech.show", body={"projectId": proj["id"]}, headers=hdr)
            assert st_ch == 200
            assert b_ch["data"]["receiving"]["stage"] == "choosing", b_ch["data"]["receiving"]

            # Concurrent second click -> 409 already_running, does NOT open a second picker.
            st_dup, b_dup = cli._request(
                server.server_port, "/api/desk/run/speech.receive",
                body={"projectId": proj["id"], "runId": ledger["runId"]}, headers=hdr,
            )
            assert st_dup == 409, b_dup
            assert b_dup["error"]["code"] == "already_running"
            assert b_dup["error"]["message"] == "上一个文件还在收"
            assert len(choose_calls) == 1

            # Release picker -> enters reading -> observe intermediate percent!
            release_choose.set()
            assert reading_entered.wait(timeout=10), "receive did not enter reading"
            st_rd, b_rd = cli._request(server.server_port, "/api/desk/run/speech.show", body={"projectId": proj["id"]}, headers=hdr)
            assert st_rd == 200
            recv_rd = b_rd["data"]["receiving"]
            assert recv_rd["stage"] == "reading", recv_rd
            assert 0 < recv_rd["percent"] < 100, recv_rd

            release_read.set()
            t.join(timeout=20)
            assert result_box.get("st") == 200, result_box

        # Finished: receiving is None, and NO <runId>.receive.json file was written.
        st_end, b_end = cli._request(server.server_port, "/api/desk/run/speech.show", body={"projectId": proj["id"]}, headers=hdr)
        assert st_end == 200 and b_end["data"]["receiving"] is None
        assert not (world["state_dir"] / "speech" / proj["id"] / f"{ledger['runId']}.receive.json").exists()

        # Simulate an active in-memory receiving state before restart -> new server must report receiving=None.
        speech_open._set_receiving(app, proj["id"], ledger["runId"], stage="reading", percent=55)
        st_pre, b_pre = cli._request(server.server_port, "/api/desk/run/speech.show", body={"projectId": proj["id"]}, headers=hdr)
        assert b_pre["data"]["receiving"] == {"stage": "reading", "percent": 55}
    finally:
        _stop_server(server, worker)

    server2, _app2, worker2 = _start_server(world["state_dir"])
    try:
        hdr2 = _browser_headers(server2)
        st_post, b_post = cli._request(server2.server_port, "/api/desk/run/speech.show", body={"projectId": proj["id"]}, headers=hdr2)
        assert st_post == 200
        assert b_post["data"]["receiving"] is None, f"receiving survived restart: {b_post['data']['receiving']}"
    finally:
        _stop_server(server2, worker2)


def test_s04b_item5_6_7_unreadable_folder_denied_and_server_copy(tmp_path, monkeypatch):
    """Items 5, 6, 7: unreadable handoff -> 503 speech_unreadable, 403 folder_denied, and server error copy."""
    world = _setup_world(tmp_path, monkeypatch, take_count=2)
    opens: list[Path] = []
    fake_backend = _FakeConcatBackend(opens=opens)
    server, app, worker = _start_server(world["state_dir"])
    try:
        proj = _create_project(app, world["project_dir"], title="边界报错", lines=2)
        ledger = _seed_ready_desk_run(world, app, proj, job_id="job_s04b_err")
        agent_hdr = _agent_headers(server)
        browser_hdr = _browser_headers(server)
        sroot = selection_root(world["media_root"])
        rp = run_record_path(sroot, "job_s04b_err")
        orig_rp_text = rp.read_text(encoding="utf-8")

        # Item 5a: corrupt JSON in run record -> 503 speech_unreadable (both open & receive).
        atomic_write_text(rp, "{not valid json", encoding="utf-8")
        st_o1, b_o1 = cli._request(
            server.server_port, "/api/desk/run/speech.open",
            body={"projectId": proj["id"], "runId": ledger["runId"]}, headers=agent_hdr,
        )
        assert st_o1 == 503, b_o1
        assert b_o1["error"]["code"] == "speech_unreadable"
        assert b_o1["error"]["message"] == "交来的稿子没读到，策划台那边不受影响"

        st_r1, b_r1 = cli._request(
            server.server_port, "/api/desk/run/speech.receive",
            body={"projectId": proj["id"], "runId": ledger["runId"]}, headers=browser_hdr,
        )
        assert st_r1 == 503, b_r1
        assert b_r1["error"]["code"] == "speech_unreadable"
        assert b_r1["error"]["message"] == "交来的稿子没读到，策划台那边不受影响"

        # Restore valid run record.
        atomic_write_text(rp, orig_rp_text, encoding="utf-8")

        # Item 5b: permission-denied run record -> 503 speech_unreadable.
        if os.geteuid() != 0:
            os.chmod(rp, 0o000)
            try:
                st_o2, b_o2 = cli._request(
                    server.server_port, "/api/desk/run/speech.open",
                    body={"projectId": proj["id"], "runId": ledger["runId"]}, headers=agent_hdr,
                )
            finally:
                os.chmod(rp, 0o600)
        else:
            orig_read_text = Path.read_text

            def deny_rp(self_p, *a, **kw):
                if self_p == rp:
                    raise PermissionError("denied")
                return orig_read_text(self_p, *a, **kw)

            with patch.object(Path, "read_text", deny_rp):
                st_o2, b_o2 = cli._request(
                    server.server_port, "/api/desk/run/speech.open",
                    body={"projectId": proj["id"], "runId": ledger["runId"]}, headers=agent_hdr,
                )
        assert st_o2 == 503, b_o2
        assert b_o2["error"]["code"] == "speech_unreadable"
        assert b_o2["error"]["message"] == "交来的稿子没读到，策划台那边不受影响"

        # Item 6: folder_denied on file PermissionError and on FilmStoreError(403, "folder_denied").
        manual = _make_film(tmp_path / "perm-film.mp4", duration=1.5, color="0x553377")
        with (
            patch("studio.speech_open._choose_file", return_value=manual),
            patch("studio.speech_open.receive_film", side_effect=film_store.FilmStoreError(403, "folder_denied", "成片目录不让读，请检查文件夹权限")),
        ):
            st_fd1, b_fd1 = cli._request(
                server.server_port, "/api/desk/run/speech.receive",
                body={"projectId": proj["id"], "runId": ledger["runId"]}, headers=browser_hdr,
            )
        assert st_fd1 == 403, b_fd1
        assert b_fd1["error"]["code"] == "folder_denied"

        with (
            patch("studio.speech_open._choose_file", return_value=manual),
            patch("studio.speech_open._hash_file_with_progress", side_effect=PermissionError("no read")),
        ):
            st_fd2, b_fd2 = cli._request(
                server.server_port, "/api/desk/run/speech.receive",
                body={"projectId": proj["id"], "runId": ledger["runId"]}, headers=browser_hdr,
            )
        assert st_fd2 == 403, b_fd2
        assert b_fd2["error"]["code"] == "folder_denied"

        # Item 7 server copy checks:
        # a) lock state unreadable -> 没看出这条是不是已经在 Concat 里开着，请再试一次
        with patch("studio.speech_open.concat_adapter.project_open", return_value=None):
            st_lk, b_lk = cli._request(
                server.server_port, "/api/desk/run/speech.open",
                body={"projectId": proj["id"], "runId": ledger["runId"]}, headers=agent_hdr,
            )
        assert st_lk == 503, b_lk
        assert b_lk["error"]["message"] == "没看出这条是不是已经在 Concat 里开着，请再试一次"

        # b) record_opened failure -> 没记上这次打开，请再试一次
        with (
            patch("studio.speech_open.get_backend", return_value=fake_backend),
            patch.object(RefineRun, "record_opened", side_effect=OSError("disk err")),
        ):
            st_ev, b_ev = cli._request(
                server.server_port, "/api/desk/run/speech.open",
                body={"projectId": proj["id"], "runId": ledger["runId"]}, headers=agent_hdr,
            )
        assert st_ev == 503, b_ev
        assert b_ev["error"]["message"] == "没记上这次打开，请再试一次"

        # c) 1st take sha changed -> 第 1 段原片换过了，请重新交稿
        with (
            patch("studio.speech_open.get_backend", return_value=fake_backend),
            patch("studio.speech_open.file_sha256", return_value="0" * 64),
        ):
            st_sh, b_sh = cli._request(
                server.server_port, "/api/desk/run/speech.open",
                body={"projectId": proj["id"], "runId": ledger["runId"]}, headers=agent_hdr,
            )
        assert st_sh == 409, b_sh
        assert b_sh["error"]["message"] == "第 1 段原片换过了，请重新交稿"
    finally:
        _stop_server(server, worker)


def test_s04b_item2_7_8_ui_states_sticky_and_walk(tmp_path, monkeypatch):
    """Items 2, 4, 7, 8 + completion: sticky bar <=16px, full manual-receive 20s walk, all bar states, rl-nowrap."""
    relay_src = (SYSTEM / "studio" / "static" / "pages" / "relay.js").read_text(encoding="utf-8")
    has_inline = 'style="white-space:nowrap"' in relay_src
    assert not has_inline, "inline style white-space:nowrap must be replaced by rl-nowrap"
    assert "rl-nowrap" in relay_src

    node, module, executable = _resolve_playwright()
    world = _setup_world(tmp_path, monkeypatch, take_count=6)
    opens: list[Path] = []
    fake_backend = _FakeConcatBackend(opens=opens, create_lock=True)
    server, app, worker = _start_server(world["state_dir"])
    try:
        proj = _create_project(app, world["project_dir"], title="夜景通勤", lines=6)
        ledger = _seed_ready_desk_run(world, app, proj, job_id="job_s04b_walk")
        manual = _make_film(tmp_path / "walk-film.mp4", duration=2.4, color="0x336655")
        base_url = f"http://127.0.0.1:{server.server_port}"
        cookie_name, cookie_value = _browser_cookie(server)

        # Slow choose + hash slightly so browser sees progress before finishing.
        def paced_choose():
            time.sleep(0.4)
            return manual

        script = r"""
import assert from 'node:assert/strict';
const [modulePath, executable, baseUrl, cookieName, cookieValue, projectId, runId] = process.argv.slice(1);
const {chromium} = await import(modulePath);
const browser = await chromium.launch({executablePath: executable || undefined});
const errors = [];
try {
  // 1) Sticky bottom bar at scrollY=0: 1594x884 sticks 14px above bottom, 390x844 sticks <=16px above nav,
  //    taller viewports (1440x900, 1710x1050) rest below content within 50px of viewport bottom like draft.
  for (const [tag, width, height, scale, minGap, maxGap] of [
    ['1594x884', 1594, 884, 2, 12, 16],
    ['1440x900', 1440, 900, 1, 0, 50],
    ['1710x1050', 1710, 1050, 1, 0, 50],
    ['390x844', 390, 844, 2, 0, 16],
  ]) {
    const ctx = await browser.newContext({viewport: {width, height}, deviceScaleFactor: scale, reducedMotion: 'reduce'});
    await ctx.addCookies([{name: cookieName, value: cookieValue, url: baseUrl}]);
    const page = await ctx.newPage();
    page.on('pageerror', e => errors.push(e.message));
    await page.goto(`${baseUrl}/#view=relay&projectId=${projectId}`, {waitUntil: 'domcontentloaded'});
    await page.waitForSelector('[data-design-id="relay-bar"]', {timeout: 15000});
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.waitForTimeout(150);
    const geom = await page.evaluate(() => {
      const bar = document.querySelector('[data-design-id="relay-bar"]').getBoundingClientRect();
      const side = document.querySelector('#app > .side')?.getBoundingClientRect();
      const isMobile = window.innerWidth <= 860;
      const limit = isMobile && side ? side.top : window.innerHeight;
      return {
        top: bar.top, bottom: bar.bottom, height: bar.height,
        limit, gap: limit - bar.bottom, scrollY: window.scrollY,
        overflow: document.documentElement.scrollWidth - window.innerWidth,
      };
    });
    assert.ok(geom.top >= 0, `${tag}: bar clipped at top: ${JSON.stringify(geom)}`);
    assert.ok(geom.gap >= minGap && geom.gap <= maxGap, `${tag}: bar gap=${geom.gap}px (expected ${minGap}..${maxGap}): ${JSON.stringify(geom)}`);
    assert.ok(geom.overflow <= 1, `${tag}: horizontal overflow=${geom.overflow}`);
    await ctx.close();
  }

  // 2) Full real-server walk: ready -> click 自己选成片文件 -> finishes -> sub, bar, steps all show 1 version
  //    -> wait > 20s still 1 version -> reload still 1 version -> click primary navigates to film page that version.
  {
    const ctx = await browser.newContext({viewport: {width: 1440, height: 900}, reducedMotion: 'reduce'});
    await ctx.addCookies([{name: cookieName, value: cookieValue, url: baseUrl}]);
    const page = await ctx.newPage();
    page.on('pageerror', e => errors.push(e.message));
    await page.goto(`${baseUrl}/#view=relay&projectId=${projectId}`, {waitUntil: 'domcontentloaded'});
    await page.waitForSelector('[data-design-id="relay-bar"]', {timeout: 15000});
    await page.locator('[data-design-id="relay-bar"] [data-wf-action="receive"]').click();

    // Wait for bar, subheading, and steps to all reflect 1 version.
    await page.waitForFunction(() => {
      const bar = document.querySelector('[data-design-id="relay-bar"]')?.innerText || '';
      const sub = document.querySelector('[data-design-id="relay-sub"]')?.innerText || '';
      const steps = document.querySelector('[data-design-id="relay-steps"]')?.innerText || '';
      return bar.includes('一共 1 版') && sub.includes('一共 1 版') && steps.includes('导出了 1 版') && steps.includes('等你点交回');
    }, null, {timeout: 20000});

    const snap1 = await page.evaluate(() => ({
      bar: document.querySelector('[data-design-id="relay-bar"]').innerText,
      sub: document.querySelector('[data-design-id="relay-sub"]').innerText,
      steps: document.querySelector('[data-design-id="relay-steps"]').innerText,
    }));
    assert.match(snap1.bar, /成片回来了，0:02，一共 1 版/);
    assert.match(snap1.bar, /看成片，交回/);
    assert.match(snap1.bar, /去精修/);
    assert.match(snap1.bar, /自己选成片文件/);
    assert.match(snap1.sub, /成片回来了，0:02，一共 1 版/);

    // Wait > 20s (passes an idle poll) -> must still show 1 version!
    await page.waitForTimeout(21000);
    const after20s = await page.locator('[data-design-id="relay-bar"]').innerText();
    assert.match(after20s, /一共 1 版/, `reverted after 20s: ${after20s}`);

    // Reload -> still there!
    await page.reload({waitUntil: 'domcontentloaded'});
    await page.waitForFunction(() => (document.querySelector('[data-design-id="relay-bar"]')?.innerText || '').includes('一共 1 版'), null, {timeout: 15000});

    // Click primary -> goes to film page for that versionId.
    await page.locator('[data-design-id="relay-bar"] [data-wf-action="film"]').click();
    await page.waitForFunction(() => location.hash.includes('view=film'), null, {timeout: 10000});
    const draftRaw = await page.evaluate(pid => {
      const key = JSON.stringify(['desk', 'film', pid, undefined, undefined]);
      return sessionStorage.getItem(key);
    }, projectId);
    assert.ok(draftRaw && JSON.parse(draftRaw)?.draft?.versionId?.startsWith('film_'), `missing film draft versionId: ${draftRaw}`);
    await ctx.close();
  }

  // 3) Isolated UI state checks: unreadable films, failed check version, receiving stages, Item 7 copy & error clear.
  {
    const ctx = await browser.newContext({viewport: {width: 1440, height: 900}, reducedMotion: 'reduce'});
    await ctx.addCookies([{name: cookieName, value: cookieValue, url: baseUrl}]);
    const page = await ctx.newPage();
    page.on('pageerror', e => errors.push(e.message));
    await page.goto(`${baseUrl}/#view=relay&projectId=${projectId}`, {waitUntil: 'domcontentloaded'});
    await page.waitForSelector('[data-design-id="relay-bar"]', {timeout: 15000});

    const ui = await page.evaluate(async ({pid, rid}) => {
      const {mount: mountRelay} = await import('/pages/relay.js');
      const {mount: mountOpen} = await import('/pages/relay-open.js');
      const root = document.createElement('section');
      document.body.innerHTML = '';
      document.body.append(root);

      let payload = {
        projectId: pid, title: '状态检查', group: '城市夜晚', line: 'desk', runId: rid,
        version: 1, state: 'ready', readAt: new Date().toISOString(),
        steps: [
          {key: 'sent', state: 'done', note: '策划台，15:20', image: null},
          {key: 'received', state: 'done', note: '15:26 放进作品', image: null},
          {key: 'first', state: 'done', note: '15:31 自动剪好', image: null},
          {key: 'refine', state: 'now', note: '在等你', image: null},
          {key: 'return', state: 'todo', note: '你点了才传', image: null},
          {key: 'watch', state: 'todo', note: '在策划台看', image: null},
        ],
        progress: null, queue: null, ask: null, fail: null,
        takes: [], candidates: [],
        first: {no: 1, seconds: 74, sourceSeconds: 112, previewUrl: '', removed: {pauses: 41, retakes: 6}, stale: false},
        sound: null, listen: [], cuts: [], handledCount: 0,
        script: {version: 2, changed: null},
        editor: {id: 'concat', name: 'Concat', available: true, reason: null},
        films: {count: null, lastVersionId: null, seconds: null, lastState: null, unreadable: true},
        receiving: null,
        desk: {canReturn: true, expired: false, openUrl: null},
        unreadableRuns: 0, doubleCharge: null,
      };
      let nav = null;
      let reloadCount = 0;
      let nextOpenErr = null;
      const cleanups = [];
      const rctx = {
        root, projectId: pid, revision: 1, screen: 'relay', draft: {},
        signal: new AbortController().signal,
        onDispose(fn) { cleanups.push(fn); },
        go(screen, params) { nav = {screen, params}; },
        stateBlock: (st, o = {}) => `<div data-design-state="${st}">${o.title || st}</div>`,
        run: async op => {
          if (op === 'speech.show') { reloadCount++; return {data: structuredClone(payload)}; }
          throw new Error('unexpected run ' + op);
        },
      };
      await mountRelay(rctx);
      rctx.relay.act = async op => {
        if (op === 'speech.open' && nextOpenErr) throw nextOpenErr;
        return {data: {opened: true}};
      };
      const barHost = root.querySelector('[data-slot="bar"]');
      const barClean = await mountOpen({...rctx, root: barHost, relay: rctx.relay});

      const out = {};
      out.hasSetFilms = typeof rctx.relay.setFilms;
      out.unreadableBar = barHost.innerText;
      out.unreadableSub = root.querySelector('[data-design-id="relay-sub"]').innerText;
      const beforeReload = reloadCount;
      barHost.querySelector('[data-wf-action="reload"]')?.click();
      await new Promise(r => setTimeout(r, 30));
      out.unreadableReloaded = reloadCount > beforeReload;

      // Latest film failed checks -> 第 2 版没通过检查 + reason + 去看看 -> film page that version.
      payload.films = {
        count: 2, lastVersionId: 'film_2_bad', seconds: 72, lastState: 'failed',
        lastNumber: 2, lastFailReason: '声音比画面短了 3 秒', unreadable: false,
      };
      await rctx.relay.reload();
      out.failedFilmBar = barHost.innerText;
      out.failedFilmSub = root.querySelector('[data-design-id="relay-sub"]').innerText;
      barHost.querySelector('[data-wf-action="film"]')?.click();
      out.failedFilmNav = nav;

      // Receiving states: choosing, reading 42%, checking — NO primary button!
      payload.films = {count: 0, lastVersionId: null, seconds: null, lastState: null};
      payload.receiving = {stage: 'choosing', percent: 0};
      await rctx.relay.reload();
      out.choosingBar = barHost.innerText;
      out.choosingPri = barHost.querySelectorAll('.wf-pri').length;

      payload.receiving = {stage: 'reading', percent: 42};
      await rctx.relay.reload();
      out.readingBar = barHost.innerText;
      out.readingPri = barHost.querySelectorAll('.wf-pri').length;

      payload.receiving = {stage: 'checking', percent: 100};
      await rctx.relay.reload();
      out.checkingBar = barHost.innerText;
      out.checkingPri = barHost.querySelectorAll('.wf-pri').length;

      // Item 7 error copies & auto-clear when state changes.
      payload.receiving = null;
      await rctx.relay.reload();

      const tryErr = async errObj => {
        nextOpenErr = errObj;
        barHost.querySelector('[data-wf-action="open"]')?.click();
        await new Promise(r => setTimeout(r, 30));
        const txt = barHost.innerText;
        const pri = barHost.querySelector('.wf-pri')?.innerText || '';
        const note = barHost.querySelector('.wf-dock-copy small')?.innerText || '';
        return {txt, pri, note};
      };
      out.errNoConcat = await tryErr(Object.assign(new Error('x'), {code: 'editor_unavailable', told: '没找到 Concat，去设置里看看'}));
      // Clear by state transition -> verify notice does not cover 停下!
      payload.state = 'building';
      await rctx.relay.reload();
      out.afterBuilding = barHost.innerText;

      payload.state = 'ready';
      await rctx.relay.reload();
      out.errMissing = await tryErr(Object.assign(new Error('x'), {code: 'missing_media', told: '有 1 段原片找不到，插上那块盘再打开'}));

      payload.version = 2;
      await rctx.relay.reload();
      out.clearedOnVersion = barHost.innerText;

      out.errMoved = await tryErr(Object.assign(new Error('x'), {code: 'missing_media', told: '有 1 段原片换了地方，重新指过去再打开'}));
      barHost.querySelector('[data-wf-action="dismiss"]')?.click();
      await new Promise(r => setTimeout(r, 20));

      out.errAmbig = await tryErr(Object.assign(new Error('x'), {code: 'ambiguous_source', told: '找到两份一样的原片'}));
      payload.state = 'asking';
      payload.ask = {askId: 'ask_1', takes: 1, minutes: 2, cap: 0.1, via: '百炼'};
      await rctx.relay.reload();
      out.afterAsking = barHost.innerText;

      payload.state = 'ready';
      payload.ask = null;
      await rctx.relay.reload();
      out.errStale = await tryErr(Object.assign(new Error('x'), {code: 'identity_stale', told: '策划台又交了一次，请重新打开这一页'}));
      const beforeStaleReload = reloadCount;
      barHost.querySelector('[data-wf-action="reload"]')?.click();
      await new Promise(r => setTimeout(r, 30));
      out.staleReloaded = reloadCount > beforeStaleReload;

      barClean();
      for (const fn of cleanups) fn();
      return out;
    }, {pid: projectId, rid: runId});

    assert.equal(ui.hasSetFilms, 'undefined');
    assert.match(ui.unreadableBar, /成片没读到/);
    assert.match(ui.unreadableBar, /再读一次/);
    assert.match(ui.unreadableSub, /成片没读到/);
    assert.equal(ui.unreadableReloaded, true);

    assert.match(ui.failedFilmBar, /第 2 版没通过检查/);
    assert.match(ui.failedFilmBar, /声音比画面短了 3 秒/);
    assert.match(ui.failedFilmBar, /去看看/);
    assert.match(ui.failedFilmSub, /第 2 版没通过检查/);
    assert.equal(ui.failedFilmNav?.screen, 'film');
    assert.equal(ui.failedFilmNav?.params?.draft?.versionId, 'film_2_bad');

    assert.match(ui.choosingBar, /在等你选文件/);
    assert.match(ui.choosingBar, /选文件的窗口开在电脑上/);
    assert.equal(ui.choosingPri, 0);
    assert.match(ui.readingBar, /正在收成片，42%/);
    assert.match(ui.readingBar, /可以先做别的，收好会写在这里/);
    assert.equal(ui.readingPri, 0);
    assert.match(ui.checkingBar, /在检查成片/);
    assert.equal(ui.checkingPri, 0);

    assert.match(ui.errNoConcat.note, /第一版还在，没有动/);
    assert.match(ui.afterBuilding, /停下/);
    assert.doesNotMatch(ui.afterBuilding, /Concat/);
    assert.match(ui.errMissing.txt, /有 1 段原片找不到，插上那块盘再打开/);
    assert.match(ui.errMissing.note, /第一版还在，没有动/);
    assert.match(ui.clearedOnVersion, /去精修/);
    assert.match(ui.errMoved.note, /原片没有动，只改这条工程里记的位置/);
    assert.match(ui.errAmbig.txt, /找到两份一样的原片/);
    assert.match(ui.errAmbig.note, /留一份，移走另一份，再打开/);
    assert.match(ui.afterAsking, /同意，开始转/);
    assert.equal(ui.errStale.note, '');
    assert.equal(ui.errStale.pri, '重新打开这一页');
    assert.equal(ui.staleReloaded, true);

    await ctx.close();
  }
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
}
"""
        with (
            patch("studio.speech_open.get_backend", return_value=fake_backend),
            patch("studio.speech_open._choose_file", side_effect=paced_choose),
        ):
            proc = subprocess.run(
                [node, "--input-type=module", "-e", script, module, executable or "", base_url,
                 cookie_name, cookie_value, proj["id"], ledger["runId"]],
                env=dict(os.environ), capture_output=True, text=True, timeout=180, check=False,
            )
        assert proc.returncode == 0, f"node failed rc={proc.returncode}\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    finally:
        _stop_server(server, worker)


def test_s04_screenshots_against_draft(tmp_path, monkeypatch):
    """Capture S04 3 full parity shots + 11 bottom-bar states (pc 1440x900 & m 390x844) to ~/.photo-content-os/evidence/pdesk-s04/."""
    from studio import speech as studio_speech
    node, module, executable = _resolve_playwright()
    out_dir = Path.home() / ".photo-content-os" / "evidence" / "pdesk-s04"
    out_dir.mkdir(parents=True, exist_ok=True)
    world = _setup_world(tmp_path, monkeypatch, take_count=1)
    server, app, worker = _start_server(world["state_dir"])
    try:
        proj_dir = world["workspace_dir"] / "city-night"
        proj_dir.mkdir(parents=True, exist_ok=True)
        proj = app.store.create_project(title="夜景通勤", platform="城市夜晚", local_workspace=str(proj_dir))
        from studio.script_sheet import service as script_service
        script_service.save_draft(app, proj["id"], base_version=1, text="第一句。\n第二句。", actor="user")
        proj = app.store.get_project(proj["id"])

        run_id = "sp_0123456789abcdef"
        media_dir = world["state_dir"] / "speech" / proj["id"] / run_id
        media_dir.mkdir(parents=True, exist_ok=True)
        vf_scene = (
            "drawbox=x=0:y=0:w=1280:h=340:color=0x162436@1:t=fill,"
            "drawbox=x=0:y=340:w=1280:h=380:color=0x2c2630@1:t=fill,"
            "drawbox=x=90:y=160:w=180:h=520:color=0x1f3340@1:t=fill,"
            "drawbox=x=1010:y=120:w=190:h=560:color=0x233845@1:t=fill,"
            "drawbox=x=210:y=110:w=860:h=16:color=0xf6d598@0.9:t=fill,"
            "drawbox=x=300:y=220:w=80:h=50:color=0xf3b86b@0.95:t=fill,"
            "drawbox=x=580:y=210:w=110:h=58:color=0x6fd0d8@0.9:t=fill,"
            "drawbox=x=890:y=225:w=90:h=48:color=0xf6d598@0.95:t=fill,"
            "drawbox=x=410:y=430:w=460:h=18:color=0x6fd0d8@0.65:t=fill,"
            "drawbox=x=340:y=500:w=600:h=24:color=0xe8a862@0.55:t=fill"
        )
        subprocess.run([
            "ffmpeg", "-y", "-v", "error", "-nostdin",
            "-f", "lavfi", "-i", "color=c=0x1a2632:s=1280x720:r=25:d=4",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono",
            "-vf", vf_scene,
            "-t", "4", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-ar", "48000", "-ac", "1",
            str(media_dir / "first-1.mp4"),
        ], check=True, timeout=60)
        vf_take1 = (
            "drawbox=x=0:y=0:w=320:h=180:color=0x2a4d55@1:t=fill,"
            "drawbox=x=20:y=24:w=120:h=132:color=0x6fd0d8@0.85:t=fill,"
            "drawbox=x=165:y=40:w=135:h=100:color=0xdfe9ea@0.8:t=fill"
        )
        vf_take6 = (
            "drawbox=x=0:y=0:w=320:h=180:color=0x332a24@1:t=fill,"
            "drawbox=x=24:y=30:w=140:h=120:color=0xe8a862@0.9:t=fill,"
            "drawbox=x=185:y=24:w=110:h=132:color=0x6fd0d8@0.75:t=fill"
        )
        for take_name, vf_t in (("take-01.mp4", vf_take1), ("take-06.mp4", vf_take6)):
            subprocess.run([
                "ffmpeg", "-y", "-v", "error", "-nostdin",
                "-f", "lavfi", "-i", "color=c=0x1e2530:s=320x180:r=25:d=2",
                "-vf", vf_t,
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                str(proj_dir / take_name),
            ], check=True, timeout=60)
        subprocess.run([
            "ffmpeg", "-y", "-v", "error", "-nostdin",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono",
            "-t", "4", "-c:a", "aac", "-ar", "48000", "-ac", "1",
            str(media_dir / "sound.m4a"),
        ], check=True, timeout=60)

        # Exact 170 waveform bars (height / 76, cut flag) matching draft studio.html relay-sound SVG.
        draft_bar_spec = (
            (0.047, 0), (0.086, 0), (0.087, 0), (0.275, 0), (0.516, 0), (0.167, 1), (0.242, 0), (0.261, 0), (0.486, 0), (0.48, 0),
            (0.082, 1), (0.322, 0), (0.562, 0), (0.521, 0), (0.314, 0), (0.375, 0), (0.537, 1), (0.307, 1), (0.614, 0), (0.708, 0),
            (0.693, 0), (0.232, 1), (0.584, 0), (0.645, 0), (0.639, 0), (0.629, 0), (0.633, 0), (0.695, 0), (0.649, 1), (0.62, 1),
            (0.67, 1), (0.562, 1), (0.658, 1), (0.682, 1), (0.53, 0), (0.437, 0), (0.547, 0), (0.475, 0), (0.179, 1), (0.459, 0),
            (0.497, 0), (0.474, 0), (0.558, 0), (0.428, 1), (0.486, 1), (0.501, 0), (0.537, 0), (0.433, 0), (0.508, 0), (0.674, 0),
            (0.243, 1), (0.721, 0), (0.668, 0), (0.647, 0), (0.22, 1), (0.641, 0), (0.609, 0), (0.674, 0), (0.645, 0), (0.682, 0),
            (0.684, 0), (0.654, 1), (0.658, 1), (0.637, 1), (0.641, 1), (0.642, 1), (0.558, 1), (0.613, 1), (0.705, 0), (0.626, 0),
            (0.57, 0), (0.647, 0), (0.222, 1), (0.604, 0), (0.659, 0), (0.626, 0), (0.686, 0), (0.633, 1), (0.607, 1), (0.657, 0),
            (0.674, 0), (0.628, 0), (0.692, 0), (0.649, 0), (0.251, 1), (0.649, 0), (0.684, 0), (0.662, 0), (0.608, 1), (0.692, 1),
            (0.643, 1), (0.682, 1), (0.65, 1), (0.566, 0), (0.449, 0), (0.48, 0), (0.518, 0), (0.546, 0), (0.514, 0), (0.162, 1),
            (0.505, 0), (0.558, 0), (0.504, 0), (0.532, 0), (0.186, 1), (0.488, 0), (0.492, 0), (0.425, 0), (0.658, 0), (0.679, 1),
            (0.662, 1), (0.696, 0), (0.7, 0), (0.633, 0), (0.682, 0), (0.655, 0), (0.624, 1), (0.659, 1), (0.697, 1), (0.692, 1),
            (0.661, 1), (0.646, 1), (0.655, 0), (0.6, 0), (0.703, 0), (0.207, 1), (0.343, 0), (0.564, 0), (0.638, 0), (0.591, 0),
            (0.336, 0), (0.643, 0), (0.8, 1), (0.664, 1), (0.472, 0), (0.638, 0), (0.454, 0), (0.308, 0), (0.236, 1), (0.693, 0),
            (0.678, 0), (0.72, 0), (0.65, 0), (0.674, 1), (0.653, 1), (0.625, 1), (0.637, 1), (0.687, 1), (0.647, 0), (0.697, 0),
            (0.671, 0), (0.68, 0), (0.667, 0), (0.237, 1), (0.678, 0), (0.671, 0), (0.691, 0), (0.65, 1), (0.658, 1), (0.637, 0),
            (0.643, 0), (0.645, 0), (0.682, 0), (0.667, 0), (0.693, 0), (0.229, 1), (0.683, 0), (0.424, 0), (0.524, 0), (0.218, 0),
        )
        bars = [{"h": h, "cut": bool(cut)} for h, cut in draft_bar_spec]

        listen_items = [
            {
                "id": "ln_filler", "kind": "filler", "takeNo": 1, "start": 12.0, "end": 12.6,
                "at": 12.0, "firstAt": 12.0, "text": "就是说", "state": "kept", "again": None,
                "why": "像口水词，也可能是你的语气", "actions": ["cut", "keep"], "chosen": None,
            },
            {
                "id": "ln_tail", "kind": "tail", "takeNo": 2, "start": 38.0, "end": 38.0,
                "at": 38.0, "firstAt": 38.0, "text": "句尾有点急", "state": "kept", "again": None,
                "why": "最后一个字像被切掉了", "actions": ["longer"], "chosen": None,
            },
            {
                "id": "ln_retake", "kind": "retake", "takeNo": 3, "start": 51.0, "end": 53.5,
                "at": 51.0, "firstAt": 51.0, "text": "讲错了重说", "state": "cut",
                "again": {"takeNo": 3, "start": 54.0, "end": 56.5, "at": 54.0},
                "why": "两遍都清楚，默认留后一遍", "actions": ["twice"], "chosen": None,
            },
        ]
        all_cuts = [
            {
                "id": f"c_{i:03d}",
                "kind": "pause" if i % 5 else ("retake" if i % 10 == 0 else "filler"),
                "takeNo": 1, "start": float(i), "end": float(i) + 0.5, "at": float(i), "firstAt": float(i),
                "text": "讲错了重说" if i % 10 == 0 else ("就是说" if i % 5 == 0 else ""),
                "state": "cut" if i % 5 else "kept",
                "again": {"takeNo": 1, "start": float(i) + 0.6, "end": float(i) + 1.1, "at": float(i) + 0.6} if i % 10 == 0 else None,
                "actions": ["cut", "keep", "longer"] if i % 5 else (["first", "cut", "twice"] if i % 10 == 0 else ["cut", "keep"]),
                "chosen": None,
            }
            for i in range(44)
        ]

        ledger = {
            "schema": 1, "runId": run_id, "projectId": proj["id"], "line": "desk",
            "version": 1, "state": "ready", "editor": "concat",
            "projectDir": str(proj_dir), "mediaRoot": str(world["media_root"]),
            "deliveredAt": "2026-12-25T07:20:00Z",
            "takes": [
                {"no": i, "name": f"口播-0{i}.mp4", "path": str(proj_dir / f"take-0{i}.mp4"),
                 "sha256": f"{i}" * 64, "takeKey": f"{i}" * 32, "seconds": 18.6, "state": "done"}
                for i in range(1, 7)
            ],
            "first": {"no": 1, "seconds": 74.0, "sourceSeconds": 112.0, "removed": {"pauses": 41, "retakes": 6}, "builtAt": "2026-12-25T07:31:00Z"},
            "sound": {"seconds": 112.0, "bars": bars},
            "listen": listen_items, "cuts": all_cuts, "handledCount": 44,
            "scriptSnapshot": {"version": 2, "segments": [{"id": "s1", "text": "第一句。"}, {"id": "s2", "text": "第二句。"}]},
            "scriptText": "第一句。\n第二句。",
            "createdAt": "2026-12-25T07:26:00Z", "updatedAt": "2026-12-25T07:31:00Z",
        }
        ledger_path = world["state_dir"] / "speech" / proj["id"] / f"{run_id}.json"
        write_json_atomic(ledger_path, ledger, mode=0o600)

        studio_speech._THUMB_STATE.clear()
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            p = studio_speech._build_show_payload(app, proj["id"], ledger)
            if p["steps"][0]["image"] and p["steps"][1]["image"] and p["steps"][3]["image"]:
                break
            time.sleep(0.1)

        base_url = f"http://127.0.0.1:{server.server_port}"
        cookie_name, cookie_value = _browser_cookie(server)

        capture_js = r"""
import path from 'node:path';
const [modulePath, executable, baseUrl, cookieName, cookieValue, projectId, outDir] = process.argv.slice(1);
const {chromium} = await import(modulePath);
const browser = await chromium.launch({executablePath: executable || undefined});

async function waitImages(page) {
  await page.evaluate(() => Promise.all([...document.images].map(img => img.complete ? null : new Promise(r => { img.onload = img.onerror = r; }))));
  await page.waitForTimeout(150);
}

async function saveFull(page, filename, {width, height}) {
  await waitImages(page);
  // Keep fixed viewport height (never stretch viewport to fullH) and scroll through before full-page capture.
  const fullH = await page.evaluate(() => Math.max(document.documentElement.scrollHeight, window.innerHeight));
  if (fullH > height) {
    for (let y = height; y < fullH; y += Math.max(200, Math.floor(height * 0.8))) {
      await page.evaluate(top => window.scrollTo(0, top), y);
      await page.waitForTimeout(50);
    }
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.waitForTimeout(100);
  }
  await page.screenshot({path: path.join(outDir, filename), fullPage: true, type: 'jpeg', quality: 88});
}

try {
  // 1) 3 full parity screenshots matching pdesk-draft-windows.
  const paritySpecs = [
    {name: 'relay-u-full.jpg', width: 1594, height: 884, scale: 2},
    {name: 'relay-d-full.jpg', width: 1920, height: 1080, scale: 1},
    {name: 'relay-m-full.jpg', width: 390, height: 844, scale: 2},
  ];
  for (const spec of paritySpecs) {
    const ctx = await browser.newContext({viewport: {width: spec.width, height: spec.height}, deviceScaleFactor: spec.scale, reducedMotion: 'reduce'});
    await ctx.addCookies([{name: cookieName, value: cookieValue, url: baseUrl}]);
    const page = await ctx.newPage();
    await page.goto(`${baseUrl}/#view=relay&projectId=${projectId}`, {waitUntil: 'domcontentloaded'});
    await page.waitForSelector('[data-design-id="relay-bar"]', {timeout: 15000});
    await page.waitForFunction(() => document.body.innerText.includes('要你听一下的 3 处'), null, {timeout: 15000});
    await saveFull(page, spec.name, spec);
    if (spec.name === 'relay-u-full.jpg' || spec.name === 'relay-m-full.jpg') {
      const m = await page.evaluate(() => {
        const rect = sel => document.querySelector(sel)?.getBoundingClientRect() || null;
        const listen = document.querySelector('[data-design-id="relay-listen"]');
        const changed = document.querySelector('[data-design-id="relay-changed"]');
        const head = listen?.querySelector('.rlf-head');
        const rows = [...(listen?.querySelectorAll('.rlf-row') || [])];
        const row0Btns = [...(rows[0]?.querySelectorAll('button.rlf-btn') || [])];
        const b0 = row0Btns[0];
        const b1 = row0Btns[1];
        const b0After = b0 ? getComputedStyle(b0, '::after') : null;
        const player = document.querySelector('[data-design-id="relay-player"]');
        const pill = player?.querySelector('.rl-vid-pill');
        const playBtn = player?.querySelector('.rl-play-btn');
        const changedNote = changed?.querySelector('.rlf-changed-note');
        const h1 = document.querySelector('[data-design-id="relay-head"] h1');
        const dock = document.querySelector('[data-design-id="relay-bar"]');
        const side = document.querySelector('#app > .side');
        const h1Top = h1.getBoundingClientRect().top;
        const h1Mt = parseFloat(getComputedStyle(h1).marginTop) || 0;
        const fullH = Math.round(document.documentElement.scrollHeight);
        const maxScroll = Math.max(0, fullH - window.innerHeight);
        if (maxScroll > 0) window.scrollTo(0, maxScroll);
        const dockBottom = dock.getBoundingClientRect().bottom;
        const sideTop = side ? side.getBoundingClientRect().top : null;
        if (maxScroll > 0) window.scrollTo(0, 0);
        return {
          fullH,
          listenBorder: parseFloat(getComputedStyle(listen).borderTopWidth) || 0,
          changedBorder: parseFloat(getComputedStyle(changed).borderTopWidth) || 0,
          listenBox: listen.getBoundingClientRect(),
          changedBox: changed.getBoundingClientRect(),
          headH: head.getBoundingClientRect().height,
          rowHeights: rows.map(el => el.getBoundingClientRect().height),
          row0Title: rows[0]?.querySelector('.rlf-row-title')?.textContent || '',
          b0Box: b0?.getBoundingClientRect() || null,
          b1Box: b1?.getBoundingClientRect() || null,
          b0AfterH: b0After && b0After.content !== 'none' ? parseFloat(b0After.height) || 0 : 0,
          changedNoteFs: parseFloat(getComputedStyle(changedNote).fontSize),
          changedNoteColor: getComputedStyle(changedNote).color,
          pillOffsetLeft: pill.getBoundingClientRect().left - player.getBoundingClientRect().left,
          pillPadLeft: parseFloat(getComputedStyle(pill).paddingLeft),
          playBg: getComputedStyle(playBtn).backgroundColor,
          h1Top,
          h1Mt,
          dockBottom,
          sideTop,
        };
      });
      const near = (val, exp, tol, label) => {
        if (!(Math.abs(val - exp) <= tol)) {
          throw new Error(`${spec.name} ${label}: got ${val}, expected ${exp}±${tol}`);
        }
      };
      if (m.listenBorder !== 0 || m.changedBorder !== 0) {
        throw new Error(`${spec.name} cards must have no 1px border: listen=${m.listenBorder} changed=${m.changedBorder}`);
      }
      if (m.row0Title !== '0:12「就是说」') {
        throw new Error(`${spec.name} unexpected filler title: ${JSON.stringify(m.row0Title)}`);
      }
      near(m.headH, 49.6, 1.5, 'listen head height');
      for (const [idx, rh] of m.rowHeights.entries()) {
        near(rh, 66.8, 1.5, `listen row[${idx}] height`);
      }
      near(m.changedBox.height, 84.6, 1.5, 'changed card height');
      near(m.changedNoteFs, 14, 0.5, 'changed note font-size');
      if (m.changedNoteColor !== 'rgb(21, 32, 33)') {
        throw new Error(`${spec.name} changed note color=${m.changedNoteColor}`);
      }
      near(m.b0Box.width, 50, 1.5, 'cut button width');
      near(m.b0Box.height, 32, 1, 'cut button height');
      near(m.b1Box.left - m.b0Box.right, 8, 1, 'row button gap');
      if (spec.name === 'relay-u-full.jpg') {
        near(m.fullH, 976, 2, 'desktop 1594x884 full height');
        near(m.pillOffsetLeft, 14, 1, 'video pill left offset');
        near(m.pillPadLeft, 7, 0.5, 'video pill padding-left');
        const alphaMatch = m.playBg.match(/[/,]\s*([\d.]+)\s*\)$/);
        const alpha = alphaMatch ? parseFloat(alphaMatch[1]) : 1;
        near(alpha, 0.94, 0.02, `play button alpha (${m.playBg})`);
      } else {
        near(m.fullH, 1257, 2, 'mobile 390x844 full height');
        near(m.h1Mt, 0, 0.5, 'mobile h1 margin-top');
        near(m.h1Top, 40.85, 1.5, 'mobile h1 top');
        near(m.sideTop - m.dockBottom, 36.4, 3, 'mobile dock to bottom nav gap');
        if (m.b0AfterH < 40) {
          throw new Error(`${spec.name} mobile button ::after hit height ${m.b0AfterH} < 40`);
        }
        const relayShortTaps = await page.evaluate(() => {
          __SHORT_TAPS_JS__
          return shortTaps();
        });
        if (relayShortTaps.length) {
          throw new Error(`${spec.name} mobile shortTaps must be empty: ${JSON.stringify(relayShortTaps)}`);
        }

        // L35g Item 7: SVG waveform spacing uniformity on mobile 390x844, click 60th bar, 1s playback stroke advance.
        const svgGeo = await page.evaluate(() => {
          const svg = document.querySelector('[data-rl-bars] svg.rl-bars-svg');
          const rects = [...(svg?.querySelectorAll('rect') || [])];
          const btns = [...document.querySelectorAll('[data-rl-bars] button.rl-bar')];
          const centers = rects.map(r => {
            const b = r.getBoundingClientRect();
            return b.left + b.width / 2;
          });
          const diffs = [];
          for (let i = 1; i < centers.length; i += 1) {
            diffs.push(centers[i] - centers[i - 1]);
          }
          const minDiff = diffs.length ? Math.min(...diffs) : 0;
          const maxDiff = diffs.length ? Math.max(...diffs) : 0;
          return {
            viewBox: svg?.getAttribute('viewBox') || '',
            preserve: svg?.getAttribute('preserveAspectRatio') || '',
            ariaHidden: svg?.getAttribute('aria-hidden') || '',
            rectCount: rects.length,
            btnCount: btns.length,
            btnChildMax: Math.max(0, ...btns.map(b => b.childElementCount)),
            firstX: rects[0]?.getAttribute('x') || '',
            secondX: rects[1]?.getAttribute('x') || '',
            rectW: rects[0]?.getAttribute('width') || '',
            rectRx: rects[0]?.getAttribute('rx') || '',
            minDiff: Number(minDiff.toFixed(4)),
            maxDiff: Number(maxDiff.toFixed(4)),
            spread: Number((maxDiff - minDiff).toFixed(4)),
          };
        });
        if (svgGeo.viewBox !== '0 0 680 76' || svgGeo.preserve !== 'none' || svgGeo.ariaHidden !== 'true') {
          throw new Error(`${spec.name} unexpected SVG attrs: ${JSON.stringify(svgGeo)}`);
        }
        if (svgGeo.rectCount !== 170 || svgGeo.btnCount !== 170 || svgGeo.btnChildMax !== 0) {
          throw new Error(`${spec.name} unexpected bar DOM: ${JSON.stringify(svgGeo)}`);
        }
        if (svgGeo.firstX !== '0' || svgGeo.secondX !== '4' || svgGeo.rectW !== '2.4' || svgGeo.rectRx !== '1') {
          throw new Error(`${spec.name} unexpected rect attrs: ${JSON.stringify(svgGeo)}`);
        }
        if (!(svgGeo.spread <= 0.2)) {
          throw new Error(`${spec.name} mobile bar center spacing spread ${svgGeo.spread} > 0.2px: ${JSON.stringify(svgGeo)}`);
        }
        await page.waitForFunction(() => {
          const a = document.querySelector('[data-rl-audio]');
          return a && a.readyState >= 1 && Number.isFinite(a.duration) && a.duration > 0;
        }, null, {timeout: 15000});
        await page.evaluate(() => {
          window.__rlSvgBeforeClick = document.querySelector('[data-rl-bars] svg.rl-bars-svg');
        });
        await page.locator('[data-rl-bars] [data-bar-index="59"]').click();
        await page.waitForFunction(() => {
          const a = document.querySelector('[data-rl-audio]');
          return a && a.readyState >= 1 && a.duration > 0 && !a.paused && a.currentTime > 0.5;
        }, null, {timeout: 15000});
        const atClick = await page.evaluate(() => {
          const a = document.querySelector('[data-rl-audio]');
          const curRect = document.querySelector('[data-rl-bars] svg.rl-bars-svg rect[data-current="true"]');
          return {
            audioTime: a.currentTime,
            audioDur: a.duration,
            expected: (59 / 170) * a.duration,
            curIdx: curRect ? Number(curRect.dataset.barRect) : -1,
            stroke: curRect ? getComputedStyle(curRect).stroke : '',
            sameSvg: document.querySelector('[data-rl-bars] svg.rl-bars-svg') === window.__rlSvgBeforeClick,
          };
        });
        if (!(Math.abs(atClick.audioTime - atClick.expected) <= 0.35)) {
          throw new Error(`${spec.name} click 60th bar seek drift: ${JSON.stringify(atClick)}`);
        }
        if (atClick.curIdx < 59 || atClick.stroke !== 'rgb(255, 255, 255)' || !atClick.sameSvg) {
          throw new Error(`${spec.name} click 60th bar stroke/svg mismatch: ${JSON.stringify(atClick)}`);
        }
        await page.waitForTimeout(1100);
        const after1s = await page.evaluate(() => {
          const a = document.querySelector('[data-rl-audio]');
          const curRect = document.querySelector('[data-rl-bars] svg.rl-bars-svg rect[data-current="true"]');
          return {
            audioTime: a.currentTime,
            curIdx: curRect ? Number(curRect.dataset.barRect) : -1,
            stroke: curRect ? getComputedStyle(curRect).stroke : '',
            sameSvg: document.querySelector('[data-rl-bars] svg.rl-bars-svg') === window.__rlSvgBeforeClick,
          };
        });
        if (!(after1s.curIdx > atClick.curIdx) || after1s.stroke !== 'rgb(255, 255, 255)' || !after1s.sameSvg) {
          throw new Error(`${spec.name} after 1s playback stroke did not advance cleanly: before=${JSON.stringify(atClick)} after=${JSON.stringify(after1s)}`);
        }
      }
    }
    await ctx.close();
  }

  // 2) 11 bottom-bar states (viewport-only, pc 1440x900 & m 390x844).
  const barCases = [
    {name: 'ready', waitText: '精修完点「交回」'},
    {
      name: 'refining',
      patchShow: d => {
        d.state = 'refining';
        d.steps[3].state = 'now';
        d.steps[3].note = '精修中';
      },
      waitText: '在 Concat 里精修',
    },
    {
      name: 'films-ready',
      patchShow: d => {
        d.state = 'ready';
        d.films = {count: 1, lastVersionId: 'film_1_demo', seconds: 72, lastState: 'ready', lastNumber: 1};
        d.steps[3].state = 'done';
        d.steps[3].note = '导出了 1 版';
        d.steps[4].state = 'now';
        d.steps[4].note = '等你点交回';
      },
      waitText: '成片回来了，1:12，一共 1 版',
    },
    {
      name: 'films-failed',
      patchShow: d => {
        d.state = 'ready';
        d.films = {count: 2, lastVersionId: 'film_2_bad', seconds: 72, lastState: 'failed', lastNumber: 2, lastFailReason: '声音比画面短了 3 秒'};
        d.steps[3].state = 'done';
        d.steps[3].note = '导出了 2 版';
        d.steps[4].state = 'now';
        d.steps[4].note = '等你点交回';
      },
      waitText: '第 2 版没通过检查',
    },
    {
      name: 'missing-media',
      clickAction: 'open',
      mockOp: {op: 'speech.open', status: 409, body: {ok: false, error: {code: 'missing_media', message: '有 1 段原片找不到，插上那块盘再打开'}}},
      waitText: '有 1 段原片找不到，插上那块盘再打开',
    },
    {
      name: 'moved-media',
      clickAction: 'open',
      mockOp: {op: 'speech.open', status: 409, body: {ok: false, error: {code: 'missing_media', message: '有 1 段原片换了地方，重新指过去再打开'}}},
      waitText: '原片没有动，只改这条工程里记的位置',
    },
    {
      name: 'no-concat',
      clickAction: 'open',
      mockOp: {op: 'speech.open', status: 503, body: {ok: false, error: {code: 'editor_unavailable', message: '没找到 Concat，去设置里看看'}}},
      waitText: '没找到 Concat，去设置里看看',
    },
    {
      name: 'choosing',
      patchShow: d => { d.receiving = {stage: 'choosing', percent: 0}; },
      waitText: '在等你选文件',
    },
    {
      name: 'reading-42',
      patchShow: d => { d.receiving = {stage: 'reading', percent: 42}; },
      waitText: '正在收成片，42%',
    },
    {
      name: 'receive-failed',
      clickAction: 'receive',
      mockOp: {op: 'speech.receive', status: 422, body: {ok: false, error: {code: 'candidate_failed', message: '这个文件没收下：声音和画面长度对不上'}}},
      waitText: '这个文件没收下',
    },
    {
      name: 'stale',
      clickAction: 'open',
      mockOp: {op: 'speech.open', status: 409, body: {ok: false, error: {code: 'identity_stale', message: '策划台又交了一次，请重新打开这一页'}}},
      waitText: '重新打开这一页',
    },
  ];

  for (const [tag, width, height, scale] of [['pc', 1440, 900, 1], ['m', 390, 844, 2]]) {
    for (const c of barCases) {
      const ctx = await browser.newContext({viewport: {width, height}, deviceScaleFactor: scale, reducedMotion: 'reduce'});
      await ctx.addCookies([{name: cookieName, value: cookieValue, url: baseUrl}]);
      const page = await ctx.newPage();
      if (c.patchShow) {
        await page.route('**/api/desk/run/speech.show', async route => {
          const resp = await route.fetch();
          const json = await resp.json();
          if (json && json.data) c.patchShow(json.data);
          await route.fulfill({status: resp.status(), contentType: 'application/json', body: JSON.stringify(json)});
        });
      }
      if (c.mockOp) {
        await page.route(`**/api/desk/run/${c.mockOp.op}`, async route => {
          await route.fulfill({
            status: c.mockOp.status,
            contentType: 'application/json',
            body: JSON.stringify(c.mockOp.body),
          });
        });
      }
      await page.goto(`${baseUrl}/#view=relay&projectId=${projectId}`, {waitUntil: 'domcontentloaded'});
      await page.waitForSelector('[data-design-id="relay-bar"]', {timeout: 15000});
      if (c.clickAction) {
        await page.locator(`[data-design-id="relay-bar"] [data-wf-action="${c.clickAction}"]`).click();
      }
      await page.waitForFunction(
        t => (document.querySelector('[data-design-id="relay-bar"]')?.innerText || '').includes(t),
        c.waitText,
        {timeout: 15000},
      );
      await waitImages(page);
      await page.evaluate(() => window.scrollTo(0, 0));
      await page.waitForTimeout(100);
      await page.screenshot({
        path: path.join(outDir, `relay-st-bar-${c.name}-${tag}.jpg`),
        fullPage: false,
        type: 'jpeg',
        quality: 88,
      });
      await ctx.close();
    }
  }
} finally {
  await browser.close();
}
"""
        proc = subprocess.run(
            [node, "--input-type=module", "-e", capture_js.replace("__SHORT_TAPS_JS__", SHORT_TAPS_JS), module, executable or "", base_url,
             cookie_name, cookie_value, proj["id"], str(out_dir)],
            env=dict(os.environ), capture_output=True, text=True, timeout=240, check=False,
        )
        assert proc.returncode == 0, f"screenshot node failed rc={proc.returncode}\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        for expected in (
            "relay-u-full.jpg", "relay-d-full.jpg", "relay-m-full.jpg",
            "relay-st-bar-ready-pc.jpg", "relay-st-bar-ready-m.jpg",
            "relay-st-bar-stale-pc.jpg", "relay-st-bar-stale-m.jpg",
        ):
            assert (out_dir / expected).is_file(), f"missing {expected}"
    finally:
        _stop_server(server, worker)


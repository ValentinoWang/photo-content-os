"""Tests for direct-video delivery without Concat refine evidence (S06c r2).

Uses synthetic ffmpeg media, installed MediaPilot wheel, real browser sessions,
and an offline fake Planning Desk. No paid calls, no real media, no network.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

from bridge import openclaw_video_execution as execution
from bridge.openclaw_product_contract import ProductContractError
from edit_backends.editors.kdenlive_render import probe_media
from media_ops.first_cut_gate import read_gate, write_gate
from media_ops.media_project_selection import RefineRun, delivered_context
from scripts.atomic_write import write_json_atomic
from studio.desk.runtime import _EXECUTION, run_operation
from studio.desk.sessions import DeskError, _Sessions
from studio.direct import deliver as direct_deliver
from studio.direct.handoff_contract import selection_root
from studio.roughcut import film_store, film_submit
from studio.routes import RequestContext
from studio.server import StudioApplication
from test_p1a_installed_concat_return import DEVICE, watch  # noqa: F401
from test_p1a_installed_watch import World, installed  # noqa: F401


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _jid(label: str) -> str:
    return "dv_" + hashlib.sha256(label.encode("utf-8")).hexdigest()[:24]


def _make_direct_mp4(
    path: Path,
    *,
    kind: str,
    duration: float = 1.2,
    size: str = "288x512",
    freq: int = 440,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if kind == "silent":
        audio_input = ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
    elif kind == "music":
        audio_input = ["-f", "lavfi", "-i", f"sine=frequency={freq}:duration={duration}"]
    else:
        audio_input = ["-f", "lavfi", "-i", f"sine=frequency={freq + 220}:duration={duration}"]
    color = {"narrated": "0x25516b", "music": "0x3a6b48", "silent": "0x5a4a78"}[kind]
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-v", "error", "-y",
            "-f", "lavfi", "-i", f"color=c={color}:s={size}:r=30:d={duration}",
            *audio_input,
            "-t", f"{duration:.3f}",
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k",
            "-movflags", "+faststart",
            str(path),
        ],
        check=True,
    )
    return path


def _stage_direct_world(world: World, *, kind: str = "narrated", duration: float = 1.2) -> tuple[dict, Path]:
    project_root = world.store.local_workspace_path(world.project["id"])
    source = project_root / "source.mp4"
    if source.exists():
        source.unlink()
    _make_direct_mp4(source, kind=kind, duration=duration)
    # Remove default edit_suggestions.json so Agent pauses on FirstCutPending until release.
    suggestions = project_root / "ai-analysis" / "edit_suggestions.json"
    if suggestions.exists():
        suggestions.unlink()
    config = {
        "agent_dir": str(world.agent_dir),
        "workspace": str(world.workspace),
        "state_dir": str(world.state_dir),
        "decision": world.decision(),
        "remote": str(world.remote_file),
        "source": str(source),
        "mode": "ok",
    }
    return config, source


def _make_app_with_browser(store) -> tuple[StudioApplication, dict[str, str], _Sessions]:
    sessions = _Sessions(store.state_dir, "http://127.0.0.1:18765")
    ticket = sessions.link.rsplit("#", 1)[1]
    cookie_header = sessions.exchange(ticket).split(";", 1)[0]
    browser_headers = {
        "Host": sessions.host,
        "Origin": sessions.origin,
        "Cookie": cookie_header,
    }
    app = StudioApplication(store)
    app.server = SimpleNamespace(desk_sessions=sessions)
    return app, browser_headers, sessions


def _make_ctx(app: StudioApplication, *, headers: dict[str, str] | None = None) -> RequestContext:
    return RequestContext(
        app=app,
        headers=headers or {},
        method="POST",
        path="/api/desk/run/film.submit",
        params={},
        query="",
    )


def _submit_via_browser(app: StudioApplication, browser_headers: dict[str, str], payload: dict):
    """Real browser session path through run_operation: no second server-side ask."""
    return run_operation(_make_ctx(app, headers=browser_headers), "film.submit", payload)


def _wait_deliver_settled(app: StudioApplication, project_id: str, *, timeout: float = 45.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = film_submit.deliver_state(app, project_id)
        if state["state"] != "sending" or state["message"] == "正在交回策划台":
            return state
        time.sleep(0.1)
    raise AssertionError(f"direct delivery did not settle within {timeout}s: {state}")


def _add_direct_film(
    app: StudioApplication,
    *,
    project_id: str,
    src_path: Path,
    job_id: str,
    duration: float = 1.2,
) -> dict:
    sha = _sha256_file(src_path)
    export_id = f"direct-{job_id}-{sha[:12]}"

    def fake_checker(video, **kwargs):
        return {
            "state": "ready",
            "checks": [
                {"id": "sound", "title": "声音", "status": "pass", "detail": "音画同步", "errorCodes": []},
                {"id": "picture", "title": "画面", "status": "pass", "detail": "正常", "errorCodes": []},
                {"id": "duration", "title": "时长", "status": "pass", "detail": "正常", "errorCodes": []},
                {"id": "cuts", "title": "剪点", "status": "unknown", "detail": "未核对", "errorCodes": []},
                {"id": "subtitles", "title": "字幕", "status": "unknown", "detail": "未核对", "errorCodes": []},
            ],
            "summary": {},
            "meta": {"durationSeconds": duration, "width": 288, "height": 512, "fps": 30.0},
            "errorCodes": [],
        }

    return film_store.receive_film(
        Path(app.store.state_dir),
        project_id=project_id,
        revision=1,
        source_kind="direct",
        export_id=export_id,
        local_ref=src_path,
        sha256=sha,
        check_runner=fake_checker,
    )


def _persist_direct_job(
    app: StudioApplication,
    project_id: str,
    job_id: str,
    *,
    kind: str,
    shots: list[dict],
    compose_shots: list[dict] | None = None,
) -> Path:
    job_dir = app.direct_video.generator.path(project_id, job_id)
    job_dir.mkdir(parents=True, exist_ok=True)
    normalized_shots = [
        {
            "versions": [],
            "currentVersion": 0,
            "boxes": [],
            "look": {"status": "none", "failureCode": None, "findings": []},
            "sample": False,
            "codeChars": 0,
            **shot,
        }
        for shot in shots
    ]
    write_json_atomic(
        job_dir / "job.json",
        {
            "jobId": job_id,
            "projectId": project_id,
            "kind": "promo" if kind == "music" else "talk",
            "output": {"status": "ready", "kind": kind},
            "shots": normalized_shots,
        },
        ensure_ascii=False,
    )
    if compose_shots is not None:
        write_json_atomic(
            job_dir / "manifests" / "compose.json",
            {"fps": 30, "shots": compose_shots},
            ensure_ascii=False,
        )
    return job_dir


def _patch_direct_generator(app: StudioApplication, jobs_by_id: dict[str, dict]):
    def fake_read(project_id: str, job_id: str):
        return jobs_by_id[job_id]

    def fake_latest(project_id: str):
        if not jobs_by_id:
            return None
        return next(reversed(jobs_by_id.values()))

    return (
        patch.object(app.direct_video.generator, "read", side_effect=fake_read),
        patch.object(app.direct_video.generator, "latest", side_effect=fake_latest),
    )


def _wait_job_id_and_run_dir(world: World) -> tuple[str, Path]:
    remote = world.remote()
    assert remote.get("job") is not None, f"expected staged job, got {remote}"
    job_id = remote["job"]["job_id"]
    run_dir = world.workspace / "runs" / hashlib.sha256(job_id.encode("utf-8")).hexdigest()[:32]
    return job_id, run_dir


def _probe_duration(path: Path) -> float:
    info = probe_media(path)
    video = next(s for s in info["streams"] if s["codec_type"] == "video")
    return float(video.get("duration") or info["format"]["duration"])


def _probe_short_edge(path: Path) -> int:
    info = probe_media(path)
    video = next(s for s in info["streams"] if s["codec_type"] == "video")
    return min(int(video["width"]), int(video["height"]))


def _parse_srt(text: str) -> list[tuple[float, float, str]]:
    def to_sec(stamp: str) -> float:
        hh, mm, rest = stamp.split(":")
        ss, ms = rest.split(",")
        return int(hh) * 3600 + int(mm) * 60 + int(ss) + int(ms) / 1000.0

    cues: list[tuple[float, float, str]] = []
    for block in text.strip().split("\n\n"):
        lines = block.splitlines()
        if len(lines) < 3:
            continue
        left, right = lines[1].split(" --> ")
        cues.append((to_sec(left.strip()), to_sec(right.strip()), "\n".join(lines[2:])))
    return cues


def _run_installed_direct(installed, config, world, *, cycles: int = 2, retries: int = 0) -> subprocess.CompletedProcess:
    driver = r"""
import base64, copy, hashlib, json, sys, threading
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
cfg = json.loads(sys.argv[1])
sys.path[:0] = [cfg['repo'], cfg['scripts'], cfg['tests']]
from mediapilot import cli, video_exchange as exchange
from mediapilot.agent import Agent, AgentState, AgentStateStore
from mediapilot.catalog import InstalledCatalog
from mediapilot.device_credentials import DeviceCredentialStore
from mediapilot.remote_client import RemoteClient
from media_ops.first_cut_gate import FirstCutPending
import bridge.openclaw_media_agent as wrapper
import bridge.openclaw_video_execution as execution
from test_p1a_installed_concat_return import DEVICE, Media as BaseMedia

class DirectMedia(BaseMedia):
    def video_project_selection_confirm(self, device_id, request_id, **body):
        from test_p1a_installed_watch import build_package
        spec = self.state.pop("next_handoff", None)
        if spec is None:
            return super().video_project_selection_confirm(device_id, request_id, **body)
        assert (device_id, request_id) == (DEVICE, self.state["request"]["request_id"])
        descriptor, data, meta, self.job = build_package(
            body["project_id"],
            body["project_revision"],
            job_id=spec["job_id"],
            generation=spec["generation"],
        )
        binding_id = spec["binding_id"]
        descriptor["binding_id"] = binding_id
        self.job["binding_id"] = binding_id
        from test_p1a_installed_watch import canonical
        data = canonical(descriptor)
        meta = {
            **meta,
            "sha256": "sha256:" + hashlib.sha256(data).hexdigest(),
            "sizeBytes": len(data),
        }
        self.job["video_handoff_artifact"] = meta
        for stale_key in ("artifacts", "blocked", "completed", "pinned", "wait", "resumes"):
            self.state.pop(stale_key, None)
        self.state.update(
            consumed=True,
            job=self.job,
            descriptor=descriptor,
            meta=meta,
            data=base64.b64encode(data).decode(),
        )
        self.save()
        return {
            "binding": {
                "bindingId": binding_id,
                "bindingGeneration": spec["generation"],
                "deviceId": DEVICE,
                "publicAccountId": self.job["public_account_id"],
                "photoProjectId": body["project_id"],
                "photoProjectRevision": body["project_revision"],
            },
            "selectionRevision": spec["selection_revision"],
        }

    def check(self, job, body):
        assert job == self.job["job_id"] and self.job["state"] == "running"
        if "lease_id" in body:
            assert body["lease_id"] == self.job["lease_id"]
        if "expected_revision" in body:
            assert body["expected_revision"] == self.job["revision"]

    def video_artifact_upload(self, job, **body):
        from mediapilot.remote_client import RemoteError
        self.check(job, body)
        raw = base64.b64decode(body["contentBase64"], validate=True)
        assert body["sha256"] == "sha256:" + hashlib.sha256(raw).hexdigest()
        assert body["sizeBytes"] == len(raw)
        meta = {key: body[key] for key in ("artifactId", "sha256", "mimeType", "sizeBytes")}
        meta["downloadPath"] = f"/media/api/jobs/{job}/video-artifacts/{meta['artifactId']}"
        entry = {"meta": meta, "content": body["contentBase64"]}
        assert self.state.setdefault("artifacts", {}).setdefault(body["kind"], entry) == entry
        lose_reply = self.state.pop("lose_preview", False)
        self.save()
        if lose_reply:
            raise RemoteError("request_failed", retryable=True)
        return {"artifact": meta}

    def job_result(self, job, **body):
        if body["result_status"] != "succeeded":
            self.state["blocked"] = body
            self.state.setdefault("blocked_results", []).append({"job_id": job, "body": body})
            return self.advance("blocked")
        if "completed" in self.state:
            assert self.state["completed"] == body
            return {"job": copy.deepcopy(self.job)}
        self.check(job, body)
        artifacts = self.state["artifacts"]
        candidate = json.loads(base64.b64decode(artifacts["candidate_json"]["content"]))
        result = body["video_result"]
        if "pinned" in self.state:
            assert candidate["candidateDigest"] == self.state["pinned"]
        assert result["candidateArtifact"] == artifacts["candidate_json"]["meta"]
        assert result["previewArtifact"]["artifact"] == artifacts["preview_mp4"]["meta"]
        assert result["subtitleArtifact"] == artifacts["subtitle_text"]["meta"]
        self.state["works"] = {job: [candidate]}
        self.state.setdefault("all_succeeded_jobs", []).append(job)
        self.state["completed"] = body
        return self.advance("succeeded")

state = AgentStateStore(Path(cfg['agent_dir']) / 'state.json')
if not state.path.exists():
    state.save(AgentState(remote_base_url='https://fixture.invalid', device_id=DEVICE,
                          catalog_digest=InstalledCatalog().manifest['catalog_digest'], workspace=cfg['workspace']))

class Keyring:
    def __init__(self): self.values = {}
    def set_password(self, s, u, p): self.values[(s, u)] = p
    def get_password(self, s, u): return self.values.get((s, u))
    def delete_password(self, s, u): self.values.pop((s, u), None)

creds = DeviceCredentialStore(backend=Keyring())
creds.put_device(DEVICE, 'fixture-secret')
media = DirectMedia(Path(cfg['remote']))
step_calls = []
real_invoke = execution.PhotoNodeRegistry._invoke

def spy_invoke(self, step, *args, **kwargs):
    step_calls.append(step.get('action'))
    return real_invoke(self, step, *args, **kwargs)

pending_hits = []
upload_errors = []
real_upload = exchange.upload_outputs

def spy_upload(*args, **kwargs):
    import traceback
    try:
        return real_upload(*args, **kwargs)
    except Exception as exc:
        upload_errors.append(traceback.format_exc()[-1000:])
        raise

def run_cycles(self, **kwargs):
    for _ in range(cfg['cycles']):
        try:
            self.run_once()
        except FirstCutPending as exc:
            pending_hits.append(exc.reason)

with ExitStack() as stack:
    stack.enter_context(patch.object(exchange, 'upload_outputs', spy_upload))
    stack.enter_context(patch.object(execution.PhotoNodeRegistry, '_invoke', spy_invoke))
    stack.enter_context(patch.object(cli, 'RemoteClient', side_effect=lambda url, **_: RemoteClient(url, transport=media, retries=cfg.get('retries', 0))))
    stack.enter_context(patch.object(cli, 'DeviceCredentialStore', return_value=creds))
    stack.enter_context(patch.object(Agent, 'run_forever', run_cycles))
    rc = wrapper.main(['watch', '--agent-dir', cfg['agent_dir'], '--workspace', cfg['workspace'],
                       '--state-dir', cfg['state_dir']], confirmation_provider=lambda _: cfg['decision'])
print('DIRECT_RESULT ' + json.dumps({'rc': rc, 'step_calls': step_calls, 'pending_hits': pending_hits, 'upload_errors': upload_errors}))
"""
    payload = {
        **config,
        "repo": str(ROOT),
        "scripts": str(ROOT / "scripts"),
        "tests": str(ROOT / "tests"),
        "cycles": cycles,
        "retries": retries,
    }
    env = dict(os.environ, LOCAL_MEDIA_ROOT=str(world.media), HOME=str(world.home), PYTHONDONTWRITEBYTECODE="1")
    env.pop("PYTHONPATH", None)
    return subprocess.run(
        [str(installed.python), "-c", driver, json.dumps(payload)],
        capture_output=True,
        text=True,
        timeout=90,
        env=env,
    )


def _parse_direct_result(proc: subprocess.CompletedProcess) -> dict:
    assert proc.returncode == 0, proc.stdout[-1500:] + "\n" + proc.stderr[-1500:]
    line = next(l for l in proc.stdout.splitlines() if l.startswith("DIRECT_RESULT "))
    return json.loads(line.split(" ", 1)[1])


@pytest.fixture
def world(tmp_path, monkeypatch):
    fixture = World(tmp_path)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(fixture.media))
    return fixture


# ---------------------------------------------------------------- Tests

@pytest.mark.parametrize("kind", ["narrated", "music", "silent"])
def test_direct_deliver_all_three_kinds_end_to_end(installed, world, tmp_path, kind):
    config, _ = _stage_direct_world(world, kind=kind, duration=1.2)
    done_wait = _parse_direct_result(_run_installed_direct(installed, config, world, cycles=2))
    assert done_wait["step_calls"] == []
    assert done_wait["pending_hits"]

    app, browser, _ = _make_app_with_browser(world.store)
    project_id = world.project["id"]
    job_id, run_dir = _wait_job_id_and_run_dir(world)
    dj_id = _jid(kind)

    shots = (
        [{"shotId": "01", "dialogue": "第一句旁白", "measuredSeconds": 0.5, "estimatedSeconds": 0.5},
         {"shotId": "02", "dialogue": "第二句旁白", "measuredSeconds": 0.7, "estimatedSeconds": 0.7}]
        if kind == "narrated"
        else [{"shotId": "01", "text": "画面标题", "measuredSeconds": 1.2, "estimatedSeconds": 1.2}]
        if kind == "music"
        else [{"shotId": "01", "dialogue": "", "measuredSeconds": 1.2, "estimatedSeconds": 1.2}]
    )
    _persist_direct_job(app, project_id, dj_id, kind=kind, shots=shots)
    film_src = _make_direct_mp4(tmp_path / f"direct-{kind}.mp4", kind=kind, duration=1.2, size="288x512")
    expected_duration = _probe_duration(film_src)
    v1 = _add_direct_film(app, project_id=project_id, src_path=film_src, job_id=dj_id, duration=expected_duration)

    before = film_submit.deliver_state(app, project_id)
    assert before["available"] is True and before["state"] == "ready", before
    assert direct_deliver.direct_deliver_state(app, project_id) == before

    with patch("studio.desk.device.device_status", return_value={"running": True}):
        st, body = _submit_via_browser(
            app, browser,
            {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": f"k-{kind}"},
        )
        assert st == 200, body
        assert body["data"]["deliver"]["state"] == "sending"
        assert body["data"]["deliver"]["message"] == "正在准备小样"
        settled = _wait_deliver_settled(app, project_id)
    assert settled["state"] == "sending", settled

    dd_path = run_dir / "direct-deliver.json"
    assert dd_path.is_file()
    assert not (run_dir / "studio-refine.json").exists()
    dd = json.loads(dd_path.read_text(encoding="utf-8"))
    assert dd["schema"] == 1
    assert dd["versionId"] == v1["versionId"]
    assert dd["path"] == f"direct-deliver/{v1['versionId']}.mp4"
    assert dd["sha256"] == v1["sha256"]
    assert dd["kind"] == kind
    assert dd["identity"]["job_id"] == job_id
    assert isinstance(dd.get("cues"), list)
    assert read_gate(selection_root(world.media), job_id)["state"] == "release"

    done = _parse_direct_result(_run_installed_direct(installed, config, world, cycles=2))
    assert done["step_calls"] == []
    remote = world.remote()
    diag = {
        "blocked": remote.get("blocked"),
        "artifacts": sorted((remote.get("artifacts") or {}).keys()),
        "upload_errors": done.get("upload_errors"),
        "candidate_log": (run_dir / "candidate.log").read_text(encoding="utf-8", errors="replace")[-1500:] if (run_dir / "candidate.log").exists() else None,
        "manifest_exists": (run_dir / "handoff_manifest.json").exists(),
        "manifest_status": json.loads((run_dir / "handoff_manifest.json").read_text()).get("status") if (run_dir / "handoff_manifest.json").exists() else None,
        "manifest_fail": json.loads((run_dir / "handoff_manifest.json").read_text()).get("failure_code") if (run_dir / "handoff_manifest.json").exists() else None,
    }
    assert remote["job"]["state"] == "succeeded", diag
    assert not (run_dir / "studio-refine.json").exists()

    [candidate] = remote["works"][job_id]
    assert candidate["preview"]["shortEdge"] == 480
    preview_out = tmp_path / f"received-{kind}.mp4"
    preview_out.write_bytes(base64.b64decode(remote["artifacts"]["preview_mp4"]["content"]))
    assert _probe_short_edge(preview_out) == 480
    assert abs(_probe_duration(preview_out) - expected_duration) <= 0.1

    subtitles = base64.b64decode(remote["artifacts"]["subtitle_text"]["content"]).decode("utf-8")
    if kind == "silent":
        assert "没有声音" in (candidate.get("description") or "")
        assert "（没有字幕）" in subtitles
    elif kind == "music":
        assert "画面标题" in subtitles
    else:
        assert "第一句旁白" in subtitles and "第二句旁白" in subtitles

    after = film_submit.deliver_state(app, project_id)
    assert after["state"] == "delivered" and after["available"] is False


def test_agent_without_approval_returns_428_and_sends_nothing(installed, world, tmp_path):
    config, _ = _stage_direct_world(world, kind="narrated", duration=1.0)
    _parse_direct_result(_run_installed_direct(installed, config, world, cycles=2))
    app, _, sessions = _make_app_with_browser(world.store)
    token = sessions.agent_token("fixture-agent")
    project_id = world.project["id"]
    job_id, run_dir = _wait_job_id_and_run_dir(world)

    dj_id = _jid("agent428")
    _persist_direct_job(app, project_id, dj_id, kind="narrated", shots=[{"shotId": "01", "dialogue": "测试", "measuredSeconds": 1.0, "estimatedSeconds": 1.0}])
    v1 = _add_direct_film(app, project_id=project_id, src_path=_make_direct_mp4(tmp_path / "a.mp4", kind="narrated", duration=1.0), job_id=dj_id)

    agent_headers = {"X-Desk-Agent": "fixture-agent", "Authorization": f"Bearer {token}", "Idempotency-Key": "agent-direct-1"}
    st, body = run_operation(_make_ctx(app, headers=agent_headers), "film.submit", {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "agent-direct-1"})
    assert st == 428, body
    assert not (run_dir / "direct-deliver.json").exists()
    assert read_gate(selection_root(world.media), job_id) is None

    done = _parse_direct_result(_run_installed_direct(installed, config, world, cycles=2))
    remote = world.remote()
    assert not remote.get("artifacts") and not remote.get("works")


def test_agent_waits_three_cycles_without_uploading_when_not_submitted(installed, world, tmp_path):
    config, _ = _stage_direct_world(world, kind="narrated", duration=1.0)
    app, _, _ = _make_app_with_browser(world.store)
    project_id = world.project["id"]
    _add_direct_film(app, project_id=project_id, src_path=_make_direct_mp4(tmp_path / "unsent.mp4", kind="narrated", duration=1.0), job_id=_jid("unsent"))

    res = _parse_direct_result(_run_installed_direct(installed, config, world, cycles=4))
    assert res["step_calls"] == []
    assert len(res["pending_hits"]) >= 3
    remote = world.remote()
    assert not remote.get("artifacts") and not remote.get("works")
    assert remote["job"]["state"] not in {"failed", "blocked", "succeeded"}


def test_recompose_after_submit_still_delivers_original_clicked_version(installed, world, tmp_path):
    config, _ = _stage_direct_world(world, kind="music", duration=1.0)
    _parse_direct_result(_run_installed_direct(installed, config, world, cycles=2))
    app, browser, _ = _make_app_with_browser(world.store)
    project_id = world.project["id"]
    dj_id = _jid("recompose")
    _persist_direct_job(app, project_id, dj_id, kind="music", shots=[{"shotId": "01", "text": "旧版", "measuredSeconds": 1.0, "estimatedSeconds": 1.0}])

    v1_src = _make_direct_mp4(tmp_path / "output.mp4", kind="music", duration=1.0, freq=440)
    v1 = _add_direct_film(app, project_id=project_id, src_path=v1_src, job_id=dj_id, duration=1.0)
    v1_duration = _probe_duration(v1_src)

    with patch("studio.desk.device.device_status", return_value={"running": True}):
        st, _ = _submit_via_browser(app, browser, {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "k-v1"})
        assert st == 200
        assert _wait_deliver_settled(app, project_id)["state"] == "sending"

    _make_direct_mp4(tmp_path / "output.mp4", kind="music", duration=2.2, freq=880)
    v2 = _add_direct_film(app, project_id=project_id, src_path=tmp_path / "output.mp4", job_id=dj_id, duration=2.2)
    st2, body2 = _submit_via_browser(app, browser, {"projectId": project_id, "versionId": v2["versionId"], "deliver": True, "key": "k-v2"})
    assert st2 == 409 and body2["error"]["code"] == "already_delivered", body2

    done = _parse_direct_result(_run_installed_direct(installed, config, world, cycles=2))
    assert done["step_calls"] == []
    remote = world.remote()
    [candidate] = remote["works"][remote["job"]["job_id"]]
    assert abs(candidate["durationSeconds"] - v1_duration) <= 0.1
    assert abs(candidate["durationSeconds"] - 2.2) > 0.5


def test_network_drop_mid_upload_reconnects_and_produces_one_result(installed, world, tmp_path):
    config, _ = _stage_direct_world(world, kind="narrated", duration=1.0)
    _parse_direct_result(_run_installed_direct(installed, config, world, cycles=2))
    app, browser, _ = _make_app_with_browser(world.store)
    project_id = world.project["id"]
    dj_id = _jid("netdrop")
    _persist_direct_job(app, project_id, dj_id, kind="narrated", shots=[{"shotId": "01", "dialogue": "断网重传", "measuredSeconds": 1.0, "estimatedSeconds": 1.0}])
    v1 = _add_direct_film(app, project_id=project_id, src_path=_make_direct_mp4(tmp_path / "drop.mp4", kind="narrated", duration=1.0), job_id=dj_id, duration=1.0)

    with patch("studio.desk.device.device_status", return_value={"running": True}):
        st, _ = _submit_via_browser(app, browser, {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "k-drop"})
        assert st == 200
        _wait_deliver_settled(app, project_id)

    # Offline heartbeat while agent is running -> strictly 'waiting' with available=False.
    write_json_atomic(world.agent_dir / "heartbeat.json", {"deviceId": DEVICE, "pid": os.getpid(), "running": True, "canReceive": False, "lastContact": None, "event": "offline"})
    write_json_atomic(Path(world.state_dir) / "device" / "binding.json", {"enabled": True, "agentDir": str(world.agent_dir), "workspace": str(world.workspace), "destination": "https://fixture.invalid", "deviceId": DEVICE})
    with patch("studio.desk.device.device_status", return_value={"running": True}):
        waiting = film_submit.deliver_state(app, project_id)
    assert waiting["state"] == "waiting" and waiting["available"] is False, waiting

    # Drop preview_mp4 upload response once; RemoteClient retries once and completes with exactly ONE result.
    remote = world.remote()
    remote["lose_preview"] = True
    world.remote_file.write_text(json.dumps(remote), encoding="utf-8")
    _parse_direct_result(_run_installed_direct(installed, config, world, cycles=2, retries=1))
    _parse_direct_result(_run_installed_direct(installed, config, world, cycles=1, retries=1))
    final = world.remote()
    assert final["job"]["state"] == "succeeded", final.get("blocked")
    assert len(final["works"][final["job"]["job_id"]]) == 1
    assert film_submit.deliver_state(app, project_id)["state"] == "delivered"


def test_kill_9_mid_copy_restart_and_resubmit_delivers_same_film(installed, world, tmp_path):
    config, _ = _stage_direct_world(world, kind="narrated", duration=1.0)
    _parse_direct_result(_run_installed_direct(installed, config, world, cycles=2))
    app, browser, _ = _make_app_with_browser(world.store)
    project_id = world.project["id"]
    job_id, run_dir = _wait_job_id_and_run_dir(world)
    dj_id = _jid("kill9copy")
    _persist_direct_job(app, project_id, dj_id, kind="narrated", shots=[{"shotId": "01", "dialogue": "中断", "measuredSeconds": 1.0, "estimatedSeconds": 1.0}])
    v1 = _add_direct_film(app, project_id=project_id, src_path=_make_direct_mp4(tmp_path / "k9.mp4", kind="narrated", duration=1.0), job_id=dj_id, duration=1.0)

    target = run_dir / "direct-deliver" / f"{v1['versionId']}.mp4"
    target.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen(
        [sys.executable, "-c", "import sys,time; f=open(sys.argv[1],'wb'); f.write(b'partial'); f.flush(); print('READY',flush=True); time.sleep(60)", str(target)],
        stdout=subprocess.PIPE, text=True,
    )
    assert proc.stdout.readline().strip() == "READY"
    os.kill(proc.pid, signal.SIGKILL)
    proc.wait(timeout=5)
    assert not (run_dir / "direct-deliver.json").exists()
    assert read_gate(selection_root(world.media), job_id) is None

    with patch("studio.desk.device.device_status", return_value={"running": True}):
        st, _ = _submit_via_browser(app, browser, {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "k-k9"})
        assert st == 200
        assert _wait_deliver_settled(app, project_id)["state"] == "sending"
    assert _sha256_file(target) == v1["sha256"]
    assert _parse_direct_result(_run_installed_direct(installed, config, world, cycles=2))["step_calls"] == []
    assert world.remote()["job"]["state"] == "succeeded"


def test_kill_9_between_manifest_and_release_gate_recovers_with_one_result(installed, world, tmp_path):
    config, _ = _stage_direct_world(world, kind="narrated", duration=1.0)
    _parse_direct_result(_run_installed_direct(installed, config, world, cycles=2))
    app, browser, _ = _make_app_with_browser(world.store)
    project_id = world.project["id"]
    job_id, run_dir = _wait_job_id_and_run_dir(world)
    dj_id = _jid("kill9gate")
    _persist_direct_job(app, project_id, dj_id, kind="narrated", shots=[{"shotId": "01", "dialogue": "补放行", "measuredSeconds": 1.0, "estimatedSeconds": 1.0}])
    v1 = _add_direct_film(app, project_id=project_id, src_path=_make_direct_mp4(tmp_path / "k9g.mp4", kind="narrated", duration=1.0), job_id=dj_id, duration=1.0)

    # First run completes normally so we get a valid manifest, then simulate kill -9 before write_gate.
    with patch("studio.desk.device.device_status", return_value={"running": True}):
        st, _ = _submit_via_browser(app, browser, {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "k-k9g"})
        assert st == 200
        _wait_deliver_settled(app, project_id)
    from media_ops.first_cut_gate import gate_path
    gp = gate_path(selection_root(world.media), job_id)
    gp.unlink()
    assert read_gate(selection_root(world.media), job_id) is None

    # State MUST report failed + available=True + '没交完，再点一次接着做'.
    mid = film_submit.deliver_state(app, project_id)
    assert mid["state"] == "failed" and mid["available"] is True and mid["message"] == "没交完，再点一次接着做", mid

    # Retry MUST only release the gate (no re-copy, no preview re-encode).
    with (
        patch("studio.desk.device.device_status", return_value={"running": True}),
        patch.object(direct_deliver, "clone_or_copy", side_effect=AssertionError("must not re-copy")),
        patch.object(direct_deliver, "_check_preview_size", side_effect=AssertionError("must not re-encode preview")),
    ):
        st2, _ = _submit_via_browser(app, browser, {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "k-k9g-retry"})
        assert st2 == 200
        assert _wait_deliver_settled(app, project_id)["state"] == "sending"
    assert read_gate(selection_root(world.media), job_id)["state"] == "release"

    _parse_direct_result(_run_installed_direct(installed, config, world, cycles=2))
    final = world.remote()
    assert final["job"]["state"] == "succeeded"
    assert len(final["works"][job_id]) == 1


def test_deliver_state_caches_copied_film_sha256_and_invalidates_on_change(installed, world, tmp_path):
    config, _ = _stage_direct_world(world, kind="narrated", duration=1.0)
    _parse_direct_result(_run_installed_direct(installed, config, world, cycles=2))
    app, browser, _ = _make_app_with_browser(world.store)
    project_id = world.project["id"]
    _, run_dir = _wait_job_id_and_run_dir(world)
    dj_id = _jid("cache")
    _persist_direct_job(app, project_id, dj_id, kind="narrated", shots=[{"shotId": "01", "dialogue": "缓存", "measuredSeconds": 1.0, "estimatedSeconds": 1.0}])
    v1 = _add_direct_film(app, project_id=project_id, src_path=_make_direct_mp4(tmp_path / "cache.mp4", kind="narrated", duration=1.0), job_id=dj_id, duration=1.0)

    with patch("studio.desk.device.device_status", return_value={"running": True}):
        _submit_via_browser(app, browser, {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "k-cache"})
        _wait_deliver_settled(app, project_id)

    from scripts import media as media_mod

    copied = run_dir / "direct-deliver" / f"{v1['versionId']}.mp4"
    with media_mod._SHA256_CACHE_LOCK:
        for key in list(media_mod._SHA256_CACHE):
            if key[0] == str(copied.resolve()):
                media_mod._SHA256_CACHE.pop(key, None)
    real_sha = media_mod.file_sha256
    calls = {"copied": 0}

    def spy_sha(path: Path, **kwargs) -> str:
        if path.resolve() == copied.resolve():
            calls["copied"] += 1
        return real_sha(path, **kwargs)

    with (
        patch("studio.desk.device.device_status", return_value={"running": True}),
        patch.object(media_mod, "file_sha256", side_effect=spy_sha),
    ):
        for _ in range(10):
            assert direct_deliver.direct_deliver_state(app, project_id)["state"] == "sending"
        assert calls["copied"] == 1
        copied.write_bytes(copied.read_bytes() + b"changed")
        changed = direct_deliver.direct_deliver_state(app, project_id)
        assert changed["state"] == "failed" and calls["copied"] == 2


def test_agent_stopped_and_unknown_status_report_waiting(installed, world, tmp_path):
    config, _ = _stage_direct_world(world, kind="narrated", duration=1.0)
    _parse_direct_result(_run_installed_direct(installed, config, world, cycles=2))
    app, browser, _ = _make_app_with_browser(world.store)
    project_id = world.project["id"]
    dj_id = _jid("devstatus")
    _persist_direct_job(app, project_id, dj_id, kind="narrated", shots=[{"shotId": "01", "dialogue": "状态", "measuredSeconds": 1.0, "estimatedSeconds": 1.0}])
    v1 = _add_direct_film(app, project_id=project_id, src_path=_make_direct_mp4(tmp_path / "ds.mp4", kind="narrated", duration=1.0), job_id=dj_id, duration=1.0)

    with patch("studio.desk.device.device_status", return_value={"running": True}):
        _submit_via_browser(app, browser, {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "k-ds"})
        _wait_deliver_settled(app, project_id)

    with patch("studio.desk.device.device_status", return_value={"running": False}):
        stopped = direct_deliver.direct_deliver_state(app, project_id)
    assert stopped["state"] == "waiting" and stopped["message"] == "后台接稿没在运行，打开以后会接着交"

    with patch("studio.desk.device.device_status", side_effect=DeskError(503, "device_offline", "offline")):
        unknown = direct_deliver.direct_deliver_state(app, project_id)
    assert unknown["state"] == "waiting" and unknown["message"] == "不知道后台接稿在不在运行，稍后再看"


def test_corrupted_copy_is_retryable_while_swapped_original_blocks(installed, world, tmp_path):
    config, _ = _stage_direct_world(world, kind="narrated", duration=1.0)
    _parse_direct_result(_run_installed_direct(installed, config, world, cycles=2))
    app, browser, _ = _make_app_with_browser(world.store)
    project_id = world.project["id"]
    _, run_dir = _wait_job_id_and_run_dir(world)
    dj_id = _jid("corrupt")
    _persist_direct_job(app, project_id, dj_id, kind="narrated", shots=[{"shotId": "01", "dialogue": "损坏", "measuredSeconds": 1.0, "estimatedSeconds": 1.0}])
    v1 = _add_direct_film(app, project_id=project_id, src_path=_make_direct_mp4(tmp_path / "corrupt.mp4", kind="narrated", duration=1.0), job_id=dj_id, duration=1.0)
    stored_path = Path(film_store.show_film(Path(app.store.state_dir), project_id=project_id, version_id=v1["versionId"], include_stored_path=True)["storedPath"])
    orig_bytes = stored_path.read_bytes()

    with patch("studio.desk.device.device_status", return_value={"running": True}):
        _submit_via_browser(app, browser, {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "k-c1"})
        _wait_deliver_settled(app, project_id)

    # Case A: Corrupted copy while original is intact -> retryable.
    copied = run_dir / "direct-deliver" / f"{v1['versionId']}.mp4"
    copied.write_bytes(orig_bytes + b"corrupt-copy")
    s_copy = film_submit.deliver_state(app, project_id)
    assert s_copy["state"] == "failed" and s_copy["available"] is True and s_copy["message"] == "准备好的那份坏了，再点一次重新准备", s_copy

    with patch("studio.desk.device.device_status", return_value={"running": True}):
        st_retry, _ = _submit_via_browser(app, browser, {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "k-c1-retry"})
        assert st_retry == 200
        assert _wait_deliver_settled(app, project_id)["state"] == "sending"
    assert _sha256_file(copied) == v1["sha256"]

    # Case B: Original itself swapped -> blocked, cannot retry, Agent refuses without re-rendering.
    stored_path.write_bytes(orig_bytes + b"swapped-orig")
    copied.write_bytes(orig_bytes + b"corrupt-again")
    s_orig = film_submit.deliver_state(app, project_id)
    assert s_orig["state"] == "failed" and s_orig["available"] is False and s_orig["reread"] is False and s_orig["rehandoff"] is False and s_orig["message"] == "成片换过了", s_orig
    st_bad, body_bad = _submit_via_browser(app, browser, {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "k-c2"})
    assert st_bad == 409 and "成片换过了" in body_bad["error"]["message"]

    done = _parse_direct_result(_run_installed_direct(installed, config, world, cycles=2))
    assert done["step_calls"] == []
    assert not world.remote().get("works")


def test_unknown_failure_code_is_not_shown_to_user(installed, world, tmp_path):
    config, _ = _stage_direct_world(world, kind="narrated", duration=1.0)
    _parse_direct_result(_run_installed_direct(installed, config, world, cycles=2))
    app, browser, _ = _make_app_with_browser(world.store)
    project_id = world.project["id"]
    _, run_dir = _wait_job_id_and_run_dir(world)
    dj_id = _jid("unknowncode")
    _persist_direct_job(app, project_id, dj_id, kind="narrated", shots=[{"shotId": "01", "dialogue": "代码", "measuredSeconds": 1.0, "estimatedSeconds": 1.0}])
    v1 = _add_direct_film(app, project_id=project_id, src_path=_make_direct_mp4(tmp_path / "uc.mp4", kind="narrated", duration=1.0), job_id=dj_id, duration=1.0)

    with patch("studio.desk.device.device_status", return_value={"running": True}):
        _submit_via_browser(app, browser, {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "k-uc"})
        _wait_deliver_settled(app, project_id)

    write_json_atomic(run_dir / "video-result-1.json", {"result_status": "failed", "failure_code": "photo_weird_internal_code"})
    st = film_submit.deliver_state(app, project_id)
    assert st["state"] == "failed" and st["available"] is False and st["reread"] is False and st["rehandoff"] is True
    assert st["message"] == "没交成：交回没有成功。到策划台把这件任务重新交过来，这里就能再交"
    assert "photo_" not in st["message"]

    # A failure belonging to a different video_identity does not poison the current revision.
    write_json_atomic(
        run_dir / "video-result-1.json",
        {
            "result_status": "blocked",
            "failure_code": "photo_execution_failed",
            "video_result": {"identity": {"jobId": "older_job"}},
        },
    )
    with patch("studio.desk.device.device_status", return_value={"running": True}):
        ignored = film_submit.deliver_state(app, project_id)
    assert ignored["state"] == "sending", ignored


def test_blocked_result_is_not_retryable_until_planner_rehandoffs(installed, world, tmp_path):
    config, _ = _stage_direct_world(world, kind="narrated", duration=1.0)
    _parse_direct_result(_run_installed_direct(installed, config, world, cycles=2))
    app, browser, _ = _make_app_with_browser(world.store)
    project_id = world.project["id"]
    job1_id, run_dir1 = _wait_job_id_and_run_dir(world)
    dj_id = _jid("blockedretry")
    _persist_direct_job(
        app,
        project_id,
        dj_id,
        kind="narrated",
        shots=[{"shotId": "01", "dialogue": "第一次失败", "measuredSeconds": 1.0, "estimatedSeconds": 1.0}],
    )
    v1 = _add_direct_film(
        app,
        project_id=project_id,
        src_path=_make_direct_mp4(tmp_path / "blocked.mp4", kind="narrated", duration=1.0),
        job_id=dj_id,
        duration=1.0,
    )

    with patch("studio.desk.device.device_status", return_value={"running": True}):
        st1, _ = _submit_via_browser(app, browser, {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "k-b1"})
        assert st1 == 200
        assert _wait_deliver_settled(app, project_id)["state"] == "sending"

    # Corrupt the prepared copy right before the installed wheel runs -> real blocked video-result-1.json.
    copied = run_dir1 / "direct-deliver" / f"{v1['versionId']}.mp4"
    copied.write_bytes(copied.read_bytes() + b"corrupt-before-agent")
    _parse_direct_result(_run_installed_direct(installed, config, world, cycles=2))

    remote_after_fail = world.remote()
    assert remote_after_fail["job"]["state"] == "blocked"
    assert len(remote_after_fail.get("blocked_results", [])) == 1
    assert not remote_after_fail.get("works")
    assert any(p.name.startswith("video-result-") for p in run_dir1.iterdir())

    failed = film_submit.deliver_state(app, project_id)
    assert failed["state"] == "failed", failed
    assert failed["available"] is False, failed
    assert failed["reread"] is False, failed
    assert failed["rehandoff"] is True, failed
    assert failed["message"] == "没交成：成片没交上去。到策划台把这件任务重新交过来，这里就能再交", failed

    # Even if a stale caller posts film.submit again and the agent runs more cycles, no second result is produced.
    with patch("studio.desk.device.device_status", return_value={"running": True}):
        _submit_via_browser(app, browser, {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "k-b1-retry"})
        after_retry = _wait_deliver_settled(app, project_id)
    _parse_direct_result(_run_installed_direct(installed, config, world, cycles=3))
    remote_after_retry = world.remote()
    assert remote_after_retry["job"]["state"] == "blocked"
    assert len(remote_after_retry.get("blocked_results", [])) == 1
    assert not remote_after_retry.get("works")
    assert after_retry["state"] == "failed" and after_retry["available"] is False
    assert after_retry["message"] == failed["message"]

    # Planner re-hands over a new job (bumped project revision + new binding/request) -> Studio becomes ready again.
    job2_id = "job_p1a_fixture_2"
    world.store.update_project(project_id, {"title": "重新交接"}, expected_revision=world.project["revision"])
    remote_rehandoff = world.remote()
    remote_rehandoff["consumed"] = False
    remote_rehandoff["request"] = {
        **remote_rehandoff["request"],
        "request_id": "request_fixture_2",
        "revision": 2,
    }
    remote_rehandoff["next_handoff"] = {
        "job_id": job2_id,
        "binding_id": "binding_fixture_2",
        "generation": 4,
        "selection_revision": 3,
    }
    world.remote_file.write_text(json.dumps(remote_rehandoff), encoding="utf-8")

    _parse_direct_result(_run_installed_direct(installed, config, world, cycles=2))
    assert world.remote()["job"]["job_id"] == job2_id
    ready = film_submit.deliver_state(app, project_id)
    assert ready["state"] == "ready" and ready["available"] is True, ready

    with patch("studio.desk.device.device_status", return_value={"running": True}):
        st2, _ = _submit_via_browser(app, browser, {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "k-b2"})
        assert st2 == 200
        assert _wait_deliver_settled(app, project_id)["state"] == "sending"
    _parse_direct_result(_run_installed_direct(installed, config, world, cycles=2))

    final = world.remote()
    assert final["job"]["job_id"] == job2_id
    assert final["job"]["state"] == "succeeded", final.get("blocked")
    assert final.get("all_succeeded_jobs") == [job2_id]
    assert len(final["works"][job2_id]) == 1
    assert job1_id != job2_id
    delivered = film_submit.deliver_state(app, project_id)
    assert delivered["state"] == "delivered" and delivered["available"] is False


def test_release_gate_error_keeps_final_and_resumes_with_one_result(installed, world, tmp_path):
    config, _ = _stage_direct_world(world, kind="narrated", duration=1.0)
    _parse_direct_result(_run_installed_direct(installed, config, world, cycles=2))
    app, browser, _ = _make_app_with_browser(world.store)
    project_id = world.project["id"]
    job_id, _ = _wait_job_id_and_run_dir(world)
    dj_id = _jid("gateerr")
    _persist_direct_job(
        app,
        project_id,
        dj_id,
        kind="narrated",
        shots=[{"shotId": "01", "dialogue": "放行出错", "measuredSeconds": 1.0, "estimatedSeconds": 1.0}],
    )
    v1 = _add_direct_film(
        app,
        project_id=project_id,
        src_path=_make_direct_mp4(tmp_path / "gateerr.mp4", kind="narrated", duration=1.0),
        job_id=dj_id,
        duration=1.0,
    )

    with (
        patch("studio.desk.device.device_status", return_value={"running": True}),
        patch.object(direct_deliver, "_ensure_release_gate", side_effect=OSError("disk full")),
    ):
        st1, _ = _submit_via_browser(app, browser, {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "k-ge1"})
        assert st1 == 200
        mid = _wait_deliver_settled(app, project_id)

    # Final version is already recorded before the release gate throws.
    assert film_store.list_films(Path(app.store.state_dir), project_id=project_id)["finalVersionId"] == v1["versionId"]
    assert read_gate(selection_root(world.media), job_id) is None
    assert mid["state"] == "failed" and mid["available"] is True and mid["message"] == "没交完，再点一次接着做", mid

    # Retry also runs set_final before _ensure_release_gate and produces exactly one result.
    order: list[str] = []
    real_set_final = direct_deliver.set_final
    real_release = direct_deliver._ensure_release_gate

    def spy_set_final(*args, **kwargs):
        order.append("set_final")
        return real_set_final(*args, **kwargs)

    def spy_release(*args, **kwargs):
        order.append("release")
        return real_release(*args, **kwargs)

    with (
        patch("studio.desk.device.device_status", return_value={"running": True}),
        patch.object(direct_deliver, "set_final", side_effect=spy_set_final),
        patch.object(direct_deliver, "_ensure_release_gate", side_effect=spy_release),
    ):
        st2, _ = _submit_via_browser(app, browser, {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "k-ge2"})
        assert st2 == 200
        assert _wait_deliver_settled(app, project_id)["state"] == "sending"
    assert order == ["set_final", "release"]
    assert read_gate(selection_root(world.media), job_id)["state"] == "release"

    _parse_direct_result(_run_installed_direct(installed, config, world, cycles=2))
    final = world.remote()
    assert final["job"]["state"] == "succeeded", final.get("blocked")
    assert len(final["works"][job_id]) == 1


def test_subtitle_slashes_become_fullwidth_and_accepted_by_planner(installed, world, tmp_path):
    from fractions import Fraction
    from video_tools import direct_candidate

    config, _ = _stage_direct_world(world, kind="narrated", duration=1.0)
    _parse_direct_result(_run_installed_direct(installed, config, world, cycles=2))
    app, browser, _ = _make_app_with_browser(world.store)
    project_id = world.project["id"]
    _, run_dir = _wait_job_id_and_run_dir(world)
    dj_id = _jid("slashcues")
    _persist_direct_job(
        app,
        project_id,
        dj_id,
        kind="narrated",
        shots=[
            {
                "shotId": "01",
                "dialogue": "24/7 全天候 1/2 折 \\ 测试 /tmp/fake/dir",
                "measuredSeconds": 1.0,
                "estimatedSeconds": 1.0,
            }
        ],
    )
    v1 = _add_direct_film(
        app,
        project_id=project_id,
        src_path=_make_direct_mp4(tmp_path / "slash.mp4", kind="narrated", duration=1.0),
        job_id=dj_id,
        duration=1.0,
    )

    with patch("studio.desk.device.device_status", return_value={"running": True}):
        _submit_via_browser(app, browser, {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "k-slash"})
        _wait_deliver_settled(app, project_id)

    expected_text = "24／7 全天候 1／2 折 ＼ 测试 ／tmp／fake／dir"
    dd = json.loads((run_dir / "direct-deliver.json").read_text(encoding="utf-8"))
    assert dd["cues"][0]["text"] == expected_text

    _parse_direct_result(_run_installed_direct(installed, config, world, cycles=2))
    remote = world.remote()
    assert remote["job"]["state"] == "succeeded", remote.get("blocked")
    srt = base64.b64decode(remote["artifacts"]["subtitle_text"]["content"]).decode("utf-8")
    parsed = _parse_srt(srt)
    assert len(parsed) == 1
    assert parsed[0][2] == expected_text
    assert "/" not in parsed[0][2] and "\\" not in parsed[0][2]

    srt_cues = direct_candidate._build_srt_cues(
        [{"start": 0.0, "end": 1.0, "text": "24/7 和 a\\b 和 x\x00y"}],
        fps=Fraction(30, 1),
        frames=30,
        duration=1.0,
    )
    assert srt_cues[0][2] == "24／7 和 a＼b 和 x y"


def test_real_cues_from_updated_storyboard_and_song_match_video_boundaries(installed, world, tmp_path):
    config, _ = _stage_direct_world(world, kind="music", duration=1.5)
    _parse_direct_result(_run_installed_direct(installed, config, world, cycles=2))
    app, browser, _ = _make_app_with_browser(world.store)
    project_id = world.project["id"]
    job_id, run_dir = _wait_job_id_and_run_dir(world)
    dj_id = _jid("realcues")

    # Updated storyboard + song switch: exact composed frame boundaries are 18f (0.6s) and 27f (0.9s).
    shots = [
        {"shotId": "01", "text": "改后的开场", "measuredSeconds": 0.4, "estimatedSeconds": 0.4},
        {"shotId": "02", "text": "换歌后的收尾", "measuredSeconds": 0.8, "estimatedSeconds": 0.8},
    ]
    compose_shots = [
        {"id": "01", "start_frame": 0, "frames": 18},
        {"id": "02", "start_frame": 18, "frames": 27},
    ]
    _persist_direct_job(app, project_id, dj_id, kind="music", shots=shots, compose_shots=compose_shots)
    v1 = _add_direct_film(app, project_id=project_id, src_path=_make_direct_mp4(tmp_path / "promo.mp4", kind="music", duration=1.5), job_id=dj_id, duration=1.5)

    with patch("studio.desk.device.device_status", return_value={"running": True}):
        _submit_via_browser(app, browser, {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "k-cues"})
        _wait_deliver_settled(app, project_id)

    dd = json.loads((run_dir / "direct-deliver.json").read_text(encoding="utf-8"))
    assert dd["cues"] == [
        {"start": 0.0, "end": 0.6, "text": "改后的开场"},
        {"start": 0.6, "end": 1.5, "text": "换歌后的收尾"},
    ]

    done = _parse_direct_result(_run_installed_direct(installed, config, world, cycles=2))
    remote = world.remote()
    diag = {
        "blocked": remote.get("blocked"),
        "artifacts": sorted((remote.get("artifacts") or {}).keys()),
        "upload_errors": done.get("upload_errors"),
        "candidate_log": (run_dir / "candidate.log").read_text(encoding="utf-8", errors="replace")[-1500:] if (run_dir / "candidate.log").exists() else None,
        "manifest_exists": (run_dir / "handoff_manifest.json").exists(),
        "manifest_status": json.loads((run_dir / "handoff_manifest.json").read_text()).get("status") if (run_dir / "handoff_manifest.json").exists() else None,
        "manifest_fail": json.loads((run_dir / "handoff_manifest.json").read_text()).get("failure_code") if (run_dir / "handoff_manifest.json").exists() else None,
    }
    assert remote["job"]["state"] == "succeeded", diag
    srt = base64.b64decode(remote["artifacts"]["subtitle_text"]["content"]).decode("utf-8")
    parsed = _parse_srt(srt)
    assert len(parsed) == 2
    assert parsed[0][2] == "改后的开场" and abs(parsed[0][0] - 0.0) <= 1 / 30 and abs(parsed[0][1] - 0.6) <= 1 / 30
    assert parsed[1][2] == "换歌后的收尾" and abs(parsed[1][0] - 0.6) <= 1 / 30 and abs(parsed[1][1] - 1.5) <= 1 / 30


def test_web_click_returns_sending_fast_and_records_preview_too_large_async(installed, world, tmp_path):
    config, _ = _stage_direct_world(world, kind="narrated", duration=1.0)
    _parse_direct_result(_run_installed_direct(installed, config, world, cycles=2))
    app, browser, _ = _make_app_with_browser(world.store)
    project_id = world.project["id"]
    job_id, run_dir = _wait_job_id_and_run_dir(world)
    dj_id = _jid("asyncbig")
    _persist_direct_job(app, project_id, dj_id, kind="narrated", shots=[{"shotId": "01", "dialogue": "超大", "measuredSeconds": 1.0, "estimatedSeconds": 1.0}])
    v1 = _add_direct_film(app, project_id=project_id, src_path=_make_direct_mp4(tmp_path / "big.mp4", kind="narrated", duration=1.0), job_id=dj_id, duration=1.0)

    entered = threading.Event()
    release = threading.Event()
    calls = {"count": 0}

    def gated_preview(video_path, output_path, *, exact_480=False):
        calls["count"] += 1
        entered.set()
        assert release.wait(timeout=15)
        raise ProductContractError("video_preview_size_rejected")

    with patch("video_tools.video_candidate.preview_video", side_effect=gated_preview):
        t0 = time.monotonic()
        st1, body1 = _submit_via_browser(app, browser, {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "k-big"})
        assert st1 == 200 and time.monotonic() - t0 < 1.0
        assert body1["data"]["deliver"]["state"] == "sending" and body1["data"]["deliver"]["message"] == "正在准备小样"

        assert entered.wait(timeout=10)
        st2, body2 = _submit_via_browser(app, browser, {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "k-big"})
        assert st2 == 200 and body2["data"]["deliver"]["state"] == "sending"

        release.set()
        failed = _wait_deliver_settled(app, project_id)
    assert calls["count"] == 1
    assert failed["state"] == "failed" and failed["available"] is False and failed["reread"] is False and failed["rehandoff"] is False and "20 MB" in failed["message"]
    assert not (run_dir / "direct-deliver.json").exists()
    assert read_gate(selection_root(world.media), job_id) is None

    # CLI/agent inline execution returns 413 synchronously.
    tok = _EXECUTION.set({"jobId": "cli-job"})
    try:
        with patch("video_tools.video_candidate.preview_video", side_effect=ProductContractError("video_preview_size_rejected")):
            st_cli, body_cli = _submit_via_browser(app, browser, {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "k-big-cli"})
    finally:
        _EXECUTION.reset(tok)
    assert st_cli == 413 and body_cli["error"]["code"] == "preview_too_large"

    # Switching to a different version (v2) is NOT locked out by v1's preview_too_large receipt.
    v2 = _add_direct_film(app, project_id=project_id, src_path=_make_direct_mp4(tmp_path / "small.mp4", kind="narrated", duration=1.0, freq=660), job_id=dj_id, duration=1.0)
    with patch("studio.desk.device.device_status", return_value={"running": True}):
        st_fin, body_fin = _submit_via_browser(app, browser, {"projectId": project_id, "versionId": v2["versionId"], "deliver": False})
        assert st_fin == 200
        assert body_fin["data"]["deliver"]["state"] == "ready"
        assert body_fin["data"]["deliver"]["available"] is True
        assert body_fin["data"]["deliver"]["reread"] is False
        assert body_fin["data"]["deliver"]["rehandoff"] is False
        st_v2, _ = _submit_via_browser(app, browser, {"projectId": project_id, "versionId": v2["versionId"], "deliver": True, "key": "k-small-v2"})
        assert st_v2 == 200
        assert _wait_deliver_settled(app, project_id)["state"] == "sending"
    _parse_direct_result(_run_installed_direct(installed, config, world, cycles=2))
    final = world.remote()
    assert final["job"]["state"] == "succeeded", final.get("blocked")
    assert len(final["works"][job_id]) == 1


def test_project_without_handoff_has_available_false(world, tmp_path):
    app, _, _ = _make_app_with_browser(world.store)
    project_id = world.project["id"]
    _add_direct_film(app, project_id=project_id, src_path=_make_direct_mp4(tmp_path / "local.mp4", kind="silent", duration=1.0), job_id=_jid("local"))

    d1 = direct_deliver.direct_deliver_state(app, project_id)
    d2 = film_submit.deliver_state(app, project_id)
    assert d1["available"] is False and d1["state"] == "none"
    assert d2["available"] is False and d2["state"] == "none"


def test_single_shot_retry_ignores_direct_deliver_json(tmp_path):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "direct-deliver.json").write_text('{"schema": 1}', encoding="utf-8")
    registry = execution.PhotoNodeRegistry(SimpleNamespace(), tmp_path / "binding.json")
    assert registry._load_direct_deliver(run_dir, {"handoff_digest": "x"}, {"retryShotId": "01", "identity": {}}) is None
    assert registry._load_direct_deliver(run_dir, {"handoff_digest": "x"}, {"renderShotIds": ["01"], "identity": {}}) is None


def test_opened_concat_project_rejects_submit_direct(installed, world, tmp_path):
    config, source = _stage_direct_world(world, kind="narrated", duration=1.0)
    _parse_direct_result(_run_installed_direct(installed, config, world, cycles=2))
    app, _, _ = _make_app_with_browser(world.store)
    project_id = world.project["id"]
    ctx = delivered_context(world.store, project_id, world.remote()["job"]["video_identity"])
    refine = RefineRun(ctx)
    proj = refine.directory / "editor" / "concat-project"
    proj.mkdir(parents=True, exist_ok=True)
    (proj / "concat.json").write_text("{}", encoding="utf-8")
    refine.record_opened(proj, {"editor_backend": "concat", "opened": True}, "sha256:" + _sha256_file(source))

    v1 = _add_direct_film(app, project_id=project_id, src_path=_make_direct_mp4(tmp_path / "co.mp4", kind="narrated", duration=1.0), job_id=_jid("co"))
    stored = film_store.show_film(Path(app.store.state_dir), project_id=project_id, version_id=v1["versionId"], include_stored_path=True)
    with pytest.raises(film_store.FilmStoreError) as exc_info:
        direct_deliver.submit_direct(app, ctx, stored, "k-co")
    assert exc_info.value.status == 409
    assert not (refine.directory / "direct-deliver.json").exists()


def test_idempotent_retry_and_stale_generation(installed, world, tmp_path):
    config, _ = _stage_direct_world(world, kind="narrated", duration=1.0)
    _parse_direct_result(_run_installed_direct(installed, config, world, cycles=2))
    app, browser, _ = _make_app_with_browser(world.store)
    project_id = world.project["id"]
    _, run_dir = _wait_job_id_and_run_dir(world)
    dj_id = _jid("idem")
    _persist_direct_job(app, project_id, dj_id, kind="narrated", shots=[{"shotId": "01", "dialogue": "幂等", "measuredSeconds": 1.0, "estimatedSeconds": 1.0}])
    v1 = _add_direct_film(app, project_id=project_id, src_path=_make_direct_mp4(tmp_path / "idem.mp4", kind="narrated", duration=1.0), job_id=dj_id, duration=1.0)

    with patch("studio.desk.device.device_status", return_value={"running": True}):
        st1, _ = _submit_via_browser(app, browser, {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "k-1"})
        _wait_deliver_settled(app, project_id)
        first_json = (run_dir / "direct-deliver.json").read_text(encoding="utf-8")
        st2, _ = _submit_via_browser(app, browser, {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "k-1"})
        _wait_deliver_settled(app, project_id)
        second_json = (run_dir / "direct-deliver.json").read_text(encoding="utf-8")
    assert st1 == 200 and st2 == 200 and first_json == second_json

    # Transient stale context reports reread=True, rehandoff=False, and recovers cleanly on re-read.
    from studio._project_paths import ProjectStoreError
    with patch.object(
        app.video_workflow,
        "context",
        side_effect=ProjectStoreError("revision_conflict", "conflict"),
    ):
        stale_state = direct_deliver.direct_deliver_state(app, project_id)
    assert stale_state["state"] == "failed"
    assert stale_state["available"] is False
    assert stale_state["reread"] is True
    assert stale_state["rehandoff"] is False
    assert "作品交接已变化" in stale_state["message"]
    with patch("studio.desk.device.device_status", return_value={"running": True}):
        recovered = direct_deliver.direct_deliver_state(app, project_id)
    assert recovered["state"] == "sending" and recovered["reread"] is False, recovered

    world.store.update_project(project_id, {"title": "已换代"}, expected_revision=world.project["revision"])
    st_stale, body_stale = _submit_via_browser(app, browser, {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "k-stale"})
    assert st_stale in {409, 422}
    assert body_stale["error"]["code"] in {"video_identity_stale", "deliver_unavailable"}

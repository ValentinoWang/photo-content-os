"""Tests for film.submit, deliver_state, set_final, and film.list additions (E10a)."""
from __future__ import annotations

import base64
import copy
import hashlib
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from studio.desk.runtime import run_operation
from studio.desk.sessions import _Sessions
from studio.roughcut import constants as rc
from studio.roughcut import film_store, film_submit
from studio.routes import RequestContext, edit as edit_routes
from studio.server import StudioApplication
from test_p1a_installed_concat_return import (
    DEVICE,
    WAITING,
    Media as BaseMedia,
    concat_double,
    job_identity,
    stage_fixture,
    watch,
)
from test_p1a_installed_watch import World, installed  # noqa: F401


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _make_mp4(path: Path, *, duration: float = 1.0, freq: int = 660, size: str = "288x512") -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-i", f"color=c=0x25516b:s={size}:r=30:d={duration}",
            "-f", "lavfi", "-i", f"sine=frequency={freq}:duration={duration}",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
            str(path),
        ],
        check=True,
    )
    return path.read_bytes()


def _add_film(
    base_dir: Path,
    *,
    project_id: str,
    src_path: Path,
    export_id: str,
    source_kind: str = "manual",
    state: str = "ready",
    checks: list[dict] | None = None,
) -> dict:
    sha = _sha256_bytes(src_path.read_bytes())

    def fake_checker(video, **kwargs):
        return {
            "state": state,
            "checks": checks if checks is not None else [
                {"id": "sound", "title": "声音", "status": "pass", "detail": "音画同步", "errorCodes": []},
                {"id": "picture", "title": "画面", "status": "pass", "detail": "正常", "errorCodes": []},
                {"id": "duration", "title": "时长", "status": "pass", "detail": "正常", "errorCodes": []},
                {"id": "cuts", "title": "剪点", "status": "unknown", "detail": "未核对", "errorCodes": []},
                {"id": "subtitles", "title": "字幕", "status": "unknown", "detail": "未核对", "errorCodes": []},
            ],
            "summary": {},
            "meta": {"durationSeconds": 1.0, "width": 288, "height": 512, "fps": 30.0},
            "errorCodes": [],
        }

    return film_store.receive_film(
        base_dir,
        project_id=project_id,
        revision=1,
        source_kind=source_kind,
        export_id=export_id,
        local_ref=src_path,
        sha256=sha,
        check_runner=fake_checker,
    )


def _make_app(store, *, sessions=None):
    app = StudioApplication(store)
    app.server = SimpleNamespace(desk_sessions=sessions)
    return app


def _make_ctx(app, *, headers=None, params=None, path="/api/desk/run/film.submit"):
    return RequestContext(
        app=app,
        headers=headers or {},
        method="POST",
        path=path,
        params=params or {},
        query="",
    )


class FilmMedia(BaseMedia):
    """Allow manual_export candidate results whose subtitleArtifact is None."""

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
            variant=spec.get("variant", "variant_fixture"),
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
        for stale_key in ("artifacts", "blocked", "completed", "pinned", "wait", "resumes",
                          "jobs", "root_job_id", "round_state", "rounds"):
            self.state.pop(stale_key, None)
        self.state.update(
            consumed=True,
            job=self.job,
            root_job_id=self.job["job_id"],
            jobs={self.job["job_id"]: copy.deepcopy(self.job)},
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

    def job_result(self, job, **body):
        bucket = self._round_bucket(job)
        if body["result_status"] != "succeeded":
            return super().job_result(job, **body)
        if "completed" in bucket:
            assert bucket["completed"] == body
            return {"job": copy.deepcopy(self._job_obj(job))}
        self.check(job, body)
        artifacts = bucket["artifacts"]
        candidate = json.loads(base64.b64decode(artifacts["candidate_json"]["content"]))
        result = body["video_result"]
        assert candidate["candidateDigest"] == bucket["pinned"]
        assert result["candidateArtifact"] == artifacts["candidate_json"]["meta"]
        assert result["previewArtifact"]["artifact"] == artifacts["preview_mp4"]["meta"]
        if result.get("subtitleArtifact") is None:
            assert "subtitle_text" not in artifacts
        else:
            assert result["subtitleArtifact"] == artifacts["subtitle_text"]["meta"]
        self.state.setdefault("works", {})[job] = [candidate]
        bucket["completed"] = body
        return self.advance("succeeded", job_id=job)


def _watch_manual(installed, config, world, *, cycles: int | None = None):
    """Run the installed watch driver with FilmMedia supporting manual_export."""
    script = f"""
import sys, json, io, subprocess, threading
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, {str(Path(__file__).resolve().parent)!r})
import test_film_submit as tfs
from test_p1a_installed_concat_return import DEVICE, concat_double
from mediapilot import cli
from mediapilot.agent import Agent, AgentState, AgentStateStore
from mediapilot.catalog import InstalledCatalog
from mediapilot.device_credentials import DeviceCredentialStore
from mediapilot.remote_client import RemoteClient
import bridge.openclaw_media_agent as wrapper
import bridge.openclaw_video_execution as execution

config = json.loads(sys.argv[1])
state = AgentStateStore(Path(config["agent_dir"]) / "state.json")
if not state.path.exists():
    state.save(AgentState(remote_base_url="https://fixture.invalid", device_id=DEVICE,
                          catalog_digest=InstalledCatalog().manifest["catalog_digest"], workspace=config["workspace"]))

class Keyring:
    def __init__(self):
        self.values = {{}}
    def set_password(self, service, user, password):
        self.values[service, user] = password
    def get_password(self, service, user):
        return self.values.get((service, user))

credentials = DeviceCredentialStore(backend=Keyring())
credentials.put_device(DEVICE, "fixture-secret")
media = tfs.FilmMedia(Path(config["remote"]))
recorded = {{}}
actual_run = subprocess.run
real_forever = Agent.run_forever

class Cycles(threading.Event):
    remaining = {cycles!r} if {cycles!r} is not None else (1 if state.load().active_job or media.job is not None else 2)
    def wait(self, timeout=None):
        self.remaining -= 1
        if self.remaining == 0:
            self.set()
        return self.is_set()

def local_render(args, **kwargs):
    if args[:2] != [str(execution.PHOTO_PYTHON), "-c"] or args[2] != execution._LOCAL_DRIVER:
        return actual_run(args, **kwargs)
    with patch("sys.stdin", io.StringIO(kwargs["input"])):
        exec(compile(execution._LOCAL_DRIVER, "<photo-local-driver>", "exec"), {{}})
    return subprocess.CompletedProcess(args, 0, "", "")

with ExitStack() as stack:
    for substitute in concat_double(Path(config["source"]), recorded, config["mode"]):
        stack.enter_context(substitute)
    stack.enter_context(patch.object(execution, "subprocess", type("Render", (), {{"run": staticmethod(local_render)}})()))
    stack.enter_context(patch.object(cli, "RemoteClient",
                                     side_effect=lambda url, **_: RemoteClient(url, transport=media, retries=0)))
    stack.enter_context(patch.object(cli, "DeviceCredentialStore", return_value=credentials))
    stack.enter_context(patch.object(Agent, "run_forever", lambda self, **_: real_forever(self, stop_event=Cycles())))
    wrapper.main(["watch", "--agent-dir", config["agent_dir"], "--workspace", config["workspace"],
                  "--state-dir", config["state_dir"]], confirmation_provider=lambda _: config["decision"])
print("CONCAT_COUNTS " + json.dumps({{"build": sum(tool == "project_create" for tool, _ in recorded.get("calls", [])),
                                    "open": len(recorded.get("opens", []))}}))
"""
    env = dict(os.environ, LOCAL_MEDIA_ROOT=str(world.media), HOME=str(world.home), PYTHONDONTWRITEBYTECODE="1")
    env.pop("PYTHONPATH", None)
    done = subprocess.run([str(installed.python), "-c", script, json.dumps(config)],
                          capture_output=True, text=True, timeout=45, env=env)
    assert done.returncode == 0, done.stdout + done.stderr
    return json.loads(next(line.split(" ", 1)[1] for line in done.stdout.splitlines() if line.startswith("CONCAT_COUNTS ")))


@pytest.fixture
def world(tmp_path, monkeypatch):
    fixture = World(tmp_path)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(fixture.media))
    return fixture


def _prepare_waiting_task(installed, world):
    config = stage_fixture(world, "ok")
    assert watch(installed, config, world) == {"build": 1, "open": 1}
    remote = world.remote()
    assert remote["job"]["state"] == WAITING, remote.get("blocked")
    identity = job_identity(remote["job"])
    return config, identity


def _dispatch_submit(app, value, *, headers=None):
    return app.registry.dispatch(_make_ctx(app, headers=headers), "film.submit", value)


def _film_list(app, project_id):
    status, body = app.registry.dispatch(
        _make_ctx(app, path="/api/desk/run/film.list"),
        "film.list",
        {"projectId": project_id},
    )
    assert status == 200, body
    return body["data"]


def _wait_deliver_done(app, project_id, *, timeout: float = 45.0):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = _film_list(app, project_id)["deliver"]
        if last["state"] != "sending":
            return last
        time.sleep(0.05)
    raise AssertionError(f"deliver stayed in sending: {last}")


def _set_desk_execution():
    from studio.desk import runtime as desk_runtime
    return desk_runtime._EXECUTION.set({"jobId": "desk-test-job"})


def _reset_desk_execution(token):
    from studio.desk import runtime as desk_runtime
    desk_runtime._EXECUTION.reset(token)


def test_local_project_can_finalize_without_network_and_warn_allowed(world, tmp_path):
    app = _make_app(world.store)
    project_id = world.project["id"]
    src = tmp_path / "local.mp4"
    _make_mp4(src)
    # Sound check has 'warn' ("没听") — must NOT block finalization.
    v1 = _add_film(
        world.store.state_dir,
        project_id=project_id,
        src_path=src,
        export_id="exp-local-1",
        checks=[
            {"id": "sound", "title": "声音", "status": "warn", "detail": "有一处没听清", "errorCodes": []},
            {"id": "picture", "title": "画面", "status": "pass", "detail": "正常", "errorCodes": []},
            {"id": "duration", "title": "时长", "status": "pass", "detail": "正常", "errorCodes": []},
            {"id": "cuts", "title": "剪点", "status": "unknown", "detail": "未核对", "errorCodes": []},
            {"id": "subtitles", "title": "字幕", "status": "unknown", "detail": "未核对", "errorCodes": []},
        ],
    )
    # Failed version must be blocked with 409 version_failed naming the failed item.
    v_bad = _add_film(
        world.store.state_dir,
        project_id=project_id,
        src_path=tmp_path / "bad.mp4" if (tmp_path / "bad.mp4").exists() else (lambda p: (_make_mp4(p, freq=440), p)[1])(tmp_path / "bad.mp4"),
        export_id="exp-local-bad",
        state="check_failed",
        checks=[
            {"id": "sound", "title": "声音", "status": "fail", "detail": "音画差太大", "errorCodes": ["av_duration_mismatch"]},
            {"id": "picture", "title": "画面", "status": "pass", "detail": "正常", "errorCodes": []},
        ],
    )

    with patch("urllib.request.urlopen", side_effect=AssertionError("no outbound network allowed")):
        status_bad, body_bad = _dispatch_submit(app, {"projectId": project_id, "versionId": v_bad["versionId"], "deliver": False})
        assert status_bad == 409
        assert body_bad["error"]["code"] == "version_failed"
        assert "声音" in body_bad["error"]["message"]

        status, body = _dispatch_submit(app, {"projectId": project_id, "versionId": v1["versionId"], "deliver": False})
        assert status == 200
        assert body["data"]["finalVersionId"] == v1["versionId"]
        assert body["data"]["deliver"]["available"] is False
        assert body["data"]["deliver"]["state"] == "none"

        # film.submit with deliver=True on local-only project returns 422 deliver_unavailable.
        s_del, b_del = _dispatch_submit(app, {"projectId": project_id, "versionId": v1["versionId"], "deliver": True})
        assert s_del == 422
        assert b_del["error"]["code"] == "deliver_unavailable"

        # film.list includes mediaSrc, posterSrc (both present when video exists), finalVersionId, deliver; _SLOTS trimmed.
        list_data = _film_list(app, project_id)
        assert list_data["finalVersionId"] == v1["versionId"]
        assert list_data["deliver"]["available"] is False
        v_map = {row["versionId"]: row for row in list_data["versions"]}
        assert v_map[v1["versionId"]]["mediaSrc"] == f"/api/review/pieces/{project_id}/media/film/{v1['versionId']}"
        # Poster is generated lazily by the media route, so posterSrc is emitted as soon as the video exists.
        assert v_map[v1["versionId"]]["posterSrc"] == f"/api/review/pieces/{project_id}/media/filmposter/{v1['versionId']}"

        # When the video file is missing on disk, both mediaSrc and posterSrc become None.
        stored = film_store.show_film(world.store.state_dir, project_id=project_id, version_id=v1["versionId"], include_stored_path=True)
        video_path = Path(stored["storedPath"])
        backup = video_path.read_bytes()
        video_path.unlink()
        list_data_missing = _film_list(app, project_id)
        v_map_missing = {row["versionId"]: row for row in list_data_missing["versions"]}
        assert v_map_missing[v1["versionId"]]["mediaSrc"] is None
        assert v_map_missing[v1["versionId"]]["posterSrc"] is None
        video_path.write_bytes(backup)

    # Dead slots removed from _SLOTS.
    slot_modules = {m for _, _, m in edit_routes._SLOTS}
    assert not (slot_modules & {"shots-asks", "cut-music", "edit-editor"})

    # deliver_state unreadable does NOT break film.list.
    with patch("studio.roughcut.film_submit.deliver_state", side_effect=RuntimeError("boom")):
        st_list3, list_body3 = app.registry.dispatch(
            _make_ctx(app, path="/api/desk/run/film.list"),
            "film.list",
            {"projectId": project_id},
        )
        assert st_list3 == 200
        assert list_body3["data"]["deliver"]["state"] == "failed"
        assert "没读到" in list_body3["data"]["deliver"]["message"]


def test_corrupt_handoff_and_journal_report_unreadable(world, installed):
    app = _make_app(world.store)
    project_id = world.project["id"]
    # BE-11: corrupt handoff record is NOT reported as "no task".
    with patch.object(film_submit, "read_delivered_handoff", return_value=None), \
         patch.object(film_submit, "has_delivered_record", return_value=True):
        state = film_submit.deliver_state(app, project_id)
        assert state["available"] is False
        assert state["reread"] is True
        assert state["rehandoff"] is False
        assert state["state"] == "failed"
        assert "没读到" in state["message"]

    # Corrupt video-refine.json is reported as unreadable ("没读到").
    _prepare_waiting_task(installed, world)
    journal_path = next(world.workspace.glob(f"runs/*/{rc.FILM_REFINE_JOURNAL_FILENAME}"))
    good_raw = journal_path.read_text(encoding="utf-8")
    journal_path.write_text("{not json", encoding="utf-8")
    bad_state = film_submit.deliver_state(app, project_id)
    assert bad_state["available"] is False
    assert bad_state["reread"] is True
    assert bad_state["rehandoff"] is False
    assert bad_state["state"] == "failed"
    assert "没读到" in bad_state["message"]

    # Restore valid journal and verify state transitions.
    entry = json.loads(good_raw)
    journal_path.write_text(json.dumps(entry), encoding="utf-8")
    assert film_submit.deliver_state(app, project_id)["state"] == "ready"
    assert film_submit.deliver_state(app, project_id)["available"] is True

    # resume present -> sending
    entry["resume"] = {"expected_revision": 1}
    journal_path.write_text(json.dumps(entry), encoding="utf-8")
    assert film_submit.deliver_state(app, project_id)["state"] == "sending"

    # result succeeded -> delivered
    entry["result"] = {"result_status": "succeeded"}
    journal_path.write_text(json.dumps(entry), encoding="utf-8")
    assert film_submit.deliver_state(app, project_id)["state"] == "delivered"


def test_refine_preview_too_large_blocks_same_version_but_allows_other_version(installed, world, tmp_path):
    from bridge.openclaw_product_contract import ProductContractError

    config, _ = _prepare_waiting_task(installed, world)
    app = _make_app(world.store)
    project_id = world.project["id"]
    job_id = world.remote()["job"]["job_id"]
    v1_file = tmp_path / "refine-big.mp4"
    v1_file.write_bytes(Path(config["source"]).read_bytes())
    v2_file = tmp_path / "refine-small.mp4"
    _make_mp4(v2_file, freq=880)
    v1 = _add_film(world.store.state_dir, project_id=project_id, src_path=v1_file, export_id="exp-rbig")
    v2 = _add_film(world.store.state_dir, project_id=project_id, src_path=v2_file, export_id="exp-rsmall")

    with patch("studio.returned_candidate.project_returned", side_effect=ProductContractError("video_preview_size_rejected")):
        st1, _ = _dispatch_submit(app, {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "k-rbig"})
        assert st1 == 200
        failed = _wait_deliver_done(app, project_id)
    assert failed["state"] == "failed"
    assert failed["available"] is False
    assert failed["reread"] is False
    assert failed["rehandoff"] is False
    assert failed["versionId"] == v1["versionId"]
    assert "20 MB" in failed["message"]

    # Switching to v2 and finalizing unlocks delivery for v2.
    st_fin, body_fin = _dispatch_submit(app, {"projectId": project_id, "versionId": v2["versionId"], "deliver": False})
    assert st_fin == 200
    assert body_fin["data"]["deliver"]["state"] == "ready"
    assert body_fin["data"]["deliver"]["available"] is True
    assert body_fin["data"]["deliver"]["reread"] is False
    assert body_fin["data"]["deliver"]["rehandoff"] is False

    st2, _ = _dispatch_submit(app, {"projectId": project_id, "versionId": v2["versionId"], "deliver": True, "key": "k-rsmall"})
    assert st2 == 200
    assert _wait_deliver_done(app, project_id)["state"] == "waiting"

    _watch_manual(installed, config, world, cycles=2)
    final = world.remote()
    assert final["job"]["state"] == "succeeded", final.get("blocked")
    assert len(final["works"][job_id]) == 1
    assert film_submit.deliver_state(app, project_id)["state"] == "delivered"

    # status failed -> failed, not retryable, guides user to re-handoff from planner
    entry["status"] = "failed"
    journal_path.write_text(json.dumps(entry), encoding="utf-8")
    failed_state = film_submit.deliver_state(app, project_id)
    assert failed_state["state"] == "failed"
    assert failed_state["available"] is False
    assert failed_state["reread"] is False
    assert failed_state["rehandoff"] is True
    assert failed_state["message"] == "没交成：交回没有成功。到策划台把这件任务重新交过来，这里就能再交"

    # Transient stale handoff context reports reread=True, rehandoff=False, and recovers on re-read.
    del entry["status"]
    journal_path.write_text(json.dumps(entry), encoding="utf-8")
    from studio._project_paths import ProjectStoreError
    with patch.object(
        app.video_workflow,
        "context",
        side_effect=ProjectStoreError("revision_conflict", "conflict"),
    ):
        stale = film_submit.deliver_state(app, project_id)
    assert stale["state"] == "failed"
    assert stale["available"] is False
    assert stale["reread"] is True
    assert stale["rehandoff"] is False
    assert "作品交接已变化" in stale["message"]
    recovered = film_submit.deliver_state(app, project_id)
    assert recovered["state"] == "delivered" and recovered["reread"] is False and recovered["rehandoff"] is False, recovered


def test_task_deliver_exact_480_resume_idempotent_and_reject_second_version(installed, world, tmp_path):
    from media_ops.media_project_selection import StudioSelectionPort

    config, identity = _prepare_waiting_task(installed, world)
    app = _make_app(world.store)
    project_id = world.project["id"]
    src_bytes = Path(config["source"]).read_bytes()
    v1_file = tmp_path / "v1.mp4"
    v1_file.write_bytes(src_bytes)
    v2_file = tmp_path / "v2.mp4"
    _make_mp4(v2_file, freq=880)

    v1 = _add_film(world.store.state_dir, project_id=project_id, src_path=v1_file, export_id="exp-v1")
    v2 = _add_film(world.store.state_dir, project_id=project_id, src_path=v2_file, export_id="exp-v2")

    assert film_submit.deliver_state(app, project_id)["available"] is True

    # Submit v1 with deliver=True -> returns immediately with state='sending', then finishes to 'waiting'.
    t0 = time.monotonic()
    st, body = _dispatch_submit(app, {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "k-v1"})
    elapsed = time.monotonic() - t0
    assert st == 200, body
    assert elapsed < 1.0, f"expected immediate async response, took {elapsed:.2f}s"
    assert body["data"]["finalVersionId"] == v1["versionId"]
    assert body["data"]["deliver"]["state"] == "sending"

    done_state = _wait_deliver_done(app, project_id)
    assert done_state["state"] == "waiting", done_state
    assert done_state["versionId"] == v1["versionId"]

    port = StudioSelectionPort(world.store, device_id=DEVICE, workspace=world.workspace)
    receipt = port.read_refined_candidate(identity)
    assert receipt is not None
    preview_file = world.workspace / receipt["preview_ref"]
    initial_preview = preview_file.read_bytes()

    # Second version on same task -> 409 already_delivered, v1 receipt unchanged.
    st2, body2 = _dispatch_submit(app, {"projectId": project_id, "versionId": v2["versionId"], "deliver": True, "key": "k-v2"})
    assert st2 == 409
    assert body2["error"]["code"] == "already_delivered"
    assert "第 1 版" in body2["error"]["message"]
    assert port.read_refined_candidate(identity) == receipt

    # Simulate network loss mid-upload (lose preview reply), then reconnect and finish only remaining.
    remote = world.remote()
    remote["lose_preview"] = True
    world.remote_file.write_text(json.dumps(remote), encoding="utf-8")
    assert _watch_manual(installed, config, world) == {"build": 0, "open": 0}
    mid = world.remote()
    assert mid["job"]["state"] == "running"
    assert mid["artifacts"].keys() == {"preview_mp4"}
    assert not mid.get("works")
    mid["job"].update(state=WAITING, revision=mid["job"]["revision"] + 1, lease_id=None, lease_expires_at=None)
    world.remote_file.write_text(json.dumps(mid), encoding="utf-8")
    assert _watch_manual(installed, config, world) == {"build": 0, "open": 0}
    final = world.remote()
    assert final["job"]["state"] == "succeeded"
    [candidate] = final["works"][identity["job_id"]]
    assert candidate["preview"]["shortEdge"] == 480
    assert base64.b64decode(final["artifacts"]["preview_mp4"]["content"]) == initial_preview
    assert final["artifacts"]["preview_mp4"]["meta"]["sha256"] == "sha256:" + _sha256_bytes(initial_preview)
    assert film_submit.deliver_state(app, project_id)["state"] == "delivered"


def test_refine_preview_too_large_blocks_same_version_but_allows_other_version(installed, world, tmp_path):
    from bridge.openclaw_product_contract import ProductContractError

    config, _ = _prepare_waiting_task(installed, world)
    app = _make_app(world.store)
    project_id = world.project["id"]
    job_id = world.remote()["job"]["job_id"]
    v1_file = tmp_path / "refine-big.mp4"
    v1_file.write_bytes(Path(config["source"]).read_bytes())
    v2_file = tmp_path / "refine-small.mp4"
    _make_mp4(v2_file, freq=880)
    v1 = _add_film(world.store.state_dir, project_id=project_id, src_path=v1_file, export_id="exp-rbig")
    v2 = _add_film(world.store.state_dir, project_id=project_id, src_path=v2_file, export_id="exp-rsmall")

    with patch("studio.returned_candidate.project_returned", side_effect=ProductContractError("video_preview_size_rejected")):
        st1, _ = _dispatch_submit(app, {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "k-rbig"})
        assert st1 == 200
        failed = _wait_deliver_done(app, project_id)
    assert failed["state"] == "failed"
    assert failed["available"] is False
    assert failed["reread"] is False
    assert failed["rehandoff"] is False
    assert failed["versionId"] == v1["versionId"]
    assert "20 MB" in failed["message"]

    # Switching to v2 and finalizing unlocks delivery for v2.
    st_fin, body_fin = _dispatch_submit(app, {"projectId": project_id, "versionId": v2["versionId"], "deliver": False})
    assert st_fin == 200
    assert body_fin["data"]["deliver"]["state"] == "ready"
    assert body_fin["data"]["deliver"]["available"] is True
    assert body_fin["data"]["deliver"]["reread"] is False
    assert body_fin["data"]["deliver"]["rehandoff"] is False

    st2, _ = _dispatch_submit(app, {"projectId": project_id, "versionId": v2["versionId"], "deliver": True, "key": "k-rsmall"})
    assert st2 == 200
    assert _wait_deliver_done(app, project_id)["state"] == "waiting"

    _watch_manual(installed, config, world, cycles=2)
    final = world.remote()
    assert final["job"]["state"] == "succeeded", final.get("blocked")
    assert len(final["works"][job_id]) == 1
    assert film_submit.deliver_state(app, project_id)["state"] == "delivered"

    # Re-clicking the same v1 triggers no new requests and keeps v1 delivered.
    def _non_heartbeat_requests(state):
        return {
            key: req
            for key, req in state.get("requests", {}).items()
            if not req[0].endswith("/heartbeat")
        }

    req_all_count = len(final.get("requests", {}))
    req_job_keys = set(_non_heartbeat_requests(final))
    resume_count = len(final.get("resumes", {}))
    st_again, body_again = _dispatch_submit(app, {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "k-v1"})
    assert st_again == 200
    assert body_again["data"]["finalVersionId"] == v1["versionId"]
    assert len(world.remote().get("requests", {})) == req_all_count
    # Subsequent watch cycle only sends device heartbeat; zero new upload/resume/result requests.
    assert _watch_manual(installed, config, world) == {"build": 0, "open": 0}
    after = world.remote()
    assert set(_non_heartbeat_requests(after)) == req_job_keys
    assert len(after.get("resumes", {})) == resume_count


def test_crash_between_pin_candidate_and_pin_version_resumes_single_copy(installed, world, tmp_path):
    from media_ops.media_project_selection import RefineRun

    config, identity = _prepare_waiting_task(installed, world)
    app = _make_app(world.store)
    project_id = world.project["id"]
    v1_file = tmp_path / "v1.mp4"
    v1_file.write_bytes(Path(config["source"]).read_bytes())
    v1 = _add_film(world.store.state_dir, project_id=project_id, src_path=v1_file, export_id="exp-crash")

    real_pin_version = RefineRun.pin_version
    calls = {"count": 0}

    def kill_once(self, version_id, check_current):
        calls["count"] += 1
        if calls["count"] == 1:
            raise RuntimeError("simulated crash before pin_version")
        return real_pin_version(self, version_id, check_current)

    # Running inside desk background execution (agent/CLI approved job) executes inline without nesting a thread.
    tok = _set_desk_execution()
    try:
        with patch.object(RefineRun, "pin_version", kill_once):
            with pytest.raises(RuntimeError, match="simulated crash"):
                _dispatch_submit(app, {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "k-crash"})

        # After crash before pin_version, receipt records failure so UI never stays stuck on sending.
        assert film_submit.deliver_state(app, project_id)["state"] == "failed"

        # Retry with the same key completes cleanly with only one version entry.
        st, body = _dispatch_submit(app, {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "k-crash"})
        assert st == 200, body
        assert body["data"]["finalVersionId"] == v1["versionId"]
    finally:
        _reset_desk_execution(tok)
    ctx = app.video_workflow.context(project_id, identity=identity["video_identity"], delivered_only=True)
    opened = RefineRun(ctx).read()
    assert list(opened.get("versions", {}).keys()) == [v1["versionId"]]
    assert opened["authorizedVersion"] == v1["versionId"]


def test_rejects_stale_task_tampered_bytes_cross_project_and_oversize_preview(installed, world, tmp_path):
    from bridge.openclaw_product_contract import ProductContractError

    config, _ = _prepare_waiting_task(installed, world)
    app = _make_app(world.store)
    project_id = world.project["id"]
    v1_file = tmp_path / "v1.mp4"
    v1_file.write_bytes(Path(config["source"]).read_bytes())
    v1 = _add_film(world.store.state_dir, project_id=project_id, src_path=v1_file, export_id="exp-v1")

    # Cross-project version rejected with 404.
    st_cross, body_cross = _dispatch_submit(app, {"projectId": world.twin["id"], "versionId": v1["versionId"], "deliver": True})
    assert st_cross == 404
    assert body_cross["error"]["code"] == "film_not_found"

    # Oversize preview (>20 MB) rejected with 413 preview_too_large when running inline (agent/CLI).
    tok = _set_desk_execution()
    try:
        with patch("studio.returned_candidate.project_returned", side_effect=ProductContractError("video_preview_size_rejected")):
            st_big, body_big = _dispatch_submit(app, {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "k-big"})
            assert st_big == 413
            assert body_big["error"]["code"] == "preview_too_large"
    finally:
        _reset_desk_execution(tok)

    # Oversize preview from web click returns 200 sending immediately, then records failed with reason in film.list.
    with patch("studio.returned_candidate.project_returned", side_effect=ProductContractError("video_preview_size_rejected")):
        st_async, body_async = _dispatch_submit(app, {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "k-big-web"})
        assert st_async == 200
        assert body_async["data"]["deliver"]["state"] == "sending"
        failed_deliver = _wait_deliver_done(app, project_id)
        assert failed_deliver["state"] == "failed"
        assert "20 MB" in failed_deliver["message"]
        assert failed_deliver["available"] is False
        assert failed_deliver["reread"] is False
        assert failed_deliver["rehandoff"] is False

    # Tampered bytes on disk rejected with 409 video_identity_stale.
    stored = film_store.show_film(world.store.state_dir, project_id=project_id, version_id=v1["versionId"], include_stored_path=True)
    video_path = Path(stored["storedPath"])
    original_bytes = video_path.read_bytes()
    video_path.write_bytes(original_bytes + b"tampered")
    st_tamper, body_tamper = _dispatch_submit(app, {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "k-tamper"})
    assert st_tamper == 409
    assert body_tamper["error"]["code"] == "video_identity_stale"
    video_path.write_bytes(original_bytes)

    # Task generation change (project revision bump) rejected.
    world.store.update_project(project_id, {"title": "已换代"}, expected_revision=world.project["revision"])
    st_stale, body_stale = _dispatch_submit(app, {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "k-stale"})
    assert st_stale in {409, 422}
    assert body_stale["error"]["code"] in {"video_identity_stale", "deliver_unavailable"}


def test_agent_without_approval_returns_428_and_pins_nothing(installed, world, tmp_path):
    from media_ops.media_project_selection import StudioSelectionPort

    config, identity = _prepare_waiting_task(installed, world)
    sessions = _Sessions(world.state_dir, "http://127.0.0.1:0")
    token = sessions.agent_token("fixture-agent")
    app = _make_app(world.store, sessions=sessions)
    project_id = world.project["id"]
    v1_file = tmp_path / "v1.mp4"
    v1_file.write_bytes(Path(config["source"]).read_bytes())
    v1 = _add_film(world.store.state_dir, project_id=project_id, src_path=v1_file, export_id="exp-428")

    spec = app.registry.specification("film.submit")
    assert spec["cost"] is False
    assert spec["authorization"] == "agent"

    # Simulated agent call goes through run_operation -> must return 428 approval_required.
    agent_ctx = _make_ctx(
        app,
        headers={
            "X-Desk-Agent": "fixture-agent",
            "Authorization": f"Bearer {token}",
            "Idempotency-Key": "agent-submit-1",
        },
        path="/api/desk/run/film.submit",
    )
    status, body = run_operation(
        agent_ctx,
        "film.submit",
        {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "agent-submit-1"},
    )
    assert status == 428, body
    assert body["error"]["code"] == "approval_required"

    # Nothing pinned and finalVersionId still None.
    port = StudioSelectionPort(world.store, device_id=DEVICE, workspace=world.workspace)
    assert port.read_refined_candidate(identity) is None
    assert film_store.list_films(world.store.state_dir, project_id=project_id)["finalVersionId"] is None


def test_async_deliver_returns_fast_dedupes_double_click_and_recovers_after_kill(installed, world, tmp_path):
    from studio import returned_candidate

    config, _ = _prepare_waiting_task(installed, world)
    app = _make_app(world.store)
    project_id = world.project["id"]
    v1_file = tmp_path / "v1.mp4"
    v1_file.write_bytes(Path(config["source"]).read_bytes())
    v1 = _add_film(world.store.state_dir, project_id=project_id, src_path=v1_file, export_id="exp-async")

    # Simulate a previous worker killed mid-projection (lock released, step still 'projecting').
    journal_path = next(world.workspace.glob(f"runs/*/{rc.FILM_REFINE_JOURNAL_FILENAME}"))
    run_dir = journal_path.parent
    digest = hashlib.sha256(v1["versionId"].encode("utf-8")).hexdigest()
    submit_dir = run_dir / rc.FILM_SUBMIT_DIRNAME / digest
    submit_dir.mkdir(parents=True, exist_ok=True)
    (submit_dir / rc.FILM_SUBMIT_LOCK_FILENAME).touch()
    (submit_dir / rc.FILM_SUBMIT_RECEIPT_FILENAME).write_text(
        json.dumps({"versionId": v1["versionId"], "exportSha256": v1["sha256"], "step": "projecting"}),
        encoding="utf-8",
    )
    interrupted = _film_list(app, project_id)["deliver"]
    assert interrupted["state"] == "failed", interrupted
    assert "没做完" in interrupted["message"]
    assert interrupted["available"] is True

    # Cross-process flock held on submit.lock is detected as live 'sending' and blocks a second worker.
    lock_file = submit_dir / rc.FILM_SUBMIT_LOCK_FILENAME
    holder = subprocess.Popen(
        [
            sys.executable, "-c",
            "import fcntl, sys, time; f = open(sys.argv[1], 'a+b'); "
            "fcntl.flock(f.fileno(), fcntl.LOCK_EX); print('LOCKED', flush=True); "
            "sys.stdin.readline()",
            str(lock_file),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout.readline().strip() == "LOCKED"
        live_state = _film_list(app, project_id)["deliver"]
        assert live_state["state"] == "sending", live_state
        assert live_state["message"] == "正在压小样"
        st_dup, body_dup = _dispatch_submit(
            app,
            {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "k-dup-proc"},
        )
        assert st_dup == 200
        assert body_dup["data"]["deliver"]["state"] == "sending"
    finally:
        holder.stdin.write("\n")
        holder.stdin.flush()
        holder.wait(timeout=5)

    # Gate project_returned to verify immediate return, 'sending' in film.list, double-click dedupe, single encode.
    entered = threading.Event()
    release = threading.Event()
    calls = {"count": 0}
    real_project = returned_candidate.project_returned

    def gated_project(*args, **kwargs):
        calls["count"] += 1
        entered.set()
        assert release.wait(timeout=15), "gate was not released"
        return real_project(*args, **kwargs)

    with patch.object(returned_candidate, "project_returned", gated_project):
        t0 = time.monotonic()
        st1, body1 = _dispatch_submit(
            app,
            {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "k-async-1"},
        )
        elapsed1 = time.monotonic() - t0
        assert st1 == 200, body1
        assert elapsed1 < 1.0, f"expected return < 1s, got {elapsed1:.2f}s"
        assert body1["data"]["deliver"]["state"] == "sending"

        assert entered.wait(timeout=10), "background worker never reached project_returned"
        mid = _film_list(app, project_id)["deliver"]
        assert mid["state"] == "sending", mid
        assert mid["message"] == "正在压小样"

        # Second click while still running returns immediately without starting a second worker or receipt.
        t1 = time.monotonic()
        st2, body2 = _dispatch_submit(
            app,
            {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "k-async-1"},
        )
        elapsed2 = time.monotonic() - t1
        assert st2 == 200, body2
        assert elapsed2 < 1.0
        assert body2["data"]["deliver"]["state"] == "sending"

        release.set()
        done = _wait_deliver_done(app, project_id)

    assert done["state"] == "waiting", done
    assert calls["count"] == 1
    assert len(list((run_dir / rc.FILM_SUBMIT_DIRNAME).iterdir())) == 1
    assert _film_list(app, project_id)["finalVersionId"] == v1["versionId"]


def test_refine_terminal_failure_not_retryable_and_rehandoff_succeeds(installed, world, tmp_path):
    config, _ = _prepare_waiting_task(installed, world)
    app = _make_app(world.store)
    project_id = world.project["id"]
    journal_path = next(world.workspace.glob(f"runs/*/{rc.FILM_REFINE_JOURNAL_FILENAME}"))
    base_entry = json.loads(journal_path.read_text(encoding="utf-8"))

    # Known failure code in status=blocked -> not retryable, plain-Chinese reason + next step.
    bad_status = {**base_entry, "status": "blocked", "failure_code": "video_refine_job_ended"}
    journal_path.write_text(json.dumps(bad_status), encoding="utf-8")
    st_status = film_submit.deliver_state(app, project_id)
    assert st_status["state"] == "failed" and st_status["available"] is False
    assert st_status["message"] == "没交成：策划台已结束这件任务。到策划台把这件任务重新交过来，这里就能再交"

    # Non-succeeded result payload -> not retryable, mapped reason.
    bad_result = {**base_entry, "result": {"result_status": "blocked", "failure_code": "photo_execution_failed"}}
    journal_path.write_text(json.dumps(bad_result), encoding="utf-8")
    st_result = film_submit.deliver_state(app, project_id)
    assert st_result["state"] == "failed" and st_result["available"] is False
    assert st_result["message"] == "没交成：成片没交上去。到策划台把这件任务重新交过来，这里就能再交"

    # Unknown non-retryable error code -> not retryable, no machine code leaked.
    bad_error = {**base_entry, "error": "photo_weird_internal_code"}
    journal_path.write_text(json.dumps(bad_error), encoding="utf-8")
    st_error = film_submit.deliver_state(app, project_id)
    assert st_error["state"] == "failed" and st_error["available"] is False
    assert st_error["message"] == "没交成：交回没有成功。到策划台把这件任务重新交过来，这里就能再交"
    assert "photo_" not in st_error["message"]

    # Retryable error stays waiting (not misclassified as terminal).
    retryable_entry = {**base_entry, "error": "request_failed", "retryable": True}
    journal_path.write_text(json.dumps(retryable_entry), encoding="utf-8")
    st_wait = film_submit.deliver_state(app, project_id)
    assert st_wait["state"] == "waiting" and st_wait["available"] is False

    # End job1 on the fake planner so the installed wheel clears active_job, then re-handoff job2.
    journal_path.write_text(json.dumps(base_entry), encoding="utf-8")
    remote = world.remote()
    remote["job"]["state"] = "blocked"
    remote["job"]["revision"] += 1
    world.remote_file.write_text(json.dumps(remote), encoding="utf-8")
    _watch_manual(installed, config, world)

    job2_id = "job_p1a_fixture_2"
    world.store.update_project(project_id, {"title": "重新交接"}, expected_revision=world.project["revision"])
    remote2 = world.remote()
    remote2["consumed"] = False
    remote2["request"] = {
        **remote2["request"],
        "request_id": "request_fixture_2",
        "public_variant_id": "variant_fixture_2",
        "revision": 2,
    }
    remote2["next_handoff"] = {
        "job_id": job2_id,
        "binding_id": "binding_fixture_2",
        "variant": "variant_fixture_2",
        "generation": 4,
        "selection_revision": 3,
    }
    world.remote_file.write_text(json.dumps(remote2), encoding="utf-8")
    assert _watch_manual(installed, config, world, cycles=2) == {"build": 1, "open": 1}
    assert world.remote()["job"]["job_id"] == job2_id
    assert world.remote()["job"]["state"] == WAITING

    ready = film_submit.deliver_state(app, project_id)
    assert ready["state"] == "ready" and ready["available"] is True, ready

    v1_file = tmp_path / "rehandoff.mp4"
    v1_file.write_bytes(Path(config["source"]).read_bytes())
    v1 = _add_film(world.store.state_dir, project_id=project_id, src_path=v1_file, export_id="exp-reh1")
    st_sub, _ = _dispatch_submit(app, {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "k-reh1"})
    assert st_sub == 200
    assert _wait_deliver_done(app, project_id)["state"] == "waiting"

    _watch_manual(installed, config, world, cycles=2)
    final = world.remote()
    assert final["job"]["job_id"] == job2_id
    assert final["job"]["state"] == "succeeded", final.get("blocked")
    assert len(final["works"][job2_id]) == 1
    assert film_submit.deliver_state(app, project_id)["state"] == "delivered"


def test_refine_preview_too_large_blocks_same_version_but_allows_other_version(installed, world, tmp_path):
    from bridge.openclaw_product_contract import ProductContractError

    config, _ = _prepare_waiting_task(installed, world)
    app = _make_app(world.store)
    project_id = world.project["id"]
    job_id = world.remote()["job"]["job_id"]
    v1_file = tmp_path / "refine-big.mp4"
    v1_file.write_bytes(Path(config["source"]).read_bytes())
    v2_file = tmp_path / "refine-small.mp4"
    _make_mp4(v2_file, freq=880)
    v1 = _add_film(world.store.state_dir, project_id=project_id, src_path=v1_file, export_id="exp-rbig")
    v2 = _add_film(world.store.state_dir, project_id=project_id, src_path=v2_file, export_id="exp-rsmall")

    with patch("studio.returned_candidate.project_returned", side_effect=ProductContractError("video_preview_size_rejected")):
        st1, _ = _dispatch_submit(app, {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "k-rbig"})
        assert st1 == 200
        failed = _wait_deliver_done(app, project_id)
    assert failed["state"] == "failed"
    assert failed["available"] is False
    assert failed["reread"] is False
    assert failed["rehandoff"] is False
    assert failed["versionId"] == v1["versionId"]
    assert "20 MB" in failed["message"]

    # Switching to v2 and finalizing unlocks delivery for v2.
    st_fin, body_fin = _dispatch_submit(app, {"projectId": project_id, "versionId": v2["versionId"], "deliver": False})
    assert st_fin == 200
    assert body_fin["data"]["deliver"]["state"] == "ready"
    assert body_fin["data"]["deliver"]["available"] is True
    assert body_fin["data"]["deliver"]["reread"] is False
    assert body_fin["data"]["deliver"]["rehandoff"] is False

    st2, _ = _dispatch_submit(app, {"projectId": project_id, "versionId": v2["versionId"], "deliver": True, "key": "k-rsmall"})
    assert st2 == 200
    assert _wait_deliver_done(app, project_id)["state"] == "waiting"

    _watch_manual(installed, config, world, cycles=2)
    final = world.remote()
    assert final["job"]["state"] == "succeeded", final.get("blocked")
    assert len(final["works"][job_id]) == 1
    assert film_submit.deliver_state(app, project_id)["state"] == "delivered"


def _wheel_supports_next_round(installed) -> bool:
    check = subprocess.run(
        [
            str(installed.python), "-c",
            "from mediapilot.photo_refine_resume import RefineJournal; "
            "print('1' if callable(getattr(RefineJournal, 'open_next_round', None)) else '0')",
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert check.returncode == 0, check.stdout + check.stderr
    return check.stdout.strip() == "1"


def test_agent_capability_states_and_redeliver_flow(installed, world, tmp_path):
    """L27: capability probe (absent/unreadable/unsupported/supported), multi-round delivery, idempotency, and failure isolation."""
    from media_ops.media_project_selection import AGENT_CAPABILITY_FILENAME, RefineRun, read_agent_capability, selection_root

    supports_next = _wheel_supports_next_round(installed)
    config, identity = _prepare_waiting_task(installed, world)
    app = _make_app(world.store)
    project_id = world.project["id"]
    job0_id = identity["job_id"]
    cap_path = selection_root(world.media) / AGENT_CAPABILITY_FILENAME

    # Installed client must have recorded its capability probe automatically.
    assert cap_path.is_file() and not cap_path.is_symlink()
    cap_status, cap_ver = read_agent_capability(selection_root(world.media))
    assert cap_status == ("supported" if supports_next else "unsupported")
    assert isinstance(cap_ver, str) and cap_ver

    v1_file = tmp_path / "l27-v1.mp4"
    v1_file.write_bytes(Path(config["source"]).read_bytes())
    v2_file = tmp_path / "l27-v2.mp4"
    _make_mp4(v2_file, freq=880)
    v3_file = tmp_path / "l27-v3.mp4"
    _make_mp4(v3_file, freq=1040)
    v1 = _add_film(world.store.state_dir, project_id=project_id, src_path=v1_file, export_id="exp-l27-v1")
    v2 = _add_film(world.store.state_dir, project_id=project_id, src_path=v2_file, export_id="exp-l27-v2")
    v3 = _add_film(world.store.state_dir, project_id=project_id, src_path=v3_file, export_id="exp-l27-v3")

    # Deliver v1 first.
    st1, _ = _dispatch_submit(app, {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "k-l27-v1"})
    assert st1 == 200
    assert _wait_deliver_done(app, project_id)["state"] == "waiting"

    # While v1 is still waiting (in flight), trying to switch to v2 must be blocked.
    st_block, body_block = _dispatch_submit(app, {"projectId": project_id, "versionId": v2["versionId"], "deliver": True, "key": "k-l27-block"})
    assert st_block == 409
    assert body_block["error"]["code"] == "already_delivered"
    assert "正在交" in body_block["error"]["message"]

    # Complete v1 on the real installed wheel.
    _watch_manual(installed, config, world, cycles=2)
    after_v1 = world.remote()
    assert after_v1["jobs"][job0_id]["state"] == "succeeded", after_v1.get("blocked")
    v1_candidate = copy.deepcopy(after_v1["works"][job0_id][0])
    v1_preview_b64 = after_v1["artifacts"]["preview_mp4"]["content"]

    ctx = app.video_workflow.context(project_id, identity=identity["video_identity"], delivered_only=True)
    refine = RefineRun(ctx)
    j0_path = refine.directory / rc.FILM_REFINE_JOURNAL_FILENAME
    j0_entry = json.loads(j0_path.read_text(encoding="utf-8"))

    if not supports_next:
        # Old wheel: completed_job absent, probe says unsupported -> prompt to update, do not block old client.
        assert "completed_job" not in j0_entry
        ds_old = film_submit.deliver_state(app, project_id)
        assert ds_old["state"] == "delivered" and ds_old["versionId"] == v1["versionId"]
        assert ds_old["available"] is False
        assert ds_old["message"] == "要先更新电脑上的策划台助手，才能再交一版"
        st_old, body_old = _dispatch_submit(app, {"projectId": project_id, "versionId": v2["versionId"], "deliver": True, "key": "k-l27-old"})
        assert st_old == 409 and body_old["error"]["code"] == "already_delivered"
        assert body_old["error"]["message"] == "要先更新电脑上的策划台助手，才能再交一版"
        _watch_manual(installed, config, world, cycles=2)
        assert world.remote()["jobs"][job0_id]["state"] == "succeeded"
        assert world.remote()["works"][job0_id][0] == v1_candidate
        return

    # New wheel: completed_job written by _mark_completed.
    assert j0_entry["completed_job"]["job_id"] == job0_id

    # BE-11: absent / unreadable / unsupported capability files must stay distinct from supported.
    saved_cap = cap_path.read_text(encoding="utf-8")
    try:
        cap_path.unlink()
        ds_absent = film_submit.deliver_state(app, project_id)
        assert ds_absent["state"] == "delivered" and ds_absent["available"] is False
        assert ds_absent["message"] == "不知道助手是哪个版本，等它连上再交"
        st_abs, body_abs = _dispatch_submit(app, {"projectId": project_id, "versionId": v2["versionId"], "deliver": True, "key": "k-l27-abs"})
        assert st_abs == 409 and body_abs["error"]["message"] == "不知道助手是哪个版本，等它连上再交"

        # Corrupt JSON -> unreadable.
        cap_path.write_text("{bad-json", encoding="utf-8")
        ds_bad = film_submit.deliver_state(app, project_id)
        assert ds_bad["state"] == "delivered" and ds_bad["available"] is False
        assert ds_bad["message"] == "不知道助手是哪个版本，等它连上再交"

        # Non-bool open_next_round -> unreadable.
        cap_path.write_text(json.dumps({"version": "0.3.0", "open_next_round": "yes"}), encoding="utf-8")
        assert read_agent_capability(selection_root(world.media))[0] == "unreadable"

        # Symlink -> unreadable.
        cap_path.unlink()
        real_target = tmp_path / "fake-cap.json"
        real_target.write_text(saved_cap, encoding="utf-8")
        cap_path.symlink_to(real_target)
        assert read_agent_capability(selection_root(world.media))[0] == "unreadable"
        cap_path.unlink()

        # Unsupported -> update message.
        cap_path.write_text(json.dumps({"version": "0.3.0", "open_next_round": False}), encoding="utf-8")
        ds_unsup = film_submit.deliver_state(app, project_id)
        assert ds_unsup["state"] == "delivered" and ds_unsup["available"] is False
        assert ds_unsup["message"] == "要先更新电脑上的策划台助手，才能再交一版"
        st_unsup, body_unsup = _dispatch_submit(app, {"projectId": project_id, "versionId": v2["versionId"], "deliver": True, "key": "k-l27-unsup"})
        assert st_unsup == 409 and body_unsup["error"]["message"] == "要先更新电脑上的策划台助手，才能再交一版"
    finally:
        if cap_path.is_symlink() or cap_path.exists():
            cap_path.unlink()
        cap_path.write_text(saved_cap, encoding="utf-8")

    # Supported + completed_job -> second version can be delivered.
    ds_ready2 = film_submit.deliver_state(app, project_id)
    assert ds_ready2["state"] == "delivered" and ds_ready2["versionId"] == v1["versionId"]
    assert ds_ready2["available"] is True

    # Simulate power-off between pin_version(v2) and set_final(v2) / receipt done:
    # Deliver v2, then revert finalVersionId back to v1 to simulate crash right after pin_version.
    st2, body2 = _dispatch_submit(app, {"projectId": project_id, "versionId": v2["versionId"], "deliver": True, "key": "k-l27-v2"})
    assert st2 == 200 and body2["data"]["deliver"]["state"] == "sending"
    ds_v2_wait = _wait_deliver_done(app, project_id)
    assert ds_v2_wait["state"] == "waiting", ds_v2_wait
    assert ds_v2_wait["versionId"] == v2["versionId"]
    # Must NOT mistake v1's delivered state for v2!
    film_store.set_final(world.store.state_dir, project_id=project_id, version_id=v1["versionId"])
    ds_after_reboot = film_submit.deliver_state(app, project_id)
    assert ds_after_reboot["state"] == "waiting" and ds_after_reboot["versionId"] == v2["versionId"]

    # Repeat submit of v2 is idempotent and restores finalVersionId without opening extra rounds.
    st2_dup, body2_dup = _dispatch_submit(app, {"projectId": project_id, "versionId": v2["versionId"], "deliver": True, "key": "k-l27-v2-dup"})
    assert st2_dup == 200 and body2_dup["data"]["deliver"]["state"] == "waiting"
    assert body2_dup["data"]["deliver"]["versionId"] == v2["versionId"]

    # Trying to switch to v3 while v2 is still waiting for the Agent must be blocked.
    st_v3_block, body_v3_block = _dispatch_submit(app, {"projectId": project_id, "versionId": v3["versionId"], "deliver": True, "key": "k-l27-v3-block"})
    assert st_v3_block == 409 and body_v3_block["error"]["code"] == "already_delivered"
    assert "正在交" in body_v3_block["error"]["message"]

    # Run real installed client to pick up v2, call startVideoRefineRound, and finish job_1.
    assert _watch_manual(installed, config, world, cycles=2) == {"build": 0, "open": 0}
    after_v2 = world.remote()
    assert len(after_v2["jobs"]) == 2, list(after_v2["jobs"])
    assert len(after_v2["rounds"]) == 1
    job1_id = next(jid for jid in after_v2["jobs"] if jid != job0_id)
    assert after_v2["jobs"][job0_id]["state"] == "succeeded"
    assert after_v2["jobs"][job1_id]["state"] == "succeeded"
    assert after_v2["jobs"][job1_id]["parent_job_id"] == job0_id
    assert after_v2["jobs"][job1_id]["refine_round"] == 1
    # Round 0 candidate and preview bytes must be completely unchanged.
    assert after_v2["works"][job0_id][0] == v1_candidate
    assert after_v2["artifacts"]["preview_mp4"]["content"] == v1_preview_b64
    # Round 1 carries a different candidate (v2).
    assert after_v2["works"][job1_id][0]["publicCandidateId"] != v1_candidate["publicCandidateId"]

    ds_v2_done = film_submit.deliver_state(app, project_id)
    assert ds_v2_done["state"] == "delivered" and ds_v2_done["versionId"] == v2["versionId"]
    assert ds_v2_done["available"] is True

    # Running watch again does not open another round.
    _watch_manual(installed, config, world, cycles=2)
    assert len(world.remote()["jobs"]) == 2

    # Round 1 failure isolation & source_identity crash recovery.
    j0_after = json.loads(j0_path.read_text(encoding="utf-8"))
    assert j0_after["next_round_job_id"] == job1_id
    j1_key = hashlib.sha256(job1_id.encode("utf-8")).hexdigest()[:32]
    j1_path = refine.workspace / "runs" / j1_key / rc.FILM_REFINE_JOURNAL_FILENAME
    j1_saved = json.loads(j1_path.read_text(encoding="utf-8"))

    # Simulate round 1 blocked failure: deliver_state must report v2's failure, never v1's delivered.
    j1_failed = {k: v for k, v in j1_saved.items() if k not in {"completed_job", "result"}}
    j1_failed.update(status="blocked", failure_code="video_refine_job_ended")
    j1_path.write_text(json.dumps(j1_failed), encoding="utf-8")
    ds_v2_fail = film_submit.deliver_state(app, project_id)
    assert ds_v2_fail["state"] == "failed" and ds_v2_fail["versionId"] == v2["versionId"]
    assert ds_v2_fail["rehandoff"] is True and ds_v2_fail["available"] is False
    # Round 0 journal still records completed succeeded.
    assert json.loads(j0_path.read_text(encoding="utf-8"))["completed_job"]["job_id"] == job0_id

    # Crash before saving next_round_job_id on round 0: deliver_state must still find round 1 via source_identity.
    j0_no_ptr = {k: v for k, v in j0_after.items() if k != "next_round_job_id"}
    j0_path.write_text(json.dumps(j0_no_ptr), encoding="utf-8")
    ds_recovered = film_submit.deliver_state(app, project_id)
    assert ds_recovered["state"] == "failed" and ds_recovered["versionId"] == v2["versionId"]

    # Missing round 1 referenced by next_round_job_id must return unreadable, never fall back to round 0 delivered.
    j0_path.write_text(json.dumps(j0_after), encoding="utf-8")
    j1_path.unlink()
    ds_missing = film_submit.deliver_state(app, project_id)
    assert ds_missing["state"] == "failed" and ds_missing["reread"] is True and ds_missing["available"] is False
    # Restore j1 and deliver a third version (v3) to confirm N rounds work.
    j1_path.write_text(json.dumps(j1_saved), encoding="utf-8")
    st3, _ = _dispatch_submit(app, {"projectId": project_id, "versionId": v3["versionId"], "deliver": True, "key": "k-l27-v3"})
    assert st3 == 200
    assert _wait_deliver_done(app, project_id)["state"] == "waiting"
    _watch_manual(installed, config, world, cycles=2)
    after_v3 = world.remote()
    assert len(after_v3["jobs"]) == 3
    ds_v3 = film_submit.deliver_state(app, project_id)
    assert ds_v3["state"] == "delivered" and ds_v3["versionId"] == v3["versionId"]
    assert after_v3["works"][job0_id][0] == v1_candidate


def test_v2_pre_pin_failure_surfaces_without_corrupting_v1(installed, world, tmp_path):
    """L27: if v2 fails before pin_version (e.g. preview_too_large), deliver_state shows v2 failure while v1 stays completed."""
    from bridge.openclaw_product_contract import ProductContractError
    from media_ops.media_project_selection import RefineRun

    if not _wheel_supports_next_round(installed):
        pytest.skip("requires mediapilot wheel with open_next_round")

    config, identity = _prepare_waiting_task(installed, world)
    app = _make_app(world.store)
    project_id = world.project["id"]
    v1_file = tmp_path / "l27-prepin-v1.mp4"
    v1_file.write_bytes(Path(config["source"]).read_bytes())
    v2_file = tmp_path / "l27-prepin-v2.mp4"
    _make_mp4(v2_file, freq=920)
    v1 = _add_film(world.store.state_dir, project_id=project_id, src_path=v1_file, export_id="exp-pp-v1")
    v2 = _add_film(world.store.state_dir, project_id=project_id, src_path=v2_file, export_id="exp-pp-v2")

    st1, _ = _dispatch_submit(app, {"projectId": project_id, "versionId": v1["versionId"], "deliver": True, "key": "k-pp-v1"})
    assert st1 == 200
    assert _wait_deliver_done(app, project_id)["state"] == "waiting"
    _watch_manual(installed, config, world, cycles=2)
    assert film_submit.deliver_state(app, project_id)["available"] is True

    # Finalize v2, then fail v2 preview projection before pin_version().
    st_fin, _ = _dispatch_submit(app, {"projectId": project_id, "versionId": v2["versionId"], "deliver": False})
    assert st_fin == 200
    with patch("studio.returned_candidate.project_returned", side_effect=ProductContractError("video_preview_size_rejected")):
        st2, _ = _dispatch_submit(app, {"projectId": project_id, "versionId": v2["versionId"], "deliver": True, "key": "k-pp-v2"})
        assert st2 == 200
        ds_fail = _wait_deliver_done(app, project_id)
    assert ds_fail["state"] == "failed" and ds_fail["versionId"] == v2["versionId"]
    assert "20 MB" in ds_fail["message"]
    # v1 round journal and authorizedVersion stay intact.
    ctx = app.video_workflow.context(project_id, identity=identity["video_identity"], delivered_only=True)
    refine = RefineRun(ctx)
    assert refine.read()["authorizedVersion"] == v1["versionId"]
    j0 = json.loads((refine.directory / rc.FILM_REFINE_JOURNAL_FILENAME).read_text(encoding="utf-8"))
    assert j0["completed_job"]["job_id"] == identity["job_id"]


"""Unit and installed-wheel tests for the first-cut gate (S02c)."""
from __future__ import annotations

import copy
import hashlib
import io
import json
import os
import stat
import subprocess
import sys
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts"), str(ROOT / "tests")]

from studio.project_store import ProjectStore  # noqa: E402
from test_p1a_installed_concat_return import Media, WAITING  # noqa: E402
from test_p1a_installed_watch import DEVICE, JOB, World, build_package, installed  # noqa: E402

import bridge.openclaw_media_agent as wrapper  # noqa: E402
import bridge.studio_agent as studio_agent  # noqa: E402
import media_ops.media_project_selection as selection  # noqa: E402
from media_ops.first_cut_gate import (  # noqa: E402
    FirstCutPending,
    GateUnreadableError,
    gate_path,
    read_gate,
    write_gate,
)


def _job_identity(job):
    return {
        key: job[key]
        for key in ("job_id", "device_id", "binding_id", "binding_generation", "public_account_id", "video_identity")
    }


def _stage_delivered(world, *, with_suggestions=False, with_native=False, with_event=True):
    """Create a synthetic delivered handoff directly in world's store and selection root."""
    from studio.direct.handoff_contract import run_record_path

    project_root = world.store.local_workspace_path(world.project["id"])
    source = project_root / "source.mp4"
    source.write_bytes(b"synthetic-mp4")
    from studio.server import StudioApplication

    StudioApplication(world.store).video_editor_choice(
        world.project["id"], {"editor": "concat", "method": "external", "revision": world.project["revision"]}
    )
    port = selection.StudioSelectionPort(
        world.store,
        device_id=DEVICE,
        workspace=world.workspace,
        confirm=lambda req: world.decision(),
        media_root=world.media,
    )
    req = world.request
    chosen = port.select_project(req)
    assert chosen["status"] == "confirmed"
    descriptor, data, _meta, job = build_package(world.project["id"], world.project["revision"])
    folder = world.workspace / "video-inputs" / job["job_id"]
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "video.json").write_bytes(data)
    (folder / "handoff.json").write_text(json.dumps(descriptor["mxHandoff"]), encoding="utf-8")
    port.stage_handoff(descriptor, f"video-inputs/{job['job_id']}/video.json", chosen["local_selection"])
    if not with_event:
        event_path = port.root / "handoffs" / run_record_path(port.root, job["job_id"]).name
        event_path.unlink()
    if with_suggestions:
        analysis = project_root / "ai-analysis"
        analysis.mkdir(parents=True, exist_ok=True)
        (analysis / "edit_suggestions.json").write_text('{"suggestions":[],"duration":1}', encoding="utf-8")
    else:
        (project_root / "ai-analysis" / "edit_suggestions.json").unlink(missing_ok=True)
    run_key = hashlib.sha256(job["job_id"].encode()).hexdigest()[:32]
    run_dir = world.workspace / "runs" / run_key
    if with_native:
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "native-suggest.json").write_text('{"suggestions":[],"duration":1}', encoding="utf-8")
    return port, job, run_dir, project_root


def test_first_cut_pending_inherits_only_exception():
    exc = FirstCutPending("working")
    assert isinstance(exc, Exception)
    assert FirstCutPending.__bases__ == (Exception,)
    for forbidden in (OSError, ValueError, KeyError, TypeError):
        assert not issubclass(FirstCutPending, forbidden)


def test_gate_write_read_roundtrip_and_unreadable_cases(tmp_path):
    state_root = tmp_path / ".openclaw-p1a"
    assert read_gate(state_root, JOB) is None

    steps = [{"step": "transcribe", "status": "running", "updatedAt": "2026-12-25T07:00:00Z", "failureCode": None}]
    written = write_gate(state_root, JOB, state="working", steps=steps)
    target = gate_path(state_root, JOB)
    assert target == state_root / "first-cuts" / (hashlib.sha256(JOB.encode()).hexdigest()[:32] + ".json")
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert written["jobId"] == JOB and written["state"] == "working" and written["steps"] == steps
    assert isinstance(written["updatedAt"], str) and written["updatedAt"]
    assert read_gate(state_root, JOB) == written

    # Corrupt JSON
    target.write_text("{bad json", encoding="utf-8")
    with pytest.raises(GateUnreadableError):
        read_gate(state_root, JOB)

    # Wrong jobId
    target.write_text(json.dumps({**written, "jobId": "other_job"}), encoding="utf-8")
    with pytest.raises(GateUnreadableError):
        read_gate(state_root, JOB)

    # Unknown state / step / status
    target.write_text(json.dumps({**written, "state": "bogus"}), encoding="utf-8")
    with pytest.raises(GateUnreadableError):
        read_gate(state_root, JOB)

    target.write_text(
        json.dumps({**written, "steps": [{"step": "unknown", "status": "running", "updatedAt": "t", "failureCode": None}]}),
        encoding="utf-8",
    )
    with pytest.raises(GateUnreadableError):
        read_gate(state_root, JOB)

    target.write_text(
        json.dumps({**written, "steps": [{"step": "transcribe", "status": "bogus", "updatedAt": "t", "failureCode": None}]}),
        encoding="utf-8",
    )
    with pytest.raises(GateUnreadableError):
        read_gate(state_root, JOB)

    # Empty JSON list
    target.write_text("[]", encoding="utf-8")
    with pytest.raises(GateUnreadableError):
        read_gate(state_root, JOB)

    # Directory in place of gate file
    target.unlink()
    target.mkdir()
    with pytest.raises(GateUnreadableError):
        read_gate(state_root, JOB)
    target.rmdir()

    # Symlink in place of gate file
    real = tmp_path / "real.json"
    real.write_text(json.dumps(written), encoding="utf-8")
    target.symlink_to(real)
    with pytest.raises(GateUnreadableError):
        read_gate(state_root, JOB)

    # write_gate rejects invalid enums
    with pytest.raises(ValueError):
        write_gate(state_root, JOB, state="bogus", steps=[])
    with pytest.raises(ValueError):
        write_gate(state_root, JOB, state="working", steps=[{"step": "bad", "status": "running"}])
    with pytest.raises(ValueError):
        write_gate(state_root, JOB, state="working", steps=[{"step": "transcribe", "status": "bad"}])


def test_refine_status_gate_matrix(tmp_path, monkeypatch):
    world = World(tmp_path)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(world.media))
    port, job, run_dir, project_root = _stage_delivered(world)
    identity = _job_identity(job)

    # No gate yet -> wait
    with pytest.raises(FirstCutPending) as caught:
        port.refine_status(identity)
    assert caught.value.unreadable is False

    # working / ready / failed -> wait
    for state in ("working", "ready", "failed"):
        write_gate(port.root, JOB, state=state, steps=[])
        with pytest.raises(FirstCutPending) as caught:
            port.refine_status(identity)
        assert caught.value.unreadable is False

    # Corrupt gate -> still wait, flagged unreadable
    gate_path(port.root, JOB).write_text("{corrupt", encoding="utf-8")
    with pytest.raises(FirstCutPending) as caught:
        port.refine_status(identity)
    assert caught.value.unreadable is True

    # Remove corrupt gate before writing release (write_gate refuses to overwrite unreadable gates).
    gate_path(port.root, JOB).unlink()

    # release -> None
    write_gate(port.root, JOB, state="release", steps=[])
    assert port.refine_status(identity) is None

    # Set back to working explicitly, then add edit_suggestions.json -> None (old single proceeds)
    write_gate(port.root, JOB, state="working", steps=[], leave_release_reason="test_suggestions_bypass")
    analysis = project_root / "ai-analysis"
    analysis.mkdir(parents=True, exist_ok=True)
    sug = analysis / "edit_suggestions.json"
    sug.write_text('{"suggestions":[]}', encoding="utf-8")
    assert port.refine_status(identity) is None
    sug.unlink()

    # native-suggest.json -> None
    run_dir.mkdir(parents=True, exist_ok=True)
    native = run_dir / "native-suggest.json"
    native.write_text('{"suggestions":[]}', encoding="utf-8")
    assert port.refine_status(identity) is None
    native.unlink()

    # Opened evidence -> returns receipt even while gate says working
    ctx = selection.delivered_context(world.store, world.project["id"], job["video_identity"], media=world.media)
    run = selection.RefineRun(ctx)
    proj = run.directory / "editor" / "concat-project"
    proj.mkdir(parents=True, exist_ok=True)
    (proj / "concat.json").write_text("{}", encoding="utf-8")
    run.record_opened(proj, {"editor_backend": "concat", "opened": True}, "sha256:" + "0" * 64)
    receipt = port.refine_status(identity)
    assert receipt is not None and receipt["opened_for_refine"] is True


def test_refine_status_without_handoff_event_returns_none(tmp_path, monkeypatch):
    world = World(tmp_path)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(world.media))
    port, job, _run_dir, _project_root = _stage_delivered(world, with_event=False)
    assert port.refine_status(_job_identity(job)) is None


def test_observed_remote_merges_steps_forces_lease_and_replays_once(tmp_path):
    state_root = tmp_path / ".openclaw-p1a"
    agent_dir = tmp_path / "agent"
    agent_dir.mkdir()
    sent_progress = []
    sent_leases = []
    fail_once = {"flag": True}

    class FakeRemote:
        def heartbeat(self, **request):
            return dict(state="online", device_id=DEVICE, api_compatible=True, catalog_compatible=True, revision=2)

        def video_project_selection_list(self, device_id):
            return {"requests": []}

        def job_lease(self, job_id, **kwargs):
            sent_leases.append((job_id, kwargs))
            return {"job": {"state": "leased"}}

        def video_progress(self, job_id, **request):
            sent_progress.append((job_id, copy.deepcopy(request)))
            if fail_once["flag"]:
                fail_once["flag"] = False
                raise ConnectionError("offline")
            return {"ok": True, "job": {"job_id": job_id}}

    write_gate(
        state_root,
        JOB,
        state="working",
        steps=[
            {"step": "transcribe", "status": "failed", "updatedAt": "2026-12-25T07:01:00Z", "failureCode": "transcribe_failed"},
            {"step": "editor", "status": "waiting", "updatedAt": "2026-12-25T07:01:00Z", "failureCode": None},
        ],
    )
    observed = studio_agent._ObservedRemote(FakeRemote(), agent_dir, DEVICE, False, gate_root=state_root)
    observed.job_lease(JOB, lease_seconds=300, expected_revision=1)
    assert sent_leases == [(JOB, {"lease_seconds": 3600, "expected_revision": 1})]

    req_steps = [
        {"step": "source_import", "status": "completed", "updatedAt": "2026-12-25T07:00:00Z", "failureCode": None},
        {"step": "transcribe", "status": "running", "updatedAt": "2026-12-25T07:00:30Z", "failureCode": None},
    ]
    with pytest.raises(studio_agent._Deferred):
        observed.video_progress(JOB, expected_revision=2, steps=req_steps)
    assert (agent_dir / "progress.json").is_file()

    # Next cycle replays missed progress once and unlinks progress.json
    observed.video_project_selection_list(DEVICE)
    assert not (agent_dir / "progress.json").exists()
    assert len(sent_progress) == 2
    assert sent_progress[0] == sent_progress[1]
    merged = {s["step"]: s for s in sent_progress[1][1]["steps"]}
    assert merged["source_import"]["status"] == "completed"
    assert merged["transcribe"]["status"] == "failed"
    assert merged["transcribe"]["failureCode"] == "transcribe_failed"
    assert merged["editor"]["status"] == "waiting"

    # Third call sends nothing extra from progress.json
    observed.video_project_selection_list(DEVICE)
    assert len(sent_progress) == 2

    # Unreadable gate preserves original steps and records unreadable flag
    gate_path(state_root, JOB).write_text("{broken", encoding="utf-8")
    observed.video_progress(JOB, expected_revision=3, steps=[req_steps[0]])
    assert sent_progress[-1][1]["steps"] == [req_steps[0]]
    pulse = json.loads((agent_dir / "heartbeat.json").read_text(encoding="utf-8"))
    assert pulse.get("gateUnreadable") is True


def test_studio_agent_watch_handles_waiting_first_cut(tmp_path):
    agent_dir = tmp_path / "agent"
    agent_dir.mkdir()
    pulses = []

    class FakeRemote:
        def heartbeat(self, **request):
            return dict(state="online", device_id=DEVICE, api_compatible=True, catalog_compatible=True, revision=2)

        def video_project_selection_list(self, device_id):
            return {"requests": []}

    errors = [FirstCutPending("working"), FirstCutPending("first_cut_gate_unreadable", unreadable=True), FirstCutPending("working")]

    class FakeAgent:
        def run_once(self):
            raise errors.pop(0)

    class StopAfter:
        def is_set(self):
            return not errors and len(pulses) >= 3

        def wait(self, interval):
            assert interval == 30
            pulses.append(json.loads((agent_dir / "heartbeat.json").read_text(encoding="utf-8")))

    studio_agent._watch(FakeAgent(), FakeRemote(), agent_dir, DEVICE, StopAfter())
    assert pulses[0]["event"] == "waiting_first_cut" and pulses[0]["canReceive"] is False
    assert not pulses[0].get("gateUnreadable")
    assert pulses[1]["event"] == "waiting_first_cut" and pulses[1]["gateUnreadable"] is True
    assert pulses[2]["event"] == "waiting_first_cut" and not pulses[2].get("gateUnreadable")


def test_openclaw_wrapper_once_and_watch_catch_first_cut_pending(tmp_path, monkeypatch):
    from dataclasses import dataclass

    @dataclass
    class FakeState:
        status: str = "stopped"
        last_code: str = "idle"
        active_job: object = None

    calls = {"once": 0, "watch_cycles": 0}
    fake_state = FakeState()

    class OnceAgent:
        def run_once(self):
            calls["once"] += 1
            raise FirstCutPending("working")

        def state(self):
            return fake_state

    class WatchAgent:
        def run_forever(self, interval=30.0):
            calls["watch_cycles"] += 1
            if calls["watch_cycles"] == 1:
                raise FirstCutPending("working")
            return

        def state(self):
            return fake_state

    monkeypatch.setattr("bridge.mediapilot_port._installed_agent", lambda *a, **k: (OnceAgent(), SimpleNamespace(close=lambda: None)))
    assert wrapper.main(["once", "--state-dir", str(tmp_path)]) == 0
    assert calls["once"] == 1

    monkeypatch.setattr("bridge.mediapilot_port._installed_agent", lambda *a, **k: (WatchAgent(), SimpleNamespace(close=lambda: None)))
    assert wrapper.main(["watch", "--state-dir", str(tmp_path), "--interval", "1"]) == 0
    assert calls["watch_cycles"] == 2


# ---- Installed-wheel end-to-end driver (executed in isolated wheel venv) ----


def _run_installed_scenario(config):
    from dataclasses import asdict
    from mediapilot import cli
    from mediapilot.agent import AgentState, AgentStateStore
    from mediapilot.catalog import InstalledCatalog
    from mediapilot.device_credentials import DeviceCredentialStore
    from mediapilot.remote_client import RemoteClient
    import mediapilot.photo_refine_resume as installed_refine
    import bridge.mediapilot_port as mport
    import bridge.studio_agent as s_agent
    from media_ops.first_cut_gate import write_gate, gate_path
    from media_ops.media_project_selection import RefineRun, delivered_context

    assert Path(installed_refine.__file__).is_relative_to(sys.prefix)
    agent_dir = Path(config["agent_dir"])
    state_path = agent_dir / "state.json"
    state_store = AgentStateStore(state_path)
    if not state_store.path.exists():
        state_store.save(
            AgentState(
                remote_base_url="https://fixture.invalid",
                device_id=DEVICE,
                catalog_digest=InstalledCatalog().manifest["catalog_digest"],
                workspace=config["workspace"],
            )
        )

    class Keyring:
        def __init__(self):
            self.values = {}

        def set_password(self, service, user, password):
            self.values[service, user] = password

        def get_password(self, service, user):
            return self.values.get((service, user))

    credentials = DeviceCredentialStore(backend=Keyring())
    credentials.put_device(DEVICE, "fixture-secret")

    observed_events = {"create_run": 0, "leases": [], "progress": [], "results": []}
    disconnect_cycle = {"left": 1 if config["scenario"] == "disconnect_replay" else 0}

    class ScenarioMedia(Media):
        def job_lease(self, job, **body):
            observed_events["leases"].append(copy.deepcopy(body))
            return super().job_lease(job, **body)

        def video_progress(self, job, **body):
            if disconnect_cycle["left"] > 0:
                disconnect_cycle["left"] -= 1
                from mediapilot.remote_client import RemoteError
                raise RemoteError("simulated_drop", retryable=True)
            observed_events["progress"].append(copy.deepcopy(body))
            return super().video_progress(job, **body)

        def job_result(self, job, **body):
            observed_events["results"].append(copy.deepcopy(body))
            return super().job_result(job, **body)

    media = ScenarioMedia(Path(config["remote"]))
    store = ProjectStore(Path(config["state_dir"]))
    media_root = Path(config["media_root"])
    state_root = media_root / ".openclaw-p1a"

    if config["scenario"] == "wait_three_then_open":
        write_gate(
            state_root,
            JOB,
            state="working",
            steps=[{"step": "transcribe", "status": "running", "updatedAt": "2026-12-25T07:00:00Z", "failureCode": None}],
        )
    elif config["scenario"] == "corrupt_gate":
        target = gate_path(state_root, JOB)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("{corrupt", encoding="utf-8")
    elif config["scenario"] == "release_gate":
        write_gate(state_root, JOB, state="release", steps=[])
    elif config["scenario"] == "disconnect_replay":
        write_gate(
            state_root,
            JOB,
            state="working",
            steps=[{"step": "transcribe", "status": "running", "updatedAt": "2026-12-25T07:00:00Z", "failureCode": None}],
        )

    def counting_runtime(workspace, catalog, *, run_binding=None):
        class CountingRuntime:
            def create_run(self, *args, **kwargs):
                observed_events["create_run"] += 1
                return SimpleNamespace(status="blocked", code="fixture_stopped", receipt=None)

            def execute(self, *args, **kwargs):
                return SimpleNamespace(status="blocked", code="fixture_stopped", receipt=None)

        return CountingRuntime()

    opts = SimpleNamespace(
        agent_dir=str(agent_dir),
        workspace=config["workspace"],
        state_dir=config["state_dir"],
        local_endpoint=False,
        live=False,
    )
    pulses = []
    cycles_left = [config["cycles"]]

    class Stopper:
        def is_set(self):
            return cycles_left[0] <= 0

        def wait(self, interval):
            pulses.append(json.loads((agent_dir / "heartbeat.json").read_text(encoding="utf-8")))
            cycles_left[0] -= 1
            if config["scenario"] == "wait_three_then_open" and cycles_left[0] == 1:
                ctx = delivered_context(store, config["project_id"], media.job["video_identity"], media=media_root)
                run = RefineRun(ctx)
                proj = run.directory / "editor" / "concat-project"
                proj.mkdir(parents=True, exist_ok=True)
                (proj / "concat.json").write_text("{}", encoding="utf-8")
                run.record_opened(proj, {"editor_backend": "concat", "opened": True}, "sha256:" + "0" * 64)

    with ExitStack() as stack:
        stack.enter_context(patch.object(cli, "RemoteClient", side_effect=lambda url, **_: RemoteClient(url, transport=media, retries=0)))
        stack.enter_context(patch.object(cli, "DeviceCredentialStore", return_value=credentials))
        agent, remote = mport._installed_agent(opts, store, lambda _: config["decision"])
        agent.runtime_factory = counting_runtime
        try:
            s_agent._watch(agent, remote, agent_dir, DEVICE, Stopper())
        finally:
            remote.close()

    out = {
        "events": observed_events,
        "job": media.job,
        "pulses": pulses,
        "agent_state": asdict(agent.state()),
    }
    print("GATE_RESULT " + json.dumps(out))


def _stage_installed_world(world, *, with_suggestions=False):
    project_root = world.store.local_workspace_path(world.project["id"])
    source = project_root / "source.mp4"
    source.write_bytes(b"synthetic-mp4")
    if with_suggestions:
        analysis = project_root / "ai-analysis"
        analysis.mkdir(parents=True, exist_ok=True)
        (analysis / "edit_suggestions.json").write_text('{"suggestions":[],"duration":1}', encoding="utf-8")
    else:
        (project_root / "ai-analysis" / "edit_suggestions.json").unlink(missing_ok=True)
    from studio.server import StudioApplication

    StudioApplication(world.store).video_editor_choice(
        world.project["id"], {"editor": "concat", "method": "external", "revision": world.project["revision"]}
    )


def _run_wheel(installed, world, scenario, cycles):
    config = {
        "scenario": scenario,
        "cycles": cycles,
        "agent_dir": str(world.agent_dir),
        "workspace": str(world.workspace),
        "state_dir": str(world.state_dir),
        "media_root": str(world.media),
        "remote": str(world.remote_file),
        "project_id": world.project["id"],
        "decision": world.decision(),
    }
    env = dict(os.environ, LOCAL_MEDIA_ROOT=str(world.media), HOME=str(world.home), PYTHONDONTWRITEBYTECODE="1")
    env.pop("PYTHONPATH", None)
    done = subprocess.run(
        [str(installed.python), str(Path(__file__).resolve()), json.dumps(config)],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return json.loads(next(line.split(" ", 1)[1] for line in done.stdout.splitlines() if line.startswith("GATE_RESULT ")))


def test_installed_waits_three_cycles_reports_transcribe_then_opens(installed, tmp_path, monkeypatch):
    world = World(tmp_path)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(world.media))
    _stage_installed_world(world, with_suggestions=False)
    # Cycle 1 selects and confirms the project; cycles 2-4 wait; cycle 5 sees opened evidence.
    out = _run_wheel(installed, world, "wait_three_then_open", cycles=5)
    events = out["events"]
    assert events["create_run"] == 0
    assert events["results"] == []
    assert events["leases"] and events["leases"][0]["lease_seconds"] == 3600
    assert any(
        any(step.get("step") == "transcribe" and step.get("status") == "running" for step in call.get("steps", []))
        for call in events["progress"]
    )
    assert out["pulses"][0]["event"] == "heartbeat"
    for pulse in out["pulses"][1:4]:
        assert pulse["event"] == "waiting_first_cut" and pulse["canReceive"] is False
    assert out["job"]["state"] == WAITING


def test_installed_with_suggestions_and_release_gate_still_build(installed, tmp_path, monkeypatch):
    w1 = World(tmp_path / "sug")
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(w1.media))
    _stage_installed_world(w1, with_suggestions=True)
    # Cycle 1 selects; cycle 2 claims and runs create_run.
    out1 = _run_wheel(installed, w1, "with_suggestions", cycles=2)
    assert out1["events"]["create_run"] == 1

    w2 = World(tmp_path / "rel")
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(w2.media))
    _stage_installed_world(w2, with_suggestions=False)
    out2 = _run_wheel(installed, w2, "release_gate", cycles=2)
    assert out2["events"]["create_run"] == 1


def test_installed_corrupt_gate_never_runs_create_run(installed, tmp_path, monkeypatch):
    world = World(tmp_path)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(world.media))
    _stage_installed_world(world, with_suggestions=False)
    out = _run_wheel(installed, world, "corrupt_gate", cycles=3)
    assert out["events"]["create_run"] == 0
    assert out["events"]["results"] == []
    assert out["pulses"][0]["event"] == "heartbeat"
    assert all(p["event"] == "waiting_first_cut" and p.get("gateUnreadable") is True for p in out["pulses"][1:])


def test_installed_disconnect_replays_progress_once(installed, tmp_path, monkeypatch):
    world = World(tmp_path)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(world.media))
    _stage_installed_world(world, with_suggestions=False)
    out = _run_wheel(installed, world, "disconnect_replay", cycles=4)
    assert out["events"]["create_run"] == 0
    assert out["events"]["results"] == []
    assert out["pulses"][0]["event"] == "heartbeat"
    assert out["pulses"][1]["event"] == "offline"
    assert out["pulses"][2]["event"] == "waiting_first_cut"
    assert out["pulses"][3]["event"] == "waiting_first_cut"
    def _strip_source_import_updated_at(steps):
        return [
            {k: v for k, v in step.items() if k != "updatedAt"} if step.get("step") == "source_import" else step
            for step in steps
        ]

    # Cycle 2 dropped; cycle 3 replays missed progress once + sends cycle 3; cycle 4 sends only cycle 4.
    assert len(out["events"]["progress"]) == 3
    assert _strip_source_import_updated_at(out["events"]["progress"][0]["steps"]) == _strip_source_import_updated_at(
        out["events"]["progress"][1]["steps"]
    )
    assert not (world.agent_dir / "progress.json").exists()
    assert out["events"]["leases"][0]["lease_seconds"] == 3600


def test_write_gate_protects_release_under_lock_and_refuses_corrupt(tmp_path):
    import threading

    state_root = tmp_path / ".openclaw-p1a"
    rel = write_gate(state_root, JOB, state="release", steps=[])
    assert rel["state"] == "release"

    # Subsequent failed / working without explicit leave_release_reason must NOT overwrite release.
    after_failed = write_gate(
        state_root, JOB, state="failed", steps=[{"step": "transcribe", "status": "failed", "failureCode": "script_empty"}]
    )
    assert after_failed == rel
    assert read_gate(state_root, JOB) == rel

    after_working = write_gate(
        state_root, JOB, state="working", steps=[{"step": "transcribe", "status": "running", "failureCode": None}]
    )
    assert after_working == rel
    assert read_gate(state_root, JOB) == rel

    # Explicit leave_release_reason allows stepping back from release.
    reverted = write_gate(
        state_root, JOB, state="working", steps=[], leave_release_reason="explicit_test_reset"
    )
    assert reverted["state"] == "working"
    assert read_gate(state_root, JOB)["state"] == "working"

    # Corrupt gate must raise GateUnreadableError and remain untouched.
    target = gate_path(state_root, JOB)
    target.write_text("{corrupt", encoding="utf-8")
    with pytest.raises(GateUnreadableError):
        write_gate(state_root, JOB, state="release", steps=[])
    assert target.read_text(encoding="utf-8") == "{corrupt"

    # Concurrent race: one thread writes release, one writes failed -> final state is always release.
    target.unlink()
    for i in range(30):
        jid = f"{JOB}_race_{i}"
        barrier = threading.Barrier(2)
        errs: list[BaseException] = []

        def _rel():
            try:
                barrier.wait(timeout=5)
                write_gate(state_root, jid, state="release", steps=[])
            except BaseException as exc:
                errs.append(exc)

        def _fail():
            try:
                barrier.wait(timeout=5)
                write_gate(
                    state_root,
                    jid,
                    state="failed",
                    steps=[{"step": "transcribe", "status": "failed", "failureCode": "script_empty"}],
                )
            except BaseException as exc:
                errs.append(exc)

        t1 = threading.Thread(target=_rel)
        t2 = threading.Thread(target=_fail)
        t1.start()
        t2.start()
        t1.join(timeout=5)
        t2.join(timeout=5)
        assert not errs, (i, errs)
        assert read_gate(state_root, jid)["state"] == "release", i


if __name__ == "__main__":
    _run_installed_scenario(json.loads(sys.argv[1]))

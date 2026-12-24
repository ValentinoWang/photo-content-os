"""Synthetic package and launchctl only. No service installation or private workspace."""
import io
import json
import os
import plistlib
import subprocess
import sys
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest

from scripts.bridge import studio_agent as agent
from scripts.bridge import studio_launchd as launch
from studio.desk import device


DEVICE = "dev_fixture"
TARGET = "https://fixture.invalid"


def test_replace_both_services_and_restore_on_bootstrap_failure(tmp_path, monkeypatch):
    manager = launch.Launchd(tmp_path)
    old = tmp_path / "com.openclaw.media.agent.plist"
    active = tmp_path / (launch.LABEL + ".plist")
    old.write_bytes(b"previous")
    loaded = {old.stem}
    reject = True

    def launchctl(argv, **options):
        assert options["timeout"] > 0
        action = argv[1]
        label = argv[2].split("/")[-1]
        code = 0
        if action == "print":
            code = 0 if label in loaded else 113
        elif action == "bootout":
            loaded.remove(label)
        elif action == "bootstrap":
            assert not loaded
            name = Path(argv[3]).stem
            if reject and name == launch.LABEL:
                code = 5
            else:
                loaded.add(name)
        return subprocess.CompletedProcess(argv, code, "state = running\n  pid = 127\n", "")

    monkeypatch.setattr(subprocess, "run", launchctl)
    binding = dict(workspace=str(tmp_path / "work"), agentDir=str(tmp_path / "pair"),
                   deviceId=DEVICE, destination=TARGET)
    args = device._args("watch", tmp_path, binding)
    with pytest.raises(OSError), manager.replace(args):
        pytest.fail("failed bootstrap must not promote a binding")
    assert loaded == {old.stem} and old.read_bytes() == b"previous" and not active.exists()
    reject = False
    for _ in range(2):
        with manager.replace(args):
            assert manager.pid() == 127
            assert loaded == {launch.LABEL}
            assert list(tmp_path.glob("*.plist")) == [active]
            item = plistlib.loads(active.read_bytes())
            assert item["RunAtLoad"] and item["KeepAlive"]
            argv = item["ProgramArguments"]
            assert argv[1:4] == ["-m", "scripts.bridge.studio_agent", "watch"]
            for key, value in (("--workspace", binding["workspace"]), ("--agent-dir", binding["agentDir"]),
                               ("--device-id", DEVICE), ("--state-dir", str(tmp_path))):
                assert argv[argv.index(key) + 1] == value
    with manager.replace(None):
        assert manager.pid() is None and not active.exists()


class FakeRemote:
    def __init__(self):
        self.progress = []
        self.leases = []
        self.online = True
        self.closed = False

    def heartbeat(self, **request):
        if not self.online:
            raise ConnectionError()
        return dict(state="online", device_id=DEVICE, api_compatible=True, catalog_compatible=True,
                    claimable_job={"job_id": "job_1"}, revision=2)

    def video_project_selection_list(self, device_id):
        return {"requests": []}

    def job_lease(self, job_id, **request):
        self.leases.append(("claim", job_id))
        return {"job": {"state": "leased"}}

    def video_progress(self, job_id, **request):
        self.progress.append((job_id, request))
        if len(self.progress) == 1:
            raise TimeoutError()
        return {"ok": True, "job": {"job_id": job_id}}

    def video_refine_resume(self, job_id, **request):
        self.leases.append(("resume", job_id))
        return {"job": {"state": "running"}}

    def close(self):
        self.closed = True


class PackageAgent:
    def __init__(self, action="idle"):
        self.action = action

    def run_once(self):
        self.remote.device_credential = "fixture-secret"
        reply = self.remote.heartbeat(device_id=DEVICE, capabilities=["video_project_selection_v1"])
        self.remote.video_project_selection_list(DEVICE)
        if self.action == "claim" and reply["claimable_job"]:
            self.remote.job_lease("job_1", expected_revision=1)
            self.remote.video_progress("job_1", expected_revision=4, steps=["editor"])
        if self.action == "resume":
            self.remote.video_refine_resume("job_1", expected_revision=6)
        return SimpleNamespace(status="stopped", active_job=None)


def test_probe_uses_injected_package_without_claiming_or_printing_secrets(tmp_path, monkeypatch):
    from scripts.bridge import openclaw_product_contract as contract

    remote = FakeRemote()
    state = dict(remote_base_url=TARGET, device_id=DEVICE, workspace=str(tmp_path), revision=1,
                 active_job=None, status="stopped", credential_ref="private")
    opts = SimpleNamespace(verb="pair", target=TARGET, state_dir=str(tmp_path), agent_dir=str(tmp_path),
                           workspace=str(tmp_path))

    def cli(argv):
        assert argv[argv.index("--agent-dir") + 1] == opts.agent_dir
        if argv[0] == "pair":
            assert argv[argv.index("--pair-code") + 1] == "fixture-code"
            print(json.dumps(dict(paired=True, device=state, credential_ref="private")))
        else:
            assert argv[:2] == ["agent", "status"]
            print(json.dumps(state))
        return 0

    def installed(options, store, confirm):
        assert store.state_dir == tmp_path and not options.live
        return PackageAgent("claim"), remote

    monkeypatch.setattr(contract, "assert_compatible", lambda **kw: None)
    monkeypatch.setitem(sys.modules, "mediapilot.cli", SimpleNamespace(main=cli))
    monkeypatch.setitem(sys.modules, "bridge.mediapilot_port", SimpleNamespace(_installed_agent=installed))
    monkeypatch.setattr(sys, "stdin", io.StringIO("fixture-code"))
    result = agent._run(opts, Event())
    assert result["deviceId"] == DEVICE and "private" not in str(result)
    assert remote.closed and not remote.leases and not remote.progress
    pulse = json.loads((tmp_path / "heartbeat.json").read_text())
    assert pulse["lastContact"] and not pulse["running"] and not pulse["canReceive"]
    remote.online = False
    with pytest.raises(ConnectionError):
        agent._watch(PackageAgent("claim"), remote, tmp_path, DEVICE, Event(), probe=True)
    assert not remote.leases


def test_idle_disconnect_claim_stop_and_restart_replay(tmp_path, monkeypatch):
    remote = FakeRemote()
    folder = tmp_path / "pair"
    binding = dict(deviceId=DEVICE, enabled=True, destination=TARGET, workspace=str(tmp_path), agentDir=str(folder))
    agent._save(tmp_path / "device" / "binding.json", binding)
    state = dict(status="stopped", refining=False)
    monkeypatch.setattr(device, "_call", lambda *a: state)
    monkeypatch.setattr(launch.Launchd, "pid", lambda self: os.getpid())
    seen = []

    class Cycle:
        def __init__(self, actions):
            self.actions = actions

        def is_set(self):
            return not self.actions

        def wait(self, interval):
            seen.append(device.device_status(tmp_path))
            self.actions.pop(0)
            if self.actions:
                remote.online = self.actions[0] != "disconnect"
                worker.action = self.actions[0]

    worker = PackageAgent()
    agent._watch(worker, remote, folder, DEVICE, Cycle(["idle", "disconnect", "claim"]))
    idle, offline, claiming = seen
    assert idle["running"] and idle["canReceive"] and idle["lastContact"]
    assert offline["running"] and not offline["canReceive"] and offline["lastContact"] == idle["lastContact"]
    assert claiming["queued"] == 1 and not claiming["canReceive"]
    pulse = json.loads((folder / "heartbeat.json").read_text())
    assert pulse["event"] == "stopped" and not pulse["running"] and pulse["leaseAction"] == "claim"
    assert not device.device_status(tmp_path)["canReceive"]
    state["refining"] = True
    agent._watch(PackageAgent("resume"), remote, folder, DEVICE, Cycle(["resume"]))
    resumed = seen[-1]
    assert resumed["refining"] and not resumed["canReceive"] and resumed["queued"] == 0
    assert remote.leases == [("claim", "job_1"), ("resume", "job_1")]
    assert len(remote.progress) == 2 and remote.progress[0] == remote.progress[1]
    assert json.loads((folder / "heartbeat.json").read_text())["leaseAction"] == "resume"
    assert not any(b"fixture-secret" in p.read_bytes() for p in folder.iterdir())


def test_stale_plist_and_second_watch_never_enter_package(tmp_path, monkeypatch):
    path = tmp_path / "device" / "binding.json"
    opts = SimpleNamespace(state_dir=str(tmp_path), workspace=str(tmp_path), target=TARGET,
                           device_id=DEVICE, agent_dir=str(tmp_path / "active"))
    binding = dict(deviceId=DEVICE, workspace=opts.workspace, destination=TARGET,
                   enabled=True, agentDir=str(tmp_path / "previous"))
    agent._save(path, binding)
    calls = []

    def entered(options, stop):
        calls.append(options.device_id)
        with pytest.raises(BlockingIOError):
            agent._run_bound(options, stop)

    monkeypatch.setattr(agent, "_run", entered)
    with pytest.raises(agent._PackageError):
        agent._run_bound(opts, Event())
    assert not calls
    agent._save(path, dict(binding, agentDir=opts.agent_dir))
    agent._run_bound(opts, Event())
    assert calls == [DEVICE]

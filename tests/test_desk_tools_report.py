"""Regression coverage for default heartbeat video_tools probing on the desk."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

from bridge import mediapilot_port as port
from video_tools import ffmpeg_capabilities as caps

ALLOWED_EVIDENCE_KINDS = frozenset({"none", "process_probe", "command_probe", "mcp_handshake", "agent_connection"})
REQUIRED_REPORT_KEYS = frozenset(
    {"deviceId", "connection", "heartbeatAt", "reportCheckedAt", "reportExpiresAt", "tools", "blockerCode"}
)
REQUIRED_TOOL_KEYS = frozenset(
    {"toolId", "displayName", "status", "reasonCode", "checkedAt", "expiresAt", "installed", "version", "evidenceKind"}
)


def _write_probe_stub(directory: Path, name: str, *, exit_code: int = 0, label: str = "7.0") -> tuple[Path, Path]:
    script = directory / name
    log = directory / f"{name}.calls"
    script.write_text(
        "#!/bin/sh\n"
        f"printf 'run\\n' >> '{log}'\n"
        f"echo '{name} version {label}'\n"
        f"exit {exit_code}\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script, log


def _parse_utc(value: str) -> datetime:
    assert isinstance(value, str) and value.endswith("Z"), value
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    assert parsed.tzinfo == timezone.utc
    return parsed


def _assert_contract_shape(report: dict, *, expected_device_id: str | None = None) -> tuple[datetime, datetime]:
    assert set(report.keys()) == REQUIRED_REPORT_KEYS
    assert report["deviceId"] == expected_device_id
    assert report["heartbeatAt"] is None
    assert report["connection"] in {"online", "unavailable", "unknown"}

    now = datetime.now(timezone.utc)
    checked = _parse_utc(report["reportCheckedAt"])
    expires = _parse_utc(report["reportExpiresAt"])
    assert checked <= now
    ttl = expires - checked
    assert timedelta(seconds=0) < ttl <= timedelta(seconds=120)
    assert ttl == timedelta(seconds=115)

    tools = report["tools"]
    assert isinstance(tools, list) and len(tools) == 1
    tool = tools[0]
    assert set(tool.keys()) == REQUIRED_TOOL_KEYS
    assert tool["toolId"] == "photo_studio"
    assert tool["displayName"] == "Photo Studio"
    assert tool["status"] == report["connection"]
    assert isinstance(tool["reasonCode"], str) and tool["reasonCode"]
    assert isinstance(tool["installed"], bool)
    assert tool["evidenceKind"] in ALLOWED_EVIDENCE_KINDS
    assert tool["checkedAt"] == report["reportCheckedAt"]
    assert tool["expiresAt"] == report["reportExpiresAt"]
    # Never fabricate editor entries or leak local filesystem paths.
    for forbidden_key in ("editor", "selectedEditing", "availableEditors", "toolChain", "studioUrl"):
        assert forbidden_key not in report
    serialized = json.dumps(report)
    for marker in ("/Users/", "/home/", "/private/", "/tmp/"):
        assert marker not in serialized
    return checked, expires


@pytest.fixture(autouse=True)
def _clear_ffmpeg_cache():
    caps._build_fingerprint.cache_clear()
    yield
    caps._build_fingerprint.cache_clear()


def test_default_report_online_caches_unchanged_binaries_and_advances_timestamps(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _, ffmpeg_log = _write_probe_stub(bin_dir, "ffmpeg", exit_code=0)
    _, ffprobe_log = _write_probe_stub(bin_dir, "ffprobe", exit_code=0)
    monkeypatch.setenv("PATH", str(bin_dir))

    first = port.build_video_tools_report(device_id="dev_fixture")
    t1_checked, t1_expires = _assert_contract_shape(first, expected_device_id="dev_fixture")
    assert first["connection"] == "online"
    assert first["blockerCode"] is None
    assert first["tools"][0]["status"] == "online"
    assert first["tools"][0]["reasonCode"] == "probe_ok"
    assert first["tools"][0]["installed"] is True
    assert first["tools"][0]["evidenceKind"] == "command_probe"

    time.sleep(0.005)
    second = port.build_video_tools_report(device_id="dev_fixture")
    t2_checked, t2_expires = _assert_contract_shape(second, expected_device_id="dev_fixture")
    assert second["connection"] == "online"
    assert t2_checked > t1_checked
    assert t2_expires > t1_expires
    # Same binary files in the same process: no repeat subprocess probe.
    assert len(ffmpeg_log.read_text(encoding="utf-8").splitlines()) == 1
    assert len(ffprobe_log.read_text(encoding="utf-8").splitlines()) == 1


def test_missing_ffmpeg_reports_unavailable_without_raising(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_probe_stub(bin_dir, "ffprobe", exit_code=0)
    monkeypatch.setenv("PATH", str(bin_dir))

    report = port.build_video_tools_report()
    _assert_contract_shape(report, expected_device_id=None)
    assert report["connection"] == "unavailable"
    assert report["blockerCode"] == "ffmpeg_missing"
    tool = report["tools"][0]
    assert tool["status"] == "unavailable"
    assert tool["reasonCode"] == "ffmpeg_missing"
    assert tool["installed"] is False
    assert tool["evidenceKind"] == "none"


def test_missing_ffprobe_reports_unavailable_without_raising(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_probe_stub(bin_dir, "ffmpeg", exit_code=0)
    monkeypatch.setenv("PATH", str(bin_dir))

    report = port.build_video_tools_report()
    _assert_contract_shape(report, expected_device_id=None)
    assert report["connection"] == "unavailable"
    assert report["blockerCode"] == "ffprobe_missing"
    tool = report["tools"][0]
    assert tool["status"] == "unavailable"
    assert tool["reasonCode"] == "ffprobe_missing"
    assert tool["installed"] is False
    assert tool["evidenceKind"] == "none"


def test_broken_ffmpeg_reports_probe_failed_and_recovers_after_repair(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    ffmpeg_bin, ffmpeg_log = _write_probe_stub(bin_dir, "ffmpeg", exit_code=1, label="broken")
    _write_probe_stub(bin_dir, "ffprobe", exit_code=0)
    monkeypatch.setenv("PATH", str(bin_dir))

    failed = port.build_video_tools_report()
    _assert_contract_shape(failed)
    assert failed["connection"] == "unavailable"
    assert failed["blockerCode"] == "ffmpeg_probe_failed"
    tool = failed["tools"][0]
    assert tool["status"] == "unavailable"
    assert tool["reasonCode"] == "ffmpeg_probe_failed"
    assert tool["installed"] is True
    assert tool["evidenceKind"] == "command_probe"

    # Failures are never cached; repairing the binary immediately recovers to online.
    _write_probe_stub(bin_dir, "ffmpeg", exit_code=0, label="7.1-fixed")
    recovered = port.build_video_tools_report()
    _assert_contract_shape(recovered)
    assert recovered["connection"] == "online"
    assert recovered["blockerCode"] is None
    assert recovered["tools"][0]["reasonCode"] == "probe_ok"
    assert len(ffmpeg_log.read_text(encoding="utf-8").splitlines()) == 2

    # Replacing a working binary with a broken one invalidates the file-identity cache.
    ffmpeg_bin.write_text("#!/bin/sh\nexit 2\n# changed size and mtime\n", encoding="utf-8")
    ffmpeg_bin.chmod(stat.S_IRWXU | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH)
    rebroken = port.build_video_tools_report()
    _assert_contract_shape(rebroken)
    assert rebroken["connection"] == "unavailable"
    assert rebroken["tools"][0]["reasonCode"] == "ffmpeg_probe_failed"


def test_broken_ffprobe_and_unreadable_or_unexpected_errors_never_raise(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_probe_stub(bin_dir, "ffmpeg", exit_code=0)
    _write_probe_stub(bin_dir, "ffprobe", exit_code=1, label="broken")
    monkeypatch.setenv("PATH", str(bin_dir))

    failed = port.build_video_tools_report()
    _assert_contract_shape(failed)
    assert failed["connection"] == "unavailable"
    assert failed["tools"][0]["reasonCode"] == "ffprobe_probe_failed"
    assert failed["tools"][0]["installed"] is True
    assert failed["tools"][0]["evidenceKind"] == "command_probe"

    # Unreadable / vanished binary path is distinct from missing.
    broken_path = str(bin_dir / "vanished-ffmpeg")
    with patch.object(shutil, "which", side_effect=lambda name: broken_path if name == "ffmpeg" else None):
        unreadable = port.build_video_tools_report()
    _assert_contract_shape(unreadable)
    assert unreadable["connection"] == "unavailable"
    assert unreadable["tools"][0]["reasonCode"] == "ffmpeg_unavailable"
    assert unreadable["tools"][0]["installed"] is False
    assert unreadable["tools"][0]["evidenceKind"] == "none"

    # Unexpected internal error never raises out of the provider.
    with patch.object(shutil, "which", side_effect=RuntimeError("boom")):
        errored = port.build_video_tools_report()
    _assert_contract_shape(errored)
    assert errored["connection"] == "unavailable"
    assert errored["blockerCode"] == "probe_error"
    assert errored["tools"][0]["reasonCode"] == "probe_error"


def test_installed_agent_attaches_default_provider_and_respects_env_override(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_probe_stub(bin_dir, "ffmpeg", exit_code=0)
    _write_probe_stub(bin_dir, "ffprobe", exit_code=0)
    monkeypatch.setenv("PATH", str(bin_dir))

    @dataclass
    class FakeState:
        device_id: str = "dev_fixture"
        remote_base_url: str = "https://fixture.invalid"
        workspace: str = str(tmp_path / "ws")

    class FakeAgent:
        def __init__(self, remote, state_store, credentials, workspace, *, provider, studio_port, runtime_factory):
            self.remote = remote
            self.video_tools_provider = None
            report_path = os.environ.get("MEDIAPILOT_VIDEO_TOOLS_REPORT")
            if report_path:
                self.video_tools_provider = lambda: json.loads(Path(report_path).read_text(encoding="utf-8"))

    fake_remote = SimpleNamespace(close=lambda: None)
    components = {
        ("cli", "_agent_store"): lambda directory: SimpleNamespace(load=FakeState),
        ("cli", "_workspace"): lambda explicit, saved: Path(saved),
        ("cli", "_provider"): lambda: None,
        ("cli", "DeviceCredentialStore"): object,
        ("cli", "RemoteClient"): lambda *a, **k: fake_remote,
        ("agent", "Agent"): FakeAgent,
    }
    opts = SimpleNamespace(agent_dir=str(tmp_path / "agent"), workspace=None, live=False, local_endpoint=False)

    monkeypatch.setattr(port, "assert_compatible", lambda **kw: None)
    monkeypatch.setattr(port, "_component", lambda mod, name: components[(mod, name)])
    monkeypatch.setattr(port, "installed_port", lambda *a, **k: {"selectionPort": object(), "runtime": object()})

    # Default: no env var -> attaches built-in probe provider.
    monkeypatch.delenv("MEDIAPILOT_VIDEO_TOOLS_REPORT", raising=False)
    agent, _ = port._installed_agent(opts, store=object(), confirmation_provider=None)
    assert callable(agent.video_tools_provider)
    payload = agent.video_tools_provider()
    _assert_contract_shape(payload, expected_device_id="dev_fixture")
    assert payload["connection"] == "online"

    # Explicit MEDIAPILOT_VIDEO_TOOLS_REPORT: keeps file-based provider and does not overwrite.
    custom_report = tmp_path / "custom_tools.json"
    custom_data = {"deviceId": "dev_fixture", "connection": "online", "tools": [{"toolId": "custom_override"}]}
    custom_report.write_text(json.dumps(custom_data), encoding="utf-8")
    monkeypatch.setenv("MEDIAPILOT_VIDEO_TOOLS_REPORT", str(custom_report))
    agent_override, _ = port._installed_agent(opts, store=object(), confirmation_provider=None)
    assert callable(agent_override.video_tools_provider)
    assert agent_override.video_tools_provider() == custom_data


def test_studio_agent_launchd_minimal_path_subprocess_finds_extra_dir_and_reports_online(tmp_path):
    extra_dir = tmp_path / "homebrew-bin"
    extra_dir.mkdir()
    _, ffmpeg_log = _write_probe_stub(extra_dir, "ffmpeg", exit_code=0)
    _, ffprobe_log = _write_probe_stub(extra_dir, "ffprobe", exit_code=0)

    state_dir = tmp_path / "state"
    agent_dir = tmp_path / "agent"
    workspace = tmp_path / "ws"
    media_root = tmp_path / "media"
    for folder in (state_dir / "device", agent_dir, workspace, media_root):
        folder.mkdir(parents=True, exist_ok=True)
    device_id = "dev_fixture"
    target = "https://fixture.invalid"
    (state_dir / "device" / "binding.json").write_text(
        json.dumps(
            {
                "enabled": True,
                "agentDir": str(agent_dir),
                "workspace": str(workspace),
                "destination": target,
                "deviceId": device_id,
            }
        ),
        encoding="utf-8",
    )
    out_file = tmp_path / "observed.json"

    driver = r"""
import json, os, signal, sys
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

repo, scripts_dir, extra_dir, state_dir, agent_dir, workspace, target, device_id, out_file = sys.argv[1:10]
sys.path[:0] = [repo, scripts_dir]

import scripts.bridge.constants as bridge_constants
import scripts.bridge.openclaw_product_contract as contract
import scripts.bridge.studio_agent as studio_agent
import bridge.mediapilot_port as mport

bridge_constants.LAUNCHD_EXTRA_PATH_DIRS = (extra_dir,)
contract.assert_compatible = lambda **kw: None
mport.assert_compatible = lambda **kw: None
mport.installed_port = lambda *a, **k: {"selectionPort": SimpleNamespace(root=None), "runtime": object()}

@dataclass
class FakeState:
    device_id: str = device_id
    remote_base_url: str = target
    workspace: str = workspace
    revision: int = 1
    active_job: object = None
    status: str = "stopped"

class FakeRemote:
    def heartbeat(self, **request):
        Path(out_file).write_text(
            json.dumps({"path": os.environ.get("PATH", ""), "video_tools": request.get("video_tools")}),
            encoding="utf-8",
        )
        return {
            "device_id": device_id,
            "state": "online",
            "api_compatible": True,
            "catalog_compatible": True,
            "revision": 2,
            "claimable_job": None,
        }
    def video_project_selection_list(self, dev):
        return {"requests": []}
    def close(self):
        pass

class FakeAgent:
    def __init__(self, remote, state_store, credentials, ws, *, provider, studio_port, runtime_factory):
        self.remote = remote
        self.studio_port = studio_port
        self.video_tools_provider = None
    def run_once(self):
        vt = self.video_tools_provider() if self.video_tools_provider else None
        self.remote.heartbeat(device_id=device_id, capabilities=["video_project_selection_v1"], video_tools=vt)
        os.kill(os.getpid(), signal.SIGTERM)
        return SimpleNamespace(status="stopped", active_job=None, last_code=None)

def cli_main(argv):
    print(json.dumps({
        "remote_base_url": target,
        "device_id": device_id,
        "workspace": workspace,
        "revision": 1,
        "active_job": None,
        "status": "stopped",
    }))
    return 0

sys.modules["mediapilot"] = SimpleNamespace()
sys.modules["mediapilot.cli"] = SimpleNamespace(
    main=cli_main,
    _agent_store=lambda directory: SimpleNamespace(load=FakeState),
    _workspace=lambda explicit, saved: Path(saved),
    _provider=lambda: None,
    DeviceCredentialStore=object,
    RemoteClient=lambda *a, **k: FakeRemote(),
)
sys.modules["mediapilot.agent"] = SimpleNamespace(Agent=FakeAgent)

sys.argv = [
    "studio_agent", "watch",
    "--state-dir", state_dir,
    "--agent-dir", agent_dir,
    "--workspace", workspace,
    "--target", target,
    "--device-id", device_id,
]
raise SystemExit(studio_agent.main())
"""
    minimal_path = "/usr/bin:/bin:/usr/sbin:/sbin"
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in {"PATH", "MEDIAPILOT_VIDEO_TOOLS_REPORT", "PYTHONPATH"}
    }
    env["PATH"] = minimal_path
    env["LOCAL_MEDIA_ROOT"] = str(media_root)

    done = subprocess.run(
        [
            sys.executable,
            "-c",
            driver,
            str(ROOT),
            str(ROOT / "scripts"),
            str(extra_dir),
            str(state_dir),
            str(agent_dir),
            str(workspace),
            target,
            device_id,
            str(out_file),
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert done.returncode == 0, (done.stdout, done.stderr)
    observed = json.loads(out_file.read_text(encoding="utf-8"))
    assert observed["path"] == f"{minimal_path}:{extra_dir}"
    report = observed["video_tools"]
    _assert_contract_shape(report, expected_device_id=device_id)
    assert report["connection"] == "online"
    assert report["blockerCode"] is None
    assert report["tools"][0]["status"] == "online"
    assert report["tools"][0]["reasonCode"] == "probe_ok"
    assert report["tools"][0]["evidenceKind"] == "command_probe"
    system_has_ffmpeg = any((Path(d) / "ffmpeg").is_file() for d in minimal_path.split(os.pathsep))
    if not system_has_ffmpeg:
        assert len(ffmpeg_log.read_text(encoding="utf-8").splitlines()) == 1
    system_has_ffprobe = any((Path(d) / "ffprobe").is_file() for d in minimal_path.split(os.pathsep))
    if not system_has_ffprobe:
        assert len(ffprobe_log.read_text(encoding="utf-8").splitlines()) == 1


def test_ensure_launchd_path_skips_missing_and_existing_dirs_without_mutating_path(tmp_path, monkeypatch):
    from scripts.bridge import studio_agent

    existing_a = tmp_path / "existing-a"
    existing_b = tmp_path / "existing-b"
    existing_a.mkdir()
    existing_b.mkdir()
    not_a_dir = tmp_path / "plain-file"
    not_a_dir.write_text("x", encoding="utf-8")
    missing_dir = tmp_path / "does-not-exist"

    original = f"/usr/bin:{existing_a}/:/bin"
    monkeypatch.setenv("PATH", original)
    # Missing dir, non-directory file, and already-present dir (ignoring trailing slash) leave PATH untouched.
    result = studio_agent._ensure_launchd_path((str(missing_dir), str(not_a_dir), str(existing_a)))
    assert result == original
    assert os.environ["PATH"] == original

    # Only genuinely new existing dir is appended at the end; existing order stays intact and no duplicates are added.
    updated = studio_agent._ensure_launchd_path((str(existing_a), str(missing_dir), str(existing_b), str(existing_b)))
    assert updated == f"/usr/bin:{existing_a}/:/bin:{existing_b}"
    assert os.environ["PATH"] == updated

    # Unset PATH stays unset when no candidate dir exists.
    monkeypatch.delenv("PATH", raising=False)
    assert studio_agent._ensure_launchd_path((str(missing_dir),)) == ""
    assert "PATH" not in os.environ


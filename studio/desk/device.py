"""Studio controls one binding. Only the package subprocess handles device credentials."""
from __future__ import annotations

import json
import re
import subprocess
import tempfile
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from scripts.bridge.studio_launchd import ROOT, Launchd, command
from scripts.media import read_json_object, utc_now_datetime, write_json_atomic
from scripts.runtime_paths import local_media_root
from studio.desk.sessions import DeskError, _locked


def _offline():
    return DeskError(503, "device_offline", "暂时无法确认策划台连接状态。")


def _grant():
    return DeskError(403, "grant_required", "请先在策划台授权这台电脑。")


def _destination(target):
    if not isinstance(target, str) or not target.isprintable():
        raise ValueError("invalid destination")
    parsed = urlsplit(target)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or parsed.path not in ("", "/") or parsed.query or parsed.fragment
            or not re.fullmatch(r"[A-Za-z0-9.-]+(:[0-9]+)?", parsed.netloc)):
        raise ValueError("invalid destination")
    return "https://" + parsed.netloc


def _read(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return None
    return read_json_object(path, error=ValueError)


@contextmanager
def _binding(state_dir):
    try:
        root = Path(state_dir).expanduser().resolve()
        path = root / "device" / "binding.json"
        with _locked(path):
            current = _read(path)
            if current is not None:
                if (not Path(current["agentDir"]).is_absolute() or not Path(current["workspace"]).is_absolute()
                        or _destination(current["destination"]) != current["destination"]
                        or not re.fullmatch(r"dev_[\w-]{1,120}", current["deviceId"], re.ASCII)
                        or type(current["enabled"]) is not bool):
                    raise ValueError("invalid binding")
            yield root, path, current
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        raise _offline() from exc


def _args(verb, root, binding):
    argv = command(verb, root, binding["agentDir"], binding["workspace"])
    argv.extend(["--target", binding["destination"]])
    if verb != "pair":
        argv.extend(["--device-id", binding["deviceId"]])
    return argv


def _call(verb, root, binding, grant=None):
    args = _args(verb, root, binding)
    if verb == "revoke" and grant is not None:
        if not isinstance(grant, str) or not grant.strip():
            raise _grant()
        args.append("--configure-session")
    result = subprocess.run(args, cwd=ROOT, input=grant or "", capture_output=True,
                            text=True, encoding="utf-8", timeout=60, check=False)
    if result.returncode == 3:
        raise _grant()
    if result.returncode:
        reason = result.stderr.strip()
        if reason not in {"package_incompatible", "catalog_mismatch", "state_unavailable", "state_invalid",
                          "credential_read_failed", "credential_store_unavailable", "probe_failed",
                          "request_failed", "remote_unavailable", "remote_rejected", "binding_mismatch"}:
            reason = "unknown"
        raise _offline() from RuntimeError(f"{verb} exited {result.returncode}: {reason}")
    data = json.loads(result.stdout)
    if (not isinstance(data, dict) or data["destination"] != binding["destination"]
            or not re.fullmatch(r"dev_[\w-]{1,120}", data["deviceId"], re.ASCII)
            or data["deviceId"] != binding.get("deviceId", data["deviceId"])
            or data["status"] not in {"running", "stopped", "blocked", "revoked"}
            or type(data["refining"]) is not bool):
        raise ValueError("invalid device reply")
    return data


def _status(binding, state, pid):
    if binding is None:
        return dict(destination=None, enabled=False, running=False, lastContact=None, canReceive=False, refining=False, queued=0)
    folder = Path(binding["agentDir"])
    pulse = _read(folder / "heartbeat.json")
    pending = _read(folder / "progress.json")
    if pending is not None and (pending["deviceId"] != binding["deviceId"]
                                or not isinstance(pending["request"], dict) or not pending["job"]):
        raise ValueError("invalid pending progress")
    last, ready = None, False
    if pulse is not None:
        last = pulse["lastContact"]
        if (pulse["deviceId"] != binding["deviceId"] or type(pulse["pid"]) is not int
                or type(pulse["canReceive"]) is not bool or type(pulse["running"]) is not bool):
            raise ValueError("invalid heartbeat")
        if last is not None:
            age = (utc_now_datetime() - datetime.fromisoformat(last)).total_seconds()
            ready = pulse["pid"] == pid and pulse["running"] and pulse["canReceive"] and 0 <= age <= 90
    running = binding["enabled"] and pid is not None
    return dict(destination=binding["destination"], enabled=binding["enabled"], running=running, lastContact=last,
                canReceive=running and ready and state["status"] == "stopped" and not state["refining"]
                and pending is None, refining=state["refining"], queued=int(pending is not None))


def device_status(state_dir: Path):
    with _binding(state_dir) as (root, _, binding):
        if binding is None:
            return _status(None, None, None)
        return _status(binding, _call("status", root, binding), Launchd().pid())


def _activate(root, path, binding, state):
    service = Launchd()
    args = _args("watch", root, binding) if binding["enabled"] else None
    with service.replace(args):
        status = _status(binding, state, service.pid() if args else None)
        write_json_atomic(path, binding, mode=0o600, fsync=True, random_temp=True, cleanup="always")
    return status


def pair_device(state_dir: Path, *, target: str, isolatedState=None, deviceGrant=None, workspace=None):
    """A fresh package directory stays in place after promotion, including its revision and journals."""
    if not isinstance(deviceGrant, str) or not deviceGrant.strip():
        raise _grant()
    with _binding(state_dir) as (root, path, old):
        destination = _destination(target)
        base = Path(isolatedState or path.parent).expanduser().resolve()
        base.mkdir(mode=0o700, parents=True, exist_ok=True)
        work = Path(workspace or local_media_root() / "agent-workspace").expanduser().resolve()
        work.mkdir(parents=True, exist_ok=True)
        candidate = dict(destination=destination, workspace=str(work), enabled=old is None or old["enabled"],
                         agentDir=tempfile.mkdtemp(prefix="pair-", dir=base))
        state = _call("pair", root, candidate, deviceGrant.strip())
        candidate["deviceId"] = state["deviceId"]
        if state["status"] != "stopped" or not _status(candidate, state, None)["lastContact"]:
            raise _offline()
        return _activate(root, path, candidate, state)


def control_agent(state_dir: Path, *, verb: str, deviceGrant=None):
    with _binding(state_dir) as (root, path, binding):
        if binding is None:
            raise _grant()
        if verb in {"revoke", "unpair"}:
            with Launchd().replace(None):
                if _call("revoke", root, binding, deviceGrant)["revoked"] is not True:
                    raise _offline()
                path.unlink()
            return _status(None, None, None)
        if verb not in {"start", "stop", "restart"}:
            raise ValueError("unknown agent verb")
        state = _call("status", root, binding)
        if verb != "stop" and state["status"] == "revoked":
            raise _grant()
        return _activate(root, path, dict(binding, enabled=verb != "stop"), state)

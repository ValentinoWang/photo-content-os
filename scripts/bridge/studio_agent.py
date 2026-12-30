"""Short package commands and the launchd entry point. No web or local agent tokens."""
from __future__ import annotations

import argparse
import io
import json
import os
import signal
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from threading import Event

from scripts.media import read_json_object, utc_now_iso, write_json_atomic

_SCRIPTS_ROOT_DIR = str(Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_ROOT_DIR)

from media_ops.first_cut_gate import FirstCutPending, GateUnreadableError, merge_gate_steps, read_gate  # noqa: E402
from . import constants as _bridge_constants  # noqa: E402

FIRST_CUT_LEASE_SECONDS = 3600


def _ensure_launchd_path(extra_dirs: tuple[str, ...] | None = None) -> str:
    """Append existing standard tool directories missing from PATH without reordering."""
    dirs = _bridge_constants.LAUNCHD_EXTRA_PATH_DIRS if extra_dirs is None else extra_dirs
    current = os.environ.get("PATH", "")
    entries = [entry for entry in current.split(os.pathsep) if entry] if current else []
    normalized = {os.path.normpath(entry) for entry in entries}
    added = []
    for raw in dirs:
        if not raw:
            continue
        norm = os.path.normpath(raw)
        if norm in normalized:
            continue
        try:
            exists = Path(raw).is_dir()
        except OSError:
            exists = False
        if exists:
            added.append(raw)
            normalized.add(norm)
    if added:
        updated = os.pathsep.join([*entries, *added]) if entries else os.pathsep.join(added)
        os.environ["PATH"] = updated
        return updated
    return current


class _PackageError(Exception):
    def __init__(self, code):
        self.code = code


class _Deferred(Exception):
    """Pause this cycle without turning a transport interruption into a failed render."""


def _save(path, data):
    write_json_atomic(path, data, random_temp=True, mode=0o600, cleanup="always", fsync=True)


class _ObservedRemote:
    """Keep package ownership of authorization, job selection, leases and result journals."""

    def __init__(self, remote, folder, device, probe, *, gate_root=None):
        self.remote, self.probe, self.gate_root = remote, probe, Path(gate_root) if gate_root is not None else None
        self.path = folder / "heartbeat.json"
        self.pending = folder / "progress.json"
        try:
            self.path.lstat()
        except FileNotFoundError:
            self.pulse = dict(deviceId=device, lastContact=None)
        else:
            self.pulse = read_json_object(self.path, error=ValueError)
            if self.pulse["deviceId"] != device:
                raise ValueError("heartbeat identity mismatch")
        self.pulse.update(pid=os.getpid(), canReceive=False, running=not probe)
        self.accepted = False

    def __getattr__(self, name):
        return getattr(self.remote, name)

    def _credential(self, value):
        self.remote.device_credential = value

    device_credential = property(fset=_credential)

    def record(self, **changes):
        self.pulse.update(changes)
        _save(self.path, self.pulse)

    def heartbeat(self, **request):
        reply = self.remote.heartbeat(**request)
        self.accepted = (reply.get("device_id") == self.pulse["deviceId"] == request["device_id"]
                         and reply.get("state") == "online" and reply.get("api_compatible") is True
                         and reply.get("catalog_compatible") is True
                         and "video_project_selection_v1" in request["capabilities"])
        if self.accepted:
            self.record(lastContact=utc_now_iso(), canReceive=False)
        # The package saves the returned revision. A probe must never take work.
        return dict(reply, claimable_job=None) if self.probe else reply

    def video_project_selection_list(self, device_id):
        if self.probe:
            return {"requests": []}
        # Agent calls this after saving the heartbeat revision and before polling jobs.
        try:
            self.pending.lstat()
        except FileNotFoundError:
            pass
        else:
            item = read_json_object(self.pending, error=ValueError)
            if item["deviceId"] != device_id:
                raise ValueError("progress identity mismatch")
            self._send(item)
        return self.remote.video_project_selection_list(device_id)

    def video_progress(self, job_id, **request):
        if self.gate_root is not None:
            try:
                gate = read_gate(self.gate_root, job_id)
            except GateUnreadableError:
                self.record(gateUnreadable=True, gateError="first_cut_gate_unreadable")
            else:
                if gate is not None:
                    self.record(gateUnreadable=False, gateError=None)
                    if gate["steps"]:
                        request = dict(request, steps=merge_gate_steps(request.get("steps"), gate["steps"]))
        item = dict(job=job_id, request=request, deviceId=self.pulse["deviceId"])
        _save(self.pending, item)
        return self._send(item)

    def _send(self, item):
        try:
            result = self.remote.video_progress(item["job"], **item["request"])
        except Exception as exc:
            if isinstance(exc, OSError) or getattr(exc, "retryable", False):
                raise _Deferred from exc
            if getattr(exc, "status", None) in {400, 403, 404, 409, 422}:
                self.pending.replace(self.pending.with_name("progress-rejected.json"))
                self.record(event="progress_rejected", canReceive=False)
            raise
        if result.get("ok") is not True or result.get("job", {}).get("job_id") != item["job"]:
            raise _Deferred
        self.pending.unlink()
        return result

    def job_lease(self, *args, **kwargs):
        kwargs["lease_seconds"] = FIRST_CUT_LEASE_SECONDS
        result = self.remote.job_lease(*args, **kwargs)
        self.record(lastLease=utc_now_iso(), leaseAction="claim")
        return result

    def video_refine_resume(self, *args, **kwargs):
        result = self.remote.video_refine_resume(*args, **kwargs)
        if result["job"]["state"] == "running":
            self.record(lastLease=utc_now_iso(), leaseAction="resume")
        return result


def _watch(agent, remote, folder, device_id, stop, *, probe=False):
    gate_root = getattr(getattr(agent, "studio_port", None), "root", None)
    observed = _ObservedRemote(remote, folder, device_id, probe, gate_root=gate_root)
    agent.remote = observed
    observed.record()
    try:
        while not stop.is_set():
            observed.accepted = False
            try:
                state = agent.run_once()
                online = observed.accepted and state.status != "blocked"
                if probe:
                    if not online:
                        raise _PackageError(state.last_code or "probe_failed")
                    return
                observed.record(canReceive=online and not state.active_job,
                                event="heartbeat" if online else "offline",
                                gateUnreadable=False, gateError=None)
            except FirstCutPending as exc:
                if probe:
                    return
                observed.record(
                    canReceive=False,
                    event="waiting_first_cut",
                    gateUnreadable=bool(exc.unreadable),
                    gateError="first_cut_gate_unreadable" if exc.unreadable else None,
                )
            except (_Deferred, ConnectionError, TimeoutError):
                if probe:
                    raise
                observed.record(canReceive=False, event="offline")
            stop.wait(30)
    finally:
        observed.record(running=False, canReceive=False, event="probe" if probe else "stopped")


def _cli(main, opts, *args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main([*args, "--agent-dir", opts.agent_dir, "--json"])
    if code:
        error = json.loads(err.getvalue())["error"]["code"]
        if error in {"invalid_pair_code", "session_not_configured", "credential_not_found"}:
            raise _PackageError("grant_required")
        raise _PackageError(error)
    return json.loads(out.getvalue())


def _run(opts, stop):
    from importlib import import_module
    from scripts.bridge.openclaw_product_contract import assert_compatible

    assert_compatible(require_cloud_platform=True)
    package_main = import_module("mediapilot.cli").main

    if opts.verb == "pair":
        reply = _cli(package_main, opts, "pair", "--base-url", opts.target, "--pair-code", sys.stdin.read(),
                     "--workspace", opts.workspace, "--device-label", "制作台")
        if reply["paired"] is not True:
            raise RuntimeError("pair rejected")
        opts.device_id = reply["device"]["device_id"]
    state = _cli(package_main, opts, "agent", "status")
    if (not opts.device_id or state["device_id"] != opts.device_id or state["remote_base_url"] != opts.target
            or state["workspace"] != opts.workspace or type(state["revision"]) is not int):
        raise _PackageError("binding_mismatch")
    if opts.verb in {"pair", "watch"}:
        from bridge.mediapilot_port import _installed_agent
        from studio.project_store import ProjectStore

        if state["status"] == "revoked" or (opts.verb == "pair" and state["active_job"] is not None):
            raise ValueError("binding unavailable")
        opts.local_endpoint = opts.live = False
        agent, remote = _installed_agent(opts, ProjectStore(Path(opts.state_dir)), None)
        try:
            _watch(agent, remote, Path(opts.agent_dir), opts.device_id, stop, probe=opts.verb == "pair")
        finally:
            remote.close()
    if opts.verb == "revoke":
        if state["status"] != "revoked" and opts.configure_session:
            # The package consumes the optional owner grant directly from stdin.
            configured = _cli(package_main, opts, "session", "configure")
            if configured["configured"] is not True:
                raise _PackageError("grant_required")
        reply = _cli(package_main, opts, "device", "revoke", "--base-url", opts.target,
                     "--expected-revision", str(state["revision"]))
        if reply["device_id"] != opts.device_id or not (reply.get("revoked_at") or reply.get("revoked") is True):
            raise RuntimeError("revoke not confirmed")
    job = state["active_job"]
    return dict(destination=opts.target, deviceId=opts.device_id, status=state["status"],
                refining=job is not None and job["state"] == "waiting_manual_refine", revoked=opts.verb == "revoke")


def _run_bound(opts, stop):
    # Wait for activation to commit before consuming work. A stale plist must fail closed.
    import fcntl
    from studio.desk.sessions import _locked

    folder = Path(opts.state_dir) / "device"
    with (folder / "watch.lock").open("a+b") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        path = folder / "binding.json"
        with _locked(path):
            binding = read_json_object(path, error=ValueError)
            if (binding["enabled"] is not True or binding["agentDir"] != opts.agent_dir
                    or binding["workspace"] != opts.workspace or binding["destination"] != opts.target
                    or binding["deviceId"] != opts.device_id):
                raise _PackageError("binding_mismatch")
        return _run(opts, stop)


def main():
    _ensure_launchd_path()
    parser = argparse.ArgumentParser()
    parser.add_argument("verb", choices=("pair", "status", "watch", "revoke"))
    for name in ("agent-dir", "state-dir", "workspace", "target", "device-id"):
        parser.add_argument("--" + name, required=name != "device-id")
    parser.add_argument("--configure-session", action="store_true")
    opts = parser.parse_args()
    stop = Event()
    if opts.verb == "watch":
        signal.signal(signal.SIGTERM, lambda *_: stop.set())
        signal.signal(signal.SIGINT, lambda *_: stop.set())
    try:
        result = _run_bound(opts, stop) if opts.verb == "watch" else _run(opts, stop)
    except Exception as exc:
        code = getattr(exc, "code", "unknown")
        if code == "grant_required":
            return 3
        print(code if isinstance(code, str) and code.isidentifier() else "unknown", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

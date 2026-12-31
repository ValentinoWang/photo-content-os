"""Boundary for the optional MediaPilot wheel. Import it only on device operations."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from importlib import import_module, metadata
from inspect import signature
import os
from pathlib import Path
import shutil
from typing import Any, Callable, Mapping

from bridge.openclaw_product_contract import ProductContractError, assert_compatible
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from studio.project_store import ProjectStore
    from scripts.json_types import JsonRecord, JsonValue


def _probe_media_binary(executable: str) -> tuple[bool, str | None, bool, str]:
    """Check one media binary via ffmpeg_capabilities; failures stay uncached."""
    from video_tools.ffmpeg_capabilities import FFmpegCapabilityError, _build_fingerprint, _identity

    found = shutil.which(executable)
    if not found:
        return False, f"{executable}_missing", False, "none"
    try:
        binary_id = _identity(found)
    except FFmpegCapabilityError:
        return False, f"{executable}_unavailable", False, "none"
    try:
        _build_fingerprint(binary_id)
    except FFmpegCapabilityError:
        return False, f"{executable}_probe_failed", True, "command_probe"
    return True, None, True, "command_probe"


def build_video_tools_report(*, device_id: str | None = None) -> JsonRecord:
    """Build a fresh UTC video_tools report by probing local ffmpeg and ffprobe.

    Never raises so Agent heartbeats cannot fail on an unhandled probe error.
    """
    ttl_seconds = 115
    normalized_device_id = device_id if isinstance(device_id, str) and device_id else None
    status = "online"
    reason_code = "probe_ok"
    installed = True
    version: str | None = "1"
    evidence_kind = "command_probe"
    blocker_code: str | None = None
    try:
        for binary in ("ffmpeg", "ffprobe"):
            ok, reason, binary_installed, evidence = _probe_media_binary(binary)
            if not ok:
                status = "unavailable"
                reason_code = reason or f"{binary}_probe_failed"
                installed = binary_installed
                version = None
                evidence_kind = evidence
                blocker_code = reason_code
                break
    except Exception:
        status = "unavailable"
        reason_code = "probe_error"
        installed = False
        version = None
        evidence_kind = "none"
        blocker_code = "probe_error"

    now = datetime.now(timezone.utc)
    checked_at = now.isoformat().replace("+00:00", "Z")
    expires_at = (now + timedelta(seconds=ttl_seconds)).isoformat().replace("+00:00", "Z")
    return {
        "deviceId": normalized_device_id,
        "connection": status,
        "heartbeatAt": None,
        "reportCheckedAt": checked_at,
        "reportExpiresAt": expires_at,
        "tools": [
            {
                "toolId": "photo_studio",
                "displayName": "Photo Studio",
                "status": status,
                "reasonCode": reason_code,
                "checkedAt": checked_at,
                "expiresAt": expires_at,
                "installed": installed,
                "version": version,
                "evidenceKind": evidence_kind,
            }
        ],
        "blockerCode": blocker_code,
    }


def _component(module: str, name: str) -> JsonValue:
    try:
        component = getattr(import_module(f"mediapilot.{module}"), name)
    except (ImportError, AttributeError, OSError) as exc:
        raise ProductContractError("package_incompatible", f"{module}.{name}") from exc
    if not callable(component):
        raise ProductContractError("package_incompatible", f"{module}.{name}")
    return component


def _capabilities() -> list[str]:
    agent = _component("agent", "Agent")
    try:
        signature(agent).bind(None, None, None, None, provider=None, studio_port=None, runtime_factory=None)
        capability = import_module("mediapilot.photo_project_selection").CAPABILITY
    except (ImportError, AttributeError, TypeError, ValueError) as exc:
        raise ProductContractError("package_incompatible", "agent_injection_unavailable") from exc
    if capability != "video_project_selection_v1":
        raise ProductContractError("package_incompatible", "selection_unavailable")
    refine = _component("photo_refine_resume", "RefinePort")
    for method in ("refine_status", "read_refined_candidate"):
        if not callable(getattr(refine, method, None)):
            raise ProductContractError("package_incompatible", method)
    _component("pipeline_runtime", "PipelineRuntime")
    _component("pipeline_runtime", "RuntimeOutcome")
    _component("node_registry", "NodeRegistry")
    _component("node_registry", "NodeExecutionError")
    _component("remote_client", "RemoteError")
    return [capability]


def installed_port(store: ProjectStore, *, device_id: str, workspace: Path,
                   callbacks: Mapping[str, Callable] | None = None,
                   wheel_metadata: metadata.Distribution | None = None, provider: str | None = None,
                   live: bool = False, media_root: Path | None = None) -> JsonRecord:
    """Bind the Agent's StudioPort (including authorized returns) and RuntimeFactory."""
    verified = assert_compatible(wheel_metadata=wheel_metadata)
    capabilities = _capabilities()
    from media_ops.media_project_selection import StudioConfirmationStore, StudioSelectionPort
    from bridge.openclaw_video_execution import installed_runtime_factory

    hooks = dict(callbacks or {})
    for name, hook in hooks.items():
        if name not in {"confirm", "refine_status", "read_refined_candidate"} or not callable(hook):
            raise ProductContractError("package_incompatible", "callback_unavailable")
    port = StudioSelectionPort(store, device_id=device_id, workspace=workspace,
                               confirm=hooks.pop("confirm", None), media_root=media_root)
    if not callbacks or "confirm" not in callbacks:
        port.confirm = StudioConfirmationStore(port.root).provider
    for name, hook in hooks.items():
        setattr(port, name, hook)
    for name in ("select_project", "stage_handoff", "refine_status", "read_refined_candidate"):
        if not callable(getattr(port, name, None)):
            raise ProductContractError("package_incompatible", name)
    runtime = installed_runtime_factory(store, device_id=device_id, provider=provider, live=live, media_root=media_root)
    return {"version": verified.package_version, "capabilities": capabilities,
            "selectionPort": port, "runtime": runtime}


def _installed_agent(opts, store, confirmation_provider):
    """Only 0.3.0's CLI state, workspace and provider helpers are private."""
    assert_compatible()
    state_store = _component("cli", "_agent_store")(opts.agent_dir)
    state = state_store.load()
    if not state.remote_base_url or not state.device_id:
        raise ProductContractError("agent_not_paired")
    workspace = _component("cli", "_workspace")(opts.workspace, state.workspace)
    provider = _component("cli", "_provider")()
    hooks = {"confirm": confirmation_provider} if confirmation_provider is not None else {}
    ports = installed_port(store, device_id=state.device_id, workspace=workspace,
                           provider=provider, live=opts.live, callbacks=hooks)
    credentials = _component("cli", "DeviceCredentialStore")()
    remote = _component("cli", "RemoteClient")(state.remote_base_url, local_endpoint_enabled=opts.local_endpoint)
    try:
        agent = _component("agent", "Agent")(remote, state_store, credentials, workspace, provider=provider,
                                              studio_port=ports["selectionPort"], runtime_factory=ports["runtime"])
    except Exception:
        remote.close()
        raise
    if not os.environ.get("MEDIAPILOT_VIDEO_TOOLS_REPORT") and getattr(agent, "video_tools_provider", None) is None:
        device_id = state.device_id
        agent.video_tools_provider = lambda: build_video_tools_report(device_id=device_id)
    return agent, remote

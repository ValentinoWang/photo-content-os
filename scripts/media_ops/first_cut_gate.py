"""First-cut gate file shared between Studio and the installed MediaPilot Agent (S02c)."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import stat
import sys
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from typing import Literal, TypedDict
    from scripts.json_types import JsonValue

    StepName = Literal['transcribe', 'editor']

    StepStatus = Literal['waiting', 'running', 'completed', 'blocked', 'failed']

    GateState = Literal["working", "ready", "failed", "release"]

    class GateStep(TypedDict):
        step: StepName
        status: StepStatus
        updatedAt: str
        failureCode: str | None

    class Gate(TypedDict):
        jobId: str
        state: GateState
        steps: list[GateStep]
        updatedAt: str

_SCRIPTS_ROOT_DIR = str(Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_ROOT_DIR)

from atomic_write import write_json_atomic  # noqa: E402
from media import utc_now_iso  # noqa: E402

GATE_STATES = frozenset({"working", "ready", "failed", "release"})
GATE_STEPS = frozenset({"transcribe", "editor"})
GATE_STATUSES = frozenset({"waiting", "running", "completed", "blocked", "failed"})
_JOB_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}")
_STEP_KEYS = frozenset({"step", "status", "updatedAt", "failureCode"})


class FirstCutPending(Exception):
    """Pause the Agent cycle while Studio prepares the first cut.

    Inherits only from ``Exception`` so the installed ``mediapilot`` package
    (which catches ``RemoteError``, ``OSError``, ``ValueError``, ``KeyError``,
    ``TypeError`` and ``AgentError``) lets it escape to the outer watch loop.
    """

    def __init__(self, reason: str = "waiting_first_cut", *, unreadable: bool = False) -> None:
        super().__init__(reason)
        self.reason = reason
        self.unreadable = unreadable


class GateUnreadableError(Exception):
    """Raised when an existing first-cut gate file cannot be read or validated."""

    def __init__(self, code: str = "first_cut_gate_unreadable") -> None:
        super().__init__(code)
        self.code = code


def _validate_job_id(job_id: JsonValue) -> str:
    if not isinstance(job_id, str) or not _JOB_ID.fullmatch(job_id):
        raise ValueError("invalid job_id")
    return job_id


def gate_path(state_root: Path | str, job_id: str) -> Path:
    """Path to the gate file under ``<media_root>/.openclaw-p1a/first-cuts/``."""
    _validate_job_id(job_id)
    digest = hashlib.sha256(job_id.encode("utf-8")).hexdigest()[:32]
    return Path(state_root) / "first-cuts" / f"{digest}.json"


def _normalize_step(item: JsonValue | GateStep, *, default_updated_at: str | None) -> GateStep:
    if not isinstance(item, Mapping):
        raise ValueError("step must be a mapping")
    step = item.get("step")
    status = item.get("status")
    if step not in GATE_STEPS:
        raise ValueError(f"invalid gate step: {step!r}")
    if status not in GATE_STATUSES:
        raise ValueError(f"invalid gate status: {status!r}")
    updated_at = item.get("updatedAt")
    if updated_at is None:
        if default_updated_at is None:
            raise ValueError("step updatedAt missing")
        updated_at = default_updated_at
    if not isinstance(updated_at, str) or not updated_at:
        raise ValueError("step updatedAt must be a non-empty string")
    failure_code = item.get("failureCode")
    if failure_code is not None and not isinstance(failure_code, str):
        raise ValueError("step failureCode must be a string or None")
    return {
        "step": cast("StepName", step),
        "status": cast("StepStatus", status),
        "updatedAt": updated_at,
        "failureCode": failure_code,
    }


@contextmanager
def _gate_lock(target: Path):
    target.parent.mkdir(parents=True, exist_ok=True)
    lock_path = target.parent / f".{target.name}.lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            os.fchmod(fd, 0o600)
        except OSError:
            pass
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def write_gate(
    state_root: Path | str,
    job_id: str,
    *,
    state: GateState,
    steps: Sequence[GateStep],
    leave_release_reason: str | None = None,
) -> Gate:
    """Atomically write a validated first-cut gate file with mode 0600.

    Reads and writes under the same per-job lock. An existing ``release`` gate
    is preserved unless ``leave_release_reason`` is explicitly provided, and an
    unreadable gate raises ``GateUnreadableError`` without being overwritten.
    Returns the gate state actually left on disk.
    """
    valid_job_id = _validate_job_id(job_id)
    if state not in GATE_STATES:
        raise ValueError(f"invalid gate state: {state!r}")
    if isinstance(steps, (str, bytes)) or not isinstance(steps, Sequence):
        raise ValueError("steps must be a sequence")
    now = utc_now_iso()
    payload: Gate = {
        "jobId": valid_job_id,
        "state": state,
        "steps": [_normalize_step(item, default_updated_at=now) for item in steps],
        "updatedAt": now,
    }
    target = gate_path(state_root, valid_job_id)
    allow_leave_release = isinstance(leave_release_reason, str) and bool(leave_release_reason.strip())
    with _gate_lock(target):
        current = read_gate(state_root, valid_job_id)
        if current is not None and current["state"] == "release" and state != "release" and not allow_leave_release:
            return current
        write_json_atomic(
            target,
            payload,
            ensure_ascii=False,
            sort_keys=True,
            allow_nan=False,
            random_temp=True,
            mode=0o600,
            cleanup="always",
            fsync=True,
        )
        return payload


def read_gate(state_root: Path | str, job_id: str) -> Gate | None:
    """Read and validate one first-cut gate file.

    Returns ``None`` only when the file genuinely does not exist. Any read
    error, symlink, bad JSON or schema mismatch raises ``GateUnreadableError``.
    """
    try:
        valid_job_id = _validate_job_id(job_id)
    except ValueError as exc:
        raise GateUnreadableError("first_cut_gate_unreadable") from exc
    target = gate_path(state_root, valid_job_id)
    try:
        info = target.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise GateUnreadableError("first_cut_gate_unreadable") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise GateUnreadableError("first_cut_gate_unreadable")
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise GateUnreadableError("first_cut_gate_unreadable") from exc
    if not isinstance(data, dict):
        raise GateUnreadableError("first_cut_gate_unreadable")
    if data.get("jobId") != valid_job_id:
        raise GateUnreadableError("first_cut_gate_unreadable")
    if data.get("state") not in GATE_STATES:
        raise GateUnreadableError("first_cut_gate_unreadable")
    updated_at = data.get("updatedAt")
    if not isinstance(updated_at, str) or not updated_at:
        raise GateUnreadableError("first_cut_gate_unreadable")
    raw_steps = data.get("steps")
    if not isinstance(raw_steps, list):
        raise GateUnreadableError("first_cut_gate_unreadable")
    steps: list[GateStep] = []
    for item in raw_steps:
        if not isinstance(item, dict) or set(item.keys()) != _STEP_KEYS:
            raise GateUnreadableError("first_cut_gate_unreadable")
        try:
            steps.append(_normalize_step(item, default_updated_at=None))
        except ValueError as exc:
            raise GateUnreadableError("first_cut_gate_unreadable") from exc
    return {
        "jobId": valid_job_id,
        "state": data["state"],
        "steps": steps,
        "updatedAt": updated_at,
    }


def merge_gate_steps(existing: Sequence[JsonValue | GateStep] | None, gate_steps: Sequence[GateStep]) -> list[JsonValue | GateStep]:
    """Merge gate steps into request steps, letting gate steps override same-named entries."""
    result = list(existing) if existing else []
    index_by_name: dict[str, int] = {}
    for idx, item in enumerate(result):
        if isinstance(item, Mapping) and isinstance(step_name := item.get("step"), str):
            index_by_name[step_name] = idx
    for step in gate_steps:
        name = step.get("step")
        copied = step.copy()
        if isinstance(name, str) and name in index_by_name:
            result[index_by_name[name]] = copied
        else:
            if isinstance(name, str):
                index_by_name[name] = len(result)
            result.append(copied)
    return result

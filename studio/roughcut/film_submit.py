"""Finalize local film versions and hand off eligible versions back to the planner."""
from __future__ import annotations
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue
    from studio.routes import RequestContext
    from studio.server import StudioApplication


import fcntl
import hashlib
import json
import logging
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from bridge.openclaw_product_contract import ProductContractError
from media_ops.media_project_selection import (
    RefineRun,
    SelectionError,
    delivered_context,
    read_agent_capability,
    selection_root,
)
from scripts.atomic_write import write_json_atomic
from scripts.media import file_sha256
from studio._project_paths import ProjectStoreError
from studio.desk.runtime import current_execution
from studio.direct.deliver import (
    _terminal_failure_message,
    direct_deliver_state,
    has_direct_deliver,
    submit_direct,
)
from studio.direct.handoff_contract import has_delivered_record, read_delivered_handoff
from studio.roughcut.constants import (
    FILM_DELIVER_STATES,
    FILM_PREVIEW_MAX_BYTES,
    FILM_REFINE_JOURNAL_FILENAME,
    FILM_REFINE_JOURNAL_MAX_BYTES,
    FILM_SUBMIT_DIRNAME,
    FILM_SUBMIT_LOCK_FILENAME,
    FILM_SUBMIT_PAYLOAD_FILENAME,
    FILM_SUBMIT_PREVIEW_FILENAME,
    FILM_SUBMIT_RECEIPT_FILENAME,
    FILM_SUBMIT_RETURNED_FILENAME,
)
from studio.roughcut.film_store import (
    FilmStoreError,
    check_version_finalizable,
    clone_or_copy,
    list_films,
    set_final,
    show_film,
)

logger = logging.getLogger(__name__)

_STEP_MESSAGES = {
    "copying": "正在准备成片",
    "copied": "正在准备成片",
    "projecting": "正在压小样",
    "projected": "正在交给策划台",
    "pinning_candidate": "正在交给策划台",
    "candidate_pinned": "正在交给策划台",
    "pinning_version": "正在交给策划台",
}
_IN_PROGRESS_STEPS = frozenset(_STEP_MESSAGES.keys())
_PROJECTED_STEPS = frozenset({"projected", "pinning_candidate", "candidate_pinned", "pinning_version", "done"})
_ACTIVE_JOURNAL_STATES = frozenset({"sending", "waiting", "delivered", "failed"})
_RECEIPT_MATCH_KEYS = ("candidate_ref", "candidate_sha256", "preview_ref", "preview_sha256")
_SAFE_JOB_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")
_MSG_UPDATE_AGENT = "要先更新电脑上的策划台助手，才能再交一版"
_MSG_UNKNOWN_AGENT = "不知道助手是哪个版本，等它连上再交"


def _failure(status: int, code: str, message: str) -> tuple[int, JsonRecord]:
    return status, {"ok": False, "error": {"code": code, "message": message}}


def _deliver_info(
    *,
    available: bool,
    reread: bool = False,
    rehandoff: bool = False,
    state: str,
    version_id: str | None = None,
    at: str | None = None,
    message: str = "",
) -> JsonRecord:
    if state not in FILM_DELIVER_STATES:
        state = "failed"
    return {
        "available": bool(available),
        "reread": bool(reread),
        "rehandoff": bool(rehandoff),
        "state": state,
        "versionId": version_id,
        "at": at,
        "message": message,
    }


def _mtime_iso(path: Path) -> str | None:
    try:
        ts = path.stat().st_mtime
        return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat().replace("+00:00", "Z")
    except OSError:
        return None


def _read_journal_file(
    path: Path,
    *,
    expected_identity: Mapping[str, JsonValue] | None = None,
    expected_source_identity: Mapping[str, JsonValue] | None = None,
    expected_job_id: str | None = None,
) -> tuple[str, JsonRecord | None, str | None]:
    """Read and validate one video-refine.json file.

    Returns (status, entry, mtime_iso) where status is 'absent', 'ok', or 'unreadable'.
    """
    try:
        if path.is_symlink():
            return "unreadable", None, None
        with path.open("rb") as source:
            raw = source.read(FILM_REFINE_JOURNAL_MAX_BYTES + 1)
    except FileNotFoundError:
        return "absent", None, None
    except OSError:
        return "unreadable", None, None

    mtime = _mtime_iso(path)
    if len(raw) > FILM_REFINE_JOURNAL_MAX_BYTES:
        return "unreadable", None, mtime
    try:
        entry = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError, TypeError):
        return "unreadable", None, mtime
    if (
        not isinstance(entry, dict)
        or not isinstance(entry.get("identity"), dict)
        or not isinstance(entry.get("wait"), dict)
    ):
        return "unreadable", None, mtime
    if expected_identity is not None and entry["identity"] != expected_identity:
        return "unreadable", None, mtime
    if expected_source_identity is not None and entry.get("source_identity") != expected_source_identity:
        return "unreadable", None, mtime
    if expected_job_id is not None and entry["identity"].get("job_id") != expected_job_id:
        return "unreadable", None, mtime
    return "ok", entry, mtime


def _find_child_journal(
    refine: RefineRun,
    current_entry: Mapping[str, JsonValue],
    visited: set[str],
) -> tuple[JsonRecord, str | None] | None:
    """Recover a next-round journal linked by source_identity when next_round_job_id wasn't saved yet."""
    runs_dir = refine.workspace / "runs"
    if not runs_dir.is_dir() or runs_dir.is_symlink():
        return None
    wanted_receipt = current_entry.get("next_round_receipt")
    exact_match: tuple[float, dict[str, Any], str | None] | None = None
    fallback: tuple[float, dict[str, Any], str | None] | None = None
    try:
        paths = list(runs_dir.glob(f"*/{FILM_REFINE_JOURNAL_FILENAME}"))
    except OSError:
        return None
    for path in paths:
        if path.parent.resolve() == refine.directory:
            continue
        status, entry, mtime = _read_journal_file(path, expected_source_identity=refine.identity)
        if status != "ok" or entry is None:
            continue
        job_id = entry["identity"].get("job_id")
        if not isinstance(job_id, str) or not _SAFE_JOB_ID_RE.fullmatch(job_id) or job_id in visited:
            continue
        try:
            sort_ts = path.stat().st_mtime
        except OSError:
            sort_ts = 0.0
        if isinstance(wanted_receipt, Mapping) and entry.get("source_receipt") == wanted_receipt:
            if exact_match is None or sort_ts > exact_match[0]:
                exact_match = (sort_ts, entry, mtime)
        elif fallback is None or sort_ts > fallback[0]:
            fallback = (sort_ts, entry, mtime)
    chosen = exact_match or fallback
    return (chosen[1], chosen[2]) if chosen is not None else None


def _read_journal(refine: RefineRun) -> tuple[str, JsonRecord | None, str | None]:
    """Read the latest round's video-refine.json for refine, following next_round_job_id/source_identity.

    Returns (status, entry, mtime_iso) where status is 'absent', 'ok', or 'unreadable'.
    """
    status, entry, mtime = _read_journal_file(
        refine.directory / FILM_REFINE_JOURNAL_FILENAME,
        expected_identity=refine.identity,
    )
    if status != "ok" or entry is None:
        return status, entry, mtime

    root_job_id = refine.identity.get("job_id")
    visited: set[str] = {root_job_id} if isinstance(root_job_id, str) else set()
    current_entry = entry
    current_mtime = mtime
    while True:
        next_job_id = current_entry.get("next_round_job_id")
        if next_job_id is not None:
            if not isinstance(next_job_id, str) or not _SAFE_JOB_ID_RE.fullmatch(next_job_id) or next_job_id in visited:
                return "unreadable", None, current_mtime
            visited.add(next_job_id)
            key = hashlib.sha256(next_job_id.encode("utf-8")).hexdigest()[:32]
            next_path = (refine.workspace / "runs" / key / FILM_REFINE_JOURNAL_FILENAME)
            if next_path.parent.resolve() != refine.workspace / "runs" / key:
                return "unreadable", None, current_mtime
            next_status, next_entry, next_mtime = _read_journal_file(
                next_path,
                expected_source_identity=refine.identity,
                expected_job_id=next_job_id,
            )
            if next_status != "ok" or next_entry is None:
                return "unreadable", None, next_mtime or current_mtime
            current_entry = next_entry
            current_mtime = next_mtime
            continue
        child = _find_child_journal(refine, current_entry, visited)
        if child is None:
            break
        child_entry, child_mtime = child
        visited.add(child_entry["identity"]["job_id"])
        current_entry = child_entry
        current_mtime = child_mtime
    return "ok", current_entry, current_mtime


def _has_completed_job(entry: Mapping[str, JsonValue]) -> bool:
    completed = entry.get("completed_job")
    return (
        isinstance(completed, Mapping)
        and isinstance(completed.get("job_id"), str)
        and bool(completed["job_id"])
        and type(completed.get("revision")) is int
        and completed["revision"] >= 1
        and isinstance(completed.get("video_identity"), Mapping)
    )


def _receipt_matches_version(
    entry_receipt: JsonValue,
    opened: Mapping[str, JsonValue],
    version_id: str | None,
) -> bool:
    if not version_id or not isinstance(entry_receipt, Mapping):
        return False
    ver_entry = (opened.get("versions") or {}).get(version_id)
    ver_receipt = ver_entry.get("candidate") if isinstance(ver_entry, Mapping) else None
    if not isinstance(ver_receipt, Mapping):
        return False
    return all(
        isinstance(entry_receipt.get(k), str) and entry_receipt.get(k) == ver_receipt.get(k)
        for k in _RECEIPT_MATCH_KEYS
    )


def _entry_matches_version(
    entry: Mapping[str, JsonValue],
    opened: Mapping[str, JsonValue],
    version_id: str | None,
) -> bool:
    entry_receipt = entry.get("source_receipt")
    if not isinstance(entry_receipt, Mapping):
        cand = entry.get("candidate")
        entry_receipt = cand.get("receipt") if isinstance(cand, Mapping) else None
    return _receipt_matches_version(entry_receipt, opened, version_id)


def _agent_reopen_message(cap_status: str) -> str:
    if cap_status == "unsupported":
        return _MSG_UPDATE_AGENT
    if cap_status in {"absent", "unreadable"}:
        return _MSG_UNKNOWN_AGENT
    return "已交回策划台"


def _journal_deliver_state(
    entry: Mapping[str, JsonValue],
    *,
    pinned: bool,
) -> tuple[str, str]:
    """Translate the installed package's video-refine.json into a user-facing state and note."""
    error_code = entry.get("error") or entry.get("failure_code") or entry.get("lastError")
    if isinstance(entry.get("status"), str) and entry["status"] in {"failed", "blocked", "cancelled"}:
        return "failed", _terminal_failure_message(error_code if isinstance(error_code, str) else None)
    result = entry.get("result")
    if isinstance(result, Mapping):
        if result.get("result_status") == "succeeded":
            return "delivered", "已交回策划台"
        if result.get("result_status") is not None:
            result_code = result.get("failure_code") or result.get("error") or error_code
            return "failed", _terminal_failure_message(result_code if isinstance(result_code, str) else None)
    if error_code:
        if entry.get("retryable") is True or entry.get("state") == "waiting":
            return "waiting", "网络暂不可用，连上后接着交"
        return "failed", _terminal_failure_message(error_code if isinstance(error_code, str) else None)
    if "resume" in entry or "candidate" in entry:
        return "sending", "正在交回策划台"
    waiting_rev = entry.get("waiting_revision")
    if type(waiting_rev) is int and waiting_rev > 0:
        if pinned:
            return "waiting", "已钉住这一版，等着联网交回"
        return "ready", "可以交回策划台"
    return "none", "策划台还没进入等成片，先不能交回"


def _resolve_delivered_ctx(app: StudioApplication, project_id: str) -> tuple[str, JsonRecord | None, str | None]:
    """Resolve delivered handoff context while distinguishing absent vs unreadable/stale."""
    try:
        delivered = read_delivered_handoff(app.store, project_id, device_id=None)
    except (ProjectStoreError, OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        logger.warning("film_submit.handoff_read_failed error=%s", type(exc).__name__)
        return "unreadable", None, "交接记录没读到，先不能交回"

    if not isinstance(delivered, Mapping):
        try:
            has_record = has_delivered_record(app.store, project_id, device_id=None)
        except (ProjectStoreError, OSError, ValueError, TypeError, KeyError) as exc:
            logger.warning("film_submit.handoff_presence_failed error=%s", type(exc).__name__)
            return "unreadable", None, "交接记录没读到，先不能交回"
        if has_record:
            return "unreadable", None, "交接记录没读到，先不能交回"
        return "absent", None, "没有策划台任务，定版只存在这台电脑"

    identity = delivered.get("identity")
    try:
        ctx = app.video_workflow.context(project_id, identity=identity, delivered_only=True)
    except ProjectStoreError as exc:
        if exc.code == "revision_conflict":
            return "stale", None, "作品交接已变化，请重新打开作品"
        return "unreadable", None, "交接记录没读到，先不能交回"
    except (OSError, ValueError, TypeError, KeyError) as exc:
        logger.warning("film_submit.context_failed error=%s", type(exc).__name__)
        return "unreadable", None, "交接记录没读到，先不能交回"
    return "ok", ctx, None


def _version_label(base_dir: Path, project_id: str, version_id: str | None) -> str:
    if not version_id:
        return "一版"
    try:
        rec = show_film(base_dir, project_id=project_id, version_id=version_id)
        label = rec.get("label")
        if isinstance(label, str) and label.strip():
            return label.strip()
    except FilmStoreError:
        pass
    return "这一版"


def _step_message(step: str | None) -> str:
    return _STEP_MESSAGES.get(str(step or ""), "正在交给策划台")


def _try_lock_file(lock_path: Path):
    """Acquire an exclusive non-blocking cross-process flock, or return None if held."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_path.open("a+b")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return handle
    except BlockingIOError:
        handle.close()
        return None
    except OSError:
        handle.close()
        raise


def _release_lock_file(handle) -> None:
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass
    finally:
        try:
            handle.close()
        except OSError:
            pass


def _has_active_submit_lock(refine: RefineRun, *, exclude_version_id: str | None = None) -> bool:
    """Return True if another version's submit.lock is currently held."""
    root = refine.directory / FILM_SUBMIT_DIRNAME
    if not root.is_dir() or root.is_symlink():
        return False
    excluded_dir = hashlib.sha256(exclude_version_id.encode("utf-8")).hexdigest() if exclude_version_id else None
    try:
        subdirs = [p for p in root.iterdir() if p.is_dir() and not p.is_symlink()]
    except OSError:
        return False
    for subdir in subdirs:
        if excluded_dir is not None and subdir.name == excluded_dir:
            continue
        lock_path = subdir / FILM_SUBMIT_LOCK_FILENAME
        if not lock_path.exists():
            continue
        try:
            lock_handle = _try_lock_file(lock_path)
        except OSError:
            continue
        if lock_handle is None:
            return True
        _release_lock_file(lock_handle)
    return False


def _latest_submit_receipt_state(
    refine: RefineRun,
    *,
    final_version_id: str | None = None,
    ignore_version_id: str | None = None,
) -> JsonRecord | None:
    """Inspect film-submit/<hash>/{submit.lock,receipt.json} for running/failed/interrupted jobs."""
    root = refine.directory / FILM_SUBMIT_DIRNAME
    if not root.is_dir() or root.is_symlink():
        return None
    ignored_dir = hashlib.sha256(ignore_version_id.encode("utf-8")).hexdigest() if ignore_version_id else None
    candidates: list[tuple[float, dict[str, Any]]] = []
    try:
        subdirs = [p for p in root.iterdir() if p.is_dir() and not p.is_symlink()]
    except OSError:
        return None

    for subdir in subdirs:
        if ignored_dir is not None and subdir.name == ignored_dir:
            continue
        receipt_path = subdir / FILM_SUBMIT_RECEIPT_FILENAME
        lock_path = subdir / FILM_SUBMIT_LOCK_FILENAME
        if not receipt_path.exists() and not lock_path.exists():
            continue
        receipt = _read_receipt(receipt_path) or {}
        vid = receipt.get("versionId") if isinstance(receipt.get("versionId"), str) else None
        if ignore_version_id and vid == ignore_version_id:
            continue
        step = str(receipt.get("step") or "")
        receipt_at = _mtime_iso(receipt_path) or _mtime_iso(lock_path)
        sort_ts = 0.0
        try:
            target = receipt_path if receipt_path.exists() else lock_path
            sort_ts = target.stat().st_mtime
        except OSError:
            pass

        lock_handle = None
        if lock_path.exists():
            try:
                lock_handle = _try_lock_file(lock_path)
            except OSError:
                continue
            if lock_handle is None:
                # Lock is held by an active worker (same or another process).
                return _deliver_info(
                    available=False,
                    state="sending",
                    version_id=vid,
                    at=receipt_at,
                    message=_step_message(step),
                )
        try:
            if not receipt:
                continue
            if step == "done":
                continue
            if step == "failed":
                msg = receipt.get("errorMessage")
                if not isinstance(msg, str) or not msg.strip():
                    msg = "交回没做成，再点一次接着做"
                code = receipt.get("errorCode")
                if code == "preview_too_large" and final_version_id and vid and final_version_id != vid:
                    continue
                available = code not in {"source_changed", "preview_too_large"}
                candidates.append((
                    sort_ts,
                    _deliver_info(
                        available=available,
                        reread=False,
                        state="failed",
                        version_id=vid,
                        at=receipt_at,
                        message=msg.strip(),
                    ),
                ))
            elif step in _IN_PROGRESS_STEPS:
                # Lock is NOT held but step is incomplete -> prior process exited mid-flight.
                candidates.append((
                    sort_ts,
                    _deliver_info(
                        available=True,
                        state="failed",
                        version_id=vid,
                        at=receipt_at,
                        message="上次没做完，再点一次接着做",
                    ),
                ))
        finally:
            if lock_handle is not None:
                _release_lock_file(lock_handle)

    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def _prefers_direct_deliver(app: StudioApplication, project_id: str) -> bool:
    try:
        films = list_films(Path(app.store.state_dir), project_id=project_id)
    except FilmStoreError:
        return False
    versions = films.get("versions") or []
    if not versions:
        return False
    by_id = {row.get("versionId"): row for row in versions if isinstance(row, Mapping)}
    final_id = films.get("finalVersionId")
    if final_id and final_id in by_id:
        return by_id[final_id].get("sourceKind") == "direct"
    current_id = films.get("currentVersionId")
    if current_id and current_id in by_id:
        return by_id[current_id].get("sourceKind") == "direct"
    return versions[0].get("sourceKind") == "direct"


def deliver_state(app: StudioApplication, project_id: str) -> JsonRecord:
    """Check all four delivery conditions without making any outbound network calls."""
    status, ctx, reason = _resolve_delivered_ctx(app, project_id)
    if status == "absent":
        return _deliver_info(available=False, state="none", message=reason or "没有策划台任务，定版只存在这台电脑")
    if status != "ok" or ctx is None:
        return _deliver_info(
            available=False,
            reread=(status in {"unreadable", "stale"}),
            state="failed",
            message=reason or "交接记录没读到，先不能交回",
        )

    try:
        refine = RefineRun(ctx)
        opened = refine.read()
    except (SelectionError, OSError, ValueError, KeyError, TypeError) as exc:
        logger.warning("film_submit.refine_read_failed error=%s", type(exc).__name__)
        return _deliver_info(available=False, reread=True, state="failed", message="精修记录没读到，先不能交回")

    if opened is None:
        if has_direct_deliver(refine) or (not refine._has_open_intent() and _prefers_direct_deliver(app, project_id)):
            return direct_deliver_state(app, project_id)
        return _deliver_info(available=False, state="none", message="还没从策划台打开过精修，先不能交回")

    authorized = opened.get("authorizedVersion")
    has_legacy = "candidate" in opened
    pinned = authorized is not None or has_legacy
    pinned_version_id = authorized if isinstance(authorized, str) else None

    journal_status, entry, journal_at = _read_journal(refine)
    if journal_status == "unreadable":
        return _deliver_info(
            available=False,
            reread=True,
            state="failed",
            version_id=pinned_version_id,
            at=journal_at,
            message="交回进度没读到，请稍后重试",
        )
    if journal_status == "absent" or entry is None:
        if pinned:
            return _deliver_info(
                available=False,
                state="waiting",
                version_id=pinned_version_id,
                at=_mtime_iso(refine.path),
                message="已钉住这一版，等着联网交回",
            )
        return _deliver_info(
            available=False,
            state="none",
            message="策划台还没开始等成片，先不能交回",
        )

    state, message = _journal_deliver_state(entry, pinned=pinned)
    at = journal_at or _mtime_iso(refine.path)
    waiting_rev = entry.get("waiting_revision")
    is_waiting = type(waiting_rev) is int and waiting_rev > 0

    if pinned:
        if _has_completed_job(entry) and pinned_version_id is not None:
            if not _entry_matches_version(entry, opened, pinned_version_id):
                # New version was authorized after the previous round completed; do not
                # report the previous round's 'delivered' result for this new version.
                if _receipt_matches_version(entry.get("next_round_receipt"), opened, pinned_version_id):
                    nr_state, nr_msg = _journal_deliver_state(entry, pinned=True)
                    if nr_state in {"failed", "sending"}:
                        return _deliver_info(
                            available=False,
                            rehandoff=(nr_state == "failed"),
                            state=nr_state,
                            version_id=pinned_version_id,
                            at=at,
                            message=nr_msg,
                        )
                return _deliver_info(
                    available=False,
                    state="waiting",
                    version_id=pinned_version_id,
                    at=_mtime_iso(refine.path),
                    message="已钉住这一版，等着联网交回",
                )
            # Latest round completed and matches pinned_version_id. Check if a newer
            # version is currently being prepared or failed before pin_version().
            final_version_id = None
            try:
                films = list_films(Path(app.store.state_dir), project_id=project_id)
                raw_final = films.get("finalVersionId")
                final_version_id = raw_final if isinstance(raw_final, str) and raw_final else None
            except FilmStoreError:
                final_version_id = None
            receipt_state = _latest_submit_receipt_state(
                refine,
                final_version_id=final_version_id,
                ignore_version_id=pinned_version_id,
            )
            if receipt_state is not None:
                return receipt_state
            cap_status, _ = read_agent_capability(selection_root())
            return _deliver_info(
                available=(cap_status == "supported"),
                state="delivered",
                version_id=pinned_version_id,
                at=at,
                message=_agent_reopen_message(cap_status),
            )
        if state == "delivered":
            cap_status, _ = read_agent_capability(selection_root())
            return _deliver_info(
                available=False,
                state="delivered",
                version_id=pinned_version_id,
                at=at,
                message=_agent_reopen_message(cap_status),
            )
        return _deliver_info(
            available=False,
            rehandoff=(state == "failed"),
            state=state,
            version_id=pinned_version_id,
            at=at,
            message=message,
        )
    if not is_waiting:
        return _deliver_info(
            available=False,
            rehandoff=(state == "failed"),
            state="failed" if state == "failed" else "none",
            at=at,
            message=message if state == "failed" else "策划台还没进入等成片，先不能交回",
        )
    if state in _ACTIVE_JOURNAL_STATES:
        return _deliver_info(
            available=False,
            rehandoff=(state == "failed"),
            state=state,
            at=at,
            message=message,
        )

    final_version_id = None
    try:
        films = list_films(Path(app.store.state_dir), project_id=project_id)
        raw_final = films.get("finalVersionId")
        final_version_id = raw_final if isinstance(raw_final, str) and raw_final else None
    except FilmStoreError:
        final_version_id = None
    receipt_state = _latest_submit_receipt_state(refine, final_version_id=final_version_id)
    if receipt_state is not None:
        return receipt_state
    return _deliver_info(available=True, state="ready", at=at, message="可以交回策划台")


def _submit_dir(refine: RefineRun, version_id: str) -> Path:
    digest = hashlib.sha256(version_id.encode("utf-8")).hexdigest()
    return refine.directory / FILM_SUBMIT_DIRNAME / digest


def _read_receipt(path: Path) -> JsonRecord | None:
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError:
        return None
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except (ValueError, TypeError):
        return None


def _write_receipt(path: Path, data: Mapping[str, JsonValue]) -> None:
    write_json_atomic(
        path,
        dict(data),
        ensure_ascii=False,
        indent=2,
        trailing_newline=True,
        fsync=True,
        cleanup="error",
        ignore_cleanup_errors=True,
    )


def _check_inspected_failed(inspected: Mapping[str, JsonValue]) -> str | None:
    if inspected.get("status") == "passed":
        return None
    names = {
        "decode": "画面",
        "tracks": "音视频轨",
        "av_duration": "声音",
        "frames": "时长",
        "original_integrity": "原片核对",
    }
    bad: list[str] = []
    for row in inspected.get("checks", []):
        if isinstance(row, Mapping) and row.get("status") == "failed":
            label = names.get(str(row.get("check") or ""), "成片")
            if label not in bad:
                bad.append(label)
    if bad:
        return f"「{'、'.join(bad)}」没过，不能交回"
    return "成片检查没过，不能交回"


def _run_deliver_steps(
    app: StudioApplication,
    *,
    base_dir: Path,
    project_id: str,
    version_id: str,
    ctx: JsonRecord,
    refine: RefineRun,
    film_path: Path,
    expected_sha: str,
    original: dict[Path, str],
    submit_dir: Path,
    receipt_path: Path,
    receipt: JsonRecord,
    check_current,
) -> None:
    """Execute copy/project/pin/set_final steps under an already-held submit.lock."""
    video_path = submit_dir / FILM_SUBMIT_RETURNED_FILENAME
    preview_path = submit_dir / FILM_SUBMIT_PREVIEW_FILENAME
    payload_path = submit_dir / FILM_SUBMIT_PAYLOAD_FILENAME

    # Clear prior failure fields when retrying.
    receipt.pop("errorCode", None)
    receipt.pop("errorMessage", None)

    # Step 1: Clone or copy film into its own folder inside RefineRun.directory.
    need_copy = True
    if video_path.is_file() and not video_path.is_symlink():
        try:
            need_copy = file_sha256(video_path) != expected_sha
        except OSError:
            need_copy = True
    if need_copy:
        receipt["step"] = "copying"
        _write_receipt(receipt_path, receipt)
        clone_or_copy(film_path, video_path)
        receipt["step"] = "copied"
        _write_receipt(receipt_path, receipt)

    # Step 2: Inspect & project exact-480 preview (reuse when already projected intact).
    payload: dict[str, Any] | None = None
    if (
        receipt.get("step") in _PROJECTED_STEPS
        and preview_path.is_file()
        and payload_path.is_file()
        and isinstance(receipt.get("previewSha256"), str)
    ):
        try:
            if file_sha256(preview_path) == receipt["previewSha256"]:
                loaded = json.loads(payload_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and "candidate" in loaded and "preview_ref" in loaded:
                    payload = loaded
        except (OSError, ValueError, TypeError):
            payload = None

    if payload is None:
        from creative.review_output_video import check_output_video
        from studio.returned_candidate import project_returned
        from studio.video_workflow import review_projection

        receipt["step"] = "projecting"
        _write_receipt(receipt_path, receipt)
        inspected = check_output_video(video_path, original_hashes=original)
        fail_msg = _check_inspected_failed(inspected)
        if fail_msg is not None:
            raise FilmStoreError(409, "version_failed", fail_msg)
        checks = review_projection(inspected)
        if checks.get("expectedFrames") is None and checks.get("actualFrames"):
            checks["expectedFrames"] = checks["actualFrames"]
        try:
            payload = project_returned(ctx, video_path, submit_dir, inspected, checks, None, exact_480=True)
        except ProductContractError as exc:
            if str(exc) in {"video_preview_size_rejected", "video_preview_budget_exceeded"}:
                raise FilmStoreError(413, "preview_too_large", "交回的小样超过 20 MB，请缩短时长或压小一点") from exc
            raise FilmStoreError(422, "deliver_unavailable", "交回的小样没有生成成功，请重试") from exc
        if not preview_path.is_file() or preview_path.stat().st_size > FILM_PREVIEW_MAX_BYTES:
            preview_path.unlink(missing_ok=True)
            raise FilmStoreError(413, "preview_too_large", "交回的小样超过 20 MB，请缩短时长或压小一点")
        _write_receipt(payload_path, payload)
        receipt["previewSha256"] = file_sha256(preview_path)
        receipt["step"] = "projected"
        _write_receipt(receipt_path, receipt)
    elif preview_path.stat().st_size > FILM_PREVIEW_MAX_BYTES:
        raise FilmStoreError(413, "preview_too_large", "交回的小样超过 20 MB，请缩短时长或压小一点")

    # Step 3: Pin candidate (idempotent under RefineRun lock).
    try:
        receipt["step"] = "pinning_candidate"
        _write_receipt(receipt_path, receipt)
        refine.pin_candidate(payload, video_path, check_current, version_id=version_id)
        receipt["step"] = "candidate_pinned"
        _write_receipt(receipt_path, receipt)

        # Step 4: Authorize this exact version for the installed Agent poller.
        receipt["step"] = "pinning_version"
        _write_receipt(receipt_path, receipt)
        refine.pin_version(version_id, check_current)
    except SelectionError as exc:
        if exc.code == "video_identity_stale":
            raise FilmStoreError(409, "video_identity_stale", "作品交接已变化，请重新打开作品") from exc
        if exc.code == "video_refine_candidate_changed":
            raise FilmStoreError(409, "video_identity_stale", "成片记录和之前交的不一致，先不能交回") from exc
        if exc.code == "video_refine_candidate_rejected":
            raise FilmStoreError(422, "deliver_unavailable", "交回的小样没通过核对，先不能交回") from exc
        raise FilmStoreError(422, "deliver_unavailable", "精修记录没读到，先不能交回") from exc

    # Step 5: Persist finalVersionId in films.json and mark receipt done.
    set_final(base_dir, project_id=project_id, version_id=version_id)
    receipt["step"] = "done"
    _write_receipt(receipt_path, receipt)


def _record_failed(receipt_path: Path, receipt: JsonRecord, code: str, message: str) -> None:
    receipt["step"] = "failed"
    receipt["errorCode"] = code
    receipt["errorMessage"] = message
    try:
        _write_receipt(receipt_path, receipt)
    except OSError:
        logger.warning("film_submit.receipt_failure_write_failed path=%s", receipt_path)


def _deliver_version(
    app: StudioApplication,
    *,
    base_dir: Path,
    project_id: str,
    version_id: str,
    record: Mapping[str, JsonValue],
    key: str | None,
) -> JsonRecord:
    status, ctx, reason = _resolve_delivered_ctx(app, project_id)
    if status == "stale":
        raise FilmStoreError(409, "video_identity_stale", reason or "作品交接已变化，请重新打开作品")
    if status != "ok" or ctx is None:
        raise FilmStoreError(422, "deliver_unavailable", reason or "没有策划台任务，定版只存在这台电脑")

    try:
        refine = RefineRun(ctx)
        opened = refine.read()
    except SelectionError as exc:
        raise FilmStoreError(422, "deliver_unavailable", "精修记录没读到，先不能交回") from exc

    if opened is None:
        raise FilmStoreError(422, "deliver_unavailable", "还没从策划台打开过精修，先不能交回")

    journal_status, entry, _ = _read_journal(refine)
    if journal_status == "unreadable":
        raise FilmStoreError(422, "deliver_unavailable", "交回进度没读到，请稍后重试")
    if journal_status == "absent" or entry is None:
        raise FilmStoreError(422, "deliver_unavailable", "策划台还没开始等成片，先不能交回")
    waiting_rev = entry.get("waiting_revision")
    if type(waiting_rev) is not int or waiting_rev <= 0:
        raise FilmStoreError(422, "deliver_unavailable", "策划台还没进入等成片，先不能交回")

    authorized = opened.get("authorizedVersion")
    has_legacy = "candidate" in opened
    if _has_active_submit_lock(refine, exclude_version_id=version_id):
        raise FilmStoreError(409, "already_delivered", "上一版正在交回途中，等它交完再换")
    if authorized is not None and authorized != version_id:
        prev_completed = _has_completed_job(entry) and _entry_matches_version(entry, opened, authorized)
        if prev_completed:
            cap_status, _ = read_agent_capability(selection_root())
            if cap_status == "unsupported":
                raise FilmStoreError(409, "already_delivered", _MSG_UPDATE_AGENT)
            if cap_status in {"absent", "unreadable"}:
                raise FilmStoreError(409, "already_delivered", _MSG_UNKNOWN_AGENT)
        else:
            prev_state, _ = _journal_deliver_state(entry, pinned=True)
            label = _version_label(base_dir, project_id, authorized)
            if _has_completed_job(entry):
                # authorized points to a newer version whose next-round journal hasn't opened yet.
                raise FilmStoreError(409, "already_delivered", f"这件任务已经交过{label}，正在交回途中，等它交完再换")
            if prev_state == "delivered":
                cap_status, _ = read_agent_capability(selection_root())
                if cap_status == "unsupported":
                    raise FilmStoreError(409, "already_delivered", _MSG_UPDATE_AGENT)
                if cap_status in {"absent", "unreadable"}:
                    raise FilmStoreError(409, "already_delivered", _MSG_UNKNOWN_AGENT)
            if prev_state in {"sending", "waiting"}:
                raise FilmStoreError(409, "already_delivered", f"这件任务已经交过{label}，正在交回途中，等它交完再换")
            raise FilmStoreError(409, "already_delivered", f"这件任务已经交过{label}，新的一版先存在这台电脑")
    if authorized is None and has_legacy:
        raise FilmStoreError(409, "already_delivered", "这件任务已经交过一版，新的一版先存在这台电脑")

    # Verify stored film bytes before idempotent short-circuit or copying.
    stored_raw = record.get("storedPath")
    expected_sha = str(record.get("sha256") or "").lower()
    if not isinstance(stored_raw, str) or not stored_raw:
        raise FilmStoreError(404, "film_not_found", "没找到这一版成片文件")
    film_path = Path(stored_raw)
    try:
        actual_sha = file_sha256(film_path)
    except OSError as exc:
        raise FilmStoreError(409, "video_identity_stale", "成片文件读不到，先不能交回") from exc
    if actual_sha != expected_sha:
        raise FilmStoreError(409, "video_identity_stale", "成片文件和记录对不上，先不能交回")

    def check_current() -> None:
        current = delivered_context(app.store, ctx["identity"]["photoProjectId"], ctx["identity"])
        if current["run_record"] != ctx["run_record"]:
            raise SelectionError("video_identity_stale")

    try:
        check_current()
    except SelectionError as exc:
        raise FilmStoreError(409, "video_identity_stale", "作品交接已变化，请重新打开作品") from exc

    # Idempotent retry when this exact version is already pinned.
    if authorized == version_id:
        try:
            ver_entry = (opened.get("versions") or {}).get(version_id) or {}
            if ver_entry.get("export_sha256") != f"sha256:{actual_sha}":
                raise FilmStoreError(409, "video_identity_stale", "成片文件和之前交的不一致，先不能交回")
            refine.authorized_receipt(opened, version_id)
        except SelectionError as exc:
            raise FilmStoreError(409, "video_identity_stale", "之前交回的记录对不上，先不能交回") from exc
        set_final(base_dir, project_id=project_id, version_id=version_id)
        return deliver_state(app, project_id)

    from edit_backends.editors.kdenlive_render import sha256_file

    original: dict[Path, str] = {}
    if ctx.get("source"):
        src_path = Path(ctx["source"])
        src_sha = sha256_file(src_path)
        if opened.get("opened", {}).get("source_sha256") != f"sha256:{src_sha}":
            raise FilmStoreError(409, "video_identity_stale", "原片已经变了，请重新交接作品")
        original = {src_path: src_sha}
    else:
        raise FilmStoreError(422, "deliver_unavailable", "原片还没交接，先不能交回")

    submit_dir = _submit_dir(refine, version_id)
    submit_dir.mkdir(parents=True, exist_ok=True)
    lock_path = submit_dir / FILM_SUBMIT_LOCK_FILENAME
    receipt_path = submit_dir / FILM_SUBMIT_RECEIPT_FILENAME

    # Already running inside a desk background execution (agent/CLI approved job): run inline.
    if current_execution() is not None:
        lock_handle = lock_path.open("a+b")
        try:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
            # Re-read refine state after acquiring lock in case another worker just finished.
            latest_opened = refine.read()
            if latest_opened is not None and latest_opened.get("authorizedVersion") == version_id:
                set_final(base_dir, project_id=project_id, version_id=version_id)
                return deliver_state(app, project_id)
            receipt = _read_receipt(receipt_path) or {}
            if receipt.get("exportSha256") not in (None, expected_sha):
                receipt = {}
            receipt.setdefault("versionId", version_id)
            receipt.setdefault("exportSha256", expected_sha)
            if key:
                receipt["key"] = key
            receipt["pid"] = os.getpid()
            try:
                _run_deliver_steps(
                    app,
                    base_dir=base_dir,
                    project_id=project_id,
                    version_id=version_id,
                    ctx=ctx,
                    refine=refine,
                    film_path=film_path,
                    expected_sha=expected_sha,
                    original=original,
                    submit_dir=submit_dir,
                    receipt_path=receipt_path,
                    receipt=receipt,
                    check_current=check_current,
                )
            except FilmStoreError as exc:
                _record_failed(receipt_path, receipt, exc.code, exc.message)
                raise
            except Exception:
                _record_failed(receipt_path, receipt, "deliver_failed", "交回没做成，再点一次接着做")
                raise
        finally:
            _release_lock_file(lock_handle)
        return deliver_state(app, project_id)

    # Web/direct call: acquire per-version cross-process lock synchronously before returning 200.
    lock_handle = _try_lock_file(lock_path)
    if lock_handle is None:
        # Same version is already being processed in this or another process.
        existing = _read_receipt(receipt_path) or {}
        return _deliver_info(
            available=False,
            state="sending",
            version_id=version_id,
            at=_mtime_iso(receipt_path),
            message=_step_message(existing.get("step")),
        )

    receipt = _read_receipt(receipt_path) or {}
    if receipt.get("exportSha256") not in (None, expected_sha):
        receipt = {}
    receipt.setdefault("versionId", version_id)
    receipt.setdefault("exportSha256", expected_sha)
    if key:
        receipt["key"] = key
    receipt["pid"] = os.getpid()
    receipt.pop("errorCode", None)
    receipt.pop("errorMessage", None)
    initial_step = str(receipt.get("step") or "")
    if initial_step not in _PROJECTED_STEPS or initial_step == "done":
        receipt["step"] = "copying"
    try:
        _write_receipt(receipt_path, receipt)
    except Exception:
        _release_lock_file(lock_handle)
        raise

    def _worker() -> None:
        try:
            _run_deliver_steps(
                app,
                base_dir=base_dir,
                project_id=project_id,
                version_id=version_id,
                ctx=ctx,
                refine=refine,
                film_path=film_path,
                expected_sha=expected_sha,
                original=original,
                submit_dir=submit_dir,
                receipt_path=receipt_path,
                receipt=receipt,
                check_current=check_current,
            )
        except FilmStoreError as exc:
            _record_failed(receipt_path, receipt, exc.code, exc.message)
        except Exception as exc:
            logger.exception("film_submit.worker_failed project=%s version=%s error=%s",
                             project_id, version_id, type(exc).__name__)
            _record_failed(receipt_path, receipt, "deliver_failed", "交回没做成，再点一次接着做")
        finally:
            _release_lock_file(lock_handle)

    worker = threading.Thread(
        target=_worker,
        name=f"film-submit-{version_id[:16]}",
        daemon=True,
    )
    try:
        worker.start()
    except Exception:
        _release_lock_file(lock_handle)
        raise

    return _deliver_info(
        available=False,
        state="sending",
        version_id=version_id,
        at=_mtime_iso(receipt_path),
        message=_step_message(receipt.get("step")),
    )


def _handle(ctx: RequestContext, op: str, value: JsonRecord):
    app = ctx.app
    try:
        project_id = value["projectId"]
        version_id = value["versionId"]
        deliver = bool(value["deliver"])
        key = value.get("key") or ctx.headers.get("Idempotency-Key")
        app.store.get_project(project_id)
        base_dir = Path(app.store.state_dir)

        record = show_film(base_dir, project_id=project_id, version_id=version_id, include_stored_path=True)
        if record.get("projectId") not in (None, project_id):
            return _failure(404, "film_not_found", "没找到这一版成片")
        check_version_finalizable(record)

        if not deliver:
            set_final(base_dir, project_id=project_id, version_id=version_id)
            return 200, {
                "ok": True,
                "data": {
                    "finalVersionId": version_id,
                    "deliver": deliver_state(app, project_id),
                },
            }

        if record.get("sourceKind") == "direct":
            status, delivered_ctx, reason = _resolve_delivered_ctx(app, project_id)
            if status == "stale":
                raise FilmStoreError(409, "video_identity_stale", reason or "作品交接已变化，请重新打开作品")
            if status != "ok" or delivered_ctx is None:
                raise FilmStoreError(422, "deliver_unavailable", reason or "没有策划台任务，定版只存在这台电脑")
            state = submit_direct(
                app,
                delivered_ctx,
                record,
                key if isinstance(key, str) else None,
            )
            return 200, {
                "ok": True,
                "data": {
                    "finalVersionId": version_id,
                    "deliver": state,
                },
            }

        state = _deliver_version(
            app,
            base_dir=base_dir,
            project_id=project_id,
            version_id=version_id,
            record=record,
            key=key if isinstance(key, str) else None,
        )
        return 200, {
            "ok": True,
            "data": {
                "finalVersionId": version_id,
                "deliver": state,
            },
        }
    except FilmStoreError as exc:
        return _failure(exc.status, exc.code, exc.message)
    except ProjectStoreError as exc:
        status = {"project_not_found": 404, "project_id_invalid": 422}.get(exc.code, 503)
        return _failure(status, exc.code, "没找到这个作品，请回到项目列表重试")
    except PermissionError:
        return _failure(403, "folder_denied", "成片目录不让读，请检查文件夹权限")
    except (OSError, ValueError, KeyError, TypeError):
        return _failure(503, "films_unreadable", "成片没读到，文件还在作品里")


def edit_bindings():
    text = {"type": "string", "minLength": 1}
    failure = {"type": "object", "required": ["ok", "error"], "properties": {"ok": {"const": False}}}
    deliver_schema = {
        "type": "object",
        "required": ["available", "reread", "rehandoff", "state", "versionId", "at", "message"],
        "properties": {
            "available": {"type": "boolean"},
            "reread": {"type": "boolean"},
            "rehandoff": {"type": "boolean"},
            "state": {"enum": sorted(FILM_DELIVER_STATES)},
            "versionId": {"type": ["string", "null"]},
            "at": {"type": ["string", "null"]},
            "message": {"type": "string"},
        },
    }
    error_responses = {
        str(code): failure
        for code in (400, 403, 404, 409, 413, 422, 428, 500, 503)
    }
    yield {
        "op": "film.submit",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId", "versionId", "deliver"],
            "properties": {
                "projectId": text,
                "versionId": text,
                "deliver": {"type": "boolean"},
                "key": text,
                "revision": {"type": ["integer", "string"]},
            },
        },
        "responses": {
            "200": {
                "type": "object",
                "required": ["ok", "data"],
                "properties": {
                    "ok": {"const": True},
                    "data": {
                        "type": "object",
                        "required": ["finalVersionId", "deliver"],
                        "properties": {
                            "finalVersionId": text,
                            "deliver": deliver_schema,
                        },
                    },
                },
            },
            **error_responses,
        },
    }, _handle

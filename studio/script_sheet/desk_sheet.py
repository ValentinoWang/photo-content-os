"""Planning Desk backed script sheet: local copy, debounced flush, 3-way merge, settle, put."""
from __future__ import annotations

import copy
import fcntl
import hashlib
import json
import logging
import re
import secrets
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from scripts.atomic_write import write_json_atomic
from studio._project_paths import ProjectStoreError
from studio.desk.policy import requester
from studio.desk.sessions import DeskError
from studio.direct import handoff_contract
from studio.script_sheet import desk_port as dp
from studio.script_sheet.constants import (
    EMPTY_SCRIPT_CODE,
    EMPTY_SCRIPT_MESSAGE,
    MAX_SEGMENTS,
    REF_KINDS,
    SCRIPT_DOC,
)
from studio.script_sheet.segments import (
    carry_ids,
    estimate_seconds,
    merge_changes,
    runs,
    split_blocks,
)
from studio.script_sheet.service import (
    ScriptSheetError,
    _empty_ai,
    _empty_talk,
    _from_store_error,
    _public_segments,
    _read_at,
    _steps_and_group,
    public_clashes,
)
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue
    from studio.server import StudioApplication


logger = logging.getLogger(__name__)

COPY_SCHEMA = "desk_script_copy_v1"
DEBOUNCE_SECONDS = 10.0
REFRESH_AFTER_SECONDS = 30.0
RETRY_DELAYS = (5, 15, 60)
NEW_ID_PREFIX = "new_"
_SAFE_PROJECT_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_EDIT_SOURCE_LABELS = {
    "planning_desk": "策划台",
    "studio": "制作台",
    "agent": "agent",
}
_CJK_END_PUNCT = "。！？；，：!?;,:"

_LOCKS_GUARD = threading.Lock()
_COPY_LOCKS: dict[tuple[str, str], threading.RLock] = {}
_FLUSH_LOCKS: dict[tuple[str, str], threading.Lock] = {}
_REFRESH_INFLIGHT: set[tuple[str, str]] = set()
_REFRESH_PENDING: set[tuple[str, str]] = set()
_TIMERS: dict[tuple[str, str], threading.Timer] = {}
_AFTER_RESUME_HOOKS: list[Callable[..., Any]] = []
_THREAD_STATE = threading.local()


def register_after_resume(hook: Callable[..., JsonValue]) -> None:
    """Register a callback invoked after desk_sheet.resume_pending finishes its own work."""
    with _LOCKS_GUARD:
        if hook not in _AFTER_RESUME_HOOKS:
            _AFTER_RESUME_HOOKS.append(hook)


def _now_iso() -> str:
    return datetime.now().astimezone().replace(microsecond=0).isoformat()


def _new_temp_id() -> str:
    return f"{NEW_ID_PREFIX}{secrets.token_hex(5)}"


def _key(state_dir: Path, project_id: str) -> tuple[str, str]:
    return (str(Path(state_dir).resolve()), project_id)


def _copy_lock(state_dir: Path, project_id: str) -> threading.RLock:
    k = _key(state_dir, project_id)
    with _LOCKS_GUARD:
        lock = _COPY_LOCKS.get(k)
        if lock is None:
            lock = threading.RLock()
            _COPY_LOCKS[k] = lock
        return lock


def _flush_lock(state_dir: Path, project_id: str) -> threading.Lock:
    k = _key(state_dir, project_id)
    with _LOCKS_GUARD:
        lock = _FLUSH_LOCKS.get(k)
        if lock is None:
            lock = threading.Lock()
            _FLUSH_LOCKS[k] = lock
        return lock


def _copies_dir(app: StudioApplication) -> Path:
    return Path(app.store.state_dir) / "script-copies"


def _validate_project_id(project_id: str) -> str:
    pid = str(project_id or "")
    if not pid or not _SAFE_PROJECT_RE.fullmatch(pid) or pid in (".", ".."):
        raise ScriptSheetError(422, "project_id_invalid", "作品编号不合法。")
    return pid


def _copy_path(app: StudioApplication, project_id: str) -> Path:
    pid = _validate_project_id(project_id)
    base = _copies_dir(app).resolve()
    target = (base / f"{pid}.json").resolve()
    if not target.is_relative_to(base):
        raise ScriptSheetError(422, "project_id_invalid", "作品编号不合法。")
    return target


@contextmanager
def _locked_copy(app: StudioApplication, project_id: str):
    """Re-entrant per-process + cross-process flock guard for one project copy.

    Re-entering on the same thread skips a second `flock` to avoid self-deadlock.
    """
    state_dir = Path(app.store.state_dir)
    pid = _validate_project_id(project_id)
    k = _key(state_dir, pid)
    depths: dict[tuple[str, str], int] = getattr(_THREAD_STATE, "copy_depths", None)
    if depths is None:
        depths = {}
        _THREAD_STATE.copy_depths = depths
    mem_lock = _copy_lock(state_dir, pid)
    with mem_lock:
        depth = depths.get(k, 0)
        if depth > 0:
            depths[k] = depth + 1
            try:
                yield
            finally:
                depths[k] = depth
            return
        lock_dir = _copies_dir(app) / ".locks"
        lock_dir.mkdir(parents=True, exist_ok=True)
        lock_path = lock_dir / f"{pid}.lock"
        with lock_path.open("a+", encoding="utf-8") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            depths[k] = 1
            try:
                yield
            finally:
                depths.pop(k, None)
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _validate_copy_data(data: JsonValue) -> JsonRecord:
    if not isinstance(data, dict):
        raise ValueError("copy is not a JSON object")
    work_id = data.get("workId")
    if not isinstance(work_id, str) or not work_id.strip():
        raise ValueError("copy missing valid workId")
    base = data.get("base")
    if not isinstance(base, dict):
        raise ValueError("copy missing base")
    if type(base.get("version")) is not int or base["version"] < 0:
        raise ValueError("copy base.version invalid")
    if not isinstance(base.get("segments"), list):
        raise ValueError("copy base.segments invalid")
    for seg in base["segments"]:
        if not isinstance(seg, dict) or not isinstance(seg.get("id"), str) or not isinstance(seg.get("text"), str):
            raise ValueError("copy base.segments entry invalid")
    for field in ("mine", "clashes", "locks", "kept"):
        if not isinstance(data.get(field, []), list):
            raise ValueError(f"copy {field} invalid")
    if not isinstance(data.get("aliases", {}), dict):
        raise ValueError("copy aliases invalid")
    return data


def _read_copy(app: StudioApplication, project_id: str) -> JsonRecord | None:
    path = _copy_path(app, project_id)
    if not path.exists():
        return None
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
        return _validate_copy_data(data)
    except (OSError, ValueError, TypeError) as exc:
        raise ScriptSheetError(
            503,
            "copy_unreadable",
            "这篇稿子的本机副本读不出来，原文件已保留，请检查后再试。",
        ) from exc


def _write_copy(app: StudioApplication, project_id: str, data: JsonRecord) -> None:
    write_json_atomic(
        _copy_path(app, project_id),
        data,
        random_temp=True,
        fsync=True,
        cleanup="always",
        ensure_ascii=False,
        indent=2,
    )


def _new_copy(
    project_id: str,
    work_id: str,
    shown: Mapping[str, JsonValue],
    *,
    now: float | None = None,
    put_state: str | None = None,
) -> JsonRecord:
    ts = time.time() if now is None else now
    return {
        "schema": COPY_SCHEMA,
        "projectId": project_id,
        "workId": work_id,
        "openUrl": shown.get("openUrl"),
        "base": {
            "version": int(shown["version"]),
            "segments": [dict(s) for s in shown.get("segments", [])],
            "versions": [dict(v) for v in shown.get("versions", [])],
            "finalVersion": shown.get("finalVersion"),
            "refs": None if shown.get("refs") is None else [dict(r) for r in shown["refs"]],
            "refsError": shown.get("refsError"),
            "conversationTurns": [dict(t) for t in shown.get("conversationTurns", [])],
            "pendingCandidate": shown.get("pendingCandidate"),
            "nods": [dict(n) for n in shown.get("nods", [])],
        },
        "mine": [],
        "sending": None,
        "clashes": [],
        "locks": [],
        "lockedTexts": {},
        "aliases": {},
        "kept": [],
        "lastCheckedAt": ts,
        "lastEditedAt": None,
        "lastError": None,
        "why": None,
        "retryIndex": 0,
        "nextRetryAt": None,
        "refreshPending": False,
        "createdAt": _now_iso(),
        "putState": put_state,
    }


def _update_base_from_shown(data: JsonRecord, shown: Mapping[str, JsonValue], *, now: float) -> None:
    data["openUrl"] = shown.get("openUrl") or data.get("openUrl")
    data["base"] = {
        "version": int(shown["version"]),
        "segments": [dict(s) for s in shown.get("segments", [])],
        "versions": [dict(v) for v in shown.get("versions", [])],
        "finalVersion": shown.get("finalVersion"),
        "refs": None if shown.get("refs") is None else [dict(r) for r in shown["refs"]],
        "refsError": shown.get("refsError"),
        "conversationTurns": [dict(t) for t in shown.get("conversationTurns", [])],
        "pendingCandidate": shown.get("pendingCandidate"),
        "nods": [dict(n) for n in shown.get("nods", [])],
    }
    data["lastCheckedAt"] = now
    data["refreshPending"] = False


def _resolve_id(data: Mapping[str, JsonValue], segment_id: str) -> str:
    """Resolve a `new_` temporary ID through `aliases` to its real Planning Desk ID."""
    aliases = data.get("aliases") or {}
    cur = str(segment_id)
    seen: set[str] = set()
    while cur in aliases and cur not in seen:
        seen.add(cur)
        cur = str(aliases[cur])
    return cur


def _nearest_surviving_anchor(
    ordered_segs: Sequence[Mapping[str, JsonValue]],
    surviving_ids: set[str],
    target_id: str,
) -> str:
    """Return the nearest preceding segment id in `ordered_segs` still in `surviving_ids`, or ''."""
    if not target_id:
        return ""
    idx = next((i for i, s in enumerate(ordered_segs) if str(s.get("id")) == target_id), -1)
    if idx < 0:
        return ""
    for cursor in range(idx - 1, -1, -1):
        cand = str(ordered_segs[cursor].get("id") or "")
        if cand in surviving_ids:
            return cand
    return ""


def _effective_segments(data: Mapping[str, JsonValue]) -> list[JsonRecord]:
    """Apply locked-clash preservation and unblocked `mine` edits onto `base.segments`.

    Insert items keep their stable `new_` temp ID on every read.
    """
    locks = set(data.get("locks") or [])
    locked_texts = data.get("lockedTexts") or {}
    clash_ids = {str(c.get("id")) for c in (data.get("clashes") or []) if c.get("id")}

    result: list[dict[str, Any]] = [
        {
            "id": str(s["id"]),
            "title": "",
            "text": str(locked_texts[s["id"]]) if s["id"] in locked_texts else str(s["text"]),
            "locked": s["id"] in locks,
        }
        for s in data["base"]["segments"]
    ]
    base_segs = list(data["base"]["segments"])
    mine = list(data.get("mine") or [])

    # 1. Apply non-insert edits (replace/drop) to non-clashed existing segments.
    for item in mine:
        if "after" in item:
            continue
        sid = _resolve_id(data, str(item.get("id") or ""))
        if not sid or sid in clash_ids:
            continue
        pos = next((i for i, s in enumerate(result) if s["id"] == sid), -1)
        if pos < 0:
            continue
        if item.get("drop") is True:
            result.pop(pos)
        else:
            result[pos]["text"] = str(item.get("text") or "")

    # 2. Apply inserts in stable order, preserving chained `new_` anchors and same-anchor order.
    pending_inserts = [dict(it) for it in mine if "after" in it]
    last_inserted_after: dict[str, str] = {}
    placed_ids = {s["id"] for s in result}
    for _pass in range(len(pending_inserts) + 1):
        if not pending_inserts:
            break
        deferred: list[dict[str, Any]] = []
        progressed = False
        for item in pending_inserts:
            temp_id = str(item.get("id") or "")
            raw_anchor = _resolve_id(data, str(item.get("after") or "")) if item.get("after") else ""
            if raw_anchor and raw_anchor not in placed_ids:
                # If waiting on another unsent insert, defer one pass.
                if any(str(other.get("id") or "") == raw_anchor for other in pending_inserts):
                    deferred.append(item)
                    continue
                raw_anchor = _nearest_surviving_anchor(base_segs, placed_ids, raw_anchor)
            new_seg = {
                "id": temp_id,
                "title": "",
                "text": str(item.get("text") or ""),
                "locked": temp_id in locks,
            }
            if raw_anchor == "":
                prev_id = last_inserted_after.get("")
                if prev_id is not None:
                    p_idx = next((i for i, s in enumerate(result) if s["id"] == prev_id), -1)
                    insert_at = p_idx + 1 if p_idx >= 0 else 0
                else:
                    insert_at = 0
            else:
                prev_id = last_inserted_after.get(raw_anchor)
                if prev_id is not None:
                    p_idx = next((i for i, s in enumerate(result) if s["id"] == prev_id), -1)
                    anchor_idx = next((i for i, s in enumerate(result) if s["id"] == raw_anchor), -1)
                    insert_at = p_idx + 1 if p_idx >= 0 else (anchor_idx + 1 if anchor_idx >= 0 else len(result))
                else:
                    anchor_idx = next((i for i, s in enumerate(result) if s["id"] == raw_anchor), -1)
                    insert_at = anchor_idx + 1 if anchor_idx >= 0 else len(result)
            result.insert(insert_at, new_seg)
            if temp_id:
                placed_ids.add(temp_id)
                last_inserted_after[raw_anchor] = temp_id
            progressed = True
        pending_inserts = deferred
        if not progressed:
            for item in pending_inserts:
                temp_id = str(item.get("id") or "")
                result.append({
                    "id": temp_id,
                    "title": "",
                    "text": str(item.get("text") or ""),
                    "locked": temp_id in locks,
                })
            break

    for seg in result:
        seg["locked"] = seg["id"] in locks
    return result


def _wire_edits(data: Mapping[str, JsonValue]) -> tuple[list[JsonRecord], list[JsonRecord]]:
    """Derive Planning Desk CLI patch edits from `_effective_segments(data)`.

    Returns `(edits, new_temp_ids)` where `new_temp_ids` maps each insert's index
    in `edits` to its local `new_` temporary ID.
    """
    base_segs = list(data["base"]["segments"])
    base_map = {str(s["id"]): str(s["text"]) for s in base_segs}
    base_ids = set(base_map)
    clash_ids = {str(c.get("id")) for c in (data.get("clashes") or []) if c.get("id")}
    eff = _effective_segments(data)
    eff_ids = {str(s["id"]) for s in eff}

    drops = [
        str(s["id"]) for s in base_segs
        if str(s["id"]) not in eff_ids and str(s["id"]) not in clash_ids
    ]

    edits: list[dict[str, Any]] = []
    new_temp_ids: list[dict[str, Any]] = []
    last_anchor = ""
    for seg in eff:
        sid = str(seg["id"])
        text = str(seg["text"])
        if sid in base_ids:
            if sid not in clash_ids and text != base_map[sid]:
                edits.append({"id": sid, "text": text})
            last_anchor = sid
        else:
            idx = len(edits)
            edits.append({"after": last_anchor, "text": text})
            if sid:
                new_temp_ids.append({"index": idx, "tempId": sid})
    for sid in drops:
        edits.append({"id": sid, "drop": True})
    return edits, new_temp_ids


def _pending_count(data: Mapping[str, JsonValue]) -> int:
    edits, _ = _wire_edits(data)
    return len(edits)


def _mine_item_matches(a: Mapping[str, JsonValue], b: Mapping[str, JsonValue]) -> bool:
    return (
        a.get("id") == b.get("id")
        and a.get("after") == b.get("after")
        and a.get("drop") == b.get("drop")
        and a.get("text") == b.get("text")
    )


def _public_renamed(data: Mapping[str, JsonValue]) -> dict[str, str]:
    aliases = data.get("aliases") or {}
    return {str(k): _resolve_id(data, str(k)) for k in aliases}


def _link_status(
    data: Mapping[str, JsonValue],
    segments: Sequence[Mapping[str, JsonValue]] | None = None,
) -> JsonRecord:
    raw_clashes = list(data.get("clashes") or [])
    eff_segs = _effective_segments(data) if segments is None else segments
    clashes = public_clashes(raw_clashes, eff_segs)
    pending = _pending_count(data)
    raw_why = data.get("why")
    last_error = data.get("lastError")
    if raw_clashes:
        state = "both_changed"
        why = raw_why if raw_why in ("away", "grant") else None
        say = str(last_error) if last_error else None
    elif pending > 0 or raw_why in ("away", "grant", "sending") or bool(data.get("refreshPending")):
        state = "waiting"
        why = raw_why if raw_why in ("away", "grant", "sending") else "sending"
        say = str(last_error) if last_error else None
    else:
        state = "same"
        why = None
        say = None
    return {
        "state": state,
        "pending": pending,
        "clashes": clashes,
        "why": why,
        "say": say,
        "openUrl": data.get("openUrl"),
    }


def _map_versions(data: Mapping[str, JsonValue]) -> list[JsonRecord]:
    kept_entries = list(data.get("kept") or [])
    kept_by_ver: dict[int, list[dict[str, Any]]] = {}
    raw_versions = list(data["base"].get("versions") or [])
    known_versions = {int(v["version"]) for v in raw_versions if "version" in v}
    latest_ver = max(known_versions) if known_versions else None
    for entry in kept_entries:
        ver = entry.get("version")
        target = int(ver) if type(ver) is int and ver in known_versions else latest_ver
        if target is not None:
            kept_by_ver.setdefault(target, []).append(dict(entry))
    mapped: list[dict[str, Any]] = []
    for item in raw_versions:
        ver = int(item["version"])
        src = str(item.get("editSource") or "").strip()
        mapped.append({
            "version": ver,
            "at": item.get("at"),
            "where": _EDIT_SOURCE_LABELS.get(src),
            "by": item.get("editSourceName"),
            "what": item.get("what"),
            "kept": kept_by_ver.get(ver),
        })
    return mapped


def _map_refs(data: Mapping[str, JsonValue]) -> list[dict[str, str]] | dict[str, str]:
    refs_error = data["base"].get("refsError")
    if refs_error:
        return {"error": str(refs_error)}
    raw_refs = data["base"].get("refs")
    if not isinstance(raw_refs, list):
        return []
    return [
        {
            "id": str(r.get("id") or ""),
            "kind": str(r.get("kind")) if r.get("kind") in REF_KINDS else "link",
            "title": str(r.get("title") or ""),
            "note": str(r.get("note") or ""),
            "url": str(r.get("url") or ""),
        }
        for r in raw_refs
    ]


def _map_talk(data: Mapping[str, JsonValue]) -> JsonRecord:
    turns = data["base"].get("conversationTurns") or []
    if not turns:
        return _empty_talk()
    return {
        "earlierLabel": f"之前在策划台说过 {len(turns)} 句",
        "earlier": [dict(t) for t in turns],
        "now": [],
    }


def _record_locked_clashes(
    data: JsonRecord,
    base_segs: Sequence[Mapping[str, JsonValue]],
    now_segs: Sequence[Mapping[str, JsonValue]],
) -> list[JsonRecord]:
    """Detect remote edits to locally locked segments; keep locked text intact."""
    locks = set(data.get("locks") or [])
    if not locks:
        return []
    base_map = {str(s["id"]): str(s["text"]) for s in base_segs}
    now_map = {str(s["id"]): str(s["text"]) for s in now_segs}
    now_ids = set(now_map)
    existing_clashes = data.setdefault("clashes", [])
    locked_texts = data.setdefault("lockedTexts", {})
    existing_ids = {str(c.get("id")) for c in existing_clashes}
    added: list[dict[str, Any]] = []
    for sid in sorted(locks):
        if sid not in base_map:
            continue
        kept_local = str(locked_texts.get(sid, base_map[sid]))
        remote_text = now_map.get(sid)
        if remote_text != kept_local:
            locked_texts[sid] = kept_local
            if sid not in existing_ids:
                clash = {
                    "id": sid,
                    "base": kept_local,
                    "now": remote_text,
                    "mine": kept_local,
                    "reason": "locked",
                    "anchor": _nearest_surviving_anchor(base_segs, now_ids, sid),
                    "at": _now_iso(),
                }
                existing_clashes.append(clash)
                existing_ids.add(sid)
                added.append(clash)
    return added


def _handoff_fallback_segments(handoff: Mapping[str, JsonValue] | None, project: Mapping[str, JsonValue]) -> list[JsonRecord]:
    if isinstance(handoff, Mapping):
        descriptor = handoff.get("descriptor") or {}
        if isinstance(descriptor.get("segments"), list) and descriptor["segments"]:
            out: list[dict[str, Any]] = []
            for idx, seg in enumerate(descriptor["segments"], 1):
                if isinstance(seg, Mapping) and isinstance(seg.get("text"), str):
                    out.append({
                        "id": str(seg.get("id") or f"hf_{idx}"),
                        "title": "",
                        "text": seg["text"],
                        "locked": False,
                    })
            if out:
                return out
        copy_text = descriptor.get("copyText")
        if isinstance(copy_text, str) and copy_text.strip():
            lines = [ln.strip() for ln in copy_text.splitlines() if ln.strip()]
            return [{"id": f"hf_{idx}", "title": "", "text": ln, "locked": False} for idx, ln in enumerate(lines, 1)]
        shots = descriptor.get("shots")
        if isinstance(shots, list) and shots:
            out = []
            for idx, row in enumerate(shots, 1):
                if isinstance(row, Mapping):
                    text = str(row.get("dialogue") or row.get("subtitle") or "").strip()
                    if text:
                        sid = str((row.get("shot") or {}).get("shotId") or idx)
                        out.append({"id": f"hf_{sid}", "title": "", "text": text, "locked": False})
            if out:
                return out
    blocks = (project.get("documents") or {}).get(SCRIPT_DOC, {}).get("blocks") or []
    return split_blocks(blocks)


def _schedule_flush(app: StudioApplication, project_id: str, delay: float) -> None:
    k = _key(app.store.state_dir, project_id)
    with _LOCKS_GUARD:
        old = _TIMERS.pop(k, None)
        if old is not None:
            old.cancel()

        def _fire() -> None:
            with _LOCKS_GUARD:
                if _TIMERS.get(k) is timer:
                    _TIMERS.pop(k, None)
            try:
                if not _copy_path(app, project_id).exists():
                    return
                flush(app, project_id, force=False)
            except Exception as exc:
                logger.warning("后台补送稿子失败 %s：%s", project_id, exc, exc_info=True)

        timer = threading.Timer(max(0.05, float(delay)), _fire)
        timer.daemon = True
        _TIMERS[k] = timer
        timer.start()


def _cancel_timer(app: StudioApplication, project_id: str) -> None:
    k = _key(app.store.state_dir, project_id)
    with _LOCKS_GUARD:
        old = _TIMERS.pop(k, None)
        if old is not None:
            old.cancel()


def _apply_shown_locked(
    cur: JsonRecord,
    shown: Mapping[str, JsonValue],
    base_segs: Sequence[Mapping[str, JsonValue]],
    now_ts: float,
) -> bool:
    """Merge a fresh `port.show()` snapshot into `cur` (caller holds `_locked_copy`).

    Returns True when sendable local edits remain and a flush should run.
    """
    _record_locked_clashes(cur, base_segs, shown["segments"])
    if cur.get("mine"):
        remaining, new_clashes = _filter_remaining_mine(
            cur["mine"],
            base_segs,
            shown["segments"],
            aliases=cur.get("aliases") or {},
        )
        cur["mine"] = remaining
        _merge_clashes(cur, new_clashes, base_segs, shown["segments"])
    _update_base_from_shown(cur, shown, now=now_ts)
    has_sendable = bool(_wire_edits(cur)[0])
    if has_sendable:
        cur["why"] = "sending"
        cur["lastError"] = None
        cur["retryIndex"] = 0
        cur["nextRetryAt"] = None
        return True
    if cur.get("why") in ("away", "grant", "sending"):
        cur["why"] = None
        cur["lastError"] = None
        cur["retryIndex"] = 0
        cur["nextRetryAt"] = None
    return False


def _schedule_refresh(app: StudioApplication, project_id: str) -> None:
    k = _key(app.store.state_dir, project_id)
    with _LOCKS_GUARD:
        if k in _REFRESH_INFLIGHT:
            _REFRESH_PENDING.add(k)
            return
        _REFRESH_INFLIGHT.add(k)

    def _run() -> None:
        while True:
            try:
                _refresh_copy(app, project_id)
            except Exception as exc:
                logger.warning("后台重读策划台稿子失败 %s：%s", project_id, exc, exc_info=True)
            with _LOCKS_GUARD:
                if k in _REFRESH_PENDING:
                    _REFRESH_PENDING.discard(k)
                    continue
                _REFRESH_INFLIGHT.discard(k)
                return

    worker = threading.Thread(target=_run, daemon=True, name=f"desk-refresh-{project_id[:12]}")
    worker.start()


def _refresh_copy(app: StudioApplication, project_id: str) -> None:
    port = dp.port_for(app)
    trigger_flush = False
    for _attempt in range(3):
        with _locked_copy(app, project_id):
            data = _read_copy(app, project_id)
            if data is None or data.get("putState") == "created":
                return
            if data.get("sending") is not None:
                # Never replace base while an in-flight sending record is unresolved (#10).
                if not data.get("refreshPending"):
                    data["refreshPending"] = True
                    _write_copy(app, project_id, data)
                trigger_flush = True
                break
            work_id = data["workId"]
            base_ver = data["base"]["version"]
            base_segs = [dict(s) for s in data["base"]["segments"]]

        try:
            shown = port.show(work_id)
        except (dp.DeskAway, dp.DeskUnreadable) as exc:
            with _locked_copy(app, project_id):
                cur = _read_copy(app, project_id)
                if cur is not None:
                    cur["why"] = "away"
                    cur["lastError"] = exc.say
                    cur["refreshPending"] = True
                    _write_copy(app, project_id, cur)
            return
        except (dp.DeskDenied, dp.DeskForeign) as exc:
            with _locked_copy(app, project_id):
                cur = _read_copy(app, project_id)
                if cur is not None:
                    cur["why"] = "grant"
                    cur["lastError"] = exc.say
                    cur["refreshPending"] = True
                    _write_copy(app, project_id, cur)
            return

        retry_drift = False
        with _locked_copy(app, project_id):
            cur = _read_copy(app, project_id)
            if cur is None:
                return
            if cur.get("sending") is not None:
                cur["refreshPending"] = True
                _write_copy(app, project_id, cur)
                trigger_flush = True
            elif cur["base"]["version"] != base_ver:
                cur["refreshPending"] = True
                _write_copy(app, project_id, cur)
                retry_drift = True
            else:
                trigger_flush = _apply_shown_locked(cur, shown, base_segs, time.time())
                _write_copy(app, project_id, cur)
        if not retry_drift:
            break
    else:
        trigger_flush = True

    if trigger_flush:
        _schedule_flush(app, project_id, 0.1)


def _merge_clashes(
    data: JsonRecord,
    new_clashes: Sequence[Mapping[str, JsonValue]],
    base_segs: Sequence[Mapping[str, JsonValue]] = (),
    now_segs: Sequence[Mapping[str, JsonValue]] = (),
) -> None:
    existing = data.setdefault("clashes", [])
    by_id = {str(c.get("id")): c for c in existing if c.get("id")}
    now_ids = {str(s.get("id")) for s in now_segs}
    clashed_ids: set[str] = set()
    for clash in new_clashes:
        sid = str(clash.get("id") or "")
        if not sid:
            continue
        clashed_ids.add(sid)
        anchor = clash.get("anchor")
        if anchor is None and base_segs:
            anchor = _nearest_surviving_anchor(base_segs, now_ids, sid)
        entry = {
            "id": sid,
            "base": clash.get("base"),
            "now": clash.get("now"),
            "mine": clash.get("mine"),
            "reason": clash.get("reason") or "changed",
            "anchor": anchor if anchor is not None else "",
            "at": _now_iso(),
        }
        if sid in by_id:
            by_id[sid].update(entry)
        else:
            existing.append(entry)
            by_id[sid] = entry
    if clashed_ids:
        data["mine"] = [
            it for it in (data.get("mine") or [])
            if "after" in it or str(it.get("id") or "") not in clashed_ids
        ]


def _sending_landed(
    sending: Mapping[str, JsonValue],
    shown: Mapping[str, JsonValue],
) -> list[JsonRecord] | None:
    """Return matched `added` entries when `sending` landed on Planning Desk.

    Requires a `studio` version newer than `sending["baseVersion"]`. Since Planning
    Desk commits a patch batch atomically, at least one replace/insert outcome still
    holding (or all drops gone when the batch is drop-only) proves the batch landed.
    Unmatched inserts are omitted from `added` so no alias is recorded and none resend.
    """
    base_ver = int(sending["baseVersion"])
    if int(shown.get("version") or 0) <= base_ver:
        return None
    has_studio_after = any(
        int(v.get("version") or 0) > base_ver and v.get("editSource") == "studio"
        for v in (shown.get("versions") or [])
    )
    if not has_studio_after:
        return None
    edits = list(sending.get("edits") or [])
    if not edits:
        return None

    base_ids = {str(s["id"]) for s in (sending.get("baseSegments") or [])}
    now_segs = list(shown.get("segments") or [])
    now_map = {str(s["id"]): str(s["text"]) for s in now_segs}
    added: list[dict[str, Any]] = []
    used_ids: set[str] = set()
    anchor_cursor: dict[str, int] = {}
    has_replace_or_insert = False
    matched_any_replace_or_insert = False
    has_drop = False
    all_drops_gone = True

    for idx, edit in enumerate(edits):
        if edit.get("drop") is True:
            has_drop = True
            sid = str(edit.get("id") or "")
            if not sid or sid in now_map:
                all_drops_gone = False
            continue
        if "after" in edit:
            has_replace_or_insert = True
            anchor = str(edit.get("after") or "")
            target_text = str(edit.get("text") or "").strip()
            if not anchor:
                run_start = 0
            else:
                pos = next((i for i, s in enumerate(now_segs) if str(s["id"]) == anchor), -1)
                if pos < 0:
                    continue
                run_start = pos + 1
            start_idx = max(run_start, anchor_cursor.get(anchor, run_start))
            matched_id: str | None = None
            matched_pos = -1
            for cur_idx in range(start_idx, len(now_segs)):
                seg = now_segs[cur_idx]
                sid = str(seg["id"])
                if sid in base_ids:
                    break
                if sid in used_ids:
                    continue
                if str(seg.get("text") or "").strip() == target_text:
                    matched_id = sid
                    matched_pos = cur_idx
                    break
            if matched_id is None:
                continue
            used_ids.add(matched_id)
            anchor_cursor[anchor] = matched_pos + 1
            added.append({"index": idx, "id": matched_id})
            matched_any_replace_or_insert = True
            continue
        has_replace_or_insert = True
        sid = str(edit.get("id") or "")
        target_text = str(edit.get("text") or "").strip()
        if sid and sid in now_map and now_map[sid].strip() == target_text:
            matched_any_replace_or_insert = True

    if has_replace_or_insert:
        return added if matched_any_replace_or_insert else None
    if has_drop and all_drops_gone:
        return []
    return None


def _filter_remaining_mine(
    mine: Sequence[Mapping[str, JsonValue]],
    base_segs: Sequence[Mapping[str, JsonValue]],
    now_segs: Sequence[Mapping[str, JsonValue]],
    *,
    aliases: Mapping[str, str],
) -> tuple[list[JsonRecord], list[JsonRecord]]:
    """Split mine items into `(still_pending, new_clashes)` after re-reading remote `now_segs`."""
    base_map = {str(s["id"]): str(s["text"]) for s in base_segs}
    now_map = {str(s["id"]): str(s["text"]) for s in now_segs}
    now_ids = set(now_map)
    remaining: list[dict[str, Any]] = []
    clashes: list[dict[str, Any]] = []
    for item in mine:
        if "after" in item:
            updated = dict(item)
            anchor = str(updated.get("after") or "")
            if anchor and anchor in aliases:
                anchor = aliases[anchor]
            if anchor and anchor in base_map and anchor not in now_ids:
                # Deleted insert anchor is NOT a clash; walk backward to nearest surviving segment (#6).
                anchor = _nearest_surviving_anchor(base_segs, now_ids, anchor)
            updated["after"] = anchor
            remaining.append(updated)
            continue

        sid = str(item.get("id") or "")
        if item.get("drop") is True:
            change = {"id": sid, "drop": True}
        else:
            change = {"id": sid, "text": str(item.get("text") or "")}
        _merged, item_clashes = merge_changes(base_segs, now_segs, [change])
        if item_clashes:
            for cl in item_clashes:
                cl["anchor"] = _nearest_surviving_anchor(base_segs, now_ids, str(cl.get("id") or sid))
            clashes.extend(item_clashes)
            continue
        if item.get("drop") is True:
            if sid in now_map:
                remaining.append(dict(item))
            continue
        mine_text = str(item.get("text") or "").strip()
        if sid in now_map and now_map[sid].strip() == mine_text:
            continue
        updated = dict(item)
        updated["baseText"] = now_map.get(sid)
        remaining.append(updated)
    return remaining, clashes


def _apply_added_aliases(
    data: JsonRecord,
    sending_snap: Mapping[str, JsonValue],
    added: Sequence[Mapping[str, JsonValue]],
) -> dict[str, str]:
    """Record `tempId -> realId` in `aliases` and migrate locks/lockedTexts/clashes/mine."""
    index_to_temp = {
        int(entry["index"]): str(entry["tempId"])
        for entry in (sending_snap.get("newTempIds") or [])
        if isinstance(entry, Mapping) and "index" in entry and entry.get("tempId")
    }
    aliases = data.setdefault("aliases", {})
    new_map: dict[str, str] = {}
    for entry in added:
        idx = entry.get("index")
        real_id = entry.get("id")
        if type(idx) is not int or not isinstance(real_id, str) or not real_id:
            continue
        temp_id = index_to_temp.get(idx)
        if not temp_id:
            continue
        aliases[temp_id] = real_id
        new_map[temp_id] = real_id

    if not new_map:
        return {}

    locks: list[str] = []
    for lid in data.get("locks") or []:
        mapped = new_map.get(str(lid), str(lid))
        if mapped not in locks:
            locks.append(mapped)
    data["locks"] = locks

    locked_texts = data.get("lockedTexts") or {}
    if locked_texts:
        data["lockedTexts"] = {new_map.get(str(k), str(k)): v for k, v in locked_texts.items()}

    for cl in data.get("clashes") or []:
        cid = str(cl.get("id") or "")
        if cid in new_map:
            cl["id"] = new_map[cid]

    return new_map


def _combine_both(desk_text: str | None, mine_text: str | None) -> str:
    d = str(desk_text or "").strip()
    m = str(mine_text or "").strip()
    if d and m:
        if d[-1] in _CJK_END_PUNCT:
            return f"{d}{m}"
        return f"{d} {m}"
    return d or m


def _read_delivered_or_503(app: StudioApplication, project_id: str) -> JsonRecord | None:
    try:
        handoff = handoff_contract.read_delivered_handoff(app.store, project_id, device_id=None)
    except (ProjectStoreError, OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as exc:
        raise ScriptSheetError(503, "handoff_unreadable", "交稿记录没读到，请稍后再试。") from exc
    if handoff is not None:
        return handoff
    try:
        has_rec = bool(handoff_contract.has_delivered_record(app.store, project_id, device_id=None))
    except (ProjectStoreError, OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as exc:
        raise ScriptSheetError(503, "handoff_unreadable", "交稿记录没读到，请稍后再试。") from exc
    if has_rec:
        raise ScriptSheetError(503, "handoff_unreadable", "交稿记录在，但暂时读不出来，请稍后再试。")
    return None


def _raise_desk_error(exc: dp.DeskPortError) -> None:
    if isinstance(exc, (dp.DeskDenied, dp.DeskForeign)):
        raise ScriptSheetError(403, exc.code, exc.say) from exc
    if isinstance(exc, dp.DeskAway):
        raise ScriptSheetError(503, exc.code, exc.say) from exc
    if isinstance(exc, dp.DeskUnreadable) and exc.code == "not_found":
        raise ScriptSheetError(404, exc.code, exc.say) from exc
    raise ScriptSheetError(503, exc.code, exc.say) from exc


def _upsert_mine(data: JsonRecord, new_items: Sequence[Mapping[str, JsonValue]], base_map: Mapping[str, str]) -> list[str]:
    """Coalesce local changes into `data['mine']` keeping stable `new_` IDs.

    Never drops a replace edit solely because it equals `base_map[id]` (#3):
    if an in-flight `sending` holds an older edit, this revert must still survive.
    Deleting a temp ID already in `sending.newTempIds` leaves a `drop` tombstone
    so it gets deleted once the real Planning Desk ID is returned.
    """
    mine: list[dict[str, Any]] = list(data.get("mine") or [])
    sending_temp_ids = {
        str(entry.get("tempId") or "")
        for entry in ((data.get("sending") or {}).get("newTempIds") or [])
        if isinstance(entry, Mapping) and entry.get("tempId")
    }
    saved_ids: list[str] = []
    for raw in new_items:
        if "after" in raw:
            temp_id = str(raw.get("id") or _new_temp_id())
            resolved = _resolve_id(data, temp_id)
            new_text = str(raw.get("text") or "").strip()
            if resolved != temp_id:
                # Already aliased to a real Planning Desk ID: treat as edit/drop on the real segment.
                mine = [m for m in mine if "after" in m or str(m.get("id")) != resolved]
                if not new_text or raw.get("drop") is True:
                    if resolved in base_map:
                        mine.append({"id": resolved, "drop": True, "baseText": base_map[resolved], "at": _now_iso()})
                else:
                    mine.append({
                        "id": resolved,
                        "text": new_text,
                        "baseText": base_map.get(resolved),
                        "at": _now_iso(),
                    })
                saved_ids.append(resolved)
                continue
            insert_idx = next((i for i, m in enumerate(mine) if "after" in m and str(m.get("id") or "") == temp_id), -1)
            if insert_idx >= 0:
                if not new_text or raw.get("drop") is True:
                    removed = mine.pop(insert_idx)
                    reparent = str(removed.get("after") or "")
                    for m in mine:
                        if "after" in m and str(m.get("after") or "") == temp_id:
                            m["after"] = reparent
                    mine = [m for m in mine if "after" in m or str(m.get("id")) != temp_id]
                    if temp_id in sending_temp_ids:
                        mine.append({"id": temp_id, "drop": True, "baseText": None, "at": _now_iso()})
                elif str(mine[insert_idx].get("text") or "") != new_text:
                    mine[insert_idx] = {**mine[insert_idx], "text": new_text, "at": _now_iso()}
                saved_ids.append(temp_id)
                continue
            if temp_id in sending_temp_ids:
                # In-flight temp ID no longer in `mine`: treat as editing/dropping the in-flight segment.
                mine = [m for m in mine if "after" in m or str(m.get("id")) != temp_id]
                if not new_text or raw.get("drop") is True:
                    mine.append({"id": temp_id, "drop": True, "baseText": None, "at": _now_iso()})
                else:
                    mine.append({"id": temp_id, "text": new_text, "baseText": None, "at": _now_iso()})
                saved_ids.append(temp_id)
                continue
            if not new_text:
                continue
            anchor = _resolve_id(data, str(raw.get("after") or "")) if raw.get("after") else ""
            item = {
                "id": temp_id,
                "after": anchor,
                "text": new_text,
                "baseText": None,
                "at": _now_iso(),
            }
            mine.append(item)
            saved_ids.append(temp_id)
            continue

        sid = _resolve_id(data, str(raw["id"]))
        insert_idx = next((i for i, m in enumerate(mine) if "after" in m and str(m.get("id") or "") == sid), -1)
        if raw.get("drop") is True:
            if insert_idx >= 0:
                removed = mine.pop(insert_idx)
                reparent = str(removed.get("after") or "")
                for m in mine:
                    if "after" in m and str(m.get("after") or "") == sid:
                        m["after"] = reparent
            mine = [m for m in mine if "after" in m or str(m.get("id")) != sid]
            if sid in base_map:
                mine.append({"id": sid, "drop": True, "baseText": base_map[sid], "at": _now_iso()})
            elif sid in sending_temp_ids:
                mine.append({"id": sid, "drop": True, "baseText": None, "at": _now_iso()})
            saved_ids.append(sid)
            continue

        new_text = str(raw.get("text") or "").strip()
        if not new_text:
            if insert_idx >= 0:
                removed = mine.pop(insert_idx)
                reparent = str(removed.get("after") or "")
                for m in mine:
                    if "after" in m and str(m.get("after") or "") == sid:
                        m["after"] = reparent
            mine = [m for m in mine if "after" in m or str(m.get("id")) != sid]
            if sid in base_map:
                mine.append({"id": sid, "drop": True, "baseText": base_map[sid], "at": _now_iso()})
            elif sid in sending_temp_ids:
                mine.append({"id": sid, "drop": True, "baseText": None, "at": _now_iso()})
            saved_ids.append(sid)
            continue
        if insert_idx >= 0:
            if str(mine[insert_idx].get("text") or "") != new_text:
                mine[insert_idx] = {**mine[insert_idx], "text": new_text, "at": _now_iso()}
        else:
            mine = [m for m in mine if "after" in m or str(m.get("id")) != sid]
            mine.append({
                "id": sid,
                "text": new_text,
                "baseText": base_map.get(sid),
                "at": _now_iso(),
            })
        saved_ids.append(sid)
    data["mine"] = mine
    return saved_ids


def _derive_changes_from_text(now_segs: Sequence[Mapping[str, JsonValue]], text: str) -> list[JsonRecord]:
    lines = [ln.strip() for ln in str(text or "").splitlines() if ln.strip()]
    proposed = carry_ids(now_segs, lines, id_factory=_new_temp_id)
    now_ids = {str(s["id"]) for s in now_segs}
    now_map = {str(s["id"]): str(s["text"]) for s in now_segs}
    proposed_ids = {str(s["id"]) for s in proposed}
    changes: list[dict[str, Any]] = []
    prev_id = ""
    for seg in proposed:
        sid = str(seg["id"])
        if sid not in now_ids:
            changes.append({"id": sid, "after": prev_id, "text": seg["text"]})
        elif seg["text"] != now_map[sid]:
            changes.append({"id": sid, "text": seg["text"]})
        prev_id = sid
    for seg in now_segs:
        sid = str(seg["id"])
        if sid not in proposed_ids:
            changes.append({"id": sid, "drop": True})
    return changes


def _validate_changes(raw_changes: Sequence[JsonValue]) -> list[JsonRecord]:
    cleaned: list[dict[str, Any]] = []
    for entry in raw_changes:
        if not isinstance(entry, dict):
            raise ScriptSheetError(400, "invalid_parameters", "请检查改动内容后再试。")
        has_was = "was" in entry and entry.get("was") is not None
        if has_was and not isinstance(entry.get("was"), str):
            raise ScriptSheetError(400, "invalid_parameters", "改动前的文字必须是字符串。")
        was_val = str(entry["was"]).strip() if has_was else None
        if entry.get("drop") is True:
            sid = str(entry.get("id") or "")
            if not sid:
                raise ScriptSheetError(400, "invalid_parameters", "删除段落需要段编号。")
            item: dict[str, Any] = {"id": sid, "drop": True}
            if has_was:
                item["was"] = was_val
            cleaned.append(item)
        elif "after" in entry:
            item = {
                "after": str(entry.get("after") or ""),
                "text": str(entry.get("text") or "").strip(),
            }
            if isinstance(entry.get("id"), str) and entry["id"]:
                item["id"] = entry["id"]
            if has_was:
                item["was"] = was_val
            cleaned.append(item)
        else:
            sid = str(entry.get("id") or "")
            if not sid or "text" not in entry:
                raise ScriptSheetError(400, "invalid_parameters", "修改段落需要段编号和文字。")
            item = {"id": sid, "text": str(entry.get("text") or "").strip()}
            if has_was:
                item["was"] = was_val
            cleaned.append(item)
    return cleaned


def _load_project(app: StudioApplication, project_id: str) -> JsonRecord:
    try:
        return app.store.get_project(project_id)
    except ProjectStoreError as exc:
        raise _from_store_error(exc) from exc


def _local_script_segments(app: StudioApplication, project_id: str) -> list[JsonRecord]:
    project = _load_project(app, project_id)
    blocks = (project.get("documents") or {}).get(SCRIPT_DOC, {}).get("blocks") or []
    return split_blocks(blocks)


def _record_retry_away(app: StudioApplication, project_id: str, exc: dp.DeskPortError, clock: Callable[[], float]) -> JsonRecord:
    is_timeout = isinstance(exc, dp.DeskAway) and exc.code == "timeout"
    with _locked_copy(app, project_id):
        cur = _read_copy(app, project_id)
        if cur is not None:
            idx = int(cur.get("retryIndex") or 0)
            first_timeout = is_timeout and idx == 0
            status = "busy" if first_timeout else "away"
            why = "sending" if first_timeout else "away"
            delay = RETRY_DELAYS[min(idx, len(RETRY_DELAYS) - 1)]
            cur["why"] = why
            cur["lastError"] = exc.say
            cur["retryIndex"] = idx + 1
            cur["nextRetryAt"] = clock() + delay
            _write_copy(app, project_id, cur)
            _schedule_flush(app, project_id, delay)
            result: dict[str, Any] = {"status": status, "projectId": project_id, "retryIn": delay}
            if first_timeout:
                result["reason"] = "timeout"
            return result
    return {"status": "away", "projectId": project_id, "retryIn": RETRY_DELAYS[0]}


def _record_retry_grant(app: StudioApplication, project_id: str, exc: dp.DeskPortError, clock: Callable[[], float]) -> JsonRecord:
    with _locked_copy(app, project_id):
        cur = _read_copy(app, project_id)
        if cur is not None:
            cur["why"] = "grant"
            cur["lastError"] = exc.say
            cur["nextRetryAt"] = clock() + RETRY_DELAYS[-1]
            _write_copy(app, project_id, cur)
    return {"status": "grant", "projectId": project_id}


class DeskSource:
    """Planning Desk script source backed by `state_dir/script-copies/<projectId>.json`."""

    def __init__(
        self,
        app: StudioApplication,
        project_id: str,
        *,
        work_id: str,
        handoff: JsonRecord | None = None,
    ) -> None:
        self.app = app
        self.project_id = project_id
        self.work_id = work_id
        self.handoff = handoff

    def _seed_copy_online(self) -> JsonRecord | None:
        """Fetch initial copy outside lock when none exists yet; return None when offline."""
        port = dp.port_for(self.app)
        try:
            shown = port.show(self.work_id)
        except (dp.DeskAway, dp.DeskDenied):
            return None
        except dp.DeskPortError as exc:
            _raise_desk_error(exc)
            return None

        with _locked_copy(self.app, self.project_id):
            existing = _read_copy(self.app, self.project_id)
            if existing is not None:
                return existing
            data = _new_copy(self.project_id, self.work_id, shown)
            _write_copy(self.app, self.project_id, data)
            return data

    def _ensure_copy(self, offline_message: str) -> JsonRecord:
        """Read copy or seed it online OUTSIDE the file lock to avoid deadlock (#1)."""
        data = _read_copy(self.app, self.project_id)
        if data is not None:
            return data
        seeded = self._seed_copy_online()
        if seeded is None:
            raise ScriptSheetError(503, "desk_away", offline_message)
        return seeded

    def _readonly_handoff_sheet(self, project: JsonRecord, page: str, *, why: str = "away") -> JsonRecord:
        segments = _handoff_fallback_segments(self.handoff, project)
        seconds = estimate_seconds([s["text"] for s in segments])
        board_doc = project["documents"].get("storyboard") or {}
        board_shots = len(split_blocks(board_doc.get("blocks") or []))
        doc_version = int(project["documents"][SCRIPT_DOC]["version"])
        steps, group = _steps_and_group(self.app, project, doc_version)
        return {
            "projectId": project["id"],
            "page": page,
            "title": str(project.get("title") or ""),
            "group": group,
            "version": doc_version,
            "readAt": _read_at(),
            "link": {"state": "waiting", "pending": 0, "clashes": [], "why": why, "say": None, "openUrl": None},
            "canEdit": {"script": False, "board": False, "plan": False},
            "tabs": {
                "script": {"version": doc_version},
                "board": {"shots": board_shots, "missing": 0, "due": 0},
                "plan": {"seconds": seconds},
            },
            "steps": steps,
            "script": (
                {"seconds": seconds, "affects": [], "segments": _public_segments(segments), "renamed": {}}
                if page == "script"
                else None
            ),
            "board": None,
            "plan": None,
            "ai": _empty_ai(),
            "talk": _empty_talk(),
            "versions": [],
            "finalVersion": None,
            "refs": [],
        }

    def read(self, page: str = "script") -> JsonRecord:
        project = _load_project(self.app, self.project_id)
        data = _read_copy(self.app, self.project_id)
        if data is None:
            data = self._seed_copy_online()
            if data is None:
                return self._readonly_handoff_sheet(project, page, why="away")

        last_checked = float(data.get("lastCheckedAt") or 0.0)
        if (time.time() - last_checked) > REFRESH_AFTER_SECONDS and data.get("putState") != "created":
            need_refresh = False
            with _locked_copy(self.app, self.project_id):
                cur = _read_copy(self.app, self.project_id)
                if cur is not None:
                    if (
                        cur.get("putState") != "created"
                        and (time.time() - float(cur.get("lastCheckedAt") or 0.0)) > REFRESH_AFTER_SECONDS
                    ):
                        if not cur.get("refreshPending"):
                            cur["refreshPending"] = True
                            _write_copy(self.app, self.project_id, cur)
                        need_refresh = True
                    data = cur
            if need_refresh:
                _schedule_refresh(self.app, self.project_id)

        segments = _effective_segments(data)
        seconds = estimate_seconds([s["text"] for s in segments])
        board_doc = project["documents"].get("storyboard") or {}
        board_shots = len(split_blocks(board_doc.get("blocks") or []))
        base_version = int(data["base"]["version"])
        steps, group = _steps_and_group(self.app, project, base_version)
        link = _link_status(data, segments)
        return {
            "projectId": project["id"],
            "page": page,
            "title": str(project.get("title") or ""),
            "group": group,
            "version": base_version,
            "readAt": _read_at(),
            "link": link,
            "canEdit": {"script": True, "board": False, "plan": False},
            "tabs": {
                "script": {"version": base_version},
                "board": {"shots": board_shots, "missing": 0, "due": 0},
                "plan": {"seconds": seconds},
            },
            "steps": steps,
            "script": (
                {
                    "seconds": seconds,
                    "affects": [],
                    "segments": _public_segments(segments),
                    "renamed": _public_renamed(data),
                }
                if page == "script"
                else None
            ),
            "board": None,
            "plan": None,
            "ai": _empty_ai(),
            "talk": _map_talk(data),
            "versions": _map_versions(data),
            "finalVersion": data["base"].get("finalVersion"),
            "refs": _map_refs(data),
        }

    def save_draft(
        self,
        *,
        base_version: int,
        changes: list[JsonRecord] | None = None,
        text: str | None = None,
        actor: str = "user",
        reason: str = "script_draft",
    ) -> JsonRecord:
        if (changes is None) == (text is None):
            raise ScriptSheetError(400, "invalid_parameters", "请只传 changes 或整篇 text。")
        if isinstance(base_version, bool) or not isinstance(base_version, int) or base_version < 1:
            raise ScriptSheetError(422, "version_invalid", "版本号必须是正整数。")

        self._ensure_copy("还没拿到策划台那份稿子，连上再改。")

        with _locked_copy(self.app, self.project_id):
            data = _read_copy(self.app, self.project_id)
            if data is None:
                raise ScriptSheetError(503, "copy_unreadable", "这篇稿子的本机副本不见了。")

            locks = set(data.get("locks") or [])
            now_segs = _effective_segments(data)
            if changes is not None:
                cleaned = _validate_changes(changes)
            else:
                cleaned = _derive_changes_from_text(now_segs, str(text or ""))

            # Resolve aliases and reject missing, clashed, or locked segments before writing anything.
            now_ids = {str(s["id"]) for s in now_segs}
            clash_ids = {str(c.get("id")) for c in (data.get("clashes") or []) if c.get("id")}
            base_segs = list(data["base"]["segments"])
            base_map = {str(s["id"]): str(s["text"]) for s in base_segs}
            base_ver = int(data["base"]["version"])
            mine_list = list(data.get("mine") or [])
            mine_insert_ids = {
                str(m.get("id") or "") for m in mine_list if "after" in m and m.get("id")
            }
            sending = data.get("sending") or {}
            sending_edits = sending.get("edits") or []
            sending_temp_texts: dict[str, str] = {}
            for entry in sending.get("newTempIds") or []:
                if isinstance(entry, Mapping) and entry.get("tempId"):
                    tid = str(entry["tempId"])
                    e_idx = entry.get("index")
                    if type(e_idx) is int and 0 <= e_idx < len(sending_edits):
                        sending_temp_texts[tid] = str(sending_edits[e_idx].get("text") or "").strip()
                    else:
                        sending_temp_texts.setdefault(tid, "")
            sending_temp_ids = set(sending_temp_texts)
            batch_new_ids: set[str] = set()
            skipped_after: dict[str, str] = {}
            resolved_cleaned: list[dict[str, Any]] = []
            was_clashes: list[dict[str, Any]] = []
            kept_added: list[dict[str, Any]] = []
            # Track effective unsent state across items within the same batch: sid -> (has_M, M_text_or_None)
            batch_mine_state: dict[str, tuple[bool, str | None]] = {}

            def _mine_state(seg_id: str) -> tuple[bool, str | None]:
                if seg_id in batch_mine_state:
                    return batch_mine_state[seg_id]
                entry = next(
                    (
                        m for m in mine_list
                        if (
                            ("after" in m and str(m.get("id") or "") == seg_id)
                            or ("after" not in m and _resolve_id(data, str(m.get("id") or "")) == seg_id)
                        )
                    ),
                    None,
                )
                if entry is not None:
                    val = None if entry.get("drop") is True else str(entry.get("text") or "").strip()
                    return True, val
                if seg_id in sending_temp_texts:
                    return True, sending_temp_texts[seg_id]
                return False, None

            def _resolve_skipped(after_id: str) -> str:
                cur = after_id
                seen: set[str] = set()
                while cur in skipped_after and cur not in seen:
                    seen.add(cur)
                    cur = skipped_after[cur]
                return cur

            def _append_kept(seg_id: str, old_text: str) -> None:
                if not old_text:
                    return
                if any(
                    k.get("segmentId") == seg_id and k.get("text") == old_text and k.get("version") == base_ver
                    for k in (data.get("kept") or [])
                ) or any(
                    k.get("segmentId") == seg_id and k.get("text") == old_text and k.get("version") == base_ver
                    for k in kept_added
                ):
                    return
                kept_added.append({
                    "id": f"kept_{secrets.token_hex(4)}",
                    "version": base_ver,
                    "at": _now_iso(),
                    "segmentId": seg_id,
                    "text": old_text,
                    "kept": "here",
                })

            for ch in cleaned:
                item = dict(ch)
                has_was = "was" in item and item.get("was") is not None
                was_text = str(item.get("was")).strip() if has_was else None

                if "after" in item:
                    raw_id = item.get("id") if isinstance(item.get("id"), str) and item["id"] else ""
                    resolved_id = _resolve_id(data, raw_id) if raw_id else ""
                    is_existing_temp = bool(
                        raw_id and (
                            resolved_id != raw_id
                            or raw_id in mine_insert_ids
                            or raw_id in sending_temp_ids
                            or raw_id in batch_new_ids
                        )
                    )
                    if is_existing_temp:
                        target_id = resolved_id
                        if target_id in clash_ids:
                            raise ScriptSheetError(409, "block_clashed", "这一段两边都改过，先挑一句")
                        if target_id in locks:
                            raise ScriptSheetError(409, "block_locked", "这一段已锁住，不能改。")
                        if resolved_id != raw_id:
                            # Already aliased to a real Planning Desk segment: treat as edit/drop on real ID.
                            if not has_was:
                                has_m, m_val = _mine_state(target_id)
                                desk_raw = base_map.get(target_id)
                                b_val = desk_raw.strip() if desk_raw is not None else None
                                eff_val = m_val if has_m else b_val
                                new_t = str(item.get("text") or "").strip() or None
                                if new_t == eff_val:
                                    batch_new_ids.add(raw_id)
                                    continue
                                if eff_val is not None:
                                    _append_kept(target_id, eff_val)
                            if not item.get("text"):
                                item = {"id": target_id, "drop": True}
                            else:
                                item = {"id": target_id, "text": item["text"]}
                            if has_was:
                                item["was"] = was_text
                            batch_new_ids.add(raw_id)
                        elif not item.get("text"):
                            if not has_was:
                                has_m, m_val = _mine_state(raw_id)
                                if has_m and m_val is not None:
                                    _append_kept(raw_id, m_val)
                            item = {"id": target_id, "drop": True}
                            if has_was:
                                item["was"] = was_text
                        else:
                            # Still in mine inserts or sending.newTempIds: compare against M, keep position.
                            new_t = str(item["text"]).strip()
                            has_m, m_val = _mine_state(raw_id)
                            if has_m and new_t == m_val:
                                batch_new_ids.add(raw_id)
                                continue
                            if has_m and m_val is not None and (not has_was or was_text != m_val):
                                _append_kept(raw_id, m_val)
                            batch_new_ids.add(raw_id)
                            batch_mine_state[raw_id] = (True, new_t)
                            resolved_cleaned.append(item)
                            continue
                    else:
                        raw_after = _resolve_skipped(str(item.get("after") or ""))
                        anchor = _resolve_id(data, raw_after) if raw_after else ""
                        if not item.get("text"):
                            if raw_id:
                                skipped_after[raw_id] = anchor
                            continue
                        if anchor and anchor not in now_ids and anchor not in batch_new_ids:
                            if anchor in clash_ids:
                                raise ScriptSheetError(409, "block_clashed", "这一段两边都改过，先挑一句")
                            raise ScriptSheetError(409, "block_missing", "这一段已经不在了，刷新看看再改")
                        item["after"] = anchor
                        if raw_id:
                            batch_new_ids.add(raw_id)
                            batch_mine_state[raw_id] = (True, str(item["text"]).strip())
                        resolved_cleaned.append(item)
                        continue

                # Non-insert edit or drop
                item["id"] = _resolve_id(data, item["id"])
                sid = item["id"]
                if item.get("drop") is not True and not str(item.get("text") or "").strip():
                    item = {"id": sid, "drop": True, **({"was": was_text} if has_was else {})}
                is_drop = item.get("drop") is True
                if sid in clash_ids:
                    raise ScriptSheetError(409, "block_clashed", "这一段两边都改过，先挑一句")
                if sid in locks:
                    raise ScriptSheetError(409, "block_locked", "这一段已锁住，不能改。")

                has_m, m_val = _mine_state(sid)
                new_t: str | None = None if is_drop else str(item.get("text") or "").strip()

                if sid not in now_ids and sid not in sending_temp_ids and not has_m:
                    if has_was:
                        if is_drop:
                            continue
                        was_clashes.append({
                            "id": sid,
                            "base": was_text,
                            "now": None,
                            "mine": new_t,
                            "reason": "deleted",
                            "anchor": _nearest_surviving_anchor(base_segs, set(base_map), sid),
                        })
                        continue
                    raise ScriptSheetError(409, "block_missing", "这一段已经不在了，刷新看看再改")

                if has_was:
                    desk_raw = base_map.get(sid)
                    b_val = desk_raw.strip() if desk_raw is not None else None
                    eff_val = m_val if has_m else b_val

                    # Row 1: T matches current effective text (M if present, else B) -> no-op
                    if new_t == eff_val:
                        continue

                    if has_m:
                        # Row 2: has M and was == M -> normal edit, no `kept`
                        # Row 3: has M and was != M -> another window wrote M; later save wins, M -> `kept`, no clash
                        if was_text != m_val and m_val is not None:
                            _append_kept(sid, m_val)
                    else:
                        # No M: compare against B
                        if b_val is None:
                            # Segment not on desk anymore
                            if is_drop:
                                continue
                            was_clashes.append({
                                "id": sid,
                                "base": was_text,
                                "now": None,
                                "mine": new_t,
                                "reason": "deleted",
                                "anchor": _nearest_surviving_anchor(base_segs, set(base_map), sid),
                            })
                            continue
                        # Row 4: no M and was == B -> normal edit
                        # Row 5: no M and was != B and T != B -> desk changed, record clash
                        if was_text != b_val:
                            was_clashes.append({
                                "id": sid,
                                "base": was_text,
                                "now": desk_raw,
                                "mine": new_t,
                                "reason": "edited" if is_drop else "changed",
                            })
                            continue

                batch_mine_state[sid] = (True, new_t)
                resolved_cleaned.append(item)

            if resolved_cleaned:
                preview_items = [
                    it for it in resolved_cleaned
                    if not ("after" in it and str(it.get("id") or "") in sending_temp_ids)
                ]
                preview, _ = merge_changes(now_segs, now_segs, preview_items)
                if not preview:
                    raise ScriptSheetError(422, EMPTY_SCRIPT_CODE, EMPTY_SCRIPT_MESSAGE)
                if len(preview) > MAX_SEGMENTS:
                    raise ScriptSheetError(422, "too_many_segments", "段数太多，请分成两条稿子写。")

            if kept_added:
                data.setdefault("kept", []).extend(kept_added)

            saved_ids: list[str] = []
            if resolved_cleaned:
                saved_ids = _upsert_mine(data, resolved_cleaned, base_map)
                data["lastEditedAt"] = time.time()
                if data.get("why") not in ("away", "grant"):
                    data["why"] = "sending"

            if was_clashes:
                _merge_clashes(data, was_clashes, base_segs, base_segs)

            if resolved_cleaned or was_clashes or kept_added:
                _write_copy(self.app, self.project_id, data)

            final_segs = _effective_segments(data)
            link = _link_status(data, final_segs)
            version_out = int(data["base"]["version"])
            clashes_out = link["clashes"]
            renamed_out = _public_renamed(data)

        if resolved_cleaned:
            _schedule_flush(self.app, self.project_id, DEBOUNCE_SECONDS)
        return {
            "version": version_out,
            "saved": saved_ids,
            "clashes": clashes_out,
            "renamed": renamed_out,
            "segments": _public_segments(final_segs),
            "seconds": estimate_seconds([s["text"] for s in final_segs]),
            "link": link,
        }

    def set_lock(
        self,
        *,
        base_version: int,
        segment_id: str,
        locked: bool,
        actor: str = "user",
    ) -> JsonRecord:
        self._ensure_copy("还没拿到策划台那份稿子，连上再锁。")

        with _locked_copy(self.app, self.project_id):
            data = _read_copy(self.app, self.project_id)
            if data is None:
                raise ScriptSheetError(503, "copy_unreadable", "这篇稿子的本机副本不见了。")
            resolved_id = _resolve_id(data, segment_id)
            clash_ids = {str(c.get("id")) for c in (data.get("clashes") or []) if c.get("id")}
            segs = _effective_segments(data)
            if resolved_id in clash_ids:
                raise ScriptSheetError(409, "block_clashed", "这一段两边都改过，先挑一句")
            if not any(s["id"] == resolved_id for s in segs):
                raise ScriptSheetError(409, "block_missing", "这一段已经不在了，刷新看看再改")
            locks = list(data.get("locks") or [])
            if locked:
                if resolved_id not in locks:
                    locks.append(resolved_id)
            else:
                locks = [x for x in locks if x != resolved_id]
                (data.get("lockedTexts") or {}).pop(resolved_id, None)
            data["locks"] = locks
            _write_copy(self.app, self.project_id, data)
            final_segs = _effective_segments(data)
            return {
                "version": int(data["base"]["version"]),
                "segmentId": resolved_id,
                "locked": bool(locked),
                "renamed": _public_renamed(data),
                "segments": _public_segments(final_segs),
            }

    def compare(self, *, from_version: int, to_version: int) -> JsonRecord:
        data = self._ensure_copy("连不上策划台，暂时看不了版本对比。")
        port = dp.port_for(self.app)
        base_ver = int(data["base"]["version"])
        try:
            from_segs = (
                data["base"]["segments"]
                if from_version == base_ver
                else port.show(self.work_id, version=from_version)["segments"]
            )
            to_segs = (
                data["base"]["segments"]
                if to_version == base_ver
                else port.show(self.work_id, version=to_version)["segments"]
            )
        except dp.DeskPortError as exc:
            _raise_desk_error(exc)
            raise  # unreachable

        from_map = {s["id"]: s for s in from_segs}
        to_map = {s["id"]: s for s in to_segs}
        rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        for seg in to_segs:
            sid = seg["id"]
            seen.add(sid)
            if sid not in from_map:
                rows.append({"id": sid, "status": "added", "from": None, "to": seg["text"], "runs": runs("", seg["text"])})
            elif from_map[sid]["text"] != seg["text"]:
                rows.append({
                    "id": sid,
                    "status": "changed",
                    "from": from_map[sid]["text"],
                    "to": seg["text"],
                    "runs": runs(from_map[sid]["text"], seg["text"]),
                })
            else:
                rows.append({"id": sid, "status": "same", "from": seg["text"], "to": seg["text"], "runs": []})
        for seg in from_segs:
            if seg["id"] not in seen:
                rows.append({"id": seg["id"], "status": "dropped", "from": seg["text"], "to": None, "runs": []})
        diff_lines = [
            f"- {r['from']}" if r["status"] == "dropped"
            else f"+ {r['to']}" if r["status"] == "added"
            else f"- {r['from']}\n+ {r['to']}"
            for r in rows if r["status"] != "same"
        ]
        return {
            "projectId": self.project_id,
            "fromVersion": from_version,
            "toVersion": to_version,
            "diff": "\n".join(diff_lines),
            "segments": rows,
        }

    def restore(
        self,
        *,
        base_version: int,
        target_version: int,
        segment_id: str | None = None,
        actor: str = "user",
    ) -> JsonRecord:
        self._ensure_copy("连不上策划台，暂时不能退回旧版。")

        with _locked_copy(self.app, self.project_id):
            data = _read_copy(self.app, self.project_id)
            if data is None:
                raise ScriptSheetError(503, "copy_unreadable", "这篇稿子的本机副本不见了。")
            locks = set(data.get("locks") or [])
            clash_ids = {str(c.get("id")) for c in (data.get("clashes") or []) if c.get("id")}
            resolved_seg = _resolve_id(data, segment_id) if segment_id is not None else None
            if resolved_seg is not None and resolved_seg in clash_ids:
                raise ScriptSheetError(409, "block_clashed", "这一段两边都改过，先挑一句")
            if resolved_seg is not None and resolved_seg in locks:
                raise ScriptSheetError(409, "block_locked", "这一段已锁住，不能退回。")
            now_segs = _effective_segments(data)

        port = dp.port_for(self.app)
        try:
            target = port.show(self.work_id, version=target_version)
        except dp.DeskPortError as exc:
            _raise_desk_error(exc)
            raise  # unreachable

        target_segs = target["segments"]
        now_by_id = {s["id"]: s for s in now_segs}
        now_ids = set(now_by_id)
        if resolved_seg is not None:
            t_seg = next((s for s in target_segs if s["id"] == resolved_seg), None)
            if t_seg is None:
                if resolved_seg not in now_by_id:
                    raise ScriptSheetError(409, "block_missing", "这一段已经不在了，刷新看看再改")
                raise ScriptSheetError(404, "block_not_found", "那一版里没有这一段。")
            if resolved_seg in now_by_id:
                changes = [{"id": resolved_seg, "text": t_seg["text"]}]
            else:
                anchor = _nearest_surviving_anchor(target_segs, now_ids, resolved_seg)
                changes = [{"id": _new_temp_id(), "after": anchor, "text": t_seg["text"]}]
        else:
            target_by_id = {s["id"]: s for s in target_segs}
            changes = []
            prev_id = ""
            for t_seg in target_segs:
                sid = t_seg["id"]
                if sid in locks:
                    prev_id = sid
                    continue
                if sid not in now_by_id:
                    temp_id = _new_temp_id()
                    changes.append({"id": temp_id, "after": prev_id, "text": t_seg["text"]})
                    prev_id = temp_id
                else:
                    if now_by_id[sid]["text"] != t_seg["text"]:
                        changes.append({"id": sid, "text": t_seg["text"]})
                    prev_id = sid
            for n_seg in now_segs:
                sid = n_seg["id"]
                if sid in locks:
                    continue
                if sid not in target_by_id:
                    changes.append({"id": sid, "drop": True})

        with _locked_copy(self.app, self.project_id):
            data = _read_copy(self.app, self.project_id)
            if data is None:
                raise ScriptSheetError(503, "copy_unreadable", "这篇稿子的本机副本不见了。")
            if resolved_seg is not None:
                cur_clashes = {str(c.get("id")) for c in (data.get("clashes") or []) if c.get("id")}
                cur_locks = set(data.get("locks") or [])
                if resolved_seg in cur_clashes:
                    raise ScriptSheetError(409, "block_clashed", "这一段两边都改过，先挑一句")
                if resolved_seg in cur_locks:
                    raise ScriptSheetError(409, "block_locked", "这一段已锁住，不能退回。")
            base_map = {str(s["id"]): str(s["text"]) for s in data["base"]["segments"]}
            _upsert_mine(data, changes, base_map)
            data["lastEditedAt"] = time.time()
            if data.get("why") not in ("away", "grant"):
                data["why"] = "sending"
            _write_copy(self.app, self.project_id, data)
            final_segs = _effective_segments(data)
            version_out = int(data["base"]["version"])
            renamed_out = _public_renamed(data)

        _schedule_flush(self.app, self.project_id, DEBOUNCE_SECONDS)
        return {
            "version": version_out,
            "targetVersion": int(target_version),
            "segmentId": resolved_seg,
            "renamed": renamed_out,
            "segments": _public_segments(final_segs),
            "seconds": estimate_seconds([s["text"] for s in final_segs]),
        }

    def add_ref(
        self,
        *,
        base_version: int,
        title: str,
        url: str,
        kind: str = "link",
        platform: str = "未指定",
        note: str = "",
        actor: str = "user",
        path: str | Path | None = None,
        imagePath: str | Path | None = None,
        dataBytes: bytes | None = None,
    ) -> JsonRecord:
        if kind not in REF_KINDS:
            raise ScriptSheetError(422, "invalid_parameters", "参考类型不支持。")
        port = dp.port_for(self.app)
        if kind == "image":
            item: dict[str, Any] = {"kind": "image", "title": title, "note": note}
            if dataBytes is not None:
                item["dataBytes"] = bytes(dataBytes)
            else:
                item["path"] = Path(path or imagePath or url)
        else:
            item = {"kind": kind, "url": url, "title": title, "note": note}
        try:
            created = port.add_ref(self.work_id, item)
        except ValueError as exc:
            raise ScriptSheetError(422, "image_invalid", str(exc)) from exc
        except dp.DeskPortError as exc:
            _raise_desk_error(exc)
            raise  # unreachable

        with _locked_copy(self.app, self.project_id):
            data = _read_copy(self.app, self.project_id)
            if data is not None and isinstance(data["base"].get("refs"), list):
                data["base"]["refs"].append(dict(created))
                _write_copy(self.app, self.project_id, data)
            refs_out = _map_refs(data) if data is not None else [created]
        return {"projectId": self.project_id, "ref": created, "refs": refs_out}


def is_put_pending(app: StudioApplication, project_id: str) -> bool:
    """Return True when a local-only script already created a Planning Desk work awaiting body."""
    if not _copy_path(app, project_id).exists():
        return False
    data = _read_copy(app, project_id)
    return data is not None and data.get("putState") == "created"


def open_source(app: StudioApplication, project_id: str) -> DeskSource | None:
    """Return DeskSource if project has a copy with workId or a delivered handoff.

    While `putState == "created"`, the script is still served by `LocalSource`.
    """
    data = _read_copy(app, project_id)
    if data is not None:
        if data.get("putState") == "created":
            return None
        return DeskSource(app, project_id, work_id=data["workId"])
    handoff = _read_delivered_or_503(app, project_id)
    if handoff is None:
        return None
    work_id = str((handoff.get("identity") or {}).get("publicVariantId") or "").strip()
    if not work_id:
        raise ScriptSheetError(503, "handoff_unreadable", "交稿里缺少策划台作品编号。")
    return DeskSource(app, project_id, work_id=work_id, handoff=handoff)


def flush(
    app: StudioApplication,
    project_id: str,
    *,
    force: bool = False,
    now_fn: Callable[[], float] | None = None,
) -> JsonRecord:
    """Single-flight flush of local copy changes to Planning Desk."""
    pid = _validate_project_id(project_id)
    clock = now_fn or time.time
    f_lock = _flush_lock(app.store.state_dir, pid)
    if not f_lock.acquire(blocking=False):
        return {"status": "busy", "projectId": pid}
    try:
        return _flush_locked(app, pid, force=force, clock=clock)
    finally:
        f_lock.release()


def _prune_unchanged_mine(data: JsonRecord) -> None:
    base_map = {str(s["id"]): str(s["text"]) for s in data["base"]["segments"]}
    data["mine"] = [
        it for it in (data.get("mine") or [])
        if "after" in it
        or (it.get("drop") is True and str(it.get("id") or "") in base_map)
        or (
            not it.get("drop")
            and str(it.get("id") or "") in base_map
            and str(it.get("text") or "").strip() != base_map[str(it["id"])].strip()
        )
    ]


def _complete_send(
    app: StudioApplication,
    project_id: str,
    sending_snap: Mapping[str, JsonValue],
    *,
    is_put: bool,
    version: int,
    remote_segs: Sequence[Mapping[str, JsonValue]],
    added: Sequence[Mapping[str, JsonValue]],
    refreshed: Mapping[str, JsonValue] | None,
    unchanged: bool,
    clock: Callable[[], float],
) -> JsonRecord | None:
    """Shared completion path for a confirmed send and a landed lost-receipt send.

    Returns the flush result dict when no more sendable edits remain, or None to loop.
    """
    local_segs = _local_script_segments(app, project_id) if is_put else None
    with _locked_copy(app, project_id):
        cur = _read_copy(app, project_id)
        if cur is None:
            return {"status": "saved", "projectId": project_id, "version": int(version)}
        base_segs = sending_snap["baseSegments"]
        _apply_added_aliases(cur, sending_snap, added)
        if not is_put:
            _record_locked_clashes(cur, base_segs, remote_segs)
        if refreshed is not None:
            _update_base_from_shown(cur, refreshed, now=clock())
        else:
            cur["base"]["version"] = int(version)
            cur["base"]["segments"] = [dict(s) for s in remote_segs]
            cur["refreshPending"] = True

        remote_map = {str(s["id"]): str(s["text"]) for s in remote_segs}
        sent_items = list(sending_snap.get("mineItems") or [])
        unmatched_sent = list(sent_items)
        kept_mine: list[dict[str, Any]] = []
        for m_item in cur.get("mine") or []:
            match_idx = next((i for i, s_it in enumerate(unmatched_sent) if _mine_item_matches(m_item, s_it)), None)
            if match_idx is not None:
                unmatched_sent.pop(match_idx)
                continue
            item_id = str(m_item.get("id") or "")
            resolved_item_id = _resolve_id(cur, item_id) if item_id else ""
            if "after" in m_item:
                if resolved_item_id and resolved_item_id != item_id:
                    kept_mine.append({
                        "id": resolved_item_id,
                        "text": str(m_item.get("text") or ""),
                        "baseText": remote_map.get(resolved_item_id),
                        "at": m_item.get("at") or _now_iso(),
                    })
                    continue
                anchor_id = str(m_item.get("after") or "")
                resolved_anchor = _resolve_id(cur, anchor_id) if anchor_id else ""
                if resolved_anchor and resolved_anchor != anchor_id:
                    updated_item = dict(m_item)
                    updated_item["after"] = resolved_anchor
                    kept_mine.append(updated_item)
                    continue
                kept_mine.append(m_item)
                continue

            if resolved_item_id and resolved_item_id != item_id:
                updated_item = dict(m_item)
                updated_item["id"] = resolved_item_id
                updated_item["baseText"] = remote_map.get(resolved_item_id, updated_item.get("baseText"))
                kept_mine.append(updated_item)
                continue
            kept_mine.append(m_item)

        cur["mine"] = kept_mine
        cur["sending"] = None
        cur["retryIndex"] = 0
        cur["nextRetryAt"] = None
        cur["lastError"] = None
        if is_put:
            cur["putState"] = None
            added_by_idx = {
                int(e["index"]): str(e["id"])
                for e in (added or [])
                if isinstance(e, Mapping)
                and type(e.get("index")) is int
                and isinstance(e.get("id"), str)
                and e["id"]
            }
            put_sent_segs = [
                {"id": added_by_idx[idx], "text": str(edit.get("text") or "")}
                for idx, edit in enumerate(sending_snap.get("edits") or [])
                if "after" in edit and idx in added_by_idx
            ]
            local_text = "\n".join(str(s["text"]) for s in (local_segs or []))
            if put_sent_segs and local_text.strip():
                extra_changes = _derive_changes_from_text(put_sent_segs, local_text)
                if extra_changes:
                    _upsert_mine(cur, extra_changes, remote_map)
        more_sendable = bool(_wire_edits(cur)[0])
        if not more_sendable:
            _prune_unchanged_mine(cur)
            cur["why"] = None
        else:
            cur["why"] = "sending"
        _write_copy(app, project_id, cur)
        has_clashes = bool(cur.get("clashes"))
        if not more_sendable:
            _cancel_timer(app, project_id)
            return {
                "status": "clashes" if has_clashes else "saved",
                "projectId": project_id,
                "version": int(cur["base"]["version"]),
                "unchanged": unchanged,
            }
    return None


def _flush_locked(app: StudioApplication, project_id: str, *, force: bool, clock: Callable[[], float]) -> JsonRecord:
    port = dp.port_for(app)
    for _attempt in range(3):
        now_ts = clock()
        pull_only = False
        pull_base_ver = 0
        pull_base_segs: list[dict[str, Any]] = []
        local_segs_for_put = _local_script_segments(app, project_id)
        with _locked_copy(app, project_id):
            data = _read_copy(app, project_id)
            if data is None:
                return {"status": "idle", "projectId": project_id}
            if data.get("putState") == "created":
                is_put = True
                work_id = data["workId"]
                sending = data.get("sending")
                was_replay = sending is not None
                if sending is None:
                    edits = [{"after": "", "text": str(s["text"])} for s in local_segs_for_put]
                    sending = {
                        "id": f"snd_{secrets.token_hex(6)}",
                        "baseVersion": int(data["base"]["version"]),
                        "baseSegments": [],
                        "edits": edits,
                        "newTempIds": [],
                        "mineItems": [{"after": "", "text": str(s["text"]), "baseText": None} for s in local_segs_for_put],
                        "startedAt": _now_iso(),
                    }
                    data["sending"] = sending
                    _write_copy(app, project_id, data)
            else:
                is_put = False
                work_id = data["workId"]
                sending = data.get("sending")
                was_replay = sending is not None
                if sending is None:
                    next_retry = data.get("nextRetryAt")
                    if not force and next_retry is not None and now_ts < float(next_retry):
                        return {"status": "waiting_retry", "projectId": project_id}
                    edits, new_temp_ids = _wire_edits(data)
                    if not edits:
                        if not (force or bool(data.get("refreshPending"))):
                            _prune_unchanged_mine(data)
                            if data.get("why") == "sending":
                                data["why"] = None
                                data["lastError"] = None
                            _write_copy(app, project_id, data)
                            return {
                                "status": "clashes" if data.get("clashes") else "idle",
                                "projectId": project_id,
                            }
                        pull_only = True
                        pull_base_ver = int(data["base"]["version"])
                        pull_base_segs = [dict(s) for s in data["base"]["segments"]]
                    else:
                        last_edited = data.get("lastEditedAt")
                        if not force and last_edited is not None and (now_ts - float(last_edited)) < DEBOUNCE_SECONDS:
                            remaining = DEBOUNCE_SECONDS - (now_ts - float(last_edited))
                            _schedule_flush(app, project_id, remaining)
                            return {"status": "debouncing", "projectId": project_id, "waitSeconds": round(remaining, 2)}
                        sending = {
                            "id": f"snd_{secrets.token_hex(6)}",
                            "baseVersion": int(data["base"]["version"]),
                            "baseSegments": [dict(s) for s in data["base"]["segments"]],
                            "edits": edits,
                            "newTempIds": new_temp_ids,
                            "mineItems": copy.deepcopy(list(data.get("mine") or [])),
                            "startedAt": _now_iso(),
                        }
                        data["sending"] = sending
                        if data.get("why") not in ("away", "grant"):
                            data["why"] = "sending"
                        _write_copy(app, project_id, data)
            sending_snap = copy.deepcopy(sending) if not pull_only else None

        if pull_only:
            try:
                shown_pull = port.show(work_id)
            except (dp.DeskAway, dp.DeskUnreadable) as exc:
                return _record_retry_away(app, project_id, exc, clock)
            except (dp.DeskDenied, dp.DeskForeign) as exc:
                return _record_retry_grant(app, project_id, exc, clock)
            with _locked_copy(app, project_id):
                cur = _read_copy(app, project_id)
                if cur is None:
                    return {"status": "idle", "projectId": project_id}
                if cur.get("sending") is not None or cur["base"]["version"] != pull_base_ver:
                    cur["refreshPending"] = True
                    _write_copy(app, project_id, cur)
                    continue
                has_sendable = _apply_shown_locked(cur, shown_pull, pull_base_segs, clock())
                if not has_sendable:
                    _prune_unchanged_mine(cur)
                _write_copy(app, project_id, cur)
                if not has_sendable:
                    _cancel_timer(app, project_id)
                    return {
                        "status": "clashes" if cur.get("clashes") else "idle",
                        "projectId": project_id,
                        "version": int(cur["base"]["version"]),
                    }
            continue

        if not sending_snap["edits"]:
            with _locked_copy(app, project_id):
                cur = _read_copy(app, project_id)
                if cur is not None:
                    cur["sending"] = None
                    if is_put:
                        cur["putState"] = None
                    _write_copy(app, project_id, cur)
            return {"status": "idle", "projectId": project_id}

        if was_replay:
            # Before replaying a send whose outcome is unknown, check whether its
            # edits already landed (inserts against a surviving anchor may not trigger 409).
            try:
                shown_check = port.show(work_id)
            except (dp.DeskAway, dp.DeskUnreadable) as exc:
                return _record_retry_away(app, project_id, exc, clock)
            except (dp.DeskDenied, dp.DeskForeign) as exc:
                return _record_retry_grant(app, project_id, exc, clock)
            landed_added = _sending_landed(sending_snap, shown_check)
            if landed_added is not None:
                done = _complete_send(
                    app,
                    project_id,
                    sending_snap,
                    is_put=is_put,
                    version=int(shown_check["version"]),
                    remote_segs=shown_check["segments"],
                    added=landed_added,
                    refreshed=shown_check,
                    unchanged=False,
                    clock=clock,
                )
                if done is not None:
                    return done
                continue
            if is_put and int(shown_check["version"]) > int(sending_snap["baseVersion"]):
                with _locked_copy(app, project_id):
                    cur = _read_copy(app, project_id)
                    if cur is not None:
                        _update_base_from_shown(cur, shown_check, now=clock())
                        cur["sending"] = None
                        _write_copy(app, project_id, cur)
                continue

        try:
            result = port.save(work_id, int(sending_snap["baseVersion"]), sending_snap["edits"])
        except (dp.DeskAway, dp.DeskUnreadable) as exc:
            return _record_retry_away(app, project_id, exc, clock)
        except (dp.DeskDenied, dp.DeskForeign) as exc:
            return _record_retry_grant(app, project_id, exc, clock)
        except dp.DeskChanged:
            try:
                shown = port.show(work_id)
            except (dp.DeskAway, dp.DeskUnreadable) as exc:
                return _record_retry_away(app, project_id, exc, clock)
            except (dp.DeskDenied, dp.DeskForeign) as exc:
                return _record_retry_grant(app, project_id, exc, clock)

            landed_added = _sending_landed(sending_snap, shown)
            if landed_added is not None:
                done = _complete_send(
                    app,
                    project_id,
                    sending_snap,
                    is_put=is_put,
                    version=int(shown["version"]),
                    remote_segs=shown["segments"],
                    added=landed_added,
                    refreshed=shown,
                    unchanged=False,
                    clock=clock,
                )
                if done is not None:
                    return done
                continue

            with _locked_copy(app, project_id):
                cur = _read_copy(app, project_id)
                if cur is None:
                    return {"status": "idle", "projectId": project_id}
                base_segs = sending_snap["baseSegments"]
                if is_put:
                    _update_base_from_shown(cur, shown, now=clock())
                    cur["sending"] = None
                    cur["retryIndex"] = 0
                    cur["nextRetryAt"] = None
                    cur["lastError"] = None
                    _write_copy(app, project_id, cur)
                    continue

                _record_locked_clashes(cur, base_segs, shown["segments"])
                remaining_mine, new_clashes = _filter_remaining_mine(
                    cur.get("mine") or [],
                    base_segs,
                    shown["segments"],
                    aliases=cur.get("aliases") or {},
                )
                cur["mine"] = remaining_mine
                _merge_clashes(cur, new_clashes, base_segs, shown["segments"])
                _update_base_from_shown(cur, shown, now=clock())
                cur["sending"] = None
                cur["retryIndex"] = 0
                cur["nextRetryAt"] = None
                cur["lastError"] = None
                more_sendable = bool(_wire_edits(cur)[0])
                if not more_sendable:
                    _prune_unchanged_mine(cur)
                    cur["why"] = None
                _write_copy(app, project_id, cur)
                if not more_sendable:
                    _cancel_timer(app, project_id)
                    return {
                        "status": "clashes" if cur.get("clashes") else "saved",
                        "projectId": project_id,
                        "version": int(shown["version"]),
                    }
            continue

        refreshed = None
        try:
            refreshed = port.show(work_id)
        except dp.DeskPortError:
            refreshed = None

        remote_segs = refreshed["segments"] if refreshed is not None else result["segments"]
        done = _complete_send(
            app,
            project_id,
            sending_snap,
            is_put=is_put,
            version=int(result["version"]),
            remote_segs=remote_segs,
            added=result.get("added") or [],
            refreshed=refreshed,
            unchanged=bool(result.get("unchanged", False)),
            clock=clock,
        )
        if done is not None:
            if refreshed is None:
                _schedule_flush(app, project_id, 0.1)
            return done
        continue

    _schedule_flush(app, project_id, 0.5)
    return {"status": "busy", "projectId": project_id}


def settle(
    app: StudioApplication,
    project_id: str,
    *,
    segment_id: str,
    keep: str,
    actor: str = "user",
) -> JsonRecord:
    """Resolve one clashed segment with keep in ('desk', 'here', 'both')."""
    if keep not in ("desk", "here", "both"):
        raise ScriptSheetError(400, "invalid_parameters", "keep 只能是 desk、here 或 both。")

    need_flush = False
    with _locked_copy(app, project_id):
        data = _read_copy(app, project_id)
        if data is None:
            raise ScriptSheetError(404, "clash_not_found", "没有找到这篇稿子的副本。")
        resolved_id = _resolve_id(data, segment_id)
        clashes = list(data.get("clashes") or [])
        idx = next((i for i, c in enumerate(clashes) if str(c.get("id")) == resolved_id), -1)
        if idx < 0:
            raise ScriptSheetError(404, "clash_not_found", "这一段现在没有两边改得不一样的地方。")
        clash = clashes.pop(idx)
        data["clashes"] = clashes
        locks = list(data.get("locks") or [])
        was_locked = resolved_id in locks
        locked_texts = data.setdefault("lockedTexts", {})

        def _drop_lock(seg_id: str) -> None:
            data["locks"] = [x for x in (data.get("locks") or []) if x != seg_id]
            locked_texts.pop(seg_id, None)

        def _move_lock(old_id: str, new_id: str, chosen_text: str) -> None:
            updated = [x for x in (data.get("locks") or []) if x != old_id]
            if new_id not in updated:
                updated.append(new_id)
            data["locks"] = updated
            locked_texts.pop(old_id, None)
            locked_texts[new_id] = chosen_text

        desk_text = clash.get("now")
        mine_text = clash.get("mine")
        base_ver = int(data["base"]["version"])
        base_segs = list(data["base"]["segments"])
        base_map = {str(s["id"]): str(s["text"]) for s in base_segs}
        base_ids = set(base_map)
        restore_anchor = str(clash.get("anchor") or "")
        if restore_anchor and restore_anchor not in base_ids:
            restore_anchor = ""

        if keep == "desk":
            if mine_text is not None and mine_text != desk_text:
                data.setdefault("kept", []).append({
                    "id": f"kept_{secrets.token_hex(4)}",
                    "version": base_ver,
                    "at": _now_iso(),
                    "segmentId": resolved_id,
                    "text": mine_text,
                    "kept": "desk",
                })
            if desk_text is None:
                _drop_lock(resolved_id)
            elif was_locked:
                locked_texts[resolved_id] = str(desk_text)
            else:
                locked_texts.pop(resolved_id, None)
        elif keep == "here":
            if desk_text is not None and desk_text != mine_text:
                data.setdefault("kept", []).append({
                    "id": f"kept_{secrets.token_hex(4)}",
                    "version": base_ver,
                    "at": _now_iso(),
                    "segmentId": resolved_id,
                    "text": desk_text,
                    "kept": "here",
                })
            if mine_text is None:
                _upsert_mine(data, [{"id": resolved_id, "drop": True}], base_map)
                _drop_lock(resolved_id)
            elif desk_text is None:
                chosen = str(mine_text).strip()
                temp_id = _new_temp_id()
                _upsert_mine(data, [{"id": temp_id, "after": restore_anchor, "text": chosen}], base_map)
                if was_locked:
                    _move_lock(resolved_id, temp_id, chosen)
                else:
                    locked_texts.pop(resolved_id, None)
            else:
                chosen = str(mine_text).strip()
                _upsert_mine(data, [{"id": resolved_id, "text": chosen}], base_map)
                if was_locked:
                    locked_texts[resolved_id] = chosen
                else:
                    locked_texts.pop(resolved_id, None)
            data["lastEditedAt"] = time.time()
            need_flush = True
        else:
            combined = _combine_both(desk_text, mine_text)
            if desk_text is None:
                temp_id = _new_temp_id()
                _upsert_mine(data, [{"id": temp_id, "after": restore_anchor, "text": combined}], base_map)
                if was_locked:
                    _move_lock(resolved_id, temp_id, combined)
                else:
                    locked_texts.pop(resolved_id, None)
            else:
                _upsert_mine(data, [{"id": resolved_id, "text": combined}], base_map)
                if was_locked:
                    locked_texts[resolved_id] = combined
                else:
                    locked_texts.pop(resolved_id, None)
            data["lastEditedAt"] = time.time()
            need_flush = True

        _write_copy(app, project_id, data)

    if need_flush:
        flush(app, project_id, force=True)

    with _locked_copy(app, project_id):
        after = _read_copy(app, project_id)
        if after is None:
            raise ScriptSheetError(503, "copy_unreadable", "这篇稿子的本机副本不见了。")
        final_segs = _effective_segments(after)
        link = _link_status(after, final_segs)
        return {
            "projectId": project_id,
            "version": int(after["base"]["version"]),
            "segmentId": resolved_id,
            "keep": keep,
            "link": link,
            "clashes": link["clashes"],
            "kept": list(after.get("kept") or []),
            "renamed": _public_renamed(after),
            "segments": _public_segments(final_segs),
        }


def put_to_desk(app: StudioApplication, project_id: str, *, actor: str = "user") -> JsonRecord:
    """Upload a local script to Planning Desk: persist workId BEFORE sending body."""
    pid = _validate_project_id(project_id)
    project = _load_project(app, pid)
    title = str(project.get("title") or "未命名稿子")
    blocks = (project.get("documents") or {}).get(SCRIPT_DOC, {}).get("blocks") or []
    local_segs = [{"text": s["text"]} for s in split_blocks(blocks)]

    with _locked_copy(app, pid):
        existing = _read_copy(app, pid)
        if existing is not None and existing.get("putState") != "created":
            return {
                "projectId": pid,
                "workId": existing["workId"],
                "version": int(existing["base"]["version"]),
                "openUrl": existing.get("openUrl"),
                "link": _link_status(existing),
            }

    if existing is None:
        delivered = _read_delivered_or_503(app, pid)
        if delivered is not None:
            work_id = str((delivered.get("identity") or {}).get("publicVariantId") or "").strip()
            if not work_id:
                raise ScriptSheetError(503, "handoff_unreadable", "交稿里缺少策划台作品编号。")
            return {
                "projectId": pid,
                "workId": work_id,
                "version": int((delivered.get("identity") or {}).get("workRevision") or 1),
                "openUrl": None,
                "link": {"state": "waiting", "pending": 0, "clashes": [], "why": "away", "say": None, "openUrl": None},
            }

        f_lock = _flush_lock(app.store.state_dir, pid)
        if not f_lock.acquire(blocking=False):
            raise ScriptSheetError(409, "put_in_progress", "正在放过去，请稍等。")
        try:
            with _locked_copy(app, pid):
                existing = _read_copy(app, pid)
            if existing is not None and existing.get("putState") != "created":
                return {
                    "projectId": pid,
                    "workId": existing["workId"],
                    "version": int(existing["base"]["version"]),
                    "openUrl": existing.get("openUrl"),
                    "link": _link_status(existing),
                }
            if existing is None:
                port = dp.port_for(app)
                request_ref = hashlib.sha256(str(pid).encode("utf-8")).hexdigest()[:32]
                try:
                    created = port.create(title, [], request_ref=request_ref)
                except dp.DeskPortError as exc:
                    _raise_desk_error(exc)
                    raise  # unreachable
                shown_stub = {
                    "version": int(created["version"]),
                    "segments": [],
                    "versions": [],
                    "finalVersion": None,
                    "refs": [],
                    "refsError": None,
                    "openUrl": created.get("openUrl"),
                    "conversationTurns": [],
                    "pendingCandidate": None,
                    "nods": [],
                }
                with _locked_copy(app, pid):
                    copy_data = _new_copy(
                        pid,
                        created["work"],
                        shown_stub,
                        put_state="created" if local_segs else None,
                    )
                    _write_copy(app, pid, copy_data)
                if not local_segs:
                    return {
                        "projectId": pid,
                        "workId": created["work"],
                        "version": int(created["version"]),
                        "openUrl": created.get("openUrl"),
                        "link": _link_status(copy_data),
                    }
        finally:
            f_lock.release()

    result = flush(app, pid, force=True)
    if result.get("status") == "busy":
        raise ScriptSheetError(409, "put_in_progress", "正在放过去，请稍等。")
    if result.get("status") == "away":
        raise ScriptSheetError(503, "desk_away", "新作品建好了，正文还没送过去，连上再点一次就能接着送。")
    if result.get("status") == "grant":
        raise ScriptSheetError(403, "desk_denied", "还没允许这台电脑操作策划台。")
    if result.get("status") == "error":
        raise ScriptSheetError(503, str(result.get("code") or "desk_error"), "正文暂时没送过去，稍后再点一次就能接着送。")

    with _locked_copy(app, pid):
        final_copy = _read_copy(app, pid)
        if final_copy is None:
            raise ScriptSheetError(503, "copy_unreadable", "这篇稿子的本机副本不见了。")
        return {
            "projectId": pid,
            "workId": final_copy["workId"],
            "version": int(final_copy["base"]["version"]),
            "openUrl": final_copy.get("openUrl"),
            "link": _link_status(final_copy),
        }


def copy_snapshot(app: StudioApplication, project_id: str) -> JsonRecord | None:
    """Return a safe read-only snapshot of the Planning Desk copy, or None if absent."""
    data = _read_copy(app, project_id)
    if data is None:
        return None
    return {
        "workId": data["workId"],
        "putState": data.get("putState"),
        "openUrl": data.get("openUrl"),
        "base": copy.deepcopy(data["base"]),
        "segments": _effective_segments(data),
        "clashes": [dict(c) for c in (data.get("clashes") or [])],
        "locks": list(data.get("locks") or []),
        "aliases": dict(data.get("aliases") or {}),
    }


def resolve_segment_id(app: StudioApplication, project_id: str, segment_id: str) -> str:
    """Resolve a temporary segment ID through this project's copy `aliases`, if any."""
    data = _read_copy(app, project_id)
    if data is None:
        return str(segment_id)
    return _resolve_id(data, segment_id)


def _resume_work(app: StudioApplication, *, background: bool = True) -> JsonRecord:
    resumed: list[str] = []
    prefetched: list[str] = []
    copies_dir = _copies_dir(app)
    if copies_dir.is_dir():
        for path in sorted(copies_dir.glob("*.json")):
            pid = path.stem
            try:
                data = _read_copy(app, pid)
            except ScriptSheetError:
                logger.warning("副本损坏，跳过恢复并保留原文件 %s", path.name)
                continue
            if data is None:
                continue
            if data.get("sending") or data.get("putState") == "created":
                try:
                    flush(app, pid, force=True)
                    resumed.append(pid)
                except (ScriptSheetError, ProjectStoreError, dp.DeskPortError, OSError, ValueError, TypeError, KeyError) as exc:
                    logger.warning("恢复发送失败 %s：%s", pid, exc, exc_info=True)
                continue
            if _wire_edits(data)[0] or data.get("refreshPending"):
                try:
                    flush(app, pid, force=True)
                    resumed.append(pid)
                except (ScriptSheetError, ProjectStoreError, dp.DeskPortError, OSError, ValueError, TypeError, KeyError) as exc:
                    logger.warning("恢复补送失败 %s：%s", pid, exc, exc_info=True)

    try:
        projects = app.store.list_projects()
    except (ProjectStoreError, OSError, ValueError, TypeError) as exc:
        logger.warning("预读交稿时列项目失败：%s", exc, exc_info=True)
        projects = []
    for project in projects:
        pid = project.get("id")
        if not isinstance(pid, str) or not pid:
            continue
        try:
            if _copy_path(app, pid).exists():
                continue
            handoff = handoff_contract.read_delivered_handoff(app.store, pid, device_id=None)
            if handoff is None:
                continue
            work_id = str((handoff.get("identity") or {}).get("publicVariantId") or "").strip()
            if not work_id:
                continue
            src = DeskSource(app, pid, work_id=work_id, handoff=handoff)
            if src._seed_copy_online() is not None:
                prefetched.append(pid)
        except (ScriptSheetError, ProjectStoreError, dp.DeskPortError, OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            logger.warning("预读交稿副本失败 %s：%s", pid, exc, exc_info=True)

    with _LOCKS_GUARD:
        hooks = list(_AFTER_RESUME_HOOKS)
    for hook in hooks:
        try:
            hook(app, background=background)
        except (ImportError, OSError, RuntimeError, ValueError, TypeError) as exc:
            logger.warning("稿子恢复后处理失败：%s", type(exc).__name__)

    return {"resumed": resumed, "prefetched": prefetched}


def resume_pending(app: StudioApplication, *, background: bool = True) -> JsonRecord | threading.Thread:
    """Resume unsent copies and prefetch missing copies for delivered handoffs."""
    if background:
        worker = threading.Thread(target=_resume_work, args=(app,), kwargs={"background": True}, daemon=True, name="desk-resume-pending")
        worker.start()
        return worker
    return _resume_work(app, background=False)


def _actor(ctx) -> str:
    try:
        who = requester(ctx)
    except DeskError:
        return "user"
    return "user" if who == "local" else who


def _failure(status: int, code: str, message: str):
    return status, {"ok": False, "error": {"code": code, "message": message}}


def _handle_binding(ctx, op: str, value: JsonRecord):
    app = ctx.app
    project_id = value["projectId"]
    actor = _actor(ctx)
    try:
        if op == "script.settle":
            data = settle(app, project_id, segment_id=value["id"], keep=value["keep"], actor=actor)
        elif op == "script.put":
            data = put_to_desk(app, project_id, actor=actor)
        else:
            return _failure(404, "route_not_found", "接口不存在")
        return 200, {"ok": True, "data": data}
    except ScriptSheetError as exc:
        return _failure(exc.http_status, exc.code, exc.message)
    except ProjectStoreError as exc:
        mapped = _from_store_error(exc)
        return _failure(mapped.http_status, mapped.code, mapped.message)


def script_bindings():
    """Auto-discovered by `studio.routes.script.register`."""
    text = {"type": "string"}
    nonempty = {"type": "string", "minLength": 1}
    version = {"type": "integer", "minimum": 1}
    common_props = {"baseVersion": version, "key": text, "revision": {"type": ["integer", "string"]}}
    failure = {"type": "object", "required": ["ok", "error"], "properties": {"ok": {"const": False}}}
    success = {
        "type": "object",
        "required": ["ok", "data"],
        "properties": {"ok": {"const": True}, "data": {"type": "object"}},
    }
    responses = {
        "200": success,
        **{code: failure for code in ("400", "403", "404", "409", "422", "500", "503")},
    }
    settle_spec = {
        "op": "script.settle",
        "authorization": "browser",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId", "id", "keep"],
            "properties": {
                "projectId": nonempty,
                "id": nonempty,
                "keep": {"enum": ["desk", "here", "both"]},
                **common_props,
            },
        },
        "responses": responses,
    }
    put_spec = {
        "op": "script.put",
        "authorization": "browser",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId"],
            "properties": {
                "projectId": nonempty,
                **common_props,
            },
        },
        "responses": responses,
    }
    return [(settle_spec, _handle_binding), (put_spec, _handle_binding)]

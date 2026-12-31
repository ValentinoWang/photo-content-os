"""Server-side 'talk to AI' for script, storyboard, and edit-plan sheets (S14)."""
from __future__ import annotations
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from types import ModuleType
    from scripts.json_types import JsonRecord, JsonValue
    from studio.server import StudioApplication


import copy
import fcntl
import json
import logging
import os
import re
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from importlib import import_module
from importlib.util import find_spec
from pathlib import Path
from typing import Any, Mapping, Sequence

from scripts import llm
from scripts.atomic_write import write_json_atomic
from scripts.media import stable_json_hash
from studio import ai_patch
from studio._project_paths import ProjectStoreError
from studio.desk.policy import is_trusted_web
from studio.desk.runtime import current_execution
from studio.desk.sessions import DeskError
from studio.script_sheet import desk_port as dp
from studio.script_sheet import desk_sheet, service
from studio.script_sheet.constants import PAGES, SCRIPT_DOC
from studio.script_sheet.segments import estimate_seconds, runs, split_blocks
from studio.script_sheet.service import ScriptSheetError

logger = logging.getLogger(__name__)

ASKS_SCHEMA = "script_asks_v1"
ASKS_DIRNAME = "script-asks"
_SAFE_PROJECT_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_INTERIM_FAIL_MESSAGE = "上次没做完，不知道扣没扣额度"
_ASK_RUNNING_MESSAGE = "上一句还在改，先等它，或者停下"
_ASKS_UNREADABLE_WHY = "改稿记录读不出来，原来的文件留着"
_DESK_UNREACHABLE_WHY = "策划台没连上，这次没改成"
QUOTE_CACHE_SECONDS = 600.0
QUOTE_FAIL_COOLDOWN_SECONDS = 300.0
LOCAL_EARLIER_LIMIT = 10

POLL_FAST_SECONDS = 5.0
POLL_SLOW_SECONDS = 60.0
POLL_FAST_WINDOW_SECONDS = 600.0
POLL_EXPIRE_SECONDS = 7 * 86400.0

_PAGE_MODULES: dict[str, str] = {
    "board": "studio.script_tables.storyboard",
    "plan": "studio.script_tables.edit_plan",
}
_PAGE_DOCS: dict[str, str] = {
    "script": SCRIPT_DOC,
    "board": "storyboard",
    "plan": "edl",
}

_GUARD = threading.Lock()
_FILE_LOCKS: dict[tuple[str, str], threading.RLock] = {}
_ACTIVE_LOCAL: set[tuple[str, str, str]] = set()
_ACTIVE_DESK: set[tuple[str, str, str]] = set()
_QUOTE_INFLIGHT: set[tuple[str, str]] = set()
_QUOTE_FAILED_AT: dict[tuple[str, str], tuple[str, float]] = {}
_POLL_EVENTS: dict[tuple[str, str, str], threading.Event] = {}
_THREAD_STATE = threading.local()


def _now_iso() -> str:
    return datetime.now().astimezone().replace(microsecond=0).isoformat()


def _state_key(state_dir: Path, project_id: str) -> tuple[str, str]:
    return (str(Path(state_dir).resolve()), project_id)


def _ask_key(state_dir: Path, project_id: str, ask_id: str) -> tuple[str, str, str]:
    return (str(Path(state_dir).resolve()), project_id, ask_id)


def _validate_project_id(project_id: str) -> str:
    pid = str(project_id or "")
    if not pid or not _SAFE_PROJECT_RE.fullmatch(pid) or pid in (".", ".."):
        raise ScriptSheetError(422, "project_id_invalid", "作品编号不合法。")
    return pid


def _asks_dir(app: StudioApplication) -> Path:
    return Path(app.store.state_dir) / ASKS_DIRNAME


def _asks_path(app: StudioApplication, project_id: str) -> Path:
    pid = _validate_project_id(project_id)
    base = _asks_dir(app).resolve()
    target = (base / f"{pid}.json").resolve()
    if not target.is_relative_to(base):
        raise ScriptSheetError(422, "project_id_invalid", "作品编号不合法。")
    return target


def _mem_lock(state_dir: Path, project_id: str) -> threading.RLock:
    k = _state_key(state_dir, project_id)
    with _GUARD:
        lock = _FILE_LOCKS.get(k)
        if lock is None:
            lock = threading.RLock()
            _FILE_LOCKS[k] = lock
        return lock


@contextmanager
def _locked_asks(app: StudioApplication, project_id: str):
    state_dir = Path(app.store.state_dir)
    pid = _validate_project_id(project_id)
    k = _state_key(state_dir, pid)
    depths: dict[tuple[str, str], int] = getattr(_THREAD_STATE, "ask_depths", None)
    if depths is None:
        depths = {}
        _THREAD_STATE.ask_depths = depths
    lock = _mem_lock(state_dir, pid)
    with lock:
        depth = depths.get(k, 0)
        if depth > 0:
            depths[k] = depth + 1
            try:
                yield
            finally:
                depths[k] = depth
            return
        lock_dir = _asks_dir(app) / ".locks"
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


def _empty_store(project_id: str) -> JsonRecord:
    return {"schema": ASKS_SCHEMA, "projectId": project_id, "asks": []}


def _read_asks(app: StudioApplication, project_id: str) -> JsonRecord:
    path = _asks_path(app, project_id)
    if not path.exists():
        return _empty_store(project_id)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or not isinstance(raw.get("asks"), list):
            raise ValueError("asks file malformed")
        return raw
    except (OSError, ValueError, TypeError) as exc:
        raise ScriptSheetError(503, "asks_unreadable", "改稿记录读不出来，原文件已保留。") from exc


def _write_asks(app: StudioApplication, project_id: str, data: JsonRecord) -> None:
    write_json_atomic(
        _asks_path(app, project_id),
        data,
        random_temp=True,
        fsync=True,
        cleanup="always",
        ensure_ascii=False,
        indent=2,
    )


def _find_ask(data: JsonRecord, ask_id: str) -> JsonRecord | None:
    for item in data.get("asks") or []:
        if isinstance(item, dict) and item.get("askId") == ask_id:
            return item
    return None


def _latest_ask_for_page(data: JsonRecord, page: str) -> JsonRecord | None:
    for item in reversed(data.get("asks") or []):
        if isinstance(item, dict) and item.get("page", "script") == page:
            return item
    return None


def _is_live_ask(app: StudioApplication, project_id: str, rec: Mapping[str, JsonValue]) -> bool:
    if rec.get("stopped") or rec.get("state") not in ("running", "ask", "cap"):
        return False
    ask_id = str(rec.get("askId") or "")
    if not ask_id:
        return False
    key = _ask_key(app.store.state_dir, project_id, ask_id)
    if rec.get("payer") == "desk":
        if rec.get("pendingId") and rec.get("workId"):
            created_ts = rec.get("createdTs")
            if isinstance(created_ts, (int, float)) and _is_expired(float(created_ts), rec.get("expiresAt"), time.time()):
                return False
            return True
        with _GUARD:
            return key in _ACTIVE_DESK
    with _GUARD:
        return key in _ACTIVE_LOCAL


def _find_active_ask(
    app: StudioApplication,
    project_id: str,
    data: JsonRecord,
    page: str,
    *,
    exclude_ask_id: str | None = None,
) -> JsonRecord | None:
    for item in reversed(data.get("asks") or []):
        if not isinstance(item, dict) or item.get("page", "script") != page:
            continue
        if exclude_ask_id is not None and item.get("askId") == exclude_ask_id:
            continue
        if _is_live_ask(app, project_id, item):
            return item
    return None


def _provider_label() -> str:
    raw = str(llm.configured_provider() or "").strip().lower()
    if raw in {"claude", "claude_cli", "claude-cli"}:
        return "Claude Code"
    return "Codex"


def _load_page_module(page: str):
    mod_name = _PAGE_MODULES.get(page)
    if mod_name is None:
        return None
    parts = mod_name.split(".")
    for idx in range(1, len(parts) + 1):
        if find_spec(".".join(parts[:idx])) is None:
            return None
    mod = import_module(mod_name)
    if not callable(getattr(mod, "ai_blocks", None)) or not callable(getattr(mod, "save_ai", None)):
        return None
    return mod


def _require_page_module(page: str):
    mod = _load_page_module(page)
    if mod is None:
        raise ScriptSheetError(422, "page_ai_unavailable", "这一页还不能用 AI 改。")
    return mod


def _poll_delay(created_ts: float, now_ts: float) -> float:
    elapsed = max(0.0, now_ts - created_ts)
    return POLL_FAST_SECONDS if elapsed < POLL_FAST_WINDOW_SECONDS else POLL_SLOW_SECONDS


def _is_expired(created_ts: float, expires_at: str | None, now_ts: float) -> bool:
    deadline = created_ts + POLL_EXPIRE_SECONDS
    if isinstance(expires_at, str) and expires_at.strip():
        try:
            dt = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
            if dt.tzinfo is not None:
                deadline = min(deadline, dt.timestamp())
        except ValueError:
            pass
    return now_ts >= deadline


def _to_desk_error(exc: ScriptSheetError) -> DeskError:
    return DeskError(exc.http_status, exc.code, exc.message)


def _public_ai(record: Mapping[str, JsonValue] | None, *, default_payer: str = "quota") -> JsonRecord:
    if record is None:
        return {
            "state": "idle",
            "askId": None,
            "targets": [],
            "payer": default_payer,
            "via": _provider_label() if default_payer == "quota" else None,
            "estimateCny": None,
            "spentCny": None,
            "dayCapCny": None,
            "daySpentCny": None,
            "openUrl": None,
            "why": None,
        }
    return {
        "state": str(record.get("state") or "idle"),
        "askId": record.get("askId"),
        "targets": list(record.get("targets") or []),
        "payer": record.get("payer") or default_payer,
        "via": record.get("via"),
        "estimateCny": record.get("estimateCny"),
        "spentCny": record.get("spentCny"),
        "dayCapCny": record.get("dayCapCny"),
        "daySpentCny": record.get("daySpentCny"),
        "openUrl": record.get("openUrl"),
        "why": record.get("why"),
    }


def _talk_now(record: Mapping[str, JsonValue] | None) -> list[dict[str, str]]:
    if record is None:
        return []
    turns: list[dict[str, str]] = []
    say = str(record.get("say") or "").strip()
    if say:
        turns.append({"who": "me", "text": say})
    state = record.get("state")
    reply = str(record.get("reply") or "").strip()
    if state == "done" and reply:
        turns.append({"who": "ai", "text": reply})
    elif state in ("ask", "cap") and reply:
        turns.append({"who": "ai", "text": reply})
    elif state == "failed":
        why = str(record.get("why") or "").strip()
        if why:
            turns.append({"who": "ai", "text": why})
    return turns


def _reference_texts_from_project(project: Mapping[str, JsonValue], desk_copy: Mapping[str, JsonValue] | None = None) -> list[str]:
    texts: list[str] = []
    title = str(project.get("title") or "").strip()
    if title:
        texts.append(title)
    for ref in project.get("references") or []:
        if isinstance(ref, Mapping):
            for key in ("title", "note"):
                val = str(ref.get(key) or "").strip()
                if val:
                    texts.append(val)
    if desk_copy:
        base_refs = (desk_copy.get("base") or {}).get("refs") or []
        for ref in base_refs:
            if isinstance(ref, Mapping):
                for key in ("title", "note"):
                    val = str(ref.get(key) or "").strip()
                    if val:
                        texts.append(val)
    return texts


def _source_texts_for_invented(
    say: str,
    blocks: Sequence[Mapping[str, JsonValue]],
    project: Mapping[str, JsonValue],
    desk_copy: Mapping[str, JsonValue] | None = None,
) -> list[str]:
    sources = [str(say or "")]
    for blk in blocks:
        sources.append(str(blk.get("title") or ""))
        sources.append(str(blk.get("body") if "body" in blk else blk.get("text") or ""))
    sources.extend(_reference_texts_from_project(project, desk_copy))
    return sources


def _desk_context(app: StudioApplication, project_id: str) -> tuple[JsonValue, JsonRecord | None]:
    """Return (source, desk_copy_snapshot_or_None). Handles `putState == 'created'` as local."""
    source = service.open_source(app, project_id)
    if isinstance(source, service.LocalSource):
        return source, None
    snap = desk_sheet.copy_snapshot(app, project_id)
    if snap is None and hasattr(source, "_seed_copy_online"):
        seeded = source._seed_copy_online()
        if seeded is not None:
            snap = desk_sheet.copy_snapshot(app, project_id)
    return source, snap


def _load_target_context(
    app: StudioApplication,
    project_id: str,
    page: str,
    raw_targets: Sequence[str],
    *,
    require_desk: bool = False,
) -> JsonRecord:
    if page not in PAGES:
        raise ScriptSheetError(400, "invalid_parameters", "页面名称无效。")
    try:
        project = app.store.get_project(project_id)
    except ProjectStoreError as exc:
        raise service._from_store_error(exc) from exc

    if page in ("board", "plan"):
        mod = _require_page_module(page)
        blocks = list(mod.ai_blocks(app, project))
        doc_key = _PAGE_DOCS[page]
        doc = project["documents"].get(doc_key) or {}
        current_version = int(doc.get("version") or 1)
        by_id = {str(b["id"]): b for b in blocks}
        resolved: list[str] = []
        seen: set[str] = set()
        for tid in raw_targets:
            sid = str(tid)
            if sid in seen:
                continue
            seen.add(sid)
            if sid not in by_id:
                raise ScriptSheetError(404, "block_not_found", "没找到要改的这一项。")
            if by_id[sid].get("locked"):
                raise ScriptSheetError(409, "block_locked", "这一项已锁住，不能改。")
            resolved.append(sid)
        return {
            "project": project,
            "page": page,
            "blocks": blocks,
            "selected": [by_id[sid] for sid in resolved],
            "targets": resolved,
            "currentVersion": current_version,
            "source": None,
            "deskCopy": None,
            "isDesk": False,
        }

    # page == "script"
    source, snap = _desk_context(app, project_id)
    is_desk = isinstance(source, desk_sheet.DeskSource) and snap is not None and snap.get("putState") != "created"
    if is_desk:
        assert snap is not None
        segs = list(snap["segments"])
        locks = set(snap["locks"])
        clashes = {str(c.get("id")) for c in snap["clashes"] if c.get("id")}
        current_version = int(snap["base"]["version"])
        blocks = [
            {"id": str(s["id"]), "title": "", "body": str(s["text"]), "text": str(s["text"]), "locked": str(s["id"]) in locks}
            for s in segs
        ]
        by_id = {b["id"]: b for b in blocks}
        resolved = []
        seen = set()
        for tid in raw_targets:
            sid = desk_sheet.resolve_segment_id(app, project_id, str(tid))
            if sid in seen:
                continue
            seen.add(sid)
            if sid in clashes:
                raise ScriptSheetError(409, "block_clashed", "这一段两边都改过，先挑一句")
            if sid not in by_id:
                raise ScriptSheetError(404, "block_not_found", "没找到这一段。")
            if sid in locks:
                raise ScriptSheetError(409, "block_locked", "这一段已锁住，不能改。")
            resolved.append(sid)
        return {
            "project": project,
            "page": page,
            "blocks": blocks,
            "selected": [by_id[sid] for sid in resolved],
            "targets": resolved,
            "currentVersion": current_version,
            "source": source,
            "deskCopy": snap,
            "isDesk": True,
        }

    # LocalSource (or putState == "created" or unreachable desk handoff fallback)
    if isinstance(source, desk_sheet.DeskSource) and snap is None:
        handoff_segs = desk_sheet._handoff_fallback_segments(source.handoff, project)
        doc_version = int(project["documents"][SCRIPT_DOC]["version"])
        blocks = [
            {"id": str(s["id"]), "title": "", "body": str(s["text"]), "text": str(s["text"]), "locked": bool(s.get("locked"))}
            for s in handoff_segs
        ]
        current_version = doc_version
    else:
        doc = project["documents"][SCRIPT_DOC]
        current_version = int(doc["version"])
        segs = split_blocks(doc["blocks"])
        blocks = [
            {"id": str(s["id"]), "title": str(s.get("title") or ""), "body": str(s["text"]), "text": str(s["text"]), "locked": bool(s.get("locked"))}
            for s in segs
        ]
    by_id = {b["id"]: b for b in blocks}
    resolved = []
    seen = set()
    for tid in raw_targets:
        sid = str(tid)
        if sid in seen:
            continue
        seen.add(sid)
        if sid not in by_id:
            raise ScriptSheetError(404, "block_not_found", "没找到这一段。")
        if by_id[sid].get("locked"):
            raise ScriptSheetError(409, "block_locked", "这一段已锁住，不能改。")
        resolved.append(sid)
    return {
        "project": project,
        "page": page,
        "blocks": blocks,
        "selected": [by_id[sid] for sid in resolved],
        "targets": resolved,
        "currentVersion": current_version,
        "source": source,
        "deskCopy": None,
        "isDesk": False,
    }


def _build_local_quote(value: Mapping[str, JsonValue]) -> JsonRecord:
    base_version = int(value["baseVersion"])
    targets = [str(t) for t in value["targets"]]
    say = str(value["say"])
    digest = stable_json_hash([base_version, targets, say])
    return {
        "calls": 1,
        "cap": None,
        "via": _provider_label(),
        "billing": "quota",
        "digest": digest,
        "revision": base_version,
    }


def _quote_ask(app: StudioApplication, value: JsonRecord) -> JsonRecord | None:
    """`.quote` hook for `script.ask`.

    Returns `None` when connected to Planning Desk (Planning Desk owns pricing).
    Returns quota quote for local scripts, `putState == 'created'`, unreachable desk, or board/plan.
    Locked/clashed segments, active asks, and version mismatches are rejected BEFORE quoting.
    """
    project_id = str(value["projectId"])
    page = str(value.get("page") or "script")
    ask_id = str(value.get("askId") or "")
    targets = [str(t) for t in value["targets"]]
    base_version = int(value["baseVersion"])

    try:
        ctx = _load_target_context(app, project_id, page, targets)
        with _locked_asks(app, project_id):
            asks_data = _read_asks(app, project_id)
            if _find_ask(asks_data, ask_id) is None and _find_active_ask(app, project_id, asks_data, page, exclude_ask_id=ask_id) is not None:
                raise ScriptSheetError(409, "ask_running", _ASK_RUNNING_MESSAGE)
    except ScriptSheetError as exc:
        raise _to_desk_error(exc) from exc

    if ctx["isDesk"]:
        snap = ctx["deskCopy"]
        if base_version != int(snap["base"]["version"]):
            raise DeskError(409, "version_conflict", "稿子版本已变化，请重新读取。")
        port = dp.port_for(app)
        try:
            port.quote(snap["workId"], str(value["say"]), ctx["targets"], base=base_version)
        except (dp.DeskAway, dp.DeskDenied):
            return _build_local_quote(value)
        except dp.DeskPortError as exc:
            raise DeskError(503, "quote_unavailable", str(exc)) from exc
        return None

    if base_version != int(ctx["currentVersion"]):
        raise DeskError(409, "version_conflict", "稿子版本已变化，请重新读取。")
    return _build_local_quote(value)


def _normalize_desk_items(
    raw_items: Sequence[Mapping[str, JsonValue]],
    expected_targets: Sequence[str],
    base_texts: Mapping[str, str],
    source_texts: Sequence[str],
) -> list[JsonRecord] | None:
    if not raw_items or not expected_targets:
        return None
    by_id: dict[str, str] = {}
    for entry in raw_items:
        sid = str(entry.get("id") or "")
        text = entry.get("text")
        if not sid or not isinstance(text, str) or sid in by_id:
            return None
        by_id[sid] = text
    if any(sid not in by_id for sid in expected_targets):
        return None
    out: list[dict[str, Any]] = []
    for sid in expected_targets:
        text = by_id[sid]
        out.append({
            "id": sid,
            "baseText": base_texts.get(sid, ""),
            "text": text,
            "invented": ai_patch.find_invented(text, source_texts),
            "used": None,
            "moved": False,
            "currentText": None,
        })
    return out


def _apply_desk_result(
    app: StudioApplication,
    project_id: str,
    ask_id: str,
    result: Mapping[str, JsonValue],
    *,
    source_texts: Sequence[str],
) -> JsonRecord | None:
    """Persist a Planning Desk revise/ask_state result unless stopped. Returns updated record or None."""
    with _locked_asks(app, project_id):
        data = _read_asks(app, project_id)
        rec = _find_ask(data, ask_id)
        if rec is None or rec.get("stopped") or rec.get("state") == "stopped":
            return None
        new_state = str(result.get("state") or "")
        if result.get("pendingId"):
            rec["pendingId"] = result["pendingId"]
        if result.get("expiresAt"):
            rec["expiresAt"] = result["expiresAt"]
        if result.get("openUrl"):
            rec["openUrl"] = result["openUrl"]
        if result.get("estimateCny") is not None:
            rec["estimateCny"] = result["estimateCny"]
        if result.get("dailyCapCny") is not None:
            rec["dayCapCny"] = result["dailyCapCny"]
        if result.get("dailySpentCny") is not None:
            rec["daySpentCny"] = result["dailySpentCny"]
        if result.get("reason") is not None:
            rec["why"] = result["reason"]
        if result.get("actualCny") is not None:
            rec["spentCny"] = result.get("actualCny")

        if new_state == "done":
            base_texts = {it["id"]: it.get("baseText", "") for it in (rec.get("items") or [])}
            items = _normalize_desk_items(result.get("items") or [], rec["targets"], base_texts, source_texts)
            if items is None:
                rec["state"] = "failed"
                rec["why"] = "AI 把段落合并或拆开了，对不上原来那几段。" + (
                    "候选留在策划台，打开就能看。" if rec.get("openUrl") else "请到策划台查看候选稿。"
                )
            else:
                rec["items"] = items
                rec["state"] = "done"
                rec["reply"] = result.get("reply")
                rec["why"] = None
        elif new_state in ("ask", "cap", "running"):
            rec["state"] = new_state
            if result.get("reply"):
                rec["reply"] = result["reply"]
        else:
            rec["state"] = "failed"
            rec["why"] = result.get("reply") or "策划台那边没改出来，稍后再试。"
        rec["updatedAt"] = _now_iso()
        _write_asks(app, project_id, data)
        return copy.deepcopy(rec)


def _source_texts_for_record(app: StudioApplication, project_id: str, rec: Mapping[str, JsonValue]) -> list[str]:
    try:
        project = app.store.get_project(project_id)
    except ProjectStoreError:
        return [str(rec.get("say") or "")]
    snap = desk_sheet.copy_snapshot(app, project_id)
    blocks: list[dict[str, Any]] = []
    if snap is not None and rec.get("page", "script") == "script":
        blocks = [{"title": "", "body": str(s["text"])} for s in snap.get("segments") or []]
    else:
        doc = project["documents"].get(_PAGE_DOCS.get(str(rec.get("page") or "script"), SCRIPT_DOC)) or {}
        blocks = list(doc.get("blocks") or [])
    return _source_texts_for_invented(str(rec.get("say") or ""), blocks, project, snap)


def _poll_once(app: StudioApplication, project_id: str, ask_id: str) -> str:
    """Perform one `DeskPort.ask_state` check. Returns current state string."""
    with _locked_asks(app, project_id):
        data = _read_asks(app, project_id)
        rec = _find_ask(data, ask_id)
        if rec is None or rec.get("stopped") or rec.get("state") == "stopped":
            return "stopped"
        state = str(rec.get("state") or "")
        if state in ("done", "failed", "stopped"):
            return state
        pending_id = rec.get("pendingId")
        work_id = rec.get("workId")
        created_ts = float(rec.get("createdTs") or time.time())
        expires_at = rec.get("expiresAt")
        if _is_expired(created_ts, expires_at, time.time()):
            rec["state"] = "failed"
            rec["why"] = (
                "等太久没回话，扣没扣钱在策划台能看到。"
                if state == "running"
                else "等太久过期了，这次没扣钱。"
            )
            rec["updatedAt"] = _now_iso()
            _write_asks(app, project_id, data)
            return "failed"
        if not pending_id or not work_id:
            return state

    try:
        result = dp.port_for(app).ask_state(str(work_id), str(pending_id))
    except dp.DeskPortError as exc:
        logger.warning("查策划台改稿进度失败 %s/%s：%s", project_id, ask_id, exc)
        return state

    source_texts = _source_texts_for_record(app, project_id, rec)
    updated = _apply_desk_result(app, project_id, ask_id, result, source_texts=source_texts)
    if updated is None:
        return "stopped"
    return str(updated["state"])


def _start_poller(app: StudioApplication, project_id: str, ask_id: str) -> None:
    key = _ask_key(app.store.state_dir, project_id, ask_id)
    with _GUARD:
        if key in _POLL_EVENTS:
            return
        stop_ev = threading.Event()
        _POLL_EVENTS[key] = stop_ev

    def loop():
        try:
            while not stop_ev.is_set():
                try:
                    with _locked_asks(app, project_id):
                        rec = _find_ask(_read_asks(app, project_id), ask_id)
                    if rec is None or rec.get("stopped") or rec.get("state") in ("done", "failed", "stopped"):
                        return
                    created_ts = float(rec.get("createdTs") or time.time())
                except ScriptSheetError:
                    return
                delay = _poll_delay(created_ts, time.time())
                if stop_ev.wait(timeout=delay):
                    return
                state = _poll_once(app, project_id, ask_id)
                if state in ("done", "failed", "stopped"):
                    return
        finally:
            with _GUARD:
                if _POLL_EVENTS.get(key) is stop_ev:
                    _POLL_EVENTS.pop(key, None)

    threading.Thread(target=loop, name=f"script-ask-poll-{ask_id[:12]}", daemon=True).start()


def _stop_poller(app: StudioApplication, project_id: str, ask_id: str) -> None:
    key = _ask_key(app.store.state_dir, project_id, ask_id)
    with _GUARD:
        ev = _POLL_EVENTS.pop(key, None)
    if ev is not None:
        ev.set()


def _stop_all_for_tests() -> None:
    """Stop all background pollers and clear active local task markers (test helper)."""
    with _GUARD:
        for ev in _POLL_EVENTS.values():
            ev.set()
        _POLL_EVENTS.clear()
        _ACTIVE_LOCAL.clear()
        _ACTIVE_DESK.clear()
        _QUOTE_INFLIGHT.clear()
        _QUOTE_FAILED_AT.clear()


def _refresh_desk_quote(app: StudioApplication, project_id: str, work_id: str, base_version: int) -> None:
    skey = _state_key(app.store.state_dir, project_id)
    try:
        quoted = dp.port_for(app).quote(work_id, "", (), base=base_version)
    except Exception as exc:
        logger.warning("后台问价失败 %s/%s：%s", project_id, work_id, exc)
        with _GUARD:
            _QUOTE_FAILED_AT[skey] = (work_id, time.time())
            _QUOTE_INFLIGHT.discard(skey)
        return
    try:
        with _locked_asks(app, project_id):
            data = _read_asks(app, project_id)
            data["quote"] = {
                "workId": work_id,
                "fetchedTs": time.time(),
                "estimateCny": quoted.get("estimateCny"),
                "dayCapCny": quoted.get("dailyCapCny"),
                "daySpentCny": quoted.get("dailySpentCny"),
            }
            _write_asks(app, project_id, data)
    except ScriptSheetError:
        logger.warning("改稿记录不可读，跳过缓存报价 %s", project_id)
    finally:
        with _GUARD:
            _QUOTE_FAILED_AT.pop(skey, None)
            _QUOTE_INFLIGHT.discard(skey)


def _maybe_refresh_desk_quote(app: StudioApplication, project_id: str, work_id: str, base_version: int, data: Mapping[str, JsonValue]) -> None:
    now_ts = time.time()
    cached = data.get("quote")
    if isinstance(cached, Mapping) and cached.get("workId") == work_id:
        fetched_ts = cached.get("fetchedTs")
        if isinstance(fetched_ts, (int, float)) and (now_ts - float(fetched_ts)) < QUOTE_CACHE_SECONDS:
            return
    skey = _state_key(app.store.state_dir, project_id)
    with _GUARD:
        if skey in _QUOTE_INFLIGHT:
            return
        failed = _QUOTE_FAILED_AT.get(skey)
        if failed is not None and failed[0] == work_id and (now_ts - failed[1]) < QUOTE_FAIL_COOLDOWN_SECONDS:
            return
        _QUOTE_INFLIGHT.add(skey)
    try:
        threading.Thread(
            target=_refresh_desk_quote,
            args=(app, project_id, work_id, base_version),
            name=f"script-quote-{project_id[:12]}",
            daemon=True,
        ).start()
    except Exception:
        with _GUARD:
            _QUOTE_INFLIGHT.discard(skey)


def _get_generate_text(app: StudioApplication):
    override = getattr(app, "script_ai_generate", None)
    if callable(override):
        return override
    return llm.generate_text


def _run_desk_ask(
    app: StudioApplication,
    project_id: str,
    ask_id: str,
    work_id: str,
    base_version: int,
    say: str,
    targets: list[str],
    *,
    by_hand: bool,
    source_texts: list[str],
) -> None:
    key = _ask_key(app.store.state_dir, project_id, ask_id)
    try:
        result = dp.port_for(app).revise(work_id, base_version, say, targets, by_hand=by_hand)
    except Exception as exc:
        logger.warning("策划台改稿调用失败 %s/%s：%s", project_id, ask_id, exc)
        why = exc.say if isinstance(exc, dp.DeskPortError) and exc.say else _DESK_UNREACHABLE_WHY
        with _locked_asks(app, project_id):
            data = _read_asks(app, project_id)
            rec = _find_ask(data, ask_id)
            if rec is not None and not rec.get("stopped") and rec.get("state") != "stopped":
                rec["state"] = "failed"
                rec["why"] = why
                rec["updatedAt"] = _now_iso()
                _write_asks(app, project_id, data)
        return
    finally:
        with _GUARD:
            _ACTIVE_DESK.discard(key)

    updated = _apply_desk_result(app, project_id, ask_id, result, source_texts=source_texts)
    if updated is not None and updated.get("state") in ("ask", "cap", "running") and updated.get("pendingId"):
        _start_poller(app, project_id, ask_id)


def _create_initial_record(
    *,
    ask_id: str,
    page: str,
    say: str,
    targets: list[str],
    base_version: int,
    payer: str,
    via: str | None,
    work_id: str | None,
    selected_blocks: Sequence[Mapping[str, JsonValue]],
) -> JsonRecord:
    now_iso = _now_iso()
    return {
        "askId": ask_id,
        "page": page,
        "say": say,
        "targets": list(targets),
        "baseVersion": int(base_version),
        "payer": payer,
        "via": via,
        "state": "running",
        "why": None,
        "pendingId": None,
        "expiresAt": None,
        "estimateCny": None,
        "spentCny": None,
        "dayCapCny": None,
        "daySpentCny": None,
        "openUrl": None,
        "workId": work_id,
        "reply": None,
        "ownerPid": os.getpid(),
        "createdAt": now_iso,
        "createdTs": time.time(),
        "updatedAt": now_iso,
        "items": [
            {
                "id": str(b["id"]),
                "baseTitle": str(b.get("title") or ""),
                "baseText": str(b.get("body") if "body" in b else b.get("text") or ""),
                "text": None,
                "invented": [],
                "used": None,
                "moved": False,
                "currentText": None,
            }
            for b in selected_blocks
        ],
        "stopped": False,
        "error": None,
    }


def ask(
    app: StudioApplication,
    project_id: str,
    *,
    ask_id: str,
    page: str = "script",
    say: str,
    targets: Sequence[str],
    base_version: int,
    by_hand: bool = False,
    force_local: bool = False,
    run_desk_async: bool = True,
) -> JsonRecord:
    """Start a script AI ask (either Planning Desk or local quota model)."""
    with _locked_asks(app, project_id):
        data = _read_asks(app, project_id)
        existing = _find_ask(data, ask_id)
        if existing is not None:
            return {"askId": ask_id, "ai": _public_ai(existing), "talk": {"now": _talk_now(existing)}}
        if _find_active_ask(app, project_id, data, page, exclude_ask_id=ask_id) is not None:
            raise ScriptSheetError(409, "ask_running", _ASK_RUNNING_MESSAGE)

    target_ctx = _load_target_context(app, project_id, page, targets)
    resolved_targets = target_ctx["targets"]
    selected_blocks = target_ctx["selected"]
    all_blocks = target_ctx["blocks"]
    project = target_ctx["project"]
    snap = target_ctx["deskCopy"]
    is_desk = bool(target_ctx["isDesk"]) and not force_local

    if is_desk:
        assert snap is not None
        work_id = str(snap["workId"])
        source_texts = _source_texts_for_invented(say, all_blocks, project, snap)
        key = _ask_key(app.store.state_dir, project_id, ask_id)
        rec = _create_initial_record(
            ask_id=ask_id,
            page=page,
            say=str(say),
            targets=resolved_targets,
            base_version=base_version,
            payer="desk",
            via=None,
            work_id=work_id,
            selected_blocks=selected_blocks,
        )
        with _locked_asks(app, project_id):
            data = _read_asks(app, project_id)
            existing = _find_ask(data, ask_id)
            if existing is not None:
                return {"askId": ask_id, "ai": _public_ai(existing), "talk": {"now": _talk_now(existing)}}
            if _find_active_ask(app, project_id, data, page, exclude_ask_id=ask_id) is not None:
                raise ScriptSheetError(409, "ask_running", _ASK_RUNNING_MESSAGE)
            data["asks"].append(rec)
            _write_asks(app, project_id, data)
            with _GUARD:
                _ACTIVE_DESK.add(key)
        if run_desk_async:
            try:
                threading.Thread(
                    target=_run_desk_ask,
                    args=(app, project_id, ask_id, work_id, base_version, str(say), resolved_targets),
                    kwargs={"by_hand": by_hand, "source_texts": source_texts},
                    name=f"script-ask-desk-{ask_id[:12]}",
                    daemon=True,
                ).start()
            except Exception:
                with _GUARD:
                    _ACTIVE_DESK.discard(key)
                raise
            return {"askId": ask_id, "ai": _public_ai(rec), "talk": {"now": _talk_now(rec)}}
        _run_desk_ask(
            app, project_id, ask_id, work_id, base_version, str(say), resolved_targets,
            by_hand=by_hand, source_texts=source_texts,
        )
        with _locked_asks(app, project_id):
            final = _find_ask(_read_asks(app, project_id), ask_id)
        return {"askId": ask_id, "ai": _public_ai(final), "talk": {"now": _talk_now(final)}}

    # Local quota path (runs synchronously inside runtime.py's approved job thread).
    via = _provider_label()
    rec = _create_initial_record(
        ask_id=ask_id,
        page=page,
        say=str(say),
        targets=resolved_targets,
        base_version=base_version,
        payer="quota",
        via=via,
        work_id=None,
        selected_blocks=selected_blocks,
    )
    key = _ask_key(app.store.state_dir, project_id, ask_id)
    with _locked_asks(app, project_id):
        data = _read_asks(app, project_id)
        existing = _find_ask(data, ask_id)
        if existing is not None:
            return {"askId": ask_id, "ai": _public_ai(existing), "talk": {"now": _talk_now(existing)}}
        if _find_active_ask(app, project_id, data, page, exclude_ask_id=ask_id) is not None:
            raise ScriptSheetError(409, "ask_running", _ASK_RUNNING_MESSAGE)
        data["asks"].append(rec)
        _write_asks(app, project_id, data)
        with _GUARD:
            _ACTIVE_LOCAL.add(key)

    try:
        gen_fn = _get_generate_text(app)
        ref_texts = _reference_texts_from_project(project, snap)
        proposal = ai_patch.generate_proposal(
            document_name=_PAGE_DOCS[page],
            instruction=str(say),
            selected_blocks=selected_blocks,
            surrounding_blocks=[b for b in all_blocks if b["id"] not in set(resolved_targets)],
            project_context={"title": str(project.get("title") or ""), "platform": str(project.get("platform") or "")},
            reference_texts=ref_texts,
            generate_text=gen_fn,
        )
    except Exception as exc:
        with _locked_asks(app, project_id):
            data = _read_asks(app, project_id)
            cur = _find_ask(data, ask_id)
            if cur is not None and not cur.get("stopped") and cur.get("state") != "stopped":
                cur["state"] = "failed"
                cur["why"] = str(exc) if isinstance(exc, ai_patch.AIPatchError) else "这次没改出来，不知道扣没扣额度。"
                cur["updatedAt"] = _now_iso()
                _write_asks(app, project_id, data)
                rec = copy.deepcopy(cur)
        return {"askId": ask_id, "ai": _public_ai(rec), "talk": {"now": _talk_now(rec)}}
    finally:
        with _GUARD:
            _ACTIVE_LOCAL.discard(key)

    with _locked_asks(app, project_id):
        data = _read_asks(app, project_id)
        cur = _find_ask(data, ask_id)
        if cur is None or cur.get("stopped") or cur.get("state") == "stopped":
            return {"askId": ask_id, "ai": _public_ai(cur), "talk": {"now": _talk_now(cur)}, "stopped": True}
        base_texts = {it["id"]: it.get("baseText", "") for it in (cur.get("items") or [])}
        cur["items"] = [
            {
                "id": it["id"],
                "baseText": base_texts.get(it["id"], ""),
                "text": it["text"],
                "invented": list(it.get("invented") or []),
                "used": None,
                "moved": False,
                "currentText": None,
            }
            for it in proposal["items"]
            if str(it.get("text") or "").strip() != str(base_texts.get(it["id"], "")).strip()
        ]
        cur["reply"] = proposal["reply"]
        cur["state"] = "done"
        cur["why"] = None
        cur["updatedAt"] = _now_iso()
        _write_asks(app, project_id, data)
        return {"askId": ask_id, "ai": _public_ai(cur), "talk": {"now": _talk_now(cur)}}


def stop(app: StudioApplication, project_id: str, *, ask_id: str) -> JsonRecord:
    """Stop an active ask; any late-arriving result will be discarded."""
    with _locked_asks(app, project_id):
        data = _read_asks(app, project_id)
        rec = _find_ask(data, ask_id)
        if rec is None:
            raise ScriptSheetError(404, "ask_not_found", "没找到这次改稿记录。")
        rec["stopped"] = True
        if rec.get("state") in ("running", "ask", "cap"):
            rec["state"] = "stopped"
        rec["updatedAt"] = _now_iso()
        _write_asks(app, project_id, data)
        snapshot = copy.deepcopy(rec)
    _stop_poller(app, project_id, ask_id)
    return {"askId": ask_id, "ai": _public_ai(snapshot), "talk": {"now": _talk_now(snapshot)}}


def use_items(
    app: StudioApplication,
    project_id: str,
    *,
    ask_id: str,
    items: Sequence[Mapping[str, JsonValue]],
    base_version: int,
    actor: str = "ai",
) -> JsonRecord:
    """Apply accepted proposal items in one atomic version; detect moved segments."""
    if not items:
        raise ScriptSheetError(400, "invalid_parameters", "至少选一条。")

    with _locked_asks(app, project_id):
        data = _read_asks(app, project_id)
        rec = _find_ask(data, ask_id)
        if rec is None:
            raise ScriptSheetError(404, "ask_not_found", "没找到这次改稿记录。")
        if rec.get("stopped") or rec.get("state") == "stopped":
            raise ScriptSheetError(409, "ask_stopped", "这次改法已经停下了。")
        if rec.get("state") != "done":
            raise ScriptSheetError(409, "ask_not_ready", "改法还没出来，先等一下。")

        page = str(rec.get("page") or "script")
        rec_items = {str(it["id"]): it for it in (rec.get("items") or [])}

        if page in ("board", "plan"):
            mod = _require_page_module(page)
            project = app.store.get_project(project_id)
            doc_key = _PAGE_DOCS[page]
            current_version = int(project["documents"][doc_key]["version"])
            cur_blocks = {str(b["id"]): b for b in mod.ai_blocks(app, project)}
            replacements: dict[str, Any] = {}
            applied: list[str] = []
            skipped: list[str] = []
            moved: list[dict[str, Any]] = []
            to_mark_used: list[dict[str, Any]] = []

            for entry in items:
                sid = str(entry.get("id") or "")
                use_flag = bool(entry.get("use"))
                item = rec_items.get(sid)
                if item is None:
                    raise ScriptSheetError(404, "block_not_found", "这次改法里没有这一项。")
                if not use_flag:
                    item["used"] = False
                    skipped.append(sid)
                    continue
                if item.get("used") is True:
                    applied.append(sid)
                    continue
                cur_block = cur_blocks.get(sid)
                cur_text = str(cur_block.get("body") or "") if cur_block is not None else None
                cur_title = str(cur_block.get("title") or "") if cur_block is not None else ""
                base_text = str(item.get("baseText") or "")
                has_base_title = "baseTitle" in item
                base_title = str(item.get("baseTitle") or "") if has_base_title else cur_title
                new_text = str(item.get("text") or "")
                if cur_text is not None and cur_text.strip() == new_text.strip():
                    item["used"] = True
                    item["moved"] = False
                    item["currentText"] = None
                    applied.append(sid)
                    continue
                fields = (
                    _diff_item_fields(mod, page, sid, base_text, cur_text or "", new_text, base_title=base_title, cur_title=cur_title)
                    if cur_block is not None
                    else {}
                )
                is_moved = (
                    cur_text is None
                    or cur_text.strip() != base_text.strip()
                    or (has_base_title and cur_title.strip() != base_title.strip())
                )
                if is_moved:
                    if cur_block is not None and fields and all(
                        spec["text"] == spec["was"] for spec in fields.values()
                    ):
                        item["used"] = True
                        item["moved"] = False
                        item["currentText"] = None
                        applied.append(sid)
                        continue
                    item["moved"] = True
                    item["currentText"] = cur_text
                    moved.append({
                        "id": sid,
                        "baseText": base_text,
                        "currentText": cur_text,
                        "text": item.get("text"),
                    })
                    continue
                if not fields:
                    item["used"] = True
                    item["moved"] = False
                    item["currentText"] = None
                    applied.append(sid)
                    continue
                replacements[sid] = {k: spec["text"] for k, spec in fields.items()}
                to_mark_used.append(item)

            new_version = current_version
            if replacements:
                mod.save_ai(
                    app,
                    project_id,
                    replacements,
                    base_version=current_version,
                    actor=actor,
                    reason="ai_selected_blocks",
                )
                new_version = int(app.store.get_project(project_id)["documents"][doc_key]["version"])
                for item in to_mark_used:
                    item["used"] = True
                    item["moved"] = False
                    item["currentText"] = None
                    applied.append(str(item["id"]))

            rec["updatedAt"] = _now_iso()
            _write_asks(app, project_id, data)
            return {
                "askId": ask_id,
                "version": new_version,
                "applied": applied,
                "skipped": skipped,
                "moved": moved,
                "ai": _public_ai(rec),
            }

        # page == "script"
        source, snap = _desk_context(app, project_id)
        is_desk = isinstance(source, desk_sheet.DeskSource) and snap is not None and snap.get("putState") != "created"
        if is_desk:
            assert snap is not None
            cur_segs = list(snap["segments"])
            clash_ids = {str(c.get("id")) for c in snap["clashes"] if c.get("id")}
            current_version = int(snap["base"]["version"])
        else:
            project = app.store.get_project(project_id)
            doc = project["documents"][SCRIPT_DOC]
            cur_segs = split_blocks(doc["blocks"])
            clash_ids = set()
            current_version = int(doc["version"])

        cur_map = {str(s["id"]): str(s["text"]) for s in cur_segs}
        # Map stored item IDs through current aliases too.
        rec_items_resolved: dict[str, dict[str, Any]] = {}
        for raw_id, it in rec_items.items():
            resolved_key = desk_sheet.resolve_segment_id(app, project_id, raw_id) if is_desk else raw_id
            rec_items_resolved[resolved_key] = it

        changes: list[dict[str, Any]] = []
        applied = []
        skipped = []
        moved = []
        to_mark_used = []
        for entry in items:
            raw_id = str(entry.get("id") or "")
            use_flag = bool(entry.get("use"))
            resolved_id = desk_sheet.resolve_segment_id(app, project_id, raw_id) if is_desk else raw_id
            item = rec_items.get(raw_id) or rec_items_resolved.get(resolved_id)
            if item is None:
                raise ScriptSheetError(404, "block_not_found", "这次改法里没有这一段。")
            if not use_flag:
                item["used"] = False
                skipped.append(resolved_id)
                continue
            if resolved_id in clash_ids:
                raise ScriptSheetError(409, "block_clashed", "这一段两边都改过，先挑一句")
            if item.get("used") is True:
                applied.append(resolved_id)
                continue
            cur_text = cur_map.get(resolved_id)
            base_text = str(item.get("baseText") or "")
            new_text = str(item.get("text") or "")
            if cur_text is not None and cur_text.strip() == new_text.strip():
                item["used"] = True
                item["moved"] = False
                item["currentText"] = None
                applied.append(resolved_id)
                continue
            if cur_text is None or cur_text.strip() != base_text.strip():
                item["moved"] = True
                item["currentText"] = cur_text
                moved.append({
                    "id": resolved_id,
                    "baseText": base_text,
                    "currentText": cur_text,
                    "text": item.get("text"),
                })
                continue
            changes.append({"id": resolved_id, "text": new_text, "was": cur_text})
            to_mark_used.append((resolved_id, item))

        new_version = current_version
        segments_out = service._public_segments(cur_segs)
        seconds_out = estimate_seconds([s["text"] for s in cur_segs])
        clashes_out: list[dict[str, Any]] = []
        renamed_out: dict[str, str] = {}
        if changes:
            saved = service.save_draft(
                app,
                project_id,
                base_version=current_version,
                changes=changes,
                actor=actor,
                reason="ai_selected_blocks",
            )
            new_version = int(saved["version"])
            clashes_out = list(saved.get("clashes") or [])
            renamed_out = dict(saved.get("renamed") or {})
            if saved.get("segments") is not None:
                segments_out = saved.get("segments")
            if saved.get("seconds") is not None:
                seconds_out = saved.get("seconds")
            clashed_ids = {str(c.get("id")) for c in clashes_out if isinstance(c, Mapping) and c.get("id")}
            for resolved_id, item in to_mark_used:
                final_id = renamed_out.get(resolved_id, resolved_id)
                if resolved_id in clashed_ids or final_id in clashed_ids:
                    continue
                item["used"] = True
                item["moved"] = False
                item["currentText"] = None
                applied.append(resolved_id)

        rec["updatedAt"] = _now_iso()
        _write_asks(app, project_id, data)
        return {
            "askId": ask_id,
            "version": new_version,
            "applied": applied,
            "skipped": skipped,
            "moved": moved,
            "clashes": clashes_out,
            "renamed": renamed_out,
            "seconds": seconds_out,
            "segments": segments_out,
            "ai": _public_ai(rec),
        }


def _diff_item_fields(
    mod: ModuleType,
    page: str,
    sid: str,
    base_body: str,
    cur_body: str,
    new_value: JsonValue,
    *,
    base_title: str = "",
    cur_title: str = "",
) -> dict[str, JsonRecord]:
    diff_fn = getattr(mod, "diff_ai_fields", None)
    if not callable(diff_fn):
        return {}
    if page == "plan":
        return diff_fn(base_body, cur_body, new_value, key=sid, base_title=base_title, cur_title=cur_title)
    return diff_fn(base_body, cur_body, new_value, base_title=base_title, cur_title=cur_title)


def attach_table_proposals(app: StudioApplication, project: JsonRecord, page: str, sheet: JsonRecord) -> JsonRecord:
    """Attach `proposal` (dict or None) onto `board.shots[]` or `plan.rows[]` + `plan.facts.{subtitle,cover}`."""
    if page not in ("board", "plan"):
        return sheet
    part_key = "board" if page == "board" else "plan"
    part = sheet.get(part_key)
    if not isinstance(part, dict):
        return sheet

    # Initialize every slot to None first.
    if page == "board":
        for shot in part.get("shots") or []:
            if isinstance(shot, dict):
                shot["proposal"] = None
    else:
        for row in part.get("rows") or []:
            if isinstance(row, dict):
                row["proposal"] = None
        facts = part.get("facts")
        if isinstance(facts, dict):
            for fname in ("subtitle", "cover"):
                if isinstance(facts.get(fname), dict):
                    facts[fname]["proposal"] = None

    can_edit = sheet.get("canEdit")
    link = sheet.get("link")
    if isinstance(can_edit, dict) and not can_edit.get(page, False):
        return sheet
    if isinstance(link, dict) and link.get("state") not in (None, "local_only"):
        return sheet

    mod = _load_page_module(page)
    if mod is None:
        return sheet
    sb_mod = mod if page == "board" else _load_page_module("board")
    if sb_mod is not None and callable(getattr(sb_mod, "_upstream_handoff", None)):
        try:
            if sb_mod._upstream_handoff(app, str(project["id"])) is not None:
                return sheet
        except ScriptSheetError:
            return sheet

    project_id = str(project["id"])
    try:
        data = _read_asks(app, project_id)
    except ScriptSheetError:
        return sheet

    latest = _latest_ask_for_page(data, page)
    if latest is None or latest.get("stopped") or latest.get("state") != "done":
        return sheet

    cur_blocks = {str(b["id"]): b for b in mod.ai_blocks(app, project)}
    targets_by_id: dict[str, dict[str, Any]] = {}
    if page == "board":
        for shot in part.get("shots") or []:
            if isinstance(shot, dict) and shot.get("id") is not None:
                targets_by_id[str(shot["id"])] = shot
    else:
        for row in part.get("rows") or []:
            if isinstance(row, dict) and row.get("id") is not None:
                targets_by_id[str(row["id"])] = row
        facts = part.get("facts")
        if isinstance(facts, dict):
            if isinstance(facts.get("subtitle"), dict):
                targets_by_id["fact-subtitle"] = facts["subtitle"]
            if isinstance(facts.get("cover"), dict):
                targets_by_id["fact-cover"] = facts["cover"]

    for item in latest.get("items") or []:
        if not isinstance(item, dict) or item.get("used") is not None:
            continue
        sid = str(item.get("id") or "")
        target = targets_by_id.get(sid)
        cur_block = cur_blocks.get(sid)
        if target is None or cur_block is None:
            continue
        base_body = str(item.get("baseText") or "")
        cur_body = str(cur_block.get("body") or "")
        cur_title = str(cur_block.get("title") or "")
        has_base_title = "baseTitle" in item
        base_title = str(item.get("baseTitle") or "") if has_base_title else cur_title
        new_val = item.get("text")
        fields = _diff_item_fields(
            mod, page, sid, base_body, cur_body, new_val,
            base_title=base_title, cur_title=cur_title,
        )
        if not fields:
            continue
        is_moved = (
            bool(item.get("moved"))
            or cur_body.strip() != base_body.strip()
            or (has_base_title and cur_title.strip() != base_title.strip())
        )
        target["proposal"] = {
            "askId": latest["askId"],
            "moved": is_moved,
            "invented": list(item.get("invented") or []),
            "fields": fields,
        }
    return sheet


def _local_earlier_turns(data: Mapping[str, JsonValue], page: str, latest: Mapping[str, JsonValue] | None) -> list[dict[str, str]]:
    latest_id = latest.get("askId") if latest is not None else None
    turns: list[dict[str, str]] = []
    for rec in data.get("asks") or []:
        if not isinstance(rec, Mapping) or rec.get("page", "script") != page:
            continue
        if latest_id is not None and rec.get("askId") == latest_id:
            continue
        turns.extend(_talk_now(rec))
    return turns[-LOCAL_EARLIER_LIMIT:]


def add_part(app: StudioApplication, project: JsonRecord, page: str, sheet: JsonRecord) -> JsonRecord:
    """Attach `ai`, `talk.now`, local `talk.earlier`, `script.segments[].proposal`, and `script.affects`."""
    project_id = str(project["id"])
    link = sheet.get("link") or {}
    is_desk_link = link.get("state") != "local_only" and not link.get("putPending")
    default_payer = "desk" if is_desk_link else "quota"

    try:
        data = _read_asks(app, project_id)
    except ScriptSheetError:
        ai_obj = _public_ai(None, default_payer=default_payer)
        ai_obj["state"] = "failed"
        ai_obj["why"] = _ASKS_UNREADABLE_WHY
        sheet["ai"] = ai_obj
        return sheet

    latest = _latest_ask_for_page(data, page)
    ai_obj = _public_ai(latest, default_payer=default_payer)

    if is_desk_link and page == "script":
        snap = desk_sheet.copy_snapshot(app, project_id)
        if snap is not None and snap.get("putState") != "created" and snap.get("workId"):
            work_id = str(snap["workId"])
            base_version = int((snap.get("base") or {}).get("version") or sheet.get("version") or 1)
            cached = data.get("quote")
            if ai_obj["state"] == "idle" and isinstance(cached, Mapping) and cached.get("workId") == work_id:
                ai_obj["estimateCny"] = cached.get("estimateCny")
                ai_obj["dayCapCny"] = cached.get("dayCapCny")
                ai_obj["daySpentCny"] = cached.get("daySpentCny")
            _maybe_refresh_desk_quote(app, project_id, work_id, base_version, data)

    sheet["ai"] = ai_obj

    talk = sheet.get("talk")
    if not isinstance(talk, dict):
        talk = {"earlierLabel": None, "earlier": [], "now": []}
        sheet["talk"] = talk
    talk["now"] = _talk_now(latest)
    if not is_desk_link:
        earlier = _local_earlier_turns(data, page, latest)
        talk["earlier"] = earlier
        talk["earlierLabel"] = f"之前说过 {len(earlier)} 句" if earlier else None

    if page == "script" and isinstance(sheet.get("script"), dict):
        script_part = sheet["script"]
        segs = script_part.get("segments") or []
        affects: list[int] = []
        if latest is not None and not latest.get("stopped") and latest.get("state") != "stopped":
            if latest.get("state") == "done":
                items_by_id: dict[str, dict[str, Any]] = {}
                for it in latest.get("items") or []:
                    if it.get("used") is not None:
                        continue
                    rid = desk_sheet.resolve_segment_id(app, project_id, str(it["id"])) if is_desk_link else str(it["id"])
                    items_by_id[rid] = it
                for seg in segs:
                    sid = str(seg["id"])
                    item = items_by_id.get(sid)
                    if item is None:
                        seg["proposal"] = None
                        continue
                    new_text = str(item.get("text") or "")
                    cur_text = str(seg.get("text") or "")
                    base_text = str(item.get("baseText") or "")
                    moved = bool(item.get("moved")) or (cur_text.strip() != base_text.strip())
                    seg["proposal"] = {
                        "askId": latest["askId"],
                        "text": new_text,
                        "invented": list(item.get("invented") or []),
                        "moved": moved,
                        "runs": runs(cur_text, new_text),
                    }
                    affects.append(int(seg["no"]))
            elif latest.get("state") in ("running", "ask", "cap"):
                target_ids = {
                    desk_sheet.resolve_segment_id(app, project_id, str(tid)) if is_desk_link else str(tid)
                    for tid in (latest.get("targets") or [])
                }
                for seg in segs:
                    if str(seg["id"]) in target_ids:
                        affects.append(int(seg["no"]))
        script_part["affects"] = sorted(affects)
    elif page in ("board", "plan"):
        attach_table_proposals(app, project, page, sheet)

    return sheet


def resume_pending(app: StudioApplication, *, background: bool = True) -> JsonRecord:
    """Reconcile asks on restart without ever re-sending a paid model or revise call."""
    asks_dir = _asks_dir(app)
    polled: list[str] = []
    marked_failed: list[str] = []
    if not asks_dir.is_dir():
        return {"polled": polled, "markedFailed": marked_failed}

    for path in sorted(asks_dir.glob("*.json")):
        project_id = path.stem
        try:
            with _locked_asks(app, project_id):
                data = _read_asks(app, project_id)
                changed = False
                to_poll: list[str] = []
                for rec in data.get("asks") or []:
                    if not isinstance(rec, dict) or rec.get("stopped"):
                        continue
                    state = str(rec.get("state") or "")
                    ask_id = str(rec.get("askId") or "")
                    if not ask_id:
                        continue
                    if rec.get("payer") == "desk":
                        if state in ("ask", "cap", "running") and rec.get("pendingId") and rec.get("workId"):
                            to_poll.append(ask_id)
                        elif state == "running" and not rec.get("pendingId"):
                            key = _ask_key(app.store.state_dir, project_id, ask_id)
                            with _GUARD:
                                active = key in _ACTIVE_DESK
                            if not active:
                                rec["state"] = "failed"
                                rec["why"] = _INTERIM_FAIL_MESSAGE
                                rec["updatedAt"] = _now_iso()
                                changed = True
                                marked_failed.append(f"{project_id}:{ask_id}")
                    elif state == "running":
                        key = _ask_key(app.store.state_dir, project_id, ask_id)
                        with _GUARD:
                            active = key in _ACTIVE_LOCAL
                        if not active:
                            rec["state"] = "failed"
                            rec["why"] = _INTERIM_FAIL_MESSAGE
                            rec["updatedAt"] = _now_iso()
                            changed = True
                            marked_failed.append(f"{project_id}:{ask_id}")
                if changed:
                    _write_asks(app, project_id, data)
        except ScriptSheetError:
            logger.warning("改稿记录损坏，跳过恢复 %s", path.name)
            continue

        for ask_id in to_poll:
            if background:
                _start_poller(app, project_id, ask_id)
            else:
                _poll_once(app, project_id, ask_id)
            polled.append(f"{project_id}:{ask_id}")

    return {"polled": polled, "markedFailed": marked_failed}


desk_sheet.register_after_resume(resume_pending)


def _failure(status: int, code: str, message: str):
    return status, {"ok": False, "error": {"code": code, "message": message}}


def _handle_ask(ctx, op: str, value: JsonRecord):
    app = ctx.app
    project_id = value["projectId"]
    # When runtime.py took the 428 approval path, current_execution() is set.
    # When _quote_ask returned None (Desk connected), current_execution() is None.
    force_local = current_execution() is not None
    by_hand = False if force_local else is_trusted_web(ctx, op)
    try:
        data = ask(
            app,
            project_id,
            ask_id=value["askId"],
            page=value.get("page", "script"),
            say=value["say"],
            targets=value["targets"],
            base_version=value["baseVersion"],
            by_hand=by_hand,
            force_local=force_local,
            run_desk_async=True,
        )
        return 200, {"ok": True, "data": data}
    except ScriptSheetError as exc:
        return _failure(exc.http_status, exc.code, exc.message)
    except ProjectStoreError as exc:
        mapped = service._from_store_error(exc)
        return _failure(mapped.http_status, mapped.code, mapped.message)


_handle_ask.quote = _quote_ask  # type: ignore[attr-defined]


def _handle_other(ctx, op: str, value: JsonRecord):
    app = ctx.app
    project_id = value["projectId"]
    try:
        if op == "script.stop":
            data = stop(app, project_id, ask_id=value["askId"])
        elif op == "script.use":
            data = use_items(
                app,
                project_id,
                ask_id=value["askId"],
                items=value["items"],
                base_version=value["baseVersion"],
            )
        else:
            return _failure(404, "route_not_found", "接口不存在")
        return 200, {"ok": True, "data": data}
    except ScriptSheetError as exc:
        return _failure(exc.http_status, exc.code, exc.message)
    except ProjectStoreError as exc:
        mapped = service._from_store_error(exc)
        return _failure(mapped.http_status, mapped.code, mapped.message)


def script_bindings():
    """Auto-discovered by `studio.routes.script.register`."""
    text = {"type": "string"}
    nonempty = {"type": "string", "minLength": 1}
    version = {"type": "integer", "minimum": 1}
    common_props = {"key": text, "revision": {"type": ["integer", "string"]}}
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
    ask_spec = {
        "op": "script.ask",
        "authorization": "browser",
        "cost": True,
        "stoppable": True,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId", "askId", "say", "targets", "baseVersion"],
            "properties": {
                "projectId": nonempty,
                "askId": nonempty,
                "page": {"enum": list(PAGES)},
                "say": nonempty,
                "targets": {"type": "array", "minItems": 1, "items": nonempty},
                "baseVersion": version,
                **common_props,
            },
        },
        "responses": responses,
    }
    stop_spec = {
        "op": "script.stop",
        "authorization": "browser",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId", "askId"],
            "properties": {
                "projectId": nonempty,
                "askId": nonempty,
                "baseVersion": version,
                **common_props,
            },
        },
        "responses": responses,
    }
    use_spec = {
        "op": "script.use",
        "authorization": "browser",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId", "askId", "items", "baseVersion"],
            "properties": {
                "projectId": nonempty,
                "askId": nonempty,
                "baseVersion": version,
                "items": {
                    "type": "array",
                    "minItems": 1,
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["id", "use"],
                        "properties": {
                            "id": nonempty,
                            "use": {"type": "boolean"},
                        },
                    },
                },
                **common_props,
            },
        },
        "responses": responses,
    }
    return [(ask_spec, _handle_ask), (stop_spec, _handle_other), (use_spec, _handle_other)]

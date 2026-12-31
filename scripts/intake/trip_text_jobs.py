"""Background watcher, legacy/new boundary, recovery, and user-triggered backfill for trip footage text."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import json
import logging
import os
from pathlib import Path
import sys
import threading
import time
from typing import Any
import uuid

from scripts.intake import (
    archive_replica,
    local_speech,
    segment_actions,
    text_search,
    trip_text,
    trip_text_defaults,
    trip_text_send,
)
from studio.script_sheet.desk_port import DeskPort, active_footage_op

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue
    from studio.server import StudioApplication


LOGGER = logging.getLogger("intake.trip_text_jobs")

# Polling, stopping, and schema constants (BE-39).
DEFAULT_POLL_INTERVAL_SECONDS = 60.0
DEFAULTS_POLL_INTERVAL_SECONDS = 600.0
_POLL_SLEEP_SLICE_SECONDS = 0.2
STOP_WATCHER_TIMEOUT_SECONDS = 2.0
_MORE_WORK_YIELD_SECONDS = 0.05

_JOBS_DIR_NAME = "trip-text-jobs"
_BOUNDARY_FILE_NAME = "legacy-boundary.json"
_STATE_FILE_NAME = "jobs-state.json"
_WATCHER_LOCK_NAME = ".watcher.lock"
_STATE_LOCK_NAME = ".state.lock"
_SCHEMA_VERSION = 1

_BOUNDARY_KEYS = frozenset({
    "version", "initialized", "lastAutoSend", "legacyTripIds", "legacyFingerprints", "updatedAt",
})
_JOBS_STATE_KEYS = frozenset({"version", "boundaryExpected", "policy", "pause", "backfill", "trips"})
_BACKFILL_STATUSES = frozenset({"waiting", "retry", "sent", "skipped"})
_SPEECH_DONE_STATES = frozenset({"done", "no_voice"})
_GLOBAL_HOLD_REASONS = frozenset({
    "never_fetched", "cache_corrupted", "account_changed", "identity_unknown",
    "unlinked", "denied", "unsupported", "defaults_unavailable",
})

# Single table: step/reason key -> safe Chinese message.
STATUS_MESSAGES: dict[str, str] = {
    "sent": "已传到策划台。",
    "sending": "正在传到策划台。",
    "retrying": "等待到点重试。",
    "ready": "已齐备，等待自动发送。",
    "waiting_look": "还在看图，看完后自动传。",
    "waiting_speech": "还在转文字，转完后自动传。",
    "waiting_look_and_speech": "还在看图和转文字，齐了后自动传。",
    "speech_failed": "有视频转文字失败，修复前暂不发送。",
    "withdrawn": "已撤回，不再自动发送。",
    "skipped": "没有可传内容，已跳过。",
    "already_sent": "这一趟已经传过，已跳过。",
    "auto_send_disabled": "自动传已关闭。",
    "blocked": "发送被拦下，等待处理。",
    "legacy_idle": "以前的素材，点补传才会发。",
    "backfill_queued": "已在补传批次中，排队发送。",
    "backfill_waiting": "已在补传批次中，等待齐备。",
    "trip_missing": "这一趟已不在素材库里，已跳过。",
    "unreadable": "本地记录或索引读不到，暂不发送。",
    "boundary_unreadable": "新旧素材名单读不到或已损坏，自动传已暂停。",
    "boundary_missing": "新旧素材名单不见了，自动传已暂停，防止把旧素材全传上去。",
    "index_unreadable": "素材索引读不到，自动传已暂停。",
    "look_progress_unreadable": "看图进度读不到，自动传已暂停。",
    "jobs_state_unreadable": "任务记录读不到或已损坏，自动传已暂停。",
}


class _BoundaryCorruptedError(RuntimeError):
    """Raised when legacy-boundary.json cannot be safely read or validated."""


class _JobsStateCorruptedError(RuntimeError):
    """Raised when jobs-state.json cannot be safely read or validated."""


def _shared_registries():
    for name in ("scripts.intake.trip_text_jobs", "intake.trip_text_jobs"):
        mod = sys.modules.get(name)
        if mod is not None and hasattr(mod, "_WATCHERS_LOCK") and hasattr(mod, "_WATCHERS") and hasattr(mod, "_IDLE_CACHE"):
            return mod._WATCHERS_LOCK, mod._WATCHERS, mod._IDLE_CACHE
    return threading.Lock(), {}, {}


_WATCHERS_LOCK, _WATCHERS, _IDLE_CACHE = _shared_registries()


def _msg(key: str, fallback: str = "") -> str:
    return fallback or STATUS_MESSAGES.get(key, "状态未知。")


def _now_utc(app: StudioApplication, now: datetime | None = None) -> datetime:
    val = now
    if val is None:
        clock: Callable[[], Any] | None = getattr(app, "trip_text_jobs_clock", None)
        val = clock() if callable(clock) else datetime.now(timezone.utc)
    if isinstance(val, (int, float)):
        return datetime.fromtimestamp(float(val), tz=timezone.utc)
    if isinstance(val, datetime):
        return val.astimezone(timezone.utc) if val.tzinfo is not None else val.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc)


def _parse_iso_utc(raw: JsonValue) -> datetime | None:
    if type(raw) is not str or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return trip_text_defaults._parse_iso(text).astimezone(timezone.utc)
    except trip_text_defaults._CacheCorruptedError:
        return None


def _paths(state_dir: Path) -> tuple[Path, Path, Path]:
    base = state_dir / _JOBS_DIR_NAME
    return base, base / _BOUNDARY_FILE_NAME, base / _STATE_FILE_NAME


@contextmanager
def _state_lock(state_dir: Path):
    base, _, _ = _paths(state_dir)
    base.mkdir(parents=True, exist_ok=True)
    lock_path = base / _STATE_LOCK_NAME
    if lock_path.is_symlink():
        raise OSError("jobs state lock must not be a symlink")
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        archive_replica._release_flock(fd)


def _read_json(path: Path, error_cls: type[Exception]) -> JsonValue | None:
    try:
        return trip_text_defaults._read_json_file(path)
    except trip_text_defaults._CacheCorruptedError as exc:
        raise error_cls(str(exc)) from exc


def _load_boundary(state_dir: Path) -> JsonRecord | None:
    raw = _read_json(_paths(state_dir)[1], _BoundaryCorruptedError)
    if raw is None:
        return None
    if (
        not isinstance(raw, dict)
        or set(raw.keys()) != _BOUNDARY_KEYS
        or raw["version"] != _SCHEMA_VERSION
        or type(raw["version"]) is not int
        or type(raw["initialized"]) is not bool
        or (raw["lastAutoSend"] is not None and type(raw["lastAutoSend"]) is not bool)
        or _parse_iso_utc(raw["updatedAt"]) is None
    ):
        raise _BoundaryCorruptedError("boundary schema")
    tids, fps = raw["legacyTripIds"], raw["legacyFingerprints"]
    if not isinstance(tids, list) or not all(isinstance(t, str) and trip_text._trip_id_re.fullmatch(t) for t in tids):
        raise _BoundaryCorruptedError("legacyTripIds")
    if not isinstance(fps, list) or not all(trip_text_send._valid_sha64(f) == f for f in fps):
        raise _BoundaryCorruptedError("legacyFingerprints")
    return {
        "version": _SCHEMA_VERSION, "initialized": raw["initialized"], "lastAutoSend": raw["lastAutoSend"],
        "legacyTripIds": sorted(set(tids)), "legacyFingerprints": sorted(set(fps)), "updatedAt": raw["updatedAt"],
    }


def _load_jobs_state(state_dir: Path) -> JsonRecord:
    raw = _read_json(_paths(state_dir)[2], _JobsStateCorruptedError)
    if raw is None:
        return {
            "version": _SCHEMA_VERSION, "boundaryExpected": False, "policy": None,
            "pause": {"paused": False, "reason": None, "message": ""}, "backfill": None, "trips": {},
        }
    if (
        not isinstance(raw, dict)
        or set(raw.keys()) != _JOBS_STATE_KEYS
        or type(raw["version"]) is not int or raw["version"] != _SCHEMA_VERSION
        or type(raw["boundaryExpected"]) is not bool
        or (raw["policy"] is not None and not isinstance(raw["policy"], dict))
        or not isinstance(raw["pause"], dict) or type(raw["pause"].get("paused")) is not bool
        or not isinstance(raw["trips"], dict)
    ):
        raise _JobsStateCorruptedError("jobs state schema")
    batch: dict[str, Any] | None = None
    if raw["backfill"] is not None:
        br = raw["backfill"]
        if not isinstance(br, dict) or not isinstance(br.get("batchId"), str) or not br["batchId"].strip() or type(br.get("active")) is not bool or not isinstance(br.get("items"), dict):
            raise _JobsStateCorruptedError("backfill")
        items: dict[str, dict[str, Any]] = {}
        for tid, it in br["items"].items():
            if not isinstance(tid, str) or not trip_text._trip_id_re.fullmatch(tid) or not isinstance(it, dict) or it.get("status") not in _BACKFILL_STATUSES:
                raise _JobsStateCorruptedError("backfill item")
            items[tid] = {
                "status": it["status"],
                "reason": it.get("reason") if isinstance(it.get("reason"), str) else None,
                "message": it.get("message") if isinstance(it.get("message"), str) else "",
                "updatedAt": it.get("updatedAt") if isinstance(it.get("updatedAt"), str) else "",
            }
        batch = {
            "batchId": br["batchId"], "active": br["active"], "items": items,
            "createdAt": br.get("createdAt") if isinstance(br.get("createdAt"), str) else "",
            "updatedAt": br.get("updatedAt") if isinstance(br.get("updatedAt"), str) else "",
            "finishedAt": br.get("finishedAt") if isinstance(br.get("finishedAt"), str) else None,
        }
    trips: dict[str, dict[str, Any]] = {}
    for tid, rec in raw["trips"].items():
        if not isinstance(tid, str) or not trip_text._trip_id_re.fullmatch(tid) or not isinstance(rec, dict):
            raise _JobsStateCorruptedError("trip entry")
        trips[tid] = dict(rec)
    return {
        "version": _SCHEMA_VERSION, "boundaryExpected": raw["boundaryExpected"],
        "policy": dict(raw["policy"]) if raw["policy"] is not None else None,
        "pause": {
            "paused": raw["pause"]["paused"],
            "reason": raw["pause"].get("reason") if isinstance(raw["pause"].get("reason"), str) else None,
            "message": raw["pause"].get("message") if isinstance(raw["pause"].get("message"), str) else "",
        },
        "backfill": batch, "trips": trips,
    }


def _assets_by_id(index: Mapping[str, JsonValue]) -> dict[str, JsonRecord]:
    return {
        str(a.get("assetId") or a.get("asset_id")): a
        for a in (index.get("assets") or ())
        if isinstance(a, dict) and isinstance(a.get("assetId") or a.get("asset_id"), str)
    }


def _collect_all_index_legacy(index: Mapping[str, JsonValue]) -> tuple[set[str], set[str]]:
    tids: set[str] = set(trip_text._group_trips(dict(index)).keys())
    fps: set[str] = set()
    for asset in index.get("assets") or ():
        if not isinstance(asset, Mapping):
            continue
        recs: list[Mapping[str, Any]] = [asset, *(v for v in (asset.get("versions") or ()) if isinstance(v, Mapping))]
        for rec in recs:
            for f in ("sha256", "source_sha256"):
                fp = trip_text_send._valid_sha64(rec.get(f))
                if fp is not None:
                    fps.add(fp)
            adir = rec.get("archiveDir")
            if isinstance(adir, str):
                tids.add(trip_text._trip_id_for(adir))
            elif isinstance(rec.get("source_relative_path"), str) and rec["source_relative_path"]:
                tids.add(trip_text._trip_id_for(text_search._archive_dir(rec["source_relative_path"])))
    return tids, fps


def _is_legacy_trip(trip_id: str, group: Mapping[str, JsonValue], boundary: Mapping[str, JsonValue] | None, fp_by_id: Mapping[str, str]) -> bool:
    if boundary is None or not boundary.get("initialized"):
        return True
    if trip_id in (boundary.get("legacyTripIds") or ()):
        return True
    legacy_fps = set(boundary.get("legacyFingerprints") or ())
    if not legacy_fps:
        return False
    for card, row in group.get("entries") or ():
        fp = trip_text_send._valid_sha64(row.get("sha256") or row.get("source_sha256"))
        parent = trip_text_send._parent_asset_id(card)
        if (fp is not None and fp in legacy_fps) or (parent is not None and fp_by_id.get(parent) in legacy_fps):
            return True
    return False


def _has_current_version_segments(row: Mapping[str, JsonValue]) -> bool:
    raw = row.get("segments")
    if not isinstance(raw, list):
        return False
    for seg in raw:
        if not isinstance(seg, Mapping):
            continue
        s, e = seg.get("startMs"), seg.get("endMs")
        txt = seg.get("visual") if "visual" in seg and seg.get("visual") is not None else seg.get("text")
        if type(s) is int and type(e) is int and 0 <= s < e and isinstance(txt, str) and txt.strip():
            return True
    return False


def _evaluate_trip_readiness(group: Mapping[str, JsonValue], assets_map: Mapping[str, Mapping[str, JsonValue]], look_progress: JsonRecord) -> tuple[bool, str, str | None]:
    entries = group.get("entries") or []
    if not entries:
        return False, "skipped", "all_rows_skipped"
    unreadable = not_looked = speech_pending = speech_failed = 0
    for card, row in entries:
        aid, ver, raw_sha = str(card.get("assetId") or ""), row.get("version"), row.get("sha256") or row.get("source_sha256")
        raw_asset = assets_map.get(aid)
        if not aid or type(ver) is not int or ver < 1 or not isinstance(raw_sha, str) or not raw_sha.strip() or raw_asset is None:
            unreadable += 1
            continue
        sha = raw_sha.strip()
        if not (segment_actions._is_asset_looked(look_progress, aid, ver, sha) or segment_actions._is_asset_looked(look_progress, aid, ver, sha.lower()) or _has_current_version_segments(row)):
            not_looked += 1
        sp = local_speech._asset_speech_status(raw_asset)
        if sp not in _SPEECH_DONE_STATES:
            speech_failed += sp == "failed"
            speech_pending += sp == "pending"
            unreadable += sp not in ("failed", "pending")
    if unreadable:
        return False, "unreadable", "index_unreadable"
    if speech_failed:
        return False, "speech_failed", "speech_failed"
    if not_looked and speech_pending:
        return False, "waiting_look_and_speech", "waiting_look_and_speech"
    if not_looked:
        return False, "waiting_look", "waiting_look"
    if speech_pending:
        return False, "waiting_speech", "waiting_speech"
    return True, "ready", None


def _trip_content_sig(group: Mapping[str, JsonValue], assets_map: Mapping[str, Mapping[str, JsonValue]]) -> str:
    summary = [
        {
            "assetId": str(card.get("assetId") or ""), "version": row.get("version"),
            "sha256": str(row.get("sha256") or row.get("source_sha256") or "").strip().lower(),
            "title": card.get("title") or "", "place": card.get("place") or "",
            "segments": row.get("segments") if isinstance(row.get("segments"), list) else [],
            "speech": row.get("speech") if isinstance(row.get("speech"), list) else [],
            "speechState": (assets_map.get(str(card.get("assetId") or "")) or {}).get("speechState"),
            "hasVoice": (assets_map.get(str(card.get("assetId") or "")) or {}).get("hasVoice"),
        }
        for card, row in (group.get("entries") or ())
    ]
    return hashlib.sha256(json.dumps(summary, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def _same_identity(tstate: Mapping[str, JsonValue], current_identity: Mapping[str, str] | None) -> bool:
    stored = tstate.get("deliveryIdentity") or (tstate["sent"].get("identity") if isinstance(tstate.get("sent"), Mapping) else None)
    return trip_text_send._same_delivery_identity(stored, current_identity)


def _current_trip_fingerprints(group: Mapping[str, JsonValue]) -> set[str]:
    fps: set[str] = set()
    for _card, row in group.get("entries") or ():
        fp = trip_text_send._valid_sha64(row.get("sha256") or row.get("source_sha256"))
        if fp is not None:
            fps.add(fp)
    return fps


def _sent_trip_fingerprints(tstate: Mapping[str, JsonValue]) -> set[str]:
    sent_rec = tstate.get("sent")
    if not isinstance(sent_rec, Mapping) or not isinstance(sent_rec.get("clips"), Mapping):
        return set()
    fps: set[str] = set()
    for meta in sent_rec["clips"].values():
        if isinstance(meta, Mapping):
            fp = trip_text_send._valid_sha64(meta.get("fingerprint"))
            if fp is not None:
                fps.add(fp)
    return fps


def _unhandled_new_fingerprints(
    group: Mapping[str, JsonValue],
    tstate: Mapping[str, JsonValue],
    job_rec: Mapping[str, JsonValue] | None,
) -> set[str]:
    """Fingerprints in current visible clips absent from both last sent record and already-attempted set."""
    if tstate.get("sent") is None or tstate.get("selectionMode") != "auto":
        return set()
    cur_fps = _current_trip_fingerprints(group)
    sent_fps = _sent_trip_fingerprints(tstate)
    raw_handled = job_rec.get("handledFingerprints") if isinstance(job_rec, Mapping) else None
    handled_fps: set[str] = set()
    if isinstance(raw_handled, list):
        for raw in raw_handled:
            fp = trip_text_send._valid_sha64(raw)
            if fp is not None:
                handled_fps.add(fp)
    return cur_fps - sent_fps - handled_fps


def _backfill_counts(batch: Mapping[str, JsonValue] | None) -> dict[str, int]:
    counts = {"sent": 0, "skipped": 0, "retry": 0, "waiting": 0}
    if isinstance(batch, Mapping) and isinstance(batch.get("items"), Mapping):
        for entry in batch["items"].values():
            st = entry.get("status") if isinstance(entry, Mapping) else None
            if st in counts:
                counts[st] += 1
    return counts


def _record_idle_cache(app: StudioApplication, state_dir: Path, *, now_dt: datetime, next_due_at: datetime | None, has_immediate_work: bool, defaults_checked: bool) -> None:
    _, bpath, spath = _paths(state_dir)
    with _WATCHERS_LOCK:
        prev = _IDLE_CACHE.get(state_dir)
        next_defaults = now_dt + timedelta(seconds=DEFAULTS_POLL_INTERVAL_SECONDS) if (defaults_checked or prev is None) else prev["next_defaults_at"]
        _IDLE_CACHE[state_dir] = {
            "index_sig": archive_replica._stat_sig(trip_text._index_path(app)),
            "progress_sig": archive_replica._stat_sig(segment_actions._progress_path(app)),
            "boundary_sig": archive_replica._stat_sig(bpath),
            "jobs_state_sig": archive_replica._stat_sig(spath),
            "next_due_at": next_due_at,
            "next_defaults_at": next_defaults,
            "has_immediate_work": has_immediate_work,
        }


def _is_idle(app: StudioApplication, state_dir: Path, now_dt: datetime) -> bool:
    """Single in-memory idle gate: idle until files change, retry is due, or 10m defaults poll is due."""
    with _WATCHERS_LOCK:
        cached = _IDLE_CACHE.get(state_dir)
    if cached is None or cached["has_immediate_work"]:
        return False
    if (cached["next_due_at"] is not None and now_dt >= cached["next_due_at"]) or now_dt >= cached["next_defaults_at"]:
        return False
    _, bpath, spath = _paths(state_dir)
    try:
        idx_sig = archive_replica._stat_sig(trip_text._index_path(app))
        prog_sig = archive_replica._stat_sig(segment_actions._progress_path(app))
    except (trip_text.TripTextError, segment_actions.SegmentActionError, OSError):
        return False
    return (
        idx_sig == cached["index_sig"]
        and prog_sig == cached["progress_sig"]
        and archive_replica._stat_sig(bpath) == cached["boundary_sig"]
        and archive_replica._stat_sig(spath) == cached["jobs_state_sig"]
    )


def _persist_pause(state_dir: Path, reason: str, message: str, *, policy: Mapping[str, JsonValue] | None = None) -> None:
    _, _, spath = _paths(state_dir)
    try:
        with _state_lock(state_dir):
            try:
                state = _load_jobs_state(state_dir)
            except _JobsStateCorruptedError:
                return
            state["pause"] = {"paused": True, "reason": reason, "message": message}
            if policy is not None:
                state["policy"] = dict(policy)
            trip_text_defaults._write_private_json(spath, state)
    except OSError:
        LOGGER.warning("trip_text_jobs failed to persist pause reason=%s", reason)


def _sync_boundary_locked(state_dir: Path, index: Mapping[str, JsonValue], *, current_auto_send: bool, now_str: str) -> tuple[JsonRecord, JsonRecord]:
    _, bpath, _ = _paths(state_dir)
    boundary, jobs_state = _load_boundary(state_dir), _load_jobs_state(state_dir)
    if boundary is None and jobs_state.get("boundaryExpected"):
        raise _BoundaryCorruptedError("missing")

    if current_auto_send and (boundary is None or not boundary["initialized"] or boundary["lastAutoSend"] is False):
        all_tids, all_fps = _collect_all_index_legacy(index)
        boundary = {
            "version": _SCHEMA_VERSION, "initialized": True, "lastAutoSend": True,
            "legacyTripIds": sorted((set(boundary["legacyTripIds"]) if boundary else set()) | all_tids),
            "legacyFingerprints": sorted((set(boundary["legacyFingerprints"]) if boundary else set()) | all_fps),
            "updatedAt": now_str,
        }
        trip_text_defaults._write_private_json(bpath, boundary)
        jobs_state["boundaryExpected"] = True
    elif not current_auto_send and (boundary is None or boundary["lastAutoSend"] is not False):
        boundary = {
            "version": _SCHEMA_VERSION, "initialized": boundary["initialized"] if boundary else False, "lastAutoSend": False,
            "legacyTripIds": list(boundary["legacyTripIds"]) if boundary else [],
            "legacyFingerprints": list(boundary["legacyFingerprints"]) if boundary else [],
            "updatedAt": now_str,
        }
        trip_text_defaults._write_private_json(bpath, boundary)
        jobs_state["boundaryExpected"] = True
    return boundary, jobs_state


def _refresh_backfill_items(batch: JsonRecord, *, groups: Mapping[str, JsonValue], readiness_by_tid: Mapping[str, tuple[bool, str, str | None]], tstates_by_tid: Mapping[str, tuple[JsonRecord | None, str | None]], current_identity: Mapping[str, str] | None, now_str: str) -> None:
    for tid, entry in list(batch["items"].items()):
        cur = entry["status"]
        if cur in ("sent", "skipped"):
            continue
        if tid not in groups:
            entry.update(status="skipped", reason="trip_missing", message=_msg("trip_missing"), updatedAt=now_str)
            continue
        tstate, terr = tstates_by_tid.get(tid, (None, "trip_text_unreadable"))
        if tstate is None or terr is not None:
            entry.update(status="skipped", reason=terr or "trip_text_unreadable", message=_msg("unreadable"), updatedAt=now_str)
        elif tstate.get("withdrawnByUser") is True:
            entry.update(status="skipped", reason="withdrawn_by_user", message=_msg("withdrawn"), updatedAt=now_str)
        elif tstate.get("sent") is not None and tstate.get("sending") is None and _same_identity(tstate, current_identity):
            entry.update(status="sent" if cur == "retry" else "skipped", reason="ok" if cur == "retry" else "already_sent", message=_msg("sent" if cur == "retry" else "already_sent"), updatedAt=now_str)
        elif tstate.get("sending") is not None or tstate.get("nextRetryAt") is not None:
            entry.update(status="retry", reason=str(tstate.get("lastError") or "retrying"), message=_msg("retrying"), updatedAt=now_str)
        else:
            ready, step, reason = readiness_by_tid[tid]
            entry.update(status="waiting", reason="queued" if ready else reason, message=_msg("backfill_queued" if ready else step), updatedAt=now_str)
    counts = _backfill_counts(batch)
    batch["active"] = (counts["waiting"] + counts["retry"]) > 0
    batch["updatedAt"] = now_str
    if not batch["active"] and batch.get("finishedAt") is None:
        batch["finishedAt"] = now_str


def _pick_candidates(
    state_dir: Path, groups: Mapping[str, JsonValue], boundary: Mapping[str, JsonValue], jobs_state: Mapping[str, JsonValue],
    fp_by_id: Mapping[str, str], readiness_by_tid: Mapping[str, tuple[bool, str, str | None]],
    content_sig_by_tid: Mapping[str, str], tstates_by_tid: Mapping[str, tuple[JsonRecord | None, str | None]],
    *, current_auto_send: bool, current_identity: Mapping[str, str] | None, now_dt: datetime,
) -> list[tuple[int, str, str]]:
    def _ready_free(tid: str, *, allow_new_clips: bool = False) -> bool:
        tstate, terr = tstates_by_tid[tid]
        if not (
            readiness_by_tid[tid][0] and tstate is not None and terr is None
            and tstate.get("withdrawnByUser") is not True and tstate.get("sending") is None
            and tstate.get("nextRetryAt") is None and active_footage_op(state_dir, tid) is None
        ):
            return False
        if tstate.get("sent") is not None and _same_identity(tstate, current_identity):
            if not allow_new_clips:
                return False
            prev_job = (jobs_state.get("trips") or {}).get(tid)
            return bool(_unhandled_new_fingerprints(groups[tid], tstate, prev_job))
        return True

    candidates: list[tuple[int, str, str]] = []
    seen: set[str] = set()
    for tid in sorted(groups):
        tstate, terr = tstates_by_tid[tid]
        if tstate is None or terr is not None or tstate.get("withdrawnByUser") is True or active_footage_op(state_dir, tid) is not None:
            continue
        has_sending = tstate.get("sending") is not None
        nxt = _parse_iso_utc(tstate.get("nextRetryAt"))
        if has_sending or (nxt is not None and now_dt >= nxt and readiness_by_tid[tid][0] and not (tstate.get("origin") == "auto" and not current_auto_send)):
            candidates.append((0, tid, "retry"))
            seen.add(tid)

    if current_auto_send and boundary.get("initialized"):
        for tid in sorted(groups):
            if tid in seen or _is_legacy_trip(tid, groups[tid], boundary, fp_by_id) or not _ready_free(tid, allow_new_clips=True):
                continue
            prev_job = (jobs_state.get("trips") or {}).get(tid) or {}
            if prev_job.get("step") in ("blocked", "skipped") and prev_job.get("contentSig") == content_sig_by_tid[tid]:
                continue
            candidates.append((1, tid, "auto"))
            seen.add(tid)

    batch = jobs_state.get("backfill")
    if isinstance(batch, Mapping) and batch.get("active"):
        for tid in sorted((batch.get("items") or {}).keys()):
            if tid not in seen and tid in groups and batch["items"][tid].get("status") == "waiting" and _ready_free(tid):
                candidates.append((2, tid, "backfill"))
                seen.add(tid)
    return candidates


def _apply_delivery_outcome(
    fresh_jobs: JsonRecord,
    *,
    tid: str,
    origin: str,
    result: Mapping[str, JsonValue],
    content_sig: str,
    now_str: str,
    attempted_fps: set[str] | None = None,
) -> None:
    status, reason, msg = str(result.get("status") or ""), str(result.get("reason") or ""), str(result.get("message") or "")
    prev_rec = fresh_jobs.get("trips", {}).get(tid)
    prev_handled = list(prev_rec["handledFingerprints"]) if isinstance(prev_rec, Mapping) and isinstance(prev_rec.get("handledFingerprints"), list) else []
    handled_fps = sorted(attempted_fps) if attempted_fps is not None else prev_handled
    base = {"origin": str(result.get("origin") or origin), "contentSig": content_sig, "nextRetryAt": None, "retryCount": 0, "updatedAt": now_str}
    if status in ("sent", "unchanged"):
        fresh_jobs["trips"][tid] = {**base, "step": "sent", "reason": reason or "ok", "message": _msg("sent"), "handledFingerprints": handled_fps}
    elif status == "skipped":
        step = "withdrawn" if reason == "withdrawn_by_user" else "skipped"
        fresh_jobs["trips"][tid] = {**base, "step": step, "reason": reason or "all_rows_skipped", "message": _msg(step), "handledFingerprints": handled_fps}
    elif status == "retry":
        fresh_jobs["trips"][tid] = {**base, "step": "retrying", "reason": reason or "retrying", "message": _msg("retrying", msg), "nextRetryAt": result.get("nextRetryAt"), "retryCount": int(result.get("retryCount") or 0), "handledFingerprints": prev_handled}
    elif status == "blocked":
        is_global = reason in _GLOBAL_HOLD_REASONS
        fresh_jobs["trips"][tid] = {**base, "step": "blocked", "reason": reason or "blocked", "message": _msg("blocked", msg), "contentSig": "" if is_global else content_sig, "handledFingerprints": prev_handled if is_global else handled_fps}

    batch = fresh_jobs.get("backfill")
    if isinstance(batch, dict) and batch.get("active") and tid in batch["items"]:
        item = batch["items"][tid]
        if status == "sent" or (status == "unchanged" and result.get("reconciled")):
            item.update(status="sent", reason=reason or "ok", message=_msg("sent"), updatedAt=now_str)
        elif status == "unchanged":
            item.update(status="skipped", reason=reason or "already_sent", message=_msg("already_sent"), updatedAt=now_str)
        elif status == "skipped":
            item.update(status="skipped", reason=reason or "all_rows_skipped", message=_msg("withdrawn" if reason == "withdrawn_by_user" else "skipped"), updatedAt=now_str)
        elif status == "retry":
            item.update(status="retry", reason=reason or "retrying", message=_msg("retrying", msg), updatedAt=now_str)
        elif status == "blocked":
            item.update(status="waiting" if reason in _GLOBAL_HOLD_REASONS else "skipped", reason=reason or "blocked", message=_msg("blocked", msg), updatedAt=now_str)
        counts = _backfill_counts(batch)
        batch["active"] = (counts["waiting"] + counts["retry"]) > 0
        batch["updatedAt"] = now_str
        if not batch["active"] and batch.get("finishedAt") is None:
            batch["finishedAt"] = now_str


def run_once(app: StudioApplication, *, port: DeskPort | None = None, now: datetime | None = None, force: bool = False) -> JsonRecord:
    """Execute one delivery tick, sending at most one trip."""
    state_dir = trip_text._state_dir(app)
    _, _, spath = _paths(state_dir)
    now_dt = _now_utc(app, now)
    now_str = now_dt.isoformat()

    if not force and _is_idle(app, state_dir, now_dt):
        return {"ran": False, "action": "idle", "moreWorkReady": False}

    def _pause(reason: str, message: str = "", *, policy: Mapping[str, JsonValue] | None = None, defaults_checked: bool = False) -> JsonRecord:
        if reason != "jobs_state_unreadable":
            _persist_pause(state_dir, reason, _msg(reason, message), policy=policy)
        _record_idle_cache(app, state_dir, now_dt=now_dt, next_due_at=None, has_immediate_work=False, defaults_checked=defaults_checked)
        return {"ran": True, "action": "paused", "reason": reason, "moreWorkReady": False}

    try:
        with _state_lock(state_dir):
            jobs_state, boundary = _load_jobs_state(state_dir), _load_boundary(state_dir)
    except _JobsStateCorruptedError:
        return _pause("jobs_state_unreadable")
    except _BoundaryCorruptedError:
        return _pause("boundary_unreadable")
    if boundary is None and jobs_state.get("boundaryExpected"):
        return _pause("boundary_missing")

    try:
        index = trip_text._load_index(app)
    except trip_text.TripTextError as exc:
        return _pause("index_unreadable", exc.message)
    try:
        look_progress = segment_actions._load_look_progress(app)
    except segment_actions.SegmentActionError:
        return _pause("look_progress_unreadable")

    defaults_res = trip_text_defaults.load_send_defaults(app, port=port)
    if not defaults_res.get("canSend") or not isinstance(defaults_res.get("defaults"), dict):
        hold_reason = str(defaults_res.get("reason") or "defaults_unavailable")
        hold_msg = str(defaults_res.get("message") or "暂时拿不到管理员默认设置，自动传已暂停。")
        return _pause(hold_reason, hold_msg, policy={"autoSend": None, "source": "unknown", "reason": hold_reason, "message": hold_msg, "checkedAt": now_str}, defaults_checked=True)

    current_auto_send = bool(defaults_res["defaults"]["autoSend"])
    current_identity = dict(defaults_res["identity"]) if isinstance(defaults_res.get("identity"), Mapping) else None
    policy_rec = {"autoSend": current_auto_send, "source": str(defaults_res.get("status") or "live"), "reason": str(defaults_res.get("reason") or "ok"), "message": str(defaults_res.get("message") or ""), "checkedAt": now_str}

    groups, assets_map, fp_by_id = trip_text._group_trips(index), _assets_by_id(index), trip_text_send._asset_fingerprints_by_id(index)
    readiness_by_tid, content_sig_by_tid, tstates_by_tid = {}, {}, {}
    for tid, group in sorted(groups.items()):
        readiness_by_tid[tid] = _evaluate_trip_readiness(group, assets_map, look_progress)
        content_sig_by_tid[tid] = _trip_content_sig(group, assets_map)
        try:
            tstates_by_tid[tid] = (trip_text._read_trip_state_with_meta(app, tid)[0], None)
        except trip_text.TripTextError as exc:
            tstates_by_tid[tid] = (None, exc.code)

    try:
        with _state_lock(state_dir):
            boundary, jobs_state = _sync_boundary_locked(state_dir, index, current_auto_send=current_auto_send, now_str=now_str)
            jobs_state["policy"], jobs_state["pause"] = policy_rec, {"paused": False, "reason": None, "message": ""}
            if isinstance(jobs_state.get("backfill"), dict) and jobs_state["backfill"].get("active"):
                _refresh_backfill_items(jobs_state["backfill"], groups=groups, readiness_by_tid=readiness_by_tid, tstates_by_tid=tstates_by_tid, current_identity=current_identity, now_str=now_str)
            trip_text_defaults._write_private_json(spath, jobs_state)
    except _BoundaryCorruptedError:
        return _pause("boundary_unreadable", defaults_checked=True)
    except _JobsStateCorruptedError:
        return _pause("jobs_state_unreadable", defaults_checked=True)

    candidates = _pick_candidates(state_dir, groups, boundary, jobs_state, fp_by_id, readiness_by_tid, content_sig_by_tid, tstates_by_tid, current_auto_send=current_auto_send, current_identity=current_identity, now_dt=now_dt)
    chosen, more_work_ready, delivery_result = (candidates[0] if candidates else None), len(candidates) > 1, None

    if chosen is not None:
        _, chosen_tid, chosen_origin = chosen
        try:
            delivery_result = trip_text_send.deliver_trip(app, chosen_tid, origin=chosen_origin, port=port)
        except trip_text.TripTextError as exc:
            delivery_result = {"status": "blocked", "reason": exc.code, "message": exc.message, "tripId": chosen_tid, "origin": chosen_origin, "sent": False}
        if delivery_result.get("status") == "busy":
            more_work_ready = False
        try:
            tstates_by_tid[chosen_tid] = (trip_text._read_trip_state_with_meta(app, chosen_tid)[0], None)
        except trip_text.TripTextError as exc:
            tstates_by_tid[chosen_tid] = (None, exc.code)
        with _state_lock(state_dir):
            fresh_jobs = _load_jobs_state(state_dir)
            fresh_jobs["policy"], fresh_jobs["pause"] = policy_rec, {"paused": False, "reason": None, "message": ""}
            _apply_delivery_outcome(
                fresh_jobs,
                tid=chosen_tid,
                origin=chosen_origin,
                result=delivery_result,
                content_sig=content_sig_by_tid.get(chosen_tid, ""),
                now_str=now_str,
                attempted_fps=_current_trip_fingerprints(groups[chosen_tid]) if chosen_tid in groups else None,
            )
            trip_text_defaults._write_private_json(spath, fresh_jobs)

    future_dues = [
        nxt for tstate, terr in tstates_by_tid.values()
        if tstate is not None and terr is None and tstate.get("withdrawnByUser") is not True
        and not (tstate.get("sending") is None and tstate.get("origin") == "auto" and not current_auto_send)
        for nxt in (_parse_iso_utc(tstate.get("nextRetryAt")),)
        if nxt is not None and nxt > now_dt
    ]
    if delivery_result is not None and delivery_result.get("status") == "retry":
        cand_due = _parse_iso_utc(delivery_result.get("nextRetryAt"))
        if cand_due is not None and cand_due > now_dt:
            future_dues.append(cand_due)

    _record_idle_cache(app, state_dir, now_dt=now_dt, next_due_at=min(future_dues) if future_dues else None, has_immediate_work=more_work_ready, defaults_checked=True)
    return {
        "ran": True, "action": "delivered" if chosen is not None else "checked",
        "tripId": chosen[1] if chosen is not None else None, "origin": chosen[2] if chosen is not None else None,
        "delivery": delivery_result, "moreWorkReady": more_work_ready,
    }


def backfill(app: StudioApplication, *, now: datetime | None = None) -> JsonRecord:
    """Fix currently eligible legacy trips into one batch (merging repeated clicks)."""
    state_dir = trip_text._state_dir(app)
    _, _, spath = _paths(state_dir)
    now_str = _now_utc(app, now).isoformat()
    index = trip_text._load_index(app)
    try:
        look_progress = segment_actions._load_look_progress(app)
    except segment_actions.SegmentActionError as exc:
        raise trip_text.TripTextError(503, "look_progress_unreadable", _msg("look_progress_unreadable")) from exc

    groups, assets_map, fp_by_id = trip_text._group_trips(index), _assets_by_id(index), trip_text_send._asset_fingerprints_by_id(index)
    with _state_lock(state_dir):
        try:
            jobs_state, boundary = _load_jobs_state(state_dir), _load_boundary(state_dir)
        except _JobsStateCorruptedError as exc:
            raise trip_text.TripTextError(503, "jobs_state_unreadable", _msg("jobs_state_unreadable")) from exc
        except _BoundaryCorruptedError as exc:
            raise trip_text.TripTextError(503, "boundary_unreadable", _msg("boundary_unreadable")) from exc
        if boundary is None and jobs_state.get("boundaryExpected"):
            raise trip_text.TripTextError(503, "boundary_missing", _msg("boundary_missing"))

        eligible: dict[str, dict[str, Any]] = {}
        for tid in sorted(groups):
            if not _is_legacy_trip(tid, groups[tid], boundary, fp_by_id) or active_footage_op(state_dir, tid) is not None:
                continue
            try:
                tstate, _ = trip_text._read_trip_state_with_meta(app, tid)
            except trip_text.TripTextError:
                continue
            if tstate.get("sent") is not None or tstate.get("withdrawnByUser") is True or tstate.get("sending") is not None:
                continue
            ready, step, reason = _evaluate_trip_readiness(groups[tid], assets_map, look_progress)
            if step != "unreadable":
                eligible[tid] = {"status": "waiting", "reason": "queued" if ready else reason, "message": _msg("backfill_queued" if ready else step), "updatedAt": now_str}

        existing = jobs_state.get("backfill")
        if isinstance(existing, dict) and existing.get("active"):
            batch = existing
            for tid, item in eligible.items():
                batch["items"].setdefault(tid, item)
            counts = _backfill_counts(batch)
            batch["active"], batch["updatedAt"] = (counts["waiting"] + counts["retry"]) > 0, now_str
        else:
            batch = {"batchId": uuid.uuid4().hex[:16], "active": bool(eligible), "createdAt": now_str, "updatedAt": now_str, "finishedAt": None if eligible else now_str, "items": eligible}
            jobs_state["backfill"] = batch
        trip_text_defaults._write_private_json(spath, jobs_state)

    with _WATCHERS_LOCK:
        _IDLE_CACHE.pop(state_dir, None)
        entry = _WATCHERS.get(state_dir)
        if entry is not None:
            entry[1].set()

    return {
        "batchId": batch["batchId"], "active": bool(batch["active"]), "tripIds": sorted(batch["items"].keys()),
        "counts": _backfill_counts(batch), "trips": {tid: dict(item) for tid, item in sorted(batch["items"].items())},
    }


def note_trip_withdrawn(app: StudioApplication, trip_id: str, *, now: datetime | None = None) -> None:
    """Best-effort sync of active backfill batch and idle cache after user withdraws a trip."""
    try:
        state_dir = trip_text._state_dir(app)
        _, _, spath = _paths(state_dir)
        now_str = _now_utc(app, now).isoformat()
        with _state_lock(state_dir):
            try:
                jobs_state = _load_jobs_state(state_dir)
            except _JobsStateCorruptedError:
                jobs_state = None
            if jobs_state is not None:
                batch = jobs_state.get("backfill")
                changed = False
                if isinstance(batch, dict) and trip_id in (batch.get("items") or {}):
                    item = batch["items"][trip_id]
                    if item.get("status") not in ("sent", "skipped"):
                        item.update(status="skipped", reason="withdrawn_by_user", message=_msg("withdrawn"), updatedAt=now_str)
                        counts = _backfill_counts(batch)
                        batch["active"] = (counts["waiting"] + counts["retry"]) > 0
                        batch["updatedAt"] = now_str
                        if not batch["active"] and batch.get("finishedAt") is None:
                            batch["finishedAt"] = now_str
                        changed = True
                if trip_id in (jobs_state.get("trips") or {}):
                    jobs_state["trips"][trip_id] = {
                        **jobs_state["trips"][trip_id],
                        "step": "withdrawn",
                        "reason": "withdrawn_by_user",
                        "message": _msg("withdrawn"),
                        "nextRetryAt": None,
                        "retryCount": 0,
                        "updatedAt": now_str,
                    }
                    changed = True
                if changed:
                    trip_text_defaults._write_private_json(spath, jobs_state)
        with _WATCHERS_LOCK:
            _IDLE_CACHE.pop(state_dir, None)
    except Exception:
        LOGGER.warning("trip_text_jobs note_trip_withdrawn failed trip=%s", trip_id)


def note_trip_delivery_result(
    app: StudioApplication,
    trip_id: str,
    result: Mapping[str, JsonValue],
    *,
    now: datetime | None = None,
) -> None:
    """Best-effort sync of jobs-state and idle cache after a direct manual deliver_trip call."""
    try:
        state_dir = trip_text._state_dir(app)
        _, _, spath = _paths(state_dir)
        now_str = _now_utc(app, now).isoformat()
        withdrawn_now = False
        try:
            tstate, _ = trip_text._read_trip_state_with_meta(app, trip_id)
            withdrawn_now = bool(tstate.get("withdrawnByUser") is True)
        except trip_text.TripTextError:
            pass
        attempted_fps: set[str] | None = None
        if not withdrawn_now:
            try:
                idx = trip_text._load_index(app)
                grp = trip_text._group_trips(idx).get(trip_id)
                if grp is not None:
                    attempted_fps = _current_trip_fingerprints(grp)
            except (trip_text.TripTextError, OSError):
                attempted_fps = None
        with _state_lock(state_dir):
            try:
                jobs_state = _load_jobs_state(state_dir)
            except _JobsStateCorruptedError:
                jobs_state = None
            if jobs_state is not None:
                if withdrawn_now:
                    jobs_state.setdefault("trips", {})[trip_id] = {
                        **(jobs_state.get("trips") or {}).get(trip_id, {}),
                        "step": "withdrawn",
                        "reason": "withdrawn_by_user",
                        "message": _msg("withdrawn"),
                        "nextRetryAt": None,
                        "retryCount": 0,
                        "updatedAt": now_str,
                    }
                else:
                    _apply_delivery_outcome(
                        jobs_state,
                        tid=trip_id,
                        origin=str(result.get("origin") or "manual"),
                        result=result,
                        content_sig="",
                        now_str=now_str,
                        attempted_fps=attempted_fps,
                    )
                trip_text_defaults._write_private_json(spath, jobs_state)
        with _WATCHERS_LOCK:
            _IDLE_CACHE.pop(state_dir, None)
    except Exception:
        LOGGER.warning("trip_text_jobs note_trip_delivery_result failed trip=%s", trip_id)


def _resolve_trip_status(
    state_dir: Path, tid: str, scope: str, tstate: Mapping[str, JsonValue], readiness: tuple[bool, str, str | None] | None,
    jrec: Mapping[str, JsonValue] | None, b_item: Mapping[str, JsonValue] | None, *, in_backfill: bool, paused: bool,
    pause_reason: str | None, pause_message: str, auto_send: bool | None, has_unhandled_new: bool = False,
) -> JsonRecord:
    origin = tstate.get("origin") or (jrec.get("origin") if isinstance(jrec, Mapping) else None)
    next_retry, retry_count = tstate.get("nextRetryAt"), int(tstate.get("retryCount") or 0)
    pending_new_batch = (
        tstate.get("sent") is not None
        and scope == "new"
        and has_unhandled_new
        and auto_send is not False
    )
    if tstate.get("withdrawnByUser") is True:
        step, reason, msg = "withdrawn", "withdrawn_by_user", _msg("withdrawn")
    elif tstate.get("sending") is not None or active_footage_op(state_dir, tid) is not None:
        step, reason, msg = "sending", tstate.get("lastError") or "sending", _msg("sending")
    elif next_retry is not None:
        step = "retrying"
        reason = str(tstate.get("lastError") or (jrec.get("reason") if isinstance(jrec, Mapping) else "") or "retrying")
        msg = _msg("retrying", str(jrec.get("message") or "") if isinstance(jrec, Mapping) else "")
    elif tstate.get("sent") is not None and not pending_new_batch:
        step, reason, msg = "sent", "ok", _msg("sent")
    elif isinstance(jrec, Mapping) and jrec.get("step") in ("blocked", "skipped") and not pending_new_batch:
        step, reason = str(jrec["step"]), str(jrec.get("reason") or tstate.get("lastError") or jrec["step"])
        msg = _msg(step, str(jrec.get("message") or ""))
    elif readiness is None:
        step, reason, msg = "unreadable", "look_progress_unreadable", _msg("look_progress_unreadable")
    elif not readiness[0]:
        step = "backfill_waiting" if in_backfill and readiness[1] != "speech_failed" else readiness[1]
        reason, msg = readiness[2], _msg(readiness[1])
    elif in_backfill and isinstance(b_item, Mapping) and b_item.get("status") == "waiting":
        step, reason, msg = "backfill_queued", "queued", _msg("backfill_queued")
    elif scope == "legacy":
        step, reason, msg = "legacy_idle", "legacy_trip", _msg("legacy_idle")
    elif paused:
        step, reason, msg = "blocked", pause_reason, pause_message
    elif auto_send is False:
        step, reason, msg = "skipped", "auto_send_disabled", _msg("auto_send_disabled")
    else:
        step, reason, msg = "ready", None, _msg("ready")
    return {"tripId": tid, "scope": scope, "step": step, "reason": reason, "message": msg, "origin": origin, "nextRetryAt": next_retry, "retryCount": retry_count, "inBackfill": in_backfill}


def jobs_status(app: StudioApplication, *, now: datetime | None = None, index: Mapping[str, JsonValue] | None = None) -> JsonRecord:
    """Read-only status snapshot: autoSend state plus each trip's step and reason."""
    state_dir = trip_text._state_dir(app)
    _ = _now_utc(app, now)
    with _WATCHERS_LOCK:
        entry = _WATCHERS.get(state_dir)
        watcher_running = entry is not None and entry[2].is_alive()

    paused, pause_reason, pause_message = False, None, ""
    jobs_state: dict[str, Any] | None = None
    boundary: dict[str, Any] | None = None
    try:
        jobs_state, boundary = _load_jobs_state(state_dir), _load_boundary(state_dir)
    except _JobsStateCorruptedError:
        paused, pause_reason, pause_message = True, "jobs_state_unreadable", _msg("jobs_state_unreadable")
    except _BoundaryCorruptedError:
        paused, pause_reason, pause_message = True, "boundary_unreadable", _msg("boundary_unreadable")
    if not paused and boundary is None and jobs_state is not None and jobs_state.get("boundaryExpected"):
        paused, pause_reason, pause_message = True, "boundary_missing", _msg("boundary_missing")

    auto_send, auto_src = None, "unknown"
    if jobs_state is not None and isinstance(jobs_state.get("policy"), Mapping) and type(jobs_state["policy"].get("autoSend")) is bool:
        auto_send, auto_src = jobs_state["policy"]["autoSend"], str(jobs_state["policy"].get("source") or "cached")
    if auto_send is None:
        try:
            active = trip_text_defaults._read_active_unlocked(state_dir)
            prof = trip_text_defaults._read_profile_unlocked(state_dir, active[0]) if active is not None else None
            if prof is not None and type(prof["defaults"].get("autoSend")) is bool:
                auto_send, auto_src = prof["defaults"]["autoSend"], "cached"
        except (trip_text_defaults._CacheCorruptedError, OSError, ValueError, KeyError, TypeError) as exc:
            LOGGER.warning("trip_text_jobs jobs_status defaults cache unreadable error=%s", type(exc).__name__)
            auto_src = "unreadable"
    if auto_send is None and auto_src != "unreadable" and boundary is not None and type(boundary.get("lastAutoSend")) is bool:
        auto_send, auto_src = boundary["lastAutoSend"], "cached"
    if not paused and jobs_state is not None and jobs_state["pause"]["paused"]:
        paused, pause_reason, pause_message = True, jobs_state["pause"]["reason"], jobs_state["pause"]["message"]

    loaded_index: Mapping[str, Any] | None = index
    look_progress = None
    if loaded_index is None:
        try:
            loaded_index = trip_text._load_index(app)
        except trip_text.TripTextError as exc:
            if not paused:
                paused, pause_reason, pause_message = True, "index_unreadable", _msg("index_unreadable", exc.message)
    if loaded_index is not None:
        try:
            look_progress = segment_actions._load_look_progress(app)
        except segment_actions.SegmentActionError:
            if not paused:
                paused, pause_reason, pause_message = True, "look_progress_unreadable", _msg("look_progress_unreadable")

    batch = jobs_state.get("backfill") if isinstance(jobs_state, Mapping) else None
    batch_items = batch.get("items") if isinstance(batch, Mapping) and isinstance(batch.get("items"), Mapping) else {}
    batch_active = bool(isinstance(batch, Mapping) and batch.get("active"))
    trips_out: dict[str, dict[str, Any]] = {}
    eligible_count = 0

    if loaded_index is not None:
        groups, assets_map, fp_by_id = trip_text._group_trips(dict(loaded_index)), _assets_by_id(loaded_index), trip_text_send._asset_fingerprints_by_id(loaded_index)
        job_records = jobs_state.get("trips") if isinstance(jobs_state, Mapping) else {}
        for tid in sorted(groups):
            group = groups[tid]
            if boundary is None and paused and pause_reason in ("boundary_unreadable", "boundary_missing"):
                scope = "unknown"
            else:
                scope = "legacy" if (boundary is None or not boundary.get("initialized") or _is_legacy_trip(tid, group, boundary, fp_by_id)) else "new"
            in_bf = batch_active and tid in batch_items
            try:
                tstate, _ = trip_text._read_trip_state_with_meta(app, tid)
            except trip_text.TripTextError as exc:
                trips_out[tid] = {"tripId": tid, "scope": scope, "step": "unreadable", "reason": exc.code, "message": exc.message, "origin": None, "nextRetryAt": None, "retryCount": 0, "inBackfill": in_bf}
                continue
            readiness = _evaluate_trip_readiness(group, assets_map, look_progress) if look_progress is not None else None
            if scope == "legacy" and tstate.get("sent") is None and tstate.get("withdrawnByUser") is not True and tstate.get("sending") is None and active_footage_op(state_dir, tid) is None and readiness is not None and readiness[1] != "unreadable":
                eligible_count += 1
            jrec = job_records.get(tid) if isinstance(job_records, Mapping) else None
            trips_out[tid] = _resolve_trip_status(
                state_dir, tid, scope, tstate, readiness,
                jrec,
                batch_items.get(tid) if isinstance(batch_items, Mapping) else None,
                in_backfill=in_bf, paused=paused, pause_reason=pause_reason, pause_message=pause_message, auto_send=auto_send,
                has_unhandled_new=bool(_unhandled_new_fingerprints(group, tstate, jrec)),
            )

    return {
        "autoSend": auto_send, "autoSendSource": auto_src, "paused": paused, "pauseReason": pause_reason,
        "pauseMessage": pause_message, "watcherRunning": watcher_running,
        "backfill": {"active": batch_active, "batchId": batch.get("batchId") if isinstance(batch, Mapping) else None, "tripIds": sorted(batch_items.keys()), "counts": _backfill_counts(batch), "eligibleCount": eligible_count},
        "trips": trips_out,
    }


def _wait_sliced(app: StudioApplication, state_dir: Path, stop_event: threading.Event, wake_event: threading.Event, spath: Path, last_sig: tuple[int, int] | None, *, short_delay: float | None = None) -> None:
    started = time.monotonic()
    while not stop_event.is_set() and state_dir.exists():
        if wake_event.is_set():
            wake_event.clear()
            return
        raw = getattr(app, "trip_text_jobs_poll_interval", None)
        target = short_delay if short_delay is not None else (float(raw) if isinstance(raw, (int, float)) and raw > 0 else DEFAULT_POLL_INTERVAL_SECONDS)
        remaining = (started + target) - time.monotonic()
        if remaining <= 0 or stop_event.wait(min(_POLL_SLEEP_SLICE_SECONDS, max(0.01, remaining))):
            return
        if wake_event.is_set():
            wake_event.clear()
            return
        if archive_replica._stat_sig(spath) != last_sig:
            return


def _watcher_loop(app: StudioApplication, lock_fd: int, state_dir: Path, stop_event: threading.Event, wake_event: threading.Event) -> None:
    _, _, spath = _paths(state_dir)
    try:
        _wait_sliced(app, state_dir, stop_event, wake_event, spath, archive_replica._stat_sig(spath))
        while not stop_event.is_set() and state_dir.exists():
            more = False
            try:
                more = bool(run_once(app).get("moreWorkReady"))
            except Exception:
                LOGGER.exception("trip_text_jobs watcher tick failed")
            _wait_sliced(app, state_dir, stop_event, wake_event, spath, archive_replica._stat_sig(spath), short_delay=_MORE_WORK_YIELD_SECONDS if more else None)
    finally:
        try:
            archive_replica._release_flock(lock_fd)
        finally:
            current = threading.current_thread()
            with _WATCHERS_LOCK:
                entry = _WATCHERS.get(state_dir)
                if entry is not None and entry[0] is stop_event and entry[2] is current:
                    _WATCHERS.pop(state_dir, None)


def footage_boot(app: StudioApplication) -> None:
    """Start at most one background trip-text delivery watcher per state_dir."""
    try:
        state_dir = trip_text._state_dir(app)
        base, _, _ = _paths(state_dir)
        base.mkdir(parents=True, exist_ok=True)
        with _WATCHERS_LOCK:
            existing = _WATCHERS.get(state_dir)
            if existing is not None and existing[2].is_alive():
                return
        lock_path = base / _WATCHER_LOCK_NAME
        if lock_path.is_symlink():
            raise OSError("watcher lock path must not be a symlink")
        lock_fd = archive_replica._try_acquire_flock(lock_path)
        if lock_fd is None:
            return
        stop_event, wake_event = threading.Event(), threading.Event()
        try:
            thread = threading.Thread(target=_watcher_loop, args=(app, lock_fd, state_dir, stop_event, wake_event), name=f"trip-text-jobs-{state_dir.name}", daemon=True)
            with _WATCHERS_LOCK:
                _WATCHERS[state_dir] = (stop_event, wake_event, thread)
            thread.start()
        except Exception:
            with _WATCHERS_LOCK:
                entry = _WATCHERS.get(state_dir)
                if entry is not None and entry[0] is stop_event:
                    _WATCHERS.pop(state_dir, None)
            archive_replica._release_flock(lock_fd)
            raise
    except Exception:
        LOGGER.exception("trip_text_jobs footage_boot failed")


def stop_watcher(app: StudioApplication) -> None:
    """Signal the background trip-text watcher for app's state_dir to stop and wait up to 2s."""
    state_dir = trip_text._state_dir(app)
    with _WATCHERS_LOCK:
        entry = _WATCHERS.get(state_dir)
    if entry is None:
        return
    stop_event, wake_event, thread = entry
    stop_event.set()
    wake_event.set()
    if thread is not threading.current_thread():
        thread.join(timeout=STOP_WATCHER_TIMEOUT_SECONDS)
    if not thread.is_alive():
        with _WATCHERS_LOCK:
            cur = _WATCHERS.get(state_dir)
            if cur is not None and cur[0] is stop_event and cur[2] is thread:
                _WATCHERS.pop(state_dir, None)


__all__ = [
    "DEFAULTS_POLL_INTERVAL_SECONDS",
    "DEFAULT_POLL_INTERVAL_SECONDS",
    "STATUS_MESSAGES",
    "STOP_WATCHER_TIMEOUT_SECONDS",
    "backfill",
    "footage_boot",
    "jobs_status",
    "note_trip_delivery_result",
    "note_trip_withdrawn",
    "run_once",
    "stop_watcher",
]

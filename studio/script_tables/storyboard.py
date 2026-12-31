"""Storyboard table read/write, segment linking, due detection, and upstream overlay."""
from __future__ import annotations
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue
    from studio.server import StudioApplication


from contextlib import contextmanager
import copy
import hashlib
import json
import logging
import math
from pathlib import Path
import re
import secrets
import stat
import threading
from typing import Any, Mapping, Sequence

from scripts.atomic_write import write_json_atomic
from scripts.constants import TRIP_TEXT_OPEN_FINGERPRINT_PATTERN
from scripts.intake import trip_text
from scripts.intake.asset_library_index import (
    INDEX_NAME as ASSET_LIBRARY_INDEX_NAME,
    AssetIndexError,
    get_asset,
    load_index,
)
from scripts.intake.trip_text_open import (
    _duration_ms_of,
    _match_version_by_fingerprint,
    _media_lookup_roots,
    _resolve_version_media,
)
from studio._project_paths import ProjectStoreError
from studio.constants import ASSET_LIBRARY_DIRNAME, PROJECT_STORE_SAFE_ID
from studio.project_store import _lock_file, _thread_lock, _unlock_file
from studio.direct.handoff_contract import (
    handoff_projection,
    has_delivered_record,
    read_delivered_handoff,
)
from studio.script_sheet import desk_port as dp
from studio.script_sheet import service
from studio.script_sheet.constants import (
    BOARD_DOC,
    DESK_OWN_FOOTAGE_CONFIG_UNREADABLE_MESSAGE,
    DESK_OWN_FOOTAGE_INVALID_MESSAGE,
    DESK_OWN_FOOTAGE_KEYS,
    DESK_OWN_FOOTAGE_MISSING_MESSAGE,
    DESK_OWN_FOOTAGE_OFFLINE_MESSAGE,
    DESK_OWN_FOOTAGE_OUT_OF_RANGE_MESSAGE,
    DESK_OWN_FOOTAGE_SUPERSEDED_MESSAGE,
    DESK_OWN_FOOTAGE_UNREGISTERED_MESSAGE,
    DESK_OWN_FOOTAGE_WITHDRAWN_MESSAGE,
    SCRIPT_DOC,
)
from studio.script_sheet.segments import estimate_seconds, runs, split_blocks
from studio.script_sheet.service import ScriptSheetError

OVERLAY_DIRNAME = "script-boards"
OVERLAY_SCHEMA_V1 = "script_board_overlay_v1"
OVERLAY_SCHEMA = "script_board_overlay_v2"

FIELD_PREFIXES: tuple[tuple[str, str], ...] = (
    ("seconds", "时长："),
    ("visual", "画面："),
    ("narration", "旁白："),
    ("screenText", "屏幕字："),
    ("sound", "声音："),
)
FIELD_TO_PREFIX = dict(FIELD_PREFIXES)
TEXT_FIELDS = ("title", "visual", "narration", "screenText", "sound", "seconds")
BODY_TEXT_FIELDS = ("seconds", "visual", "narration", "screenText", "sound")
WRITABLE_FIELDS = (*TEXT_FIELDS, "asset", "reshoot")

ASSET_LOST_MESSAGE = "这段素材找不到了"
UNMATCHED_MESSAGE = "还没对上"
SKIPPED_UNKNOWN_REASON_MESSAGE = "策划台没收这一段"

REFRESH_HANDOFF_FOR_DESK_MESSAGE = "请刷新交接后再选电脑这段"
WEB_CHANGED_AGAIN_MESSAGE = "网页又改了这段，请重新核对两边选法"
REHANDOFF_DIVERGED_MESSAGE = "网页已换了另一段，请点重试核对两边选法"
MISSING_PUBLIC_SOURCE_ID_MESSAGE = "还没拿到这段素材的编号"

_PLAN_ITEM_REF_MAX_LEN = 160
_FOOTAGE_BINDING_ID_RE = re.compile(r"^[A-Za-z0-9_-]{16,128}$")
_PUBLIC_SOURCE_ID_RE = re.compile(r"^ftg_[0-9a-f]{32}_[0-9a-f]{32}$")

_FOOTAGE_INVALID_REASON_MESSAGES: dict[str, str] = {
    "withdrawn": DESK_OWN_FOOTAGE_WITHDRAWN_MESSAGE,
    "superseded": DESK_OWN_FOOTAGE_SUPERSEDED_MESSAGE,
    "out_of_range": DESK_OWN_FOOTAGE_OUT_OF_RANGE_MESSAGE,
}
_UNMATCHED_REASON_MESSAGES: dict[str, str] = {
    "shot_missing": "原镜头在最新交接里找不到了",
    "empty_plan_item_ref": "原镜头缺少稳定行号，无法自动挂回",
    "duplicate_plan_item_ref": "交接里出现重复行号，无法自动挂回",
    "key_collision": "多条旧记录对到同一镜，请人工核对",
    "cannot_verify_match": "换过交接且无法唯一确认同一镜，请人工核对",
    "old_handoff_unavailable": "找不到旧交接记录，无法自动挂回",
}
_SKIPPED_REASON_MESSAGES: dict[str, str] = {
    "shot_deleted": "策划台的分镜里已经删掉了这一镜",
    "missing_shot": "策划台的分镜里已经删掉了这一镜",
    "row_deleted": "策划台的分镜里已经删掉了这一镜",
    "auto": "自动匹配的结果不会写回策划台",
    "auto_source": "自动匹配的结果不会写回策划台",
    "auto_skipped": "自动匹配的结果不会写回策划台",
    "out_of_range": DESK_OWN_FOOTAGE_OUT_OF_RANGE_MESSAGE,
    "span_out_of_range": DESK_OWN_FOOTAGE_OUT_OF_RANGE_MESSAGE,
    "span_unavailable": "这一段在策划台没有可用画面",
    "source_unavailable": "这段素材在策划台不可用",
    "clip_unavailable": "这段素材在策划台不可用",
    "withdrawn": DESK_OWN_FOOTAGE_WITHDRAWN_MESSAGE,
    "person_locked": "这一镜已在策划台手动定过",
    "not_uploaded": "这段素材还没上传到策划台",
    "unchanged": "这一镜在策划台已经是同一段",
}
_SHOT_ACTIONS = frozenset({
    "choose_web",
    "choose_desk",
    "retry",
    "reassign_unmatched",
    "dismiss_unmatched",
})
_ASSET_OVERRIDE_KEYS = (
    "asset",
    "assetOrigin",
    "baseBindingId",
    "baseBindingKnown",
    "baseHandoffJobId",
    "supersededBindingIds",
    "pendingWriteback",
    "requestKey",
    "publicSourceId",
    "conflict",
    "syncError",
    "skippedReason",
    "needsConfirmation",
    "clearedLocally",
)
_CONFIRMED_WRITEBACK_KEYS = (
    "confirmedBindingId",
    "confirmedHandoffJobId",
    "confirmedAsset",
    "confirmedSupersededBindingIds",
)

_SEND_LOCKS_GUARD = threading.Lock()
_SEND_LOCKS: dict[tuple[str, str, str], threading.Lock] = {}

logger = logging.getLogger(__name__)


@contextmanager
def _shot_send_locks(state_dir: Path, project_id: str, refs: Sequence[str]):
    """Serialize in-flight writebacks per (state_dir, project_id, planItemRef) in sorted order."""
    base = str(Path(state_dir).resolve())
    ordered_refs = sorted(set(refs))
    acquired: list[threading.Lock] = []
    try:
        for ref in ordered_refs:
            key = (base, project_id, ref)
            with _SEND_LOCKS_GUARD:
                lock = _SEND_LOCKS.get(key)
                if lock is None:
                    lock = threading.Lock()
                    _SEND_LOCKS[key] = lock
            lock.acquire()
            acquired.append(lock)
        yield
    finally:
        for lock in reversed(acquired):
            lock.release()


def _text_digest(text: str) -> str:
    return "sha256:" + hashlib.sha256(str(text or "").strip().encode("utf-8")).hexdigest()


def _parse_seconds(raw: str) -> float | None:
    cleaned = str(raw or "").strip()
    if cleaned.endswith("秒"):
        cleaned = cleaned[:-1].strip()
    elif cleaned.lower().endswith("s"):
        cleaned = cleaned[:-1].strip()
    if not cleaned:
        return None
    try:
        value = float(cleaned)
    except ValueError:
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return round(value, 1)


def _format_seconds(value: float) -> str:
    return f"{round(float(value), 1):.1f}"


def _sum_seconds(shots: list[JsonRecord]) -> float:
    total_ms = sum(round(float(shot.get("seconds") or 0.0) * 1000) for shot in shots)
    return round(total_ms / 1000.0, 1)


def _parse_body(body: str) -> JsonRecord:
    raw_lines = str(body or "").splitlines(keepends=True)
    fields: dict[str, Any] = {
        "seconds": 0.0,
        "visual": "",
        "narration": "",
        "screenText": "",
        "sound": "",
    }
    field_line_idx: dict[str, int] = {}
    unread: list[str] = []
    for idx, raw_line in enumerate(raw_lines):
        content = raw_line.rstrip("\r\n")
        if not content.strip():
            continue
        matched = False
        for field, prefix in FIELD_PREFIXES:
            if content.startswith(prefix):
                matched = True
                if field in field_line_idx:
                    unread.append(content)
                    break
                value = content[len(prefix):]
                if field == "seconds":
                    parsed = _parse_seconds(value)
                    if parsed is None:
                        unread.append(content)
                    else:
                        fields["seconds"] = parsed
                        field_line_idx[field] = idx
                else:
                    fields[field] = value.strip()
                    field_line_idx[field] = idx
                break
        if not matched:
            unread.append(content)
    return {
        "fields": fields,
        "raw_lines": raw_lines,
        "field_line_idx": field_line_idx,
        "unread": unread,
    }


def _replace_body_fields(body: str, updates: JsonRecord) -> str:
    parsed = _parse_body(body)
    raw_lines: list[str] = list(parsed["raw_lines"])
    field_line_idx: dict[str, int] = dict(parsed["field_line_idx"])
    fields: dict[str, Any] = dict(parsed["fields"])
    eol = "\r\n" if any(line.endswith("\r\n") for line in raw_lines) else "\n"

    for field, value in updates.items():
        if field not in BODY_TEXT_FIELDS:
            continue
        if field == "seconds":
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                raise ScriptSheetError(422, "invalid_parameters", "时长必须是非负数字。")
            norm_sec = round(float(value), 1)
            if field in field_line_idx and norm_sec == round(float(fields["seconds"]), 1):
                continue
            new_content = f"时长：{_format_seconds(norm_sec)}"
        else:
            if not isinstance(value, str):
                raise ScriptSheetError(422, "invalid_parameters", "分镜文字必须是字符串。")
            if "\n" in value or "\r" in value:
                raise ScriptSheetError(422, "invalid_parameters", "分镜每一项只能写一行。")
            norm_text = value.strip()
            if field in field_line_idx and norm_text == fields[field]:
                continue
            new_content = f"{FIELD_TO_PREFIX[field]}{norm_text}"

        if field in field_line_idx:
            idx = field_line_idx[field]
            old_line = raw_lines[idx]
            line_eol = old_line[len(old_line.rstrip("\r\n")):]
            raw_lines[idx] = f"{new_content}{line_eol}"
        else:
            if raw_lines and not raw_lines[-1].endswith(("\n", "\r")):
                raw_lines[-1] = raw_lines[-1] + eol
            raw_lines.append(new_content)
            field_line_idx[field] = len(raw_lines) - 1
    return "".join(raw_lines)


def _normalize_asset(raw: JsonValue) -> JsonRecord | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ScriptSheetError(422, "invalid_parameters", "素材信息格式无效。")
    asset_id = str(raw.get("assetId") or "").strip()
    if not asset_id:
        raise ScriptSheetError(422, "invalid_parameters", "素材编号不能为空。")
    version = raw.get("version", 1)
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise ScriptSheetError(422, "invalid_parameters", "素材版本号无效。")
    start_ms = raw.get("startMs")
    end_ms = raw.get("endMs")
    for val in (start_ms, end_ms):
        if val is not None and (isinstance(val, bool) or not isinstance(val, int) or val < 0):
            raise ScriptSheetError(422, "invalid_parameters", "素材起止时间无效。")
    if start_ms is not None and end_ms is not None and end_ms < start_ms:
        raise ScriptSheetError(422, "invalid_parameters", "素材结束时间不能早于开始时间。")
    label_raw = raw.get("label") if raw.get("label") is not None else raw.get("name")
    return {
        "assetId": asset_id,
        "version": version,
        "label": str(label_raw or "").strip(),
        "startMs": start_ms,
        "endMs": end_ms,
    }


def _load_project(app: StudioApplication, project_id: str) -> JsonRecord:
    try:
        return app.store.get_project(project_id)
    except ProjectStoreError as exc:
        raise service._from_store_error(exc) from exc


def _asset_index_path(app: StudioApplication) -> Path | None:
    path = getattr(app, "asset_index_path", None)
    if path is not None:
        return Path(path)
    store = getattr(app, "store", None)
    state_dir = getattr(store, "state_dir", None)
    if state_dir is not None:
        return Path(state_dir) / ASSET_LIBRARY_DIRNAME / ASSET_LIBRARY_INDEX_NAME
    return None


def _load_asset_index(app: StudioApplication) -> JsonRecord | None:
    """Return authoritative asset index, None when uninitialized, or raise 503 if unreadable."""
    path = _asset_index_path(app)
    loader = getattr(app, "load_asset_index", None)
    if callable(loader):
        try:
            index = loader()
        except (ProjectStoreError, AssetIndexError, OSError, ValueError, TypeError) as exc:
            raise ScriptSheetError(503, "asset_library_unavailable", "素材索引读不出来，请稍后再试。") from exc
        if not isinstance(index, dict):
            raise ScriptSheetError(503, "asset_library_unavailable", "素材索引读不出来，请稍后再试。")
        if (path is not None and path.is_file()) or int(index.get("revision") or 0) > 0 or index.get("assets"):
            return index
        return None
    if path is None or (not path.exists() and not path.is_symlink()):
        return None
    try:
        return load_index(path)
    except (AssetIndexError, OSError, ValueError, TypeError) as exc:
        raise ScriptSheetError(503, "asset_library_unavailable", "素材索引读不出来，请稍后再试。") from exc


def _resolve_asset(
    asset_raw: JsonValue,
    index: JsonRecord | None,
    *,
    app: StudioApplication | None = None,
    media_roots: tuple[dict[str, Path], list[Path], list[Path]] | None = None,
) -> tuple[JsonRecord | None, bool, str | None, str | None]:
    """Return (public_asset, is_lost, note, reason_code)."""
    if asset_raw is None:
        return None, False, None, None
    try:
        asset = _normalize_asset(asset_raw)
    except ScriptSheetError:
        return None, False, None, None
    if asset is None:
        return None, False, None, None
    if app is not None and media_roots is not None:
        if index is None:
            msg = DESK_OWN_FOOTAGE_MISSING_MESSAGE
            return {**asset, "missing": True, "message": msg}, True, msg, "missing"
        matched = _find_exact_asset_version(index, asset["assetId"], asset["version"])
        if matched is None:
            return {**asset, "missing": True, "message": ASSET_LOST_MESSAGE}, True, ASSET_LOST_MESSAGE, "missing"
        found, ver_obj, _fp = matched
        if not asset["label"]:
            asset["label"] = str(found.get("title") or "").strip()
        roots_by_name, project_roots, fallback_roots = media_roots
        media_state, _found_path = _resolve_version_media(
            app,
            found,
            ver_obj,
            roots_by_name=roots_by_name,
            project_roots=project_roots,
            fallback_roots=fallback_roots,
        )
        if media_state == "archive_config_unreadable":
            msg = DESK_OWN_FOOTAGE_CONFIG_UNREADABLE_MESSAGE
            return {**asset, "missing": True, "message": msg}, True, msg, "archive_config_unreadable"
        if media_state == "offline":
            msg = DESK_OWN_FOOTAGE_OFFLINE_MESSAGE
            return {**asset, "missing": True, "message": msg}, True, msg, "offline"
        if media_state == "location_unregistered":
            msg = DESK_OWN_FOOTAGE_UNREGISTERED_MESSAGE
            return {**asset, "missing": True, "message": msg}, True, msg, "location_unregistered"
        if media_state != "ready":
            msg = DESK_OWN_FOOTAGE_MISSING_MESSAGE
            return {**asset, "missing": True, "message": msg}, True, msg, "missing"
        return asset, False, None, None
    if index is not None:
        try:
            found = get_asset(index, asset["assetId"])
        except (AssetIndexError, ValueError, TypeError) as exc:
            raise ScriptSheetError(503, "asset_library_unavailable", "素材索引读不出来，请稍后再试。") from exc
        if found is None:
            return {**asset, "missing": True, "message": ASSET_LOST_MESSAGE}, True, ASSET_LOST_MESSAGE, "missing"
        versions = found.get("versions")
        if isinstance(versions, list) and versions:
            has_ver = any(
                isinstance(ver, Mapping)
                and (
                    (ver.get("version") if type(ver.get("version")) is int and ver.get("version") >= 1 else idx)
                    == asset["version"]
                )
                for idx, ver in enumerate(versions, start=1)
            )
            if not has_ver:
                return {**asset, "missing": True, "message": ASSET_LOST_MESSAGE}, True, ASSET_LOST_MESSAGE, "missing"
        else:
            top_v = found.get("version")
            actual = top_v if type(top_v) is int and top_v >= 1 else 1
            if actual != asset["version"]:
                return {**asset, "missing": True, "message": ASSET_LOST_MESSAGE}, True, ASSET_LOST_MESSAGE, "missing"
        if not asset["label"]:
            asset["label"] = str(found.get("title") or "").strip()
    return asset, False, None, None


def _extract_out_of_range_trim(
    raw: JsonValue,
    index: JsonRecord | None,
) -> JsonRecord | None:
    if index is None or not isinstance(raw, Mapping):
        return None
    fp = raw.get("fingerprint")
    if not isinstance(fp, str) or not TRIP_TEXT_OPEN_FINGERPRINT_PATTERN.fullmatch(fp):
        return None
    matched = _match_version_by_fingerprint(index, fp)
    if matched is None:
        return None
    asset_entry, ver_num, ver_obj, _ = matched
    aid = str(asset_entry.get("assetId") or asset_entry.get("asset_id") or "").strip()
    if not aid:
        return None
    dur_ms = _duration_ms_of(asset_entry, ver_obj)
    if dur_ms is None or dur_ms <= 0:
        return None
    raw_title = raw.get("title")
    label = (
        raw_title.strip()
        if isinstance(raw_title, str) and raw_title.strip()
        else str(asset_entry.get("title") or "").strip()
    )
    return {
        "assetId": aid,
        "version": ver_num,
        "label": label,
        "durationMs": dur_ms,
    }


def _resolve_desk_own_footage(
    raw: JsonValue,
    index: JsonRecord | None,
    *,
    shot_id: str,
    app: StudioApplication | None = None,
    media_roots: tuple[dict[str, Path], list[Path], list[Path]] | None = None,
    invalid_reason: JsonValue = None,
) -> tuple[JsonRecord | None, str | None, str | None, JsonRecord | None]:
    """Validate and resolve a handoff shot's ownFootage against the local asset index without writes.

    Returns (public_asset, note, reason_code, footage_trim).
    """
    if invalid_reason is not None:
        if isinstance(invalid_reason, str) and invalid_reason in _FOOTAGE_INVALID_REASON_MESSAGES:
            trim_ref = _extract_out_of_range_trim(raw, index) if invalid_reason == "out_of_range" else None
            return None, _FOOTAGE_INVALID_REASON_MESSAGES[invalid_reason], invalid_reason, trim_ref
        logger.warning("storyboard.desk_own_footage_invalid shot_id=%s reason=invalid_reason_value", shot_id)
        return None, DESK_OWN_FOOTAGE_INVALID_MESSAGE, "invalid", None

    if raw is ...:
        return None, None, None, None

    if not isinstance(raw, dict):
        logger.warning("storyboard.desk_own_footage_invalid shot_id=%s reason=not_object", shot_id)
        return None, DESK_OWN_FOOTAGE_INVALID_MESSAGE, "invalid", None
    if raw.keys() != DESK_OWN_FOOTAGE_KEYS:
        logger.warning("storyboard.desk_own_footage_invalid shot_id=%s reason=keys_mismatch", shot_id)
        return None, DESK_OWN_FOOTAGE_INVALID_MESSAGE, "invalid", None

    fingerprint = raw["fingerprint"]
    if not isinstance(fingerprint, str) or not TRIP_TEXT_OPEN_FINGERPRINT_PATTERN.fullmatch(fingerprint):
        logger.warning("storyboard.desk_own_footage_invalid shot_id=%s reason=invalid_fingerprint", shot_id)
        return None, DESK_OWN_FOOTAGE_INVALID_MESSAGE, "invalid", None

    start_ms = raw["startMs"]
    end_ms = raw["endMs"]
    if type(start_ms) is not int or type(end_ms) is not int or start_ms < 0 or end_ms <= start_ms:
        logger.warning("storyboard.desk_own_footage_invalid shot_id=%s reason=invalid_span", shot_id)
        return None, DESK_OWN_FOOTAGE_INVALID_MESSAGE, "invalid", None

    title = raw["title"]
    if not isinstance(title, str) or not title.strip():
        logger.warning("storyboard.desk_own_footage_invalid shot_id=%s reason=invalid_title", shot_id)
        return None, DESK_OWN_FOOTAGE_INVALID_MESSAGE, "invalid", None

    if index is None:
        return None, DESK_OWN_FOOTAGE_MISSING_MESSAGE, "missing", None

    matched = _match_version_by_fingerprint(index, fingerprint)
    if matched is None:
        return None, DESK_OWN_FOOTAGE_MISSING_MESSAGE, "missing", None

    asset_entry, ver_num, ver_obj, _ = matched
    aid = str(asset_entry.get("assetId") or asset_entry.get("asset_id") or "").strip()
    if not aid:
        raise ScriptSheetError(503, "asset_library_unavailable", "素材索引读不出来，请稍后再试。")

    dur_ms = _duration_ms_of(asset_entry, ver_obj)
    if dur_ms is not None and end_ms > dur_ms:
        logger.warning("storyboard.desk_own_footage_invalid shot_id=%s reason=exceeds_duration", shot_id)
        return (
            None,
            DESK_OWN_FOOTAGE_OUT_OF_RANGE_MESSAGE,
            "out_of_range",
            {
                "assetId": aid,
                "version": ver_num,
                "label": title.strip(),
                "durationMs": dur_ms,
            },
        )

    if app is not None and media_roots is not None:
        roots_by_name, project_roots, fallback_roots = media_roots
        media_state, _found_path = _resolve_version_media(
            app,
            asset_entry,
            ver_obj,
            roots_by_name=roots_by_name,
            project_roots=project_roots,
            fallback_roots=fallback_roots,
        )
        if media_state == "archive_config_unreadable":
            return None, DESK_OWN_FOOTAGE_CONFIG_UNREADABLE_MESSAGE, "archive_config_unreadable", None
        if media_state == "offline":
            return None, DESK_OWN_FOOTAGE_OFFLINE_MESSAGE, "offline", None
        if media_state == "location_unregistered":
            return None, DESK_OWN_FOOTAGE_UNREGISTERED_MESSAGE, "location_unregistered", None
        if media_state != "ready":
            return None, DESK_OWN_FOOTAGE_MISSING_MESSAGE, "missing", None

    return (
        {
            "assetId": aid,
            "version": ver_num,
            "label": title.strip(),
            "startMs": start_ms,
            "endMs": end_ms,
            "by": "desk",
        },
        None,
        None,
        None,
    )


def _valid_span_dict(raw: JsonValue) -> dict[str, int] | None:
    if not isinstance(raw, Mapping):
        return None
    start_ms = raw.get("startMs")
    end_ms = raw.get("endMs")
    if type(start_ms) is int and type(end_ms) is int and start_ms >= 0 and end_ms > start_ms:
        return {"startMs": start_ms, "endMs": end_ms}
    return None


def _match_version_by_public_source_id(
    index: Mapping[str, JsonValue] | None,
    public_source_id: str,
) -> tuple[JsonRecord, int, JsonRecord] | None:
    if index is None or not isinstance(public_source_id, str) or not _PUBLIC_SOURCE_ID_RE.fullmatch(public_source_id):
        return None
    fp_prefix = public_source_id.rsplit("_", 1)[-1].lower()
    matches: list[tuple[dict[str, Any], int, dict[str, Any]]] = []
    seen_keys: set[tuple[str, int]] = set()
    for asset in index.get("assets") or []:
        if not isinstance(asset, dict):
            continue
        aid = str(asset.get("assetId") or asset.get("asset_id") or "").strip()
        versions = asset.get("versions")
        if isinstance(versions, list) and versions:
            for ver in reversed(versions):
                if not isinstance(ver, dict):
                    continue
                sha = str(ver.get("sha256") or "").strip().lower()
                if sha.startswith(fp_prefix):
                    vnum = ver.get("version")
                    vnum_int = vnum if type(vnum) is int and vnum >= 1 else 1
                    key = (aid, vnum_int)
                    if key not in seen_keys:
                        seen_keys.add(key)
                        matches.append((asset, vnum_int, ver))
        else:
            top_sha = str(asset.get("source_sha256") or asset.get("sha256") or "").strip().lower()
            if top_sha.startswith(fp_prefix):
                vnum = asset.get("version")
                vnum_int = vnum if type(vnum) is int and vnum >= 1 else 1
                key = (aid, vnum_int)
                if key not in seen_keys:
                    seen_keys.add(key)
                    matches.append((asset, vnum_int, asset))
    if len(matches) == 1:
        return matches[0]
    return None


def _resolve_adopted_web_side(
    adopted: Mapping[str, JsonValue],
    index: JsonRecord | None,
    *,
    app: StudioApplication,
    media_roots: tuple[dict[str, Path], list[Path], list[Path]] | None,
) -> tuple[JsonRecord | None, str | None, str | None, dict[str, int] | None, JsonRecord | None]:
    """Resolve an adopted conflict web side into (asset, note, reason, selected_span, footage_trim)."""
    side = adopted.get("side")
    if not isinstance(side, Mapping):
        return None, None, None, None, None
    psid = side.get("publicSourceId")
    fp_hint = adopted.get("fingerprint")
    span = _valid_span_dict(side)
    if psid is None and not (isinstance(fp_hint, str) and TRIP_TEXT_OPEN_FINGERPRINT_PATTERN.fullmatch(fp_hint)):
        return None, None, None, None, None
    if span is None:
        return None, DESK_OWN_FOOTAGE_INVALID_MESSAGE, "invalid", None, None

    matched: tuple[dict[str, Any], int, dict[str, Any]] | None = None
    if index is not None:
        if isinstance(fp_hint, str) and TRIP_TEXT_OPEN_FINGERPRINT_PATTERN.fullmatch(fp_hint):
            m_fp = _match_version_by_fingerprint(index, fp_hint)
            if m_fp is not None:
                matched = (m_fp[0], m_fp[1], m_fp[2])
        if matched is None and isinstance(psid, str):
            matched = _match_version_by_public_source_id(index, psid)
    if matched is None:
        return None, DESK_OWN_FOOTAGE_MISSING_MESSAGE, "missing", span, None

    asset_entry, ver_num, ver_obj = matched
    aid = str(asset_entry.get("assetId") or asset_entry.get("asset_id") or "").strip()
    if not aid:
        raise ScriptSheetError(503, "asset_library_unavailable", "素材索引读不出来，请稍后再试。")

    label = str(side.get("title") or "").strip() or str(asset_entry.get("title") or "").strip()
    dur_ms = _duration_ms_of(asset_entry, ver_obj)
    if dur_ms is not None and span["endMs"] > dur_ms:
        return (
            None,
            DESK_OWN_FOOTAGE_OUT_OF_RANGE_MESSAGE,
            "out_of_range",
            span,
            {
                "assetId": aid,
                "version": ver_num,
                "label": label,
                "durationMs": dur_ms,
            },
        )

    if app is not None and media_roots is not None:
        roots_by_name, project_roots, fallback_roots = media_roots
        media_state, _found_path = _resolve_version_media(
            app,
            asset_entry,
            ver_obj,
            roots_by_name=roots_by_name,
            project_roots=project_roots,
            fallback_roots=fallback_roots,
        )
        if media_state == "archive_config_unreadable":
            return None, DESK_OWN_FOOTAGE_CONFIG_UNREADABLE_MESSAGE, "archive_config_unreadable", span, None
        if media_state == "offline":
            return None, DESK_OWN_FOOTAGE_OFFLINE_MESSAGE, "offline", span, None
        if media_state == "location_unregistered":
            return None, DESK_OWN_FOOTAGE_UNREGISTERED_MESSAGE, "location_unregistered", span, None
        if media_state != "ready":
            return None, DESK_OWN_FOOTAGE_MISSING_MESSAGE, "missing", span, None

    return (
        {
            "assetId": aid,
            "version": ver_num,
            "label": label,
            "startMs": span["startMs"],
            "endMs": span["endMs"],
            "by": "desk",
        },
        None,
        None,
        span,
        None,
    )


def _valid_plan_item_ref(raw: JsonValue) -> str | None:
    if isinstance(raw, str) and 1 <= len(raw) <= _PLAN_ITEM_REF_MAX_LEN and raw.strip() == raw:
        return raw
    return None


def _valid_binding_id(raw: JsonValue) -> tuple[str | None, bool]:
    if raw is None:
        return None, True
    if isinstance(raw, str) and _FOOTAGE_BINDING_ID_RE.fullmatch(raw):
        return raw, True
    return None, False


def _parse_handoff_shots(context: Mapping[str, JsonValue], projection: Mapping[str, JsonValue]) -> JsonRecord:
    """Align projected shots with raw descriptor shots and validate planItemRef/binding fields."""
    descriptor = context.get("descriptor") if isinstance(context, Mapping) else None
    descriptor_shots = descriptor.get("shots") if isinstance(descriptor, Mapping) else None
    proj_shots = list(projection.get("shots") or [])
    uses_refs = isinstance(descriptor_shots, list) and any(
        isinstance(item, Mapping) and "planItemRef" in item for item in descriptor_shots
    )

    ref_counts: dict[str, int] = {}
    raw_rows: list[dict[str, Any] | None] = []
    for idx, row in enumerate(proj_shots):
        sid = str(row["shotId"])
        raw_row = (
            descriptor_shots[idx]
            if (
                isinstance(descriptor_shots, list)
                and idx < len(descriptor_shots)
                and isinstance(descriptor_shots[idx], dict)
                and isinstance(descriptor_shots[idx].get("shot"), dict)
                and str(descriptor_shots[idx]["shot"].get("shotId") or "") == sid
            )
            else None
        )
        raw_rows.append(raw_row)
        if isinstance(raw_row, dict):
            ref = _valid_plan_item_ref(raw_row.get("planItemRef"))
            if ref is not None:
                ref_counts[ref] = ref_counts.get(ref, 0) + 1

    duplicate_refs = {ref for ref, cnt in ref_counts.items() if cnt > 1}
    metas: list[dict[str, Any]] = []
    by_shot_id: dict[str, dict[str, Any]] = {}
    by_ref: dict[str, dict[str, Any]] = {}

    for idx, (row, raw_row) in enumerate(zip(proj_shots, raw_rows)):
        no = idx + 1
        sid = str(row["shotId"])
        plan_item_ref: str | None = None
        ref_issue: str | None = None
        if isinstance(raw_row, dict):
            raw_ref = _valid_plan_item_ref(raw_row.get("planItemRef"))
            if raw_ref is None:
                ref_issue = "empty_plan_item_ref"
            elif raw_ref in duplicate_refs:
                ref_issue = "duplicate_plan_item_ref"
            else:
                plan_item_ref = raw_ref
        else:
            ref_issue = "empty_plan_item_ref"

        binding_id: str | None = None
        binding_known = False
        if isinstance(raw_row, dict) and "footageBindingId" in raw_row:
            binding_id, binding_known = _valid_binding_id(raw_row.get("footageBindingId"))

        raw_invalid = raw_row.get("footageInvalidReason") if isinstance(raw_row, dict) else None
        has_own = isinstance(raw_row, dict) and "ownFootage" in raw_row
        own_raw = raw_row["ownFootage"] if has_own else ...

        meta = {
            "no": no,
            "shotId": sid,
            "row": row,
            "rawRow": raw_row,
            "planItemRef": plan_item_ref,
            "refIssue": ref_issue,
            "footageBindingId": binding_id,
            "bindingKnown": binding_known,
            "footageInvalidReason": (
                raw_invalid
                if isinstance(raw_invalid, str) and raw_invalid in _FOOTAGE_INVALID_REASON_MESSAGES
                else None
            ),
            "rawInvalidReason": raw_invalid,
            "hasOwnFootage": has_own,
            "ownFootage": own_raw,
        }
        metas.append(meta)
        by_shot_id[sid] = meta
        if plan_item_ref is not None:
            by_ref[plan_item_ref] = meta

    return {
        "usesPlanItemRefs": uses_refs,
        "shots": metas,
        "byShotId": by_shot_id,
        "byRef": by_ref,
        "duplicateRefs": duplicate_refs,
    }


def _shot_content_signature(meta: Mapping[str, JsonValue]) -> tuple[str, str, str, str]:
    row = meta["row"]
    return (
        str(row.get("dialogue") or "").strip(),
        str(row.get("visual") or "").strip(),
        str(row.get("subtitle") or "").strip(),
        str(row.get("audio") or "").strip(),
    )


def _unmatched_item_view(raw: Mapping[str, JsonValue]) -> JsonRecord:
    reason = str(raw.get("reason") or "cannot_verify_match")
    entry = raw.get("entry") if isinstance(raw.get("entry"), Mapping) else {}
    return {
        "legacyKey": str(raw.get("legacyKey") or ""),
        "reason": reason,
        "reasonText": str(raw.get("reasonText") or _UNMATCHED_REASON_MESSAGES.get(reason, "原记录无法自动挂回，请人工核对")),
        "handoffJobId": raw.get("handoffJobId"),
        "shotNo": raw.get("shotNo") if type(raw.get("shotNo")) is int else None,
        "asset": copy.deepcopy(entry.get("asset")) if "asset" in entry else None,
        "hasAsset": "asset" in entry,
        "reshoot": bool(entry.get("reshoot", False)),
        "narration": str(entry.get("narration")) if isinstance(entry.get("narration"), str) else None,
    }


def _migrate_v1_overlay(
    app: StudioApplication,
    project_id: str,
    overlay: Mapping[str, JsonValue],
    context: Mapping[str, JsonValue],
    parsed_cur: Mapping[str, JsonValue],
) -> JsonRecord:
    """Migrate a v1 shotId-keyed overlay once into v2 planItemRef-keyed format."""
    if overlay.get("schema") != OVERLAY_SCHEMA_V1:
        raise ScriptSheetError(503, "board_overlay_unreadable", "分镜素材记录读不出来，请稍后再试。")
    cur_job_id = str(context["identity"]["jobId"])
    old_job_id = overlay.get("handoffJobId") if isinstance(overlay.get("handoffJobId"), str) else None
    old_shots = overlay.get("shots") if isinstance(overlay.get("shots"), Mapping) else {}
    unmatched: list[dict[str, Any]] = []
    if isinstance(overlay.get("unmatched"), list):
        unmatched.extend(copy.deepcopy(item) for item in overlay["unmatched"] if isinstance(item, Mapping))

    old_parsed: dict[str, Any] | None = None
    old_sig_counts: dict[tuple[str, str, str, str], int] = {}
    if old_job_id and old_job_id != cur_job_id:
        old_ctx = read_delivered_handoff(app.store, project_id, device_id=None, job_id=old_job_id)
        if old_ctx is not None:
            old_proj = handoff_projection(old_ctx)
            if old_proj is not None:
                old_parsed = _parse_handoff_shots(old_ctx, old_proj)
                for old_m in old_parsed["shots"]:
                    s = _shot_content_signature(old_m)
                    old_sig_counts[s] = old_sig_counts.get(s, 0) + 1

    candidates: dict[str, list[tuple[str, dict[str, Any], int | None, bool, tuple[str, str, str, str] | None]]] = {}
    for legacy_key, raw_entry in old_shots.items():
        if not isinstance(legacy_key, str) or not isinstance(raw_entry, Mapping):
            raise ScriptSheetError(503, "board_overlay_unreadable", "分镜素材记录读不出来，请稍后再试。")
        entry_copy = copy.deepcopy(dict(raw_entry))
        shot_no_hint: int | None = None
        target_ref: str | None = None
        reason: str | None = None
        via_content = False
        matched_sig: tuple[str, str, str, str] | None = None

        if old_job_id == cur_job_id:
            meta = parsed_cur["byShotId"].get(legacy_key)
            if meta is None:
                reason = "shot_missing"
            else:
                shot_no_hint = meta["no"]
                if meta["planItemRef"] is not None:
                    target_ref = meta["planItemRef"]
                else:
                    reason = meta["refIssue"] or "empty_plan_item_ref"
        else:
            if old_parsed is None:
                reason = "old_handoff_unavailable"
            else:
                old_meta = old_parsed["byShotId"].get(legacy_key)
                if old_meta is None:
                    reason = "shot_missing"
                else:
                    shot_no_hint = old_meta["no"]
                    old_ref = old_meta["planItemRef"]
                    if old_ref is not None:
                        if old_ref in parsed_cur["byRef"]:
                            target_ref = old_ref
                        elif old_ref in parsed_cur["duplicateRefs"]:
                            reason = "duplicate_plan_item_ref"
                        else:
                            reason = "shot_missing"
                    else:
                        sig = _shot_content_signature(old_meta)
                        if not (sig[0] or sig[1]):
                            reason = "cannot_verify_match"
                        else:
                            matches = [
                                cur_m
                                for cur_m in parsed_cur["shots"]
                                if _shot_content_signature(cur_m) == sig
                            ]
                            if len(matches) != 1:
                                reason = "cannot_verify_match"
                            elif matches[0]["planItemRef"] is not None:
                                target_ref = matches[0]["planItemRef"]
                                via_content = True
                                matched_sig = sig
                            else:
                                reason = matches[0]["refIssue"] or "empty_plan_item_ref"

        if target_ref is not None:
            candidates.setdefault(target_ref, []).append((legacy_key, entry_copy, shot_no_hint, via_content, matched_sig))
        else:
            fail_reason = reason or "cannot_verify_match"
            unmatched.append({
                "legacyKey": legacy_key,
                "reason": fail_reason,
                "reasonText": _UNMATCHED_REASON_MESSAGES.get(fail_reason, "原记录无法自动挂回，请人工核对"),
                "handoffJobId": old_job_id,
                "shotNo": shot_no_hint,
                "entry": entry_copy,
            })

    new_shots: dict[str, dict[str, Any]] = {}
    edit_gens: dict[str, int] = {}
    for target_ref, mapped_items in candidates.items():
        if len(mapped_items) > 1:
            for legacy_key, entry_copy, shot_no_hint, _vc, _sig in mapped_items:
                unmatched.append({
                    "legacyKey": legacy_key,
                    "reason": "key_collision",
                    "reasonText": _UNMATCHED_REASON_MESSAGES["key_collision"],
                    "handoffJobId": old_job_id,
                    "shotNo": shot_no_hint,
                    "entry": entry_copy,
                })
            continue
        legacy_key, entry_copy, shot_no_hint, via_content, matched_sig = mapped_items[0]
        if via_content and matched_sig is not None and old_sig_counts.get(matched_sig, 0) != 1:
            unmatched.append({
                "legacyKey": legacy_key,
                "reason": "cannot_verify_match",
                "reasonText": _UNMATCHED_REASON_MESSAGES["cannot_verify_match"],
                "handoffJobId": old_job_id,
                "shotNo": shot_no_hint,
                "entry": entry_copy,
            })
            continue
        v2_entry: dict[str, Any] = {}
        for keep_key in ("reshoot", "segments", "narration", "seconds", "scriptVersion"):
            if keep_key in entry_copy:
                v2_entry[keep_key] = entry_copy[keep_key]
        if "asset" in entry_copy:
            if entry_copy["asset"] is None:
                v2_entry["asset"] = None
                v2_entry["assetOrigin"] = "legacy_migrated"
                v2_entry["clearedLocally"] = True
                v2_entry["pendingWriteback"] = False
            else:
                v2_entry["asset"] = entry_copy["asset"]
                v2_entry["assetOrigin"] = "legacy_migrated"
                v2_entry["baseBindingId"] = None
                v2_entry["baseBindingKnown"] = False
                v2_entry["pendingWriteback"] = False
                v2_entry["needsConfirmation"] = True
                v2_entry["editGen"] = 1
                edit_gens[target_ref] = 1
        if v2_entry:
            new_shots[target_ref] = v2_entry

    return {
        "schema": OVERLAY_SCHEMA,
        "projectId": project_id,
        "handoffJobId": cur_job_id,
        "version": int(overlay.get("version") or 1) + 1,
        "shots": new_shots,
        "unmatched": unmatched,
        "editGens": edit_gens,
    }


def _ensure_overlay_ready(
    app: StudioApplication,
    project_id: str,
    context: Mapping[str, JsonValue],
    parsed_cur: Mapping[str, JsonValue],
) -> JsonRecord | None:
    """Return overlay, migrating v1 -> v2 once under lock when current handoff uses planItemRefs."""
    overlay = _read_overlay(app, project_id)
    if overlay is None or not parsed_cur["usesPlanItemRefs"]:
        return overlay
    if overlay.get("schema") == OVERLAY_SCHEMA:
        return overlay
    overlay_path = _overlay_path(app, project_id)
    with overlay_lock(overlay_path):
        fresh = _read_overlay(app, project_id)
        if fresh is None or fresh.get("schema") == OVERLAY_SCHEMA:
            return fresh
        upstream = _upstream_handoff(app, project_id)
        if upstream is None:
            return fresh
        cur_ctx, cur_proj = upstream
        cur_parsed = _parse_handoff_shots(cur_ctx, cur_proj)
        if not cur_parsed["usesPlanItemRefs"]:
            return fresh
        migrated = _migrate_v1_overlay(app, project_id, fresh, cur_ctx, cur_parsed)
        _write_overlay(app, project_id, migrated)
        return migrated


def _clear_asset_override_fields(entry: JsonRecord) -> None:
    for key in _ASSET_OVERRIDE_KEYS:
        entry.pop(key, None)


def _clear_confirmed_fields(entry: JsonRecord) -> None:
    for key in _CONFIRMED_WRITEBACK_KEYS:
        entry.pop(key, None)


def _entry_is_empty(entry: Mapping[str, JsonValue]) -> bool:
    meaningful = {
        k: v
        for k, v in entry.items()
        if k != "editGen" and not (k == "reshoot" and v is False)
    }
    return not meaningful


def _next_edit_gen(overlay: JsonRecord, ref: str, entry: Mapping[str, JsonValue] | None = None) -> int:
    """Monotonically advance editGen for planItemRef even across row deletion and recreation."""
    gens = overlay.setdefault("editGens", {})
    if not isinstance(gens, dict):
        gens = {}
        overlay["editGens"] = gens
    prev_map = gens.get(ref)
    prev_entry = entry.get("editGen") if isinstance(entry, Mapping) else 0
    cur = max(
        prev_map if type(prev_map) is int and prev_map >= 0 else 0,
        prev_entry if type(prev_entry) is int and prev_entry >= 0 else 0,
    )
    nxt = cur + 1
    gens[ref] = nxt
    return nxt


def _matches_sent_edit(entry: JsonValue, expected_gen: int, expected_req_key: JsonValue) -> bool:
    if not isinstance(entry, dict):
        return False
    if int(entry.get("editGen") or 0) != expected_gen:
        return False
    if not isinstance(expected_req_key, str) or not expected_req_key:
        return False
    return entry.get("requestKey") == expected_req_key


def _snapshot_is_newer_than_baseline(ov: Mapping[str, JsonValue], cur_job_id: str, meta: Mapping[str, JsonValue]) -> bool:
    base_job = ov.get("baseHandoffJobId")
    if not isinstance(base_job, str) or not base_job or base_job == cur_job_id:
        return False
    superseded = ov.get("supersededBindingIds")
    if isinstance(superseded, list) and meta.get("footageBindingId") in superseded:
        return False
    return True


def _handoff_writeback_target(context: Mapping[str, JsonValue]) -> tuple[str, str, str | None]:
    identity = context.get("identity") if isinstance(context, Mapping) else {}
    descriptor = context.get("descriptor") if isinstance(context, Mapping) else {}
    handoff_job_id = str((identity or {}).get("jobId") or "").strip()
    work_id = str((identity or {}).get("publicVariantId") or "").strip()
    raw_acct = descriptor.get("public_account_id") if isinstance(descriptor, Mapping) else None
    account_id = (
        raw_acct
        if isinstance(raw_acct, str) and raw_acct.strip() and raw_acct.strip() == raw_acct
        else None
    )
    return work_id, handoff_job_id, account_id


def _find_exact_asset_version(
    index: Mapping[str, JsonValue] | None,
    asset_id: str,
    version: int,
) -> tuple[JsonRecord, JsonRecord, str] | None:
    if index is None:
        return None
    try:
        asset_entry = get_asset(dict(index), asset_id)
    except (AssetIndexError, ValueError, TypeError) as exc:
        raise ScriptSheetError(503, "asset_library_unavailable", "素材索引读不出来，请稍后再试。") from exc
    if not isinstance(asset_entry, dict):
        return None
    versions = asset_entry.get("versions")
    if isinstance(versions, list) and versions:
        for ver in versions:
            if not isinstance(ver, dict):
                continue
            vnum = ver.get("version")
            vnum_int = vnum if type(vnum) is int and vnum >= 1 else 1
            if vnum_int == version:
                fp = str(ver.get("sha256") or "").strip().lower()
                if TRIP_TEXT_OPEN_FINGERPRINT_PATTERN.fullmatch(fp):
                    return asset_entry, ver, fp
                return None
        return None
    top_ver = asset_entry.get("version")
    top_ver_int = top_ver if type(top_ver) is int and top_ver >= 1 else 1
    if top_ver_int != version:
        return None
    fp = str(asset_entry.get("source_sha256") or asset_entry.get("sha256") or "").strip().lower()
    if TRIP_TEXT_OPEN_FINGERPRINT_PATTERN.fullmatch(fp):
        return asset_entry, asset_entry, fp
    return None


def _find_unique_sent_trip(
    app: StudioApplication,
    *,
    fingerprint: str,
    asset_id: str | None = None,
    version: int | None = None,
) -> tuple[str, int]:
    """Locate the unique live sent trip and revision for an exact clip version/fingerprint."""
    trip_dir = trip_text._trip_dir(app)
    try:
        st = trip_dir.lstat()
    except FileNotFoundError:
        raise dp.DeskUnreadable(MISSING_PUBLIC_SOURCE_ID_MESSAGE, code="missing_public_source_id") from None
    except PermissionError as exc:
        raise dp.DeskUnreadable("勾选记录目录没有读取权限", code="trip_text_unreadable") from exc
    except OSError as exc:
        raise dp.DeskUnreadable("勾选记录读不到，暂时拿不到素材编号", code="trip_text_unreadable") from exc

    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise dp.DeskUnreadable("勾选记录读不到，暂时拿不到素材编号", code="trip_text_unreadable")

    try:
        entries = sorted(trip_dir.iterdir(), key=lambda p: p.name)
    except OSError as exc:
        raise dp.DeskUnreadable("勾选记录读不到，暂时拿不到素材编号", code="trip_text_unreadable") from exc

    expected_ckey = (
        trip_text._clip_key(asset_id, version)
        if asset_id is not None and version is not None
        else None
    )
    matches: list[tuple[str, int]] = []
    unreadable_exc: Exception | None = None
    for entry in entries:
        if entry.suffix != ".json":
            continue
        stem = entry.stem
        if not trip_text._trip_id_re.fullmatch(stem):
            continue
        try:
            state, existed = trip_text._read_trip_state_with_meta(app, stem)
        except trip_text.TripTextError as exc:
            if unreadable_exc is None:
                unreadable_exc = exc
            continue
        if not existed or state.get("withdrawnByUser") is True:
            continue
        sent = state.get("sent")
        if not isinstance(sent, Mapping):
            continue
        receipt = sent.get("receipt")
        clips = sent.get("clips")
        if not isinstance(receipt, Mapping) or not isinstance(clips, Mapping):
            continue
        if str(receipt.get("tripId") or "") != stem or type(receipt.get("revision")) is not int:
            continue

        matched_this_trip = False
        if expected_ckey is not None:
            meta = clips.get(expected_ckey)
            if isinstance(meta, Mapping) and str(meta.get("fingerprint") or "").strip().lower() == fingerprint:
                matched_this_trip = True
        else:
            for meta in clips.values():
                if isinstance(meta, Mapping) and str(meta.get("fingerprint") or "").strip().lower() == fingerprint:
                    matched_this_trip = True
                    break

        if matched_this_trip:
            matches.append((stem, int(receipt["revision"])))

    if unreadable_exc is not None:
        raise dp.DeskUnreadable("勾选记录读不到，暂时拿不到素材编号", code="trip_text_unreadable") from unreadable_exc
    if len(matches) == 1:
        return matches[0]
    raise dp.DeskUnreadable(MISSING_PUBLIC_SOURCE_ID_MESSAGE, code="missing_public_source_id")


def _resolve_public_source_id_for_fingerprint(
    app: StudioApplication,
    fingerprint: str,
    *,
    asset_id: str | None = None,
    version: int | None = None,
    port: dp.DeskPort,
    trip_show_cache: dict[str, JsonRecord | None],
) -> str:
    trip_id, expected_revision = _find_unique_sent_trip(
        app,
        fingerprint=fingerprint,
        asset_id=asset_id,
        version=version,
    )
    if trip_id not in trip_show_cache:
        trip_show_cache[trip_id] = port.footage_show(trip_id)
    shown = trip_show_cache[trip_id]
    if shown is None:
        raise dp.DeskUnreadable(MISSING_PUBLIC_SOURCE_ID_MESSAGE, code="missing_public_source_id")
    return port.resolve_public_source_id(
        trip_id,
        fingerprint,
        shown=shown,
        expected_revision=expected_revision,
    )


def _resolve_local_asset_public_source_id(
    app: StudioApplication,
    asset_index: Mapping[str, JsonValue] | None,
    asset: Mapping[str, JsonValue],
    *,
    port: dp.DeskPort,
    trip_show_cache: dict[str, JsonRecord | None],
) -> tuple[str, int, int]:
    """Validate local asset span against exact version duration and resolve its unique publicSourceId."""
    asset_id = str(asset.get("assetId") or "").strip()
    version = asset.get("version", 1)
    start_ms = asset.get("startMs")
    end_ms = asset.get("endMs")
    if (
        not asset_id
        or type(version) is not int
        or version < 1
        or type(start_ms) is not int
        or type(end_ms) is not int
        or start_ms < 0
        or end_ms <= start_ms
    ):
        raise dp.DeskUnreadable("镜头起止毫秒不合法", code="invalid_writeback_span")

    found = _find_exact_asset_version(asset_index, asset_id, version)
    if found is None:
        raise dp.DeskUnreadable(MISSING_PUBLIC_SOURCE_ID_MESSAGE, code="missing_public_source_id")
    asset_entry, ver_obj, fp = found
    dur_ms = _duration_ms_of(asset_entry, ver_obj)
    if dur_ms is not None and end_ms > dur_ms:
        raise dp.DeskUnreadable(DESK_OWN_FOOTAGE_OUT_OF_RANGE_MESSAGE, code="span_out_of_range")

    psid = _resolve_public_source_id_for_fingerprint(
        app,
        fp,
        asset_id=asset_id,
        version=version,
        port=port,
        trip_show_cache=trip_show_cache,
    )
    return psid, start_ms, end_ms


def _try_verified_same_span(
    app: StudioApplication,
    asset_index: Mapping[str, JsonValue] | None,
    local_entry: Mapping[str, JsonValue],
    web_own_raw: JsonValue,
    *,
    port_holder: list[JsonValue],
    trip_show_cache: dict[str, JsonRecord | None],
) -> bool:
    """Return True only when local and web spans are verified identical (publicSourceId, startMs, endMs)."""
    local_asset = local_entry.get("asset")
    if not isinstance(local_asset, Mapping) or not isinstance(web_own_raw, Mapping):
        return False
    if web_own_raw.keys() != DESK_OWN_FOOTAGE_KEYS:
        return False
    w_start = web_own_raw.get("startMs")
    w_end = web_own_raw.get("endMs")
    l_start = local_asset.get("startMs")
    l_end = local_asset.get("endMs")
    if (
        type(w_start) is not int
        or type(w_end) is not int
        or type(l_start) is not int
        or type(l_end) is not int
        or l_start != w_start
        or l_end != w_end
    ):
        return False
    w_fp = web_own_raw.get("fingerprint")
    if not isinstance(w_fp, str) or not TRIP_TEXT_OPEN_FINGERPRINT_PATTERN.fullmatch(w_fp):
        return False

    try:
        if not port_holder:
            port_holder.append(dp.port_for(app))
        port = port_holder[0]
        stored_psid = local_entry.get("publicSourceId")
        if isinstance(stored_psid, str) and _PUBLIC_SOURCE_ID_RE.fullmatch(stored_psid):
            local_psid = stored_psid
        else:
            local_psid, _, _ = _resolve_local_asset_public_source_id(
                app,
                asset_index,
                local_asset,
                port=port,
                trip_show_cache=trip_show_cache,
            )
        web_psid = _resolve_public_source_id_for_fingerprint(
            app,
            w_fp,
            port=port,
            trip_show_cache=trip_show_cache,
        )
    except (dp.DeskPortError, ScriptSheetError):
        return False
    return local_psid == web_psid


def _is_auto_protected(meta: Mapping[str, JsonValue] | None, ov: Mapping[str, JsonValue] | None) -> bool:
    """Return True if a shot has any web selection, invalid binding, manual edit, conflict, or clear."""
    if isinstance(meta, Mapping):
        if meta.get("hasOwnFootage"):
            return True
        if meta.get("footageBindingId") is not None:
            return True
        if meta.get("rawInvalidReason") is not None:
            return True
    if isinstance(ov, Mapping):
        if "asset" in ov:
            return True
        if ov.get("pendingWriteback") or ov.get("conflict") or ov.get("clearedLocally") or ov.get("adoptedWeb"):
            return True
        if ov.get("confirmedBindingId") or ov.get("assetOrigin") in ("manual", "legacy_migrated"):
            return True
    return False


def _skipped_reason_text(reason: str) -> str:
    if isinstance(reason, str):
        return _SKIPPED_REASON_MESSAGES.get(reason, SKIPPED_UNKNOWN_REASON_MESSAGE)
    return SKIPPED_UNKNOWN_REASON_MESSAGE


def _build_missing_base_conflict(
    app: StudioApplication,
    asset_index: Mapping[str, JsonValue] | None,
    meta: Mapping[str, JsonValue],
    ov: Mapping[str, JsonValue],
    cur_job_id: str,
    *,
    port_holder: list[JsonValue],
    trip_show_cache: dict[str, JsonRecord | None],
) -> JsonRecord:
    """Convert a missing-base manual edit into a two-sided conflict when refreshed handoff carries binding key."""
    own_raw = meta.get("ownFootage")
    has_valid_own = (
        bool(meta.get("hasOwnFootage"))
        and meta.get("rawInvalidReason") is None
        and isinstance(own_raw, Mapping)
        and own_raw.keys() == DESK_OWN_FOOTAGE_KEYS
        and isinstance(own_raw.get("fingerprint"), str)
        and bool(TRIP_TEXT_OPEN_FINGERPRINT_PATTERN.fullmatch(own_raw["fingerprint"]))
        and _valid_span_dict(own_raw) is not None
    )
    web_psid: str | None = None
    web_fp: str | None = None
    if has_valid_own:
        assert isinstance(own_raw, Mapping)
        web_fp = str(own_raw["fingerprint"])
        try:
            if not port_holder:
                port_holder.append(dp.port_for(app))
            web_psid = _resolve_public_source_id_for_fingerprint(
                app,
                web_fp,
                port=port_holder[0],
                trip_show_cache=trip_show_cache,
            )
        except (dp.DeskPortError, ScriptSheetError):
            web_psid = None
        web_side: dict[str, Any] = {
            "publicSourceId": web_psid,
            "title": str(own_raw.get("title") or "").strip() or None,
            "startMs": own_raw["startMs"],
            "endMs": own_raw["endMs"],
            "thumbUrl": None,
            "decidedBy": "person",
            "decidedOn": "web",
            "updatedAt": None,
            "footageBindingId": meta.get("footageBindingId"),
        }
    else:
        web_side = {
            "publicSourceId": None,
            "title": None,
            "startMs": None,
            "endMs": None,
            "thumbUrl": None,
            "decidedBy": "person",
            "decidedOn": "web",
            "updatedAt": None,
            "footageBindingId": meta.get("footageBindingId"),
        }

    local_asset = ov.get("asset") if isinstance(ov.get("asset"), Mapping) else {}
    desk_psid: str | None = None
    stored_psid = ov.get("publicSourceId")
    if isinstance(stored_psid, str) and _PUBLIC_SOURCE_ID_RE.fullmatch(stored_psid):
        desk_psid = stored_psid
    elif local_asset:
        try:
            if not port_holder:
                port_holder.append(dp.port_for(app))
            desk_psid, _, _ = _resolve_local_asset_public_source_id(
                app,
                asset_index,
                local_asset,
                port=port_holder[0],
                trip_show_cache=trip_show_cache,
            )
        except (dp.DeskPortError, ScriptSheetError):
            desk_psid = None
    desk_side: dict[str, Any] = {
        "publicSourceId": desk_psid,
        "title": str(local_asset.get("label") or "").strip() or None,
        "startMs": local_asset.get("startMs"),
        "endMs": local_asset.get("endMs"),
        "thumbUrl": None,
        "decidedBy": "person",
        "decidedOn": "desk",
        "updatedAt": None,
    }
    conflict_obj: dict[str, Any] = {
        "web": web_side,
        "desk": desk_side,
        "handoffJobId": cur_job_id,
        "fromMissingBase": True,
    }
    if web_fp is not None:
        conflict_obj["webFingerprint"] = web_fp
    return conflict_obj


def _validate_settlement_result(result: JsonValue, expected_refs: set[str]) -> tuple[list[JsonRecord], list[JsonRecord], list[JsonRecord]]:
    if not isinstance(result, Mapping):
        raise dp.DeskUnreadable("写回结果格式有误", code="invalid_writeback_result")
    applied = result.get("applied")
    skipped = result.get("skipped")
    conflicts = result.get("conflicts")
    if not isinstance(applied, list) or not isinstance(skipped, list) or not isinstance(conflicts, list):
        raise dp.DeskUnreadable("写回结果缺少三组清单", code="invalid_writeback_result")
    seen: set[str] = set()
    for bucket_name, items in (("applied", applied), ("skipped", skipped), ("conflicts", conflicts)):
        for item in items:
            if not isinstance(item, Mapping):
                raise dp.DeskUnreadable("写回结果条目格式有误", code="invalid_writeback_result")
            ref = item.get("planItemRef")
            if not isinstance(ref, str) or ref not in expected_refs:
                raise dp.DeskUnreadable("写回结果包含未知镜头行号", code="unexpected_writeback_ref")
            if ref in seen:
                raise dp.DeskUnreadable("写回结果重复出现同一镜头行号", code="duplicate_writeback_ref")
            seen.add(ref)
            if bucket_name == "applied":
                bid = item.get("footageBindingId")
                if not isinstance(bid, str) or not _FOOTAGE_BINDING_ID_RE.fullmatch(bid):
                    raise dp.DeskUnreadable("写回结果缺少合法绑定号", code="invalid_writeback_applied")
            elif bucket_name == "skipped":
                if not isinstance(item.get("reason"), str) or not item["reason"].strip():
                    raise dp.DeskUnreadable("写回结果缺少跳过原因", code="invalid_writeback_skipped")
            else:
                if not isinstance(item.get("web"), Mapping) or not isinstance(item.get("desk"), Mapping):
                    raise dp.DeskUnreadable("写回冲突缺少双边详情", code="invalid_writeback_conflicts")
    if seen != expected_refs:
        raise dp.DeskUnreadable("写回结果未覆盖全部提交镜头", code="incomplete_writeback_result")
    return applied, skipped, conflicts


def _send_writeback_batch(
    app: StudioApplication,
    project_id: str,
    plan_item_refs: Sequence[str],
    *,
    expected_handoff_job_id: str | None = None,
    hold_send_locks: bool = True,
) -> dict[str, tuple[JsonRecord, str]]:
    """Send pending manual shot edits outside overlay_lock and settle by editGen.

    Returns {planItemRef: (applied_asset, new_footage_binding_id)} for shots applied in this call.
    """
    unique_refs = list(dict.fromkeys(r for r in plan_item_refs if isinstance(r, str) and r))
    if not unique_refs:
        return {}

    def _run_locked() -> dict[str, tuple[JsonRecord, str]]:
        overlay_path = _overlay_path(app, project_id)
        snapshots: list[dict[str, Any]] = []
        pre_errors: dict[str, tuple[int, Any, str, str]] = {}

        with overlay_lock(overlay_path):
            upstream = _upstream_handoff(app, project_id)
            if upstream is None:
                return {}
            context, projection = upstream
            parsed = _parse_handoff_shots(context, projection)
            if not parsed["usesPlanItemRefs"]:
                return {}
            work_id, handoff_job_id, account_id = _handoff_writeback_target(context)
            if expected_handoff_job_id is not None and handoff_job_id != expected_handoff_job_id:
                return {}
            overlay = _read_overlay(app, project_id)
            if overlay is None or overlay.get("schema") != OVERLAY_SCHEMA:
                return {}
            shots_map = overlay.get("shots") or {}
            for ref in unique_refs:
                entry = shots_map.get(ref)
                if not isinstance(entry, Mapping):
                    continue
                if entry.get("assetOrigin") != "manual" or not entry.get("pendingWriteback"):
                    continue
                asset = entry.get("asset")
                if not isinstance(asset, Mapping):
                    continue
                gen = int(entry.get("editGen") or 1)
                req_key = entry.get("requestKey")
                if not entry.get("baseBindingKnown"):
                    pre_errors[ref] = (gen, req_key, "missing_base_binding", "缺少原绑定号，请刷新交接后重试")
                    continue
                snapshots.append({
                    "planItemRef": ref,
                    "baseBindingId": entry.get("baseBindingId"),
                    "asset": copy.deepcopy(dict(asset)),
                    "editGen": gen,
                    "requestKey": req_key,
                    "handoffJobId": handoff_job_id,
                })

        if not snapshots and not pre_errors:
            return {}

        asset_index = _load_asset_index(app)
        port = dp.port_for(app)
        trip_show_cache: dict[str, dict[str, Any] | None] = {}
        outbound_items: list[dict[str, Any]] = []
        sent_snaps: dict[str, dict[str, Any]] = {}
        resolved_psids: dict[str, str] = {}

        for snap in snapshots:
            ref = snap["planItemRef"]
            try:
                psid, start_ms, end_ms = _resolve_local_asset_public_source_id(
                    app,
                    asset_index,
                    snap["asset"],
                    port=port,
                    trip_show_cache=trip_show_cache,
                )
            except dp.DeskPortError as exc:
                pre_errors[ref] = (snap["editGen"], snap["requestKey"], exc.code, exc.say)
                continue
            resolved_psids[ref] = psid
            sent_snaps[ref] = snap
            outbound_items.append({
                "planItemRef": ref,
                "baseBindingId": snap["baseBindingId"],
                "publicSourceId": psid,
                "startMs": start_ms,
                "endMs": end_ms,
                "source": "manual",
            })

        result: dict[str, Any] | None = None
        batch_error: tuple[str, str] | None = None
        if outbound_items:
            if not work_id:
                batch_error = ("missing_work_id", "交接里缺少作品编号，暂时无法写回策划台")
            elif not account_id:
                batch_error = ("missing_account_id", "交接里缺少账号编号，无法写回策划台")
            else:
                try:
                    raw_result = port.write_back_shot_footage(
                        work_id,
                        handoff_job_id,
                        outbound_items,
                        account_id=account_id,
                    )
                    applied_list, skipped_list, conflicts_list = _validate_settlement_result(
                        raw_result,
                        set(sent_snaps.keys()),
                    )
                    result = {
                        "applied": applied_list,
                        "skipped": skipped_list,
                        "conflicts": conflicts_list,
                    }
                except dp.DeskPortError as exc:
                    batch_error = (exc.code, exc.say)

        just_applied: dict[str, tuple[dict[str, Any], str]] = {}
        with overlay_lock(overlay_path):
            overlay = _read_overlay(app, project_id)
            if overlay is None or overlay.get("schema") != OVERLAY_SCHEMA:
                return {}
            upstream_now = _upstream_handoff(app, project_id)
            parsed_now = _parse_handoff_shots(*upstream_now) if upstream_now is not None else None
            shots_map = overlay["shots"]
            changed = False

            for ref, (sent_gen, sent_key, err_code, err_msg) in pre_errors.items():
                entry = shots_map.get(ref)
                if not _matches_sent_edit(entry, sent_gen, sent_key):
                    continue
                entry["syncError"] = {"code": err_code, "message": err_msg}
                changed = True

            for ref, psid in resolved_psids.items():
                entry = shots_map.get(ref)
                snap = sent_snaps[ref]
                if _matches_sent_edit(entry, snap["editGen"], snap["requestKey"]):
                    if entry.get("publicSourceId") != psid:
                        entry["publicSourceId"] = psid
                        changed = True

            if batch_error is not None:
                err_code, err_msg = batch_error
                for ref, snap in sent_snaps.items():
                    entry = shots_map.get(ref)
                    if not _matches_sent_edit(entry, snap["editGen"], snap["requestKey"]):
                        continue
                    entry["syncError"] = {"code": err_code, "message": err_msg}
                    changed = True
            elif result is not None:
                for item in result["applied"]:
                    ref = item["planItemRef"]
                    new_bid = item["footageBindingId"]
                    snap = sent_snaps[ref]
                    entry = shots_map.get(ref)
                    if not isinstance(entry, dict):
                        continue
                    if not _matches_sent_edit(entry, snap["editGen"], snap["requestKey"]):
                        # Stale reply: never wipe newer edit, only advance chained baseBindingId if still pending on old base.
                        if (
                            entry.get("pendingWriteback")
                            and entry.get("baseBindingKnown")
                            and entry.get("baseBindingId") == snap["baseBindingId"]
                            and int(entry.get("editGen") or 0) > snap["editGen"]
                        ):
                            old_b = snap["baseBindingId"]
                            if isinstance(old_b, str) and old_b:
                                sup = list(entry.get("supersededBindingIds") or [])
                                if old_b not in sup:
                                    sup.append(old_b)
                                entry["supersededBindingIds"] = sup
                            entry["baseBindingId"] = new_bid
                            changed = True
                        continue
                    prev_sup = list(entry.get("supersededBindingIds") or [])
                    if isinstance(snap["baseBindingId"], str) and snap["baseBindingId"] and snap["baseBindingId"] not in prev_sup:
                        prev_sup.append(snap["baseBindingId"])
                    _clear_asset_override_fields(entry)
                    entry.pop("adoptedWeb", None)
                    cur_meta = parsed_now["byRef"].get(ref) if parsed_now is not None else None
                    handoff_already_matches = bool(
                        cur_meta is not None
                        and cur_meta["bindingKnown"]
                        and cur_meta["footageBindingId"] == new_bid
                    )
                    _clear_confirmed_fields(entry)
                    if not handoff_already_matches:
                        entry["confirmedBindingId"] = new_bid
                        entry["confirmedHandoffJobId"] = handoff_job_id
                        entry["confirmedAsset"] = copy.deepcopy(dict(snap["asset"]))
                        if prev_sup:
                            entry["confirmedSupersededBindingIds"] = prev_sup
                    if _entry_is_empty(entry):
                        shots_map.pop(ref, None)
                    just_applied[ref] = (snap["asset"], new_bid)
                    changed = True

                for item in result["skipped"]:
                    ref = item["planItemRef"]
                    reason = str(item["reason"]).strip()
                    snap = sent_snaps[ref]
                    entry = shots_map.get(ref)
                    if not _matches_sent_edit(entry, snap["editGen"], snap["requestKey"]):
                        continue
                    entry["skippedReason"] = reason
                    entry.pop("conflict", None)
                    entry["syncError"] = {"code": reason, "message": _skipped_reason_text(reason)}
                    changed = True

                for item in result["conflicts"]:
                    ref = item["planItemRef"]
                    snap = sent_snaps[ref]
                    entry = shots_map.get(ref)
                    if not _matches_sent_edit(entry, snap["editGen"], snap["requestKey"]):
                        continue
                    entry["conflict"] = {
                        "web": copy.deepcopy(dict(item["web"])),
                        "desk": copy.deepcopy(dict(item["desk"])),
                        "handoffJobId": handoff_job_id,
                    }
                    entry.pop("syncError", None)
                    entry.pop("skippedReason", None)
                    changed = True

            if changed:
                overlay["version"] = int(overlay.get("version") or 1) + 1
                _write_overlay(app, project_id, overlay)
        return just_applied

    if hold_send_locks:
        with _shot_send_locks(Path(app.store.state_dir), project_id, unique_refs):
            return _run_locked()
    return _run_locked()


def _verify_choose_desk_handoff(
    app: StudioApplication,
    asset_index: Mapping[str, JsonValue] | None,
    meta: Mapping[str, JsonValue],
    entry: Mapping[str, JsonValue],
    cur_job_id: str,
) -> tuple[bool, str | None, str | None, str | None]:
    """Verify latest delivered handoff still matches the conflict's shown web side.

    Returns (ok, new_base_binding_id, error_code, error_message).
    """
    conflict = entry.get("conflict")
    if not isinstance(conflict, Mapping) or not isinstance(conflict.get("web"), Mapping):
        return False, None, "no_conflict", "当前这一镜没有待处理的冲突。"
    shown_web = conflict["web"]

    if not meta.get("bindingKnown"):
        return False, None, "refresh_handoff_required", REFRESH_HANDOFF_FOR_DESK_MESSAGE

    cur_bid = meta.get("footageBindingId")
    old_base_bid = entry.get("baseBindingId")
    conflict_job_id = conflict.get("handoffJobId")
    shown_web_bid = shown_web.get("footageBindingId") if "footageBindingId" in shown_web else ...

    if shown_web_bid is not ...:
        if cur_bid != shown_web_bid:
            if cur_job_id == conflict_job_id and cur_bid == old_base_bid:
                return False, None, "refresh_handoff_required", REFRESH_HANDOFF_FOR_DESK_MESSAGE
            return False, None, "web_changed_again", WEB_CHANGED_AGAIN_MESSAGE

    web_psid = shown_web.get("publicSourceId")
    web_start = shown_web.get("startMs")
    web_end = shown_web.get("endMs")
    from_missing_base = bool(conflict.get("fromMissingBase"))
    web_fp_hint = conflict.get("webFingerprint")

    if web_psid is None and from_missing_base and isinstance(web_fp_hint, str):
        own_raw = meta.get("ownFootage")
        if (
            not isinstance(own_raw, Mapping)
            or own_raw.keys() != DESK_OWN_FOOTAGE_KEYS
            or own_raw.get("fingerprint") != web_fp_hint
            or own_raw.get("startMs") != web_start
            or own_raw.get("endMs") != web_end
        ):
            return False, None, "web_changed_again", WEB_CHANGED_AGAIN_MESSAGE
        return True, cur_bid, None, None

    if web_psid is None:
        # Web side has no active clip (cleared or invalidated).
        if meta.get("hasOwnFootage"):
            if cur_job_id == conflict_job_id and cur_bid == old_base_bid and not from_missing_base:
                return False, None, "refresh_handoff_required", REFRESH_HANDOFF_FOR_DESK_MESSAGE
            return False, None, "web_changed_again", WEB_CHANGED_AGAIN_MESSAGE
        if cur_bid is None:
            return True, None, None, None
        if meta.get("footageInvalidReason") is not None and (cur_bid != old_base_bid or shown_web_bid is not ...):
            return True, cur_bid, None, None
        if cur_job_id == conflict_job_id and cur_bid == old_base_bid and not from_missing_base:
            return False, None, "refresh_handoff_required", REFRESH_HANDOFF_FOR_DESK_MESSAGE
        return True, cur_bid, None, None

    # Web side has a specific span: current handoff must carry that exact verified span and a non-null binding id.
    if cur_bid is None:
        if cur_job_id == conflict_job_id and old_base_bid is None and not from_missing_base:
            return False, None, "refresh_handoff_required", REFRESH_HANDOFF_FOR_DESK_MESSAGE
        return False, None, "web_changed_again", WEB_CHANGED_AGAIN_MESSAGE

    if cur_job_id == conflict_job_id and cur_bid == old_base_bid and not from_missing_base:
        return False, None, "refresh_handoff_required", REFRESH_HANDOFF_FOR_DESK_MESSAGE

    own_raw = meta.get("ownFootage")
    if not isinstance(own_raw, Mapping) or own_raw.keys() != DESK_OWN_FOOTAGE_KEYS:
        return False, None, "refresh_handoff_required", REFRESH_HANDOFF_FOR_DESK_MESSAGE
    if own_raw.get("startMs") != web_start or own_raw.get("endMs") != web_end:
        if cur_bid == old_base_bid:
            return False, None, "refresh_handoff_required", REFRESH_HANDOFF_FOR_DESK_MESSAGE
        return False, None, "web_changed_again", WEB_CHANGED_AGAIN_MESSAGE

    w_fp = own_raw.get("fingerprint")
    if not isinstance(w_fp, str) or not TRIP_TEXT_OPEN_FINGERPRINT_PATTERN.fullmatch(w_fp):
        return False, None, "refresh_handoff_required", REFRESH_HANDOFF_FOR_DESK_MESSAGE

    try:
        port = dp.port_for(app)
        resolved_web_psid = _resolve_public_source_id_for_fingerprint(
            app,
            w_fp,
            port=port,
            trip_show_cache={},
        )
    except dp.DeskPortError:
        return False, None, "refresh_handoff_required", REFRESH_HANDOFF_FOR_DESK_MESSAGE

    if resolved_web_psid != web_psid:
        if cur_bid == old_base_bid:
            return False, None, "refresh_handoff_required", REFRESH_HANDOFF_FOR_DESK_MESSAGE
        return False, None, "web_changed_again", WEB_CHANGED_AGAIN_MESSAGE

    return True, cur_bid, None, None


def _overlay_path(app: StudioApplication, project_id: str) -> Path:
    if not isinstance(project_id, str) or not PROJECT_STORE_SAFE_ID.fullmatch(project_id):
        raise ScriptSheetError(422, "project_id_invalid", "项目编号无效。")
    boards_dir = (Path(app.store.state_dir) / OVERLAY_DIRNAME).resolve()
    target = (boards_dir / f"{project_id}.json").resolve()
    if not target.is_relative_to(boards_dir):
        raise ScriptSheetError(422, "project_id_invalid", "项目编号无效。")
    return target


@contextmanager
def overlay_lock(path: Path):
    """Hold thread and cross-process exclusive lock for an overlay JSON file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(".lock")
    with _thread_lock(lock_path), lock_path.open("a+b") as handle:
        _lock_file(handle)
        try:
            yield
        finally:
            _unlock_file(handle)


def _read_overlay(app: StudioApplication, project_id: str) -> JsonRecord | None:
    path = _overlay_path(app, project_id)
    if not path.exists() and not path.is_symlink():
        return None
    if path.is_symlink() or not path.is_file():
        raise ScriptSheetError(503, "board_overlay_unreadable", "分镜素材记录读不出来，请稍后再试。")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError) as exc:
        raise ScriptSheetError(503, "board_overlay_unreadable", "分镜素材记录读不出来，请稍后再试。") from exc
    if not isinstance(data, dict):
        raise ScriptSheetError(503, "board_overlay_unreadable", "分镜素材记录读不出来，请稍后再试。")
    schema = data.get("schema")
    if schema not in (OVERLAY_SCHEMA_V1, OVERLAY_SCHEMA):
        raise ScriptSheetError(503, "board_overlay_unreadable", "分镜素材记录读不出来，请稍后再试。")
    if data.get("projectId") != project_id:
        raise ScriptSheetError(503, "board_overlay_unreadable", "分镜素材记录读不出来，请稍后再试。")
    ver = data.get("version")
    if type(ver) is not int or ver < 1:
        raise ScriptSheetError(503, "board_overlay_unreadable", "分镜素材记录读不出来，请稍后再试。")
    shots = data.get("shots")
    if not isinstance(shots, dict):
        raise ScriptSheetError(503, "board_overlay_unreadable", "分镜素材记录读不出来，请稍后再试。")
    for k, v in shots.items():
        if not isinstance(k, str) or not k.strip() or not isinstance(v, dict):
            raise ScriptSheetError(503, "board_overlay_unreadable", "分镜素材记录读不出来，请稍后再试。")
    if "unmatched" in data:
        unmatched = data.get("unmatched")
        if not isinstance(unmatched, list):
            raise ScriptSheetError(503, "board_overlay_unreadable", "分镜素材记录读不出来，请稍后再试。")
        for item in unmatched:
            if not isinstance(item, dict) or ("entry" in item and not isinstance(item["entry"], dict)):
                raise ScriptSheetError(503, "board_overlay_unreadable", "分镜素材记录读不出来，请稍后再试。")
    if "editGens" in data:
        gens = data.get("editGens")
        if not isinstance(gens, dict) or any(
            not isinstance(k, str) or not k.strip() or type(v) is not int or v < 0
            for k, v in gens.items()
        ):
            raise ScriptSheetError(503, "board_overlay_unreadable", "分镜素材记录读不出来，请稍后再试。")
    return data


def _write_overlay(app: StudioApplication, project_id: str, data: JsonRecord) -> None:
    path = _overlay_path(app, project_id)
    write_json_atomic(path, data, fsync=True, cleanup="always")


def _upstream_handoff(app: StudioApplication, project_id: str) -> tuple[JsonRecord, JsonRecord] | None:
    """Return (context, projection) for delivered projects, None for local, or raise 503 if broken."""
    try:
        delivered = bool(has_delivered_record(app.store, project_id, device_id=None))
    except (ProjectStoreError, OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as exc:
        raise ScriptSheetError(503, "handoff_unreadable", "交稿记录没读到，请稍后再试。") from exc
    if not delivered:
        return None
    context = read_delivered_handoff(app.store, project_id, device_id=None)
    if context is None:
        raise ScriptSheetError(503, "handoff_unreadable", "交稿内容坏了或读不出来，请稍后再试。")
    projection = handoff_projection(context)
    if projection is None:
        raise ScriptSheetError(503, "handoff_unreadable", "交稿内容坏了或读不出来，请稍后再试。")
    return context, projection


def _read_script_segments(
    app: StudioApplication,
    project: JsonRecord,
    *,
    is_upstream: bool,
    script_sheet: JsonRecord | None = None,
) -> tuple[list[JsonRecord], int]:
    if isinstance(script_sheet, dict) and isinstance(script_sheet.get("script"), dict):
        segs = script_sheet["script"].get("segments")
        if isinstance(segs, list):
            return segs, int(script_sheet.get("version") or project["documents"][SCRIPT_DOC]["version"])
    if is_upstream:
        from importlib import import_module

        desk_sheet = import_module("studio.script_sheet.desk_sheet")
        source = desk_sheet.open_source(app, project["id"])
        if source is not None:
            data = source.read(page="script")
            script_part = data.get("script") if isinstance(data, dict) else None
            segs = script_part.get("segments") if isinstance(script_part, dict) else None
            if isinstance(segs, list):
                return segs, int(data.get("version") or 1)
    doc = project["documents"][SCRIPT_DOC]
    return split_blocks(doc["blocks"]), int(doc["version"])


def _compute_segment_state(
    *,
    narration: str,
    link: JsonRecord | None,
    script_segments: list[JsonRecord],
) -> tuple[list[str], bool, str | None, str | None, int | None]:
    """Return (segmentIds, due, nextNarration, note, dueFromVersion)."""
    seg_by_id = {str(s["id"]): str(s.get("text") or "").strip() for s in script_segments}
    link_segs = link.get("segments") if isinstance(link, dict) else None
    if isinstance(link_segs, list):
        seg_ids: list[str] = []
        changed = False
        next_parts: list[str] = []
        for entry in link_segs:
            if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
                continue
            sid = entry["id"]
            seg_ids.append(sid)
            if sid not in seg_by_id:
                changed = True
            else:
                current_text = seg_by_id[sid]
                next_parts.append(current_text)
                if _text_digest(current_text) != entry.get("digest"):
                    changed = True
        if changed:
            from_ver = link.get("scriptVersion") if isinstance(link.get("scriptVersion"), int) else None
            return seg_ids, True, "".join(next_parts), None, from_ver
        return seg_ids, False, None, None, None

    norm = str(narration or "").strip()
    if not norm:
        return [], False, None, None, None
    matches = [str(s["id"]) for s in script_segments if str(s.get("text") or "").strip() == norm]
    if len(matches) == 1:
        return matches, False, None, None, None
    return [], False, None, UNMATCHED_MESSAGE, None


def _is_placeholder_block(block: JsonRecord) -> bool:
    return not str(block.get("body") or "").strip() and not isinstance(block.get("link"), dict)


def _read_local_board(
    app: StudioApplication,
    project: JsonRecord,
    *,
    script_segments: list[JsonRecord],
    script_version: int,
    asset_index: JsonRecord | None,
) -> JsonRecord:
    doc = project["documents"][BOARD_DOC]
    doc_version = int(doc["version"])
    shots: list[dict[str, Any]] = []
    missing: list[int] = []
    due: list[int] = []
    due_versions: list[int] = []

    no = 0
    for block in doc.get("blocks", []):
        if _is_placeholder_block(block):
            continue
        no += 1
        parsed = _parse_body(block.get("body") or "")
        fields = parsed["fields"]
        link = block.get("link") if isinstance(block.get("link"), dict) else None
        seg_ids, is_due, next_narration, match_note, from_ver = _compute_segment_state(
            narration=fields["narration"],
            link=link,
            script_segments=script_segments,
        )
        asset, asset_lost, asset_note, _ = _resolve_asset(link.get("asset") if link else None, asset_index)
        if asset is None:
            missing.append(no)
        if is_due:
            due.append(no)
            if from_ver is not None:
                due_versions.append(from_ver)
        shot: dict[str, Any] = {
            "no": no,
            "id": str(block["id"]),
            "seconds": fields["seconds"],
            "title": str(block.get("title") or ""),
            "visual": fields["visual"],
            "narration": fields["narration"],
            "segmentIds": seg_ids,
            "nextNarration": next_narration,
            "due": is_due,
            "asset": asset,
            "selectedSpan": _valid_span_dict(asset) or _valid_span_dict(link.get("asset") if link else None),
            "image": None,
            "reshoot": bool(link.get("reshoot", False)) if link else False,
            "screenText": fields["screenText"],
            "sound": fields["sound"],
            "unread": parsed["unread"],
        }
        if asset_lost:
            shot["assetMissing"] = True
            shot["note"] = asset_note
        elif match_note:
            shot["note"] = match_note
        shots.append(shot)

    follows_script = min(due_versions) if due_versions else script_version
    return {
        "version": doc_version,
        "followsScript": follows_script,
        "seconds": _sum_seconds(shots),
        "missing": missing,
        "due": due,
        "shots": shots,
    }


def _read_upstream_board(
    app: StudioApplication,
    project: JsonRecord,
    context: JsonRecord,
    projection: JsonRecord,
    *,
    script_segments: list[JsonRecord],
    script_version: int,
    asset_index: JsonRecord | None,
    just_applied: Mapping[str, tuple[JsonRecord, str]] | None = None,
) -> JsonRecord:
    parsed = _parse_handoff_shots(context, projection)
    uses_refs = parsed["usesPlanItemRefs"]
    cur_job_id = str(context["identity"]["jobId"])
    overlay = _ensure_overlay_ready(app, project["id"], context, parsed)
    media_roots = _media_lookup_roots(app)

    # One-pass reconciliation for v2 overlays: clear caught-up markers, converge newer handoffs,
    # promote missing-base manual edits to two-sided conflicts, and bump version on handoff change.
    if uses_refs and overlay is not None and overlay.get("schema") == OVERLAY_SCHEMA:
        cleanup_confirmed: list[str] = []
        cleanup_adopted: list[str] = []
        cleanup_converged: list[tuple[str, int, Any]] = []
        promote_missing_base: list[tuple[str, int, Any, dict[str, Any]]] = []
        handoff_changed = overlay.get("handoffJobId") != cur_job_id
        port_holder: list[Any] = []
        trip_show_cache: dict[str, dict[str, Any] | None] = {}
        shots_map = overlay.get("shots") or {}

        for meta in parsed["shots"]:
            ref = meta["planItemRef"]
            if ref is None:
                continue
            ov = shots_map.get(ref)
            if not isinstance(ov, Mapping):
                continue
            conf_bid = ov.get("confirmedBindingId")
            conf_job = ov.get("confirmedHandoffJobId")
            conf_sup = ov.get("confirmedSupersededBindingIds")
            if conf_bid is not None:
                is_superseded_snapshot = isinstance(conf_sup, list) and meta.get("footageBindingId") in conf_sup
                if (meta["bindingKnown"] and meta["footageBindingId"] == conf_bid) or (
                    conf_job is not None and cur_job_id != conf_job and not is_superseded_snapshot
                ):
                    cleanup_confirmed.append(ref)
            adopted = ov.get("adoptedWeb")
            if isinstance(adopted, Mapping):
                ad_bid = adopted.get("bindingId")
                ad_job = adopted.get("handoffJobId")
                if (isinstance(ad_bid, str) and meta["bindingKnown"] and meta["footageBindingId"] == ad_bid) or (
                    isinstance(ad_job, str) and cur_job_id != ad_job
                ):
                    cleanup_adopted.append(ref)
            if (
                "asset" in ov
                and ov.get("asset") is not None
                and ov.get("assetOrigin") == "manual"
                and not ov.get("baseBindingKnown")
                and not ov.get("conflict")
                and meta["bindingKnown"]
            ):
                conflict_obj = _build_missing_base_conflict(
                    app,
                    asset_index,
                    meta,
                    ov,
                    cur_job_id,
                    port_holder=port_holder,
                    trip_show_cache=trip_show_cache,
                )
                promote_missing_base.append((ref, int(ov.get("editGen") or 0), ov.get("requestKey"), conflict_obj))
            if (
                "asset" in ov
                and ov.get("asset") is not None
                and ov.get("assetOrigin") == "manual"
                and (ov.get("pendingWriteback") or ov.get("conflict"))
                and meta["bindingKnown"]
                and ov.get("baseBindingKnown")
                and _snapshot_is_newer_than_baseline(ov, cur_job_id, meta)
                and meta["footageBindingId"] != ov.get("baseBindingId")
                and meta["hasOwnFootage"]
                and meta["rawInvalidReason"] is None
            ):
                if _try_verified_same_span(
                    app,
                    asset_index,
                    ov,
                    meta["ownFootage"],
                    port_holder=port_holder,
                    trip_show_cache=trip_show_cache,
                ):
                    cleanup_converged.append((ref, int(ov.get("editGen") or 0), ov.get("requestKey")))

        if cleanup_confirmed or cleanup_adopted or cleanup_converged or promote_missing_base or handoff_changed:
            overlay_path = _overlay_path(app, project["id"])
            with overlay_lock(overlay_path):
                fresh = _read_overlay(app, project["id"])
                if fresh is not None and fresh.get("schema") == OVERLAY_SCHEMA:
                    f_shots = fresh["shots"]
                    mutated = False
                    for ref in cleanup_confirmed:
                        entry = f_shots.get(ref)
                        if isinstance(entry, dict) and any(k in entry for k in _CONFIRMED_WRITEBACK_KEYS):
                            _clear_confirmed_fields(entry)
                            if _entry_is_empty(entry):
                                f_shots.pop(ref, None)
                            mutated = True
                    for ref in cleanup_adopted:
                        entry = f_shots.get(ref)
                        if isinstance(entry, dict) and "adoptedWeb" in entry:
                            entry.pop("adoptedWeb", None)
                            if _entry_is_empty(entry):
                                f_shots.pop(ref, None)
                            mutated = True
                    for ref, expected_gen, expected_key, conflict_obj in promote_missing_base:
                        entry = f_shots.get(ref)
                        if _matches_sent_edit(entry, expected_gen, expected_key) and not entry.get("baseBindingKnown") and not entry.get("conflict"):
                            entry["conflict"] = conflict_obj
                            entry.pop("syncError", None)
                            entry.pop("skippedReason", None)
                            mutated = True
                    for ref, expected_gen, expected_key in cleanup_converged:
                        entry = f_shots.get(ref)
                        if _matches_sent_edit(entry, expected_gen, expected_key):
                            _clear_asset_override_fields(entry)
                            if _entry_is_empty(entry):
                                f_shots.pop(ref, None)
                            mutated = True
                    if fresh.get("handoffJobId") != cur_job_id:
                        fresh["handoffJobId"] = cur_job_id
                        mutated = True
                    if mutated:
                        fresh["version"] = int(fresh.get("version") or 1) + 1
                        _write_overlay(app, project["id"], fresh)
                    overlay = fresh

    overlay_shots = overlay["shots"] if overlay else {}
    board_version = int(overlay.get("version") or 1) if overlay else int(projection.get("revision") or 1)
    applied_map = just_applied or {}

    shots: list[dict[str, Any]] = []
    missing: list[int] = []
    due: list[int] = []
    due_versions: list[int] = []

    for meta in parsed["shots"]:
        no = meta["no"]
        row = meta["row"]
        sid = meta["shotId"]
        ref = meta["planItemRef"]
        ov_key = ref if uses_refs else sid
        ov = overlay_shots.get(ov_key) if (ov_key is not None and isinstance(overlay_shots.get(ov_key), dict)) else {}

        base_seconds = round(float(row["endSeconds"]) - float(row["startSeconds"]), 1)
        seconds = round(float(ov["seconds"]), 1) if isinstance(ov.get("seconds"), (int, float)) and not isinstance(ov.get("seconds"), bool) else base_seconds
        narration = str(ov["narration"]) if isinstance(ov.get("narration"), str) else str(row.get("dialogue") or "")
        visual = str(row.get("visual") or "")
        image_obj = row.get("image")
        image_url = image_obj.get("url") if isinstance(image_obj, dict) else None
        link_for_match = {"segments": ov["segments"], "scriptVersion": ov.get("scriptVersion")} if isinstance(ov.get("segments"), list) else None
        seg_ids, is_due, next_narration, match_note, from_ver = _compute_segment_state(
            narration=narration,
            link=link_for_match,
            script_segments=script_segments,
        )

        # Always resolve web selection first (no unconditional local-wins).
        web_asset, web_note, web_reason, web_trim = _resolve_desk_own_footage(
            meta["ownFootage"],
            asset_index,
            shot_id=sid,
            app=app,
            media_roots=media_roots,
            invalid_reason=meta["rawInvalidReason"],
        )

        asset: dict[str, Any] | None = None
        selected_span: dict[str, int] | None = None
        asset_lost = False
        asset_note: str | None = None
        desk_note: str | None = None
        footage_reason: str | None = None
        footage_trim: dict[str, Any] | None = None
        sync_status: str | None = None
        sync_note: str | None = None
        conflict_view: dict[str, Any] | None = None
        sync_error: dict[str, Any] | None = None
        effective_binding_id: str | None = meta["footageBindingId"]

        if ref is not None and ref in applied_map:
            applied_asset, applied_bid = applied_map[ref]
            asset, asset_lost, asset_note, footage_reason = _resolve_asset(
                applied_asset,
                asset_index,
                app=app,
                media_roots=media_roots,
            )
            selected_span = _valid_span_dict(applied_asset)
            effective_binding_id = applied_bid
            sync_status = "synced"
        elif "asset" in ov:
            if ov.get("asset") is None:
                asset, asset_lost, asset_note = None, False, None
                selected_span = None
                if uses_refs:
                    sync_status = "local_cleared"
            else:
                asset, asset_lost, asset_note, _ = _resolve_asset(ov.get("asset"), asset_index)
                selected_span = _valid_span_dict(ov.get("asset"))
                if uses_refs:
                    if isinstance(ov.get("conflict"), Mapping):
                        sync_status = "conflict"
                        conflict_view = {
                            "web": copy.deepcopy(dict(ov["conflict"]["web"])),
                            "desk": copy.deepcopy(dict(ov["conflict"]["desk"])),
                        }
                        if isinstance(ov.get("syncError"), Mapping):
                            sync_error = copy.deepcopy(dict(ov["syncError"]))
                            sync_note = str(sync_error.get("message") or "") or None
                    elif ov.get("needsConfirmation"):
                        sync_status = "needs_confirm"
                    elif (
                        ov.get("pendingWriteback")
                        and meta["bindingKnown"]
                        and ov.get("baseBindingKnown")
                        and _snapshot_is_newer_than_baseline(ov, cur_job_id, meta)
                        and meta["footageBindingId"] != ov.get("baseBindingId")
                    ):
                        sync_status = "conflict_pending"
                        sync_note = REHANDOFF_DIVERGED_MESSAGE
                        if isinstance(ov.get("syncError"), Mapping):
                            sync_error = copy.deepcopy(dict(ov["syncError"]))
                    elif isinstance(ov.get("skippedReason"), str) and ov["skippedReason"]:
                        sync_status = "skipped"
                        if isinstance(ov.get("syncError"), Mapping):
                            sync_error = copy.deepcopy(dict(ov["syncError"]))
                        else:
                            sync_error = {
                                "code": ov["skippedReason"],
                                "message": _skipped_reason_text(ov["skippedReason"]),
                            }
                        sync_note = str(sync_error.get("message") or "") or None
                    elif isinstance(ov.get("syncError"), Mapping):
                        sync_status = "error"
                        sync_error = copy.deepcopy(dict(ov["syncError"]))
                        sync_note = str(sync_error.get("message") or "") or None
                    elif ov.get("pendingWriteback"):
                        sync_status = "pending"
        elif uses_refs and isinstance(ov.get("adoptedWeb"), Mapping):
            adopted = ov["adoptedWeb"]
            asset, desk_note, footage_reason, selected_span, footage_trim = _resolve_adopted_web_side(
                adopted,
                asset_index,
                app=app,
                media_roots=media_roots,
            )
            if isinstance(adopted.get("bindingId"), str):
                effective_binding_id = adopted["bindingId"]
            elif isinstance(adopted.get("side"), Mapping) and adopted["side"].get("publicSourceId") is None:
                effective_binding_id = None
        elif uses_refs and ov.get("confirmedBindingId"):
            # Confirmed writeback on frozen snapshot: keep confirmed local asset until new handoff arrives.
            conf_asset = ov.get("confirmedAsset")
            asset, asset_lost, asset_note, footage_reason = _resolve_asset(
                conf_asset,
                asset_index,
                app=app,
                media_roots=media_roots,
            )
            selected_span = _valid_span_dict(conf_asset)
            effective_binding_id = str(ov["confirmedBindingId"])
            sync_status = "synced"
        else:
            asset = web_asset
            desk_note = web_note
            footage_reason = web_reason
            footage_trim = web_trim
            if web_reason != "invalid":
                selected_span = _valid_span_dict(web_asset) or _valid_span_dict(meta["ownFootage"])

        if asset is None:
            missing.append(no)
        if is_due:
            due.append(no)
            if from_ver is not None:
                due_versions.append(from_ver)
        shot: dict[str, Any] = {
            "no": no,
            "id": sid,
            "seconds": seconds,
            "title": visual,
            "visual": visual,
            "narration": narration,
            "segmentIds": seg_ids,
            "nextNarration": next_narration,
            "due": is_due,
            "asset": asset,
            "selectedSpan": selected_span,
            "image": image_url,
            "reshoot": bool(ov.get("reshoot", False)),
            "screenText": str(row.get("subtitle") or ""),
            "sound": str(row.get("audio") or ""),
            "unread": [],
            "planItemRef": ref,
            "footageBindingId": effective_binding_id,
            "footageInvalidReason": meta["footageInvalidReason"],
            "footageReason": footage_reason,
            "syncStatus": sync_status,
            "conflict": conflict_view,
            "syncError": sync_error,
        }
        if footage_reason == "out_of_range" and footage_trim is not None:
            shot["footageTrim"] = footage_trim
        if asset_lost:
            shot["assetMissing"] = True
            shot["note"] = asset_note
        elif sync_note:
            shot["note"] = sync_note
        elif desk_note:
            shot["note"] = desk_note
        elif match_note:
            shot["note"] = match_note
        shots.append(shot)

    unmatched_view: list[dict[str, Any]] = []
    if uses_refs and overlay is not None and overlay.get("schema") == OVERLAY_SCHEMA:
        for item in overlay.get("unmatched") or []:
            if isinstance(item, Mapping):
                unmatched_view.append(_unmatched_item_view(item))
        for stored_ref, stored_entry in (overlay.get("shots") or {}).items():
            if stored_ref not in parsed["byRef"] and isinstance(stored_entry, Mapping):
                unmatched_view.append(_unmatched_item_view({
                    "legacyKey": stored_ref,
                    "reason": "shot_missing",
                    "reasonText": _UNMATCHED_REASON_MESSAGES["shot_missing"],
                    "handoffJobId": overlay.get("handoffJobId"),
                    "shotNo": None,
                    "entry": stored_entry,
                }))

    follows_script = min(due_versions) if due_versions else script_version
    return {
        "version": board_version,
        "followsScript": follows_script,
        "seconds": _sum_seconds(shots),
        "missing": missing,
        "due": due,
        "shots": shots,
        "handoffJobId": cur_job_id,
        "unmatched": unmatched_view,
    }


def read_shots(
    app: StudioApplication,
    project_id: str,
    *,
    project: JsonRecord | None = None,
    script_sheet: JsonRecord | None = None,
    _just_applied: Mapping[str, tuple[JsonRecord, str]] | None = None,
) -> JsonRecord:
    proj = project if project is not None else _load_project(app, project_id)
    upstream = _upstream_handoff(app, proj["id"])
    asset_index = _load_asset_index(app)
    script_segments, script_version = _read_script_segments(
        app, proj, is_upstream=upstream is not None, script_sheet=script_sheet,
    )
    if upstream is not None:
        context, projection = upstream
        return _read_upstream_board(
            app, proj, context, projection,
            script_segments=script_segments,
            script_version=script_version,
            asset_index=asset_index,
            just_applied=_just_applied,
        )
    return _read_local_board(
        app, proj,
        script_segments=script_segments,
        script_version=script_version,
        asset_index=asset_index,
    )


def _read_shots_with_proposals(
    app: StudioApplication,
    project: JsonRecord,
    *,
    sheet: JsonRecord | None = None,
    script_sheet: JsonRecord | None = None,
    _just_applied: Mapping[str, tuple[JsonRecord, str]] | None = None,
) -> JsonRecord:
    board = read_shots(
        app,
        project["id"],
        project=project,
        script_sheet=script_sheet,
        _just_applied=_just_applied,
    )
    target = sheet if isinstance(sheet, dict) else {}
    target["board"] = board
    from studio.script_sheet import ai as script_ai

    script_ai.attach_table_proposals(app, project, "board", target)
    return target["board"]


def _remove_unmatched_entry(overlay: JsonRecord, legacy_key: str, active_refs: set[str]) -> JsonRecord | None:
    unmatched = overlay.get("unmatched")
    if isinstance(unmatched, list):
        for idx, item in enumerate(unmatched):
            if isinstance(item, Mapping) and item.get("legacyKey") == legacy_key:
                removed = unmatched.pop(idx)
                return copy.deepcopy(dict(removed.get("entry") or {}))
    shots_map = overlay.get("shots")
    if isinstance(shots_map, dict) and legacy_key in shots_map and legacy_key not in active_refs:
        removed_entry = shots_map.pop(legacy_key)
        return copy.deepcopy(dict(removed_entry)) if isinstance(removed_entry, Mapping) else {}
    return None


def _effective_overlay_version(overlay: Mapping[str, JsonValue], cur_job_id: str) -> int:
    base = int(overlay.get("version") or 1)
    if overlay.get("schema") == OVERLAY_SCHEMA and overlay.get("handoffJobId") != cur_job_id:
        return base + 1
    return base


def _require_handoff_job_id(handoff_job_id: str | None, cur_job_id: str) -> None:
    if not isinstance(handoff_job_id, str) or not handoff_job_id.strip():
        raise ScriptSheetError(409, "handoff_changed", "缺少交接编号，请重新读取分镜。")
    if handoff_job_id != cur_job_id:
        raise ScriptSheetError(409, "handoff_changed", "交接已更新，请重新读取分镜。")


def _require_plan_item_ref(plan_item_ref: str | None, target_ref: str | None) -> str:
    if target_ref is None:
        raise ScriptSheetError(409, "shot_ref_missing", "这一镜缺少分镜行号，请先在策划台重新交接。")
    if not isinstance(plan_item_ref, str) or not plan_item_ref.strip():
        raise ScriptSheetError(409, "shot_ref_mismatch", "缺少分镜行号，请重新读取后再操作。")
    if plan_item_ref != target_ref:
        raise ScriptSheetError(409, "shot_ref_mismatch", "分镜顺序已变化，请重新读取后再操作。")
    return target_ref


def write_shot(
    app: StudioApplication,
    project_id: str,
    shot_id: str,
    change: JsonRecord | None = None,
    *,
    base_version: int,
    actor: str = "user",
    plan_item_ref: str | None = None,
    handoff_job_id: str | None = None,
    action: str | None = None,
    legacy_key: str | None = None,
    source: str = "manual",
) -> JsonRecord:
    if action is not None and change is not None:
        raise ScriptSheetError(400, "invalid_parameters", "操作和改动内容不能同时提交。")
    if action is None and (not isinstance(change, dict) or not change):
        raise ScriptSheetError(400, "invalid_parameters", "改动内容不能为空。")
    if action is not None and (not isinstance(action, str) or action not in _SHOT_ACTIONS):
        raise ScriptSheetError(400, "invalid_parameters", "不支持的分镜操作。")
    if change is not None:
        unknown = set(change) - set(WRITABLE_FIELDS)
        if unknown:
            raise ScriptSheetError(400, "invalid_parameters", "分镜里没有这个字段。")
    if isinstance(base_version, bool) or not isinstance(base_version, int) or base_version < 1:
        raise ScriptSheetError(422, "version_invalid", "版本号必须是正整数。")
    if source != "manual":
        raise ScriptSheetError(403, "manual_source_required", "自动匹配的结果不能覆盖分镜选段，也不能直接写回策划台。")

    proj = _load_project(app, project_id)
    upstream = _upstream_handoff(app, proj["id"])
    if upstream is not None:
        if action is not None and actor != "user":
            raise ScriptSheetError(403, "manual_source_required", "只有人工操作才能处理分镜选段冲突或重试。")
        if change is not None and "asset" in change and actor != "user":
            raise ScriptSheetError(403, "manual_source_required", "自动匹配的结果不能覆盖分镜选段，也不能直接写回策划台。")

        context_pre, projection_pre = upstream
        parsed_pre = _parse_handoff_shots(context_pre, projection_pre)
        pre_job_id = str(context_pre["identity"]["jobId"])

        if parsed_pre["usesPlanItemRefs"]:
            _require_handoff_job_id(handoff_job_id, pre_job_id)
            if action != "dismiss_unmatched":
                pre_meta_chk = parsed_pre["byShotId"].get(shot_id)
                if pre_meta_chk is None:
                    raise ScriptSheetError(404, "shot_not_found", "没找到这一镜。")
                _require_plan_item_ref(plan_item_ref, pre_meta_chk["planItemRef"])

        if change is not None and any(field in change for field in TEXT_FIELDS):
            raise ScriptSheetError(423, "upstream_owned", "文字在策划台改，这里只能换素材或记补拍。")

        # Pre-check migration if needed before locking for write.
        _ensure_overlay_ready(app, proj["id"], context_pre, parsed_pre)

        overlay_path = _overlay_path(app, proj["id"])

        # Handle action branches on upstream projects.
        if action is not None:
            if not parsed_pre["usesPlanItemRefs"]:
                raise ScriptSheetError(409, "handoff_ref_required", "请先刷新策划台交接后再操作。")
            if action == "dismiss_unmatched":
                if not isinstance(legacy_key, str) or not legacy_key.strip():
                    raise ScriptSheetError(400, "invalid_parameters", "缺少待核对条目的原镜号。")
                with overlay_lock(overlay_path):
                    up_now = _upstream_handoff(app, proj["id"])
                    if up_now is None:
                        raise ScriptSheetError(409, "version_conflict", "分镜状态已变化，请重新读取。")
                    ctx_now, proj_now = up_now
                    parsed_now = _parse_handoff_shots(ctx_now, proj_now)
                    cur_job_id = str(ctx_now["identity"]["jobId"])
                    _require_handoff_job_id(handoff_job_id, cur_job_id)
                    if plan_item_ref is not None:
                        meta_chk = parsed_now["byShotId"].get(shot_id)
                        if meta_chk is not None and meta_chk["planItemRef"] != plan_item_ref:
                            raise ScriptSheetError(409, "shot_ref_mismatch", "分镜顺序已变化，请重新读取后再操作。")
                    overlay = _read_overlay(app, proj["id"])
                    if overlay is None or _effective_overlay_version(overlay, cur_job_id) != base_version:
                        raise ScriptSheetError(409, "version_conflict", "分镜版本已变化，请重新读取。")
                    removed = _remove_unmatched_entry(overlay, legacy_key, set(parsed_now["byRef"].keys()))
                    if removed is None:
                        raise ScriptSheetError(404, "unmatched_not_found", "没找到这条待核对记录。")
                    overlay["handoffJobId"] = cur_job_id
                    overlay["version"] = base_version + 1
                    _write_overlay(app, proj["id"], overlay)
                return _read_shots_with_proposals(app, proj)

            if action == "reassign_unmatched":
                if not isinstance(legacy_key, str) or not legacy_key.strip():
                    raise ScriptSheetError(400, "invalid_parameters", "缺少待核对条目的原镜号。")
                with overlay_lock(overlay_path):
                    up_now = _upstream_handoff(app, proj["id"])
                    if up_now is None:
                        raise ScriptSheetError(409, "version_conflict", "分镜状态已变化，请重新读取。")
                    ctx_now, proj_now = up_now
                    parsed_now = _parse_handoff_shots(ctx_now, proj_now)
                    cur_job_id = str(ctx_now["identity"]["jobId"])
                    _require_handoff_job_id(handoff_job_id, cur_job_id)
                    meta = parsed_now["byShotId"].get(shot_id)
                    if meta is None:
                        raise ScriptSheetError(404, "shot_not_found", "没找到这一镜。")
                    target_ref = _require_plan_item_ref(plan_item_ref, meta["planItemRef"])
                    overlay = _read_overlay(app, proj["id"])
                    if overlay is None or _effective_overlay_version(overlay, cur_job_id) != base_version:
                        raise ScriptSheetError(409, "version_conflict", "分镜版本已变化，请重新读取。")
                    removed_entry = _remove_unmatched_entry(overlay, legacy_key, set(parsed_now["byRef"].keys()))
                    if removed_entry is None:
                        raise ScriptSheetError(404, "unmatched_not_found", "没找到这条待核对记录。")
                    target_entry = dict(overlay["shots"].get(target_ref) or {})
                    for keep_key in ("reshoot", "segments", "narration", "seconds", "scriptVersion"):
                        if keep_key in removed_entry:
                            target_entry[keep_key] = removed_entry[keep_key]
                    if "asset" in removed_entry:
                        if removed_entry["asset"] is None:
                            _clear_asset_override_fields(target_entry)
                            target_entry.pop("adoptedWeb", None)
                            target_entry["asset"] = None
                            target_entry["assetOrigin"] = "manual"
                            target_entry["clearedLocally"] = True
                            target_entry["pendingWriteback"] = False
                            target_entry["editGen"] = _next_edit_gen(overlay, target_ref, target_entry)
                        else:
                            _clear_asset_override_fields(target_entry)
                            target_entry.pop("adoptedWeb", None)
                            target_entry["asset"] = _normalize_asset(removed_entry["asset"])
                            target_entry["assetOrigin"] = "legacy_migrated"
                            target_entry["baseBindingId"] = None
                            target_entry["baseBindingKnown"] = False
                            target_entry["pendingWriteback"] = False
                            target_entry["needsConfirmation"] = True
                            target_entry["editGen"] = _next_edit_gen(overlay, target_ref, target_entry)
                    overlay["shots"][target_ref] = target_entry
                    overlay["handoffJobId"] = cur_job_id
                    overlay["version"] = base_version + 1
                    _write_overlay(app, proj["id"], overlay)
                return _read_shots_with_proposals(app, proj)

            # Resolve target planItemRef before taking per-shot send lock for choose_web / choose_desk / retry.
            pre_meta = parsed_pre["byShotId"].get(shot_id)
            if pre_meta is None:
                raise ScriptSheetError(404, "shot_not_found", "没找到这一镜。")
            lock_ref = _require_plan_item_ref(plan_item_ref, pre_meta["planItemRef"])

            if action == "choose_web":
                with _shot_send_locks(Path(app.store.state_dir), proj["id"], [lock_ref]):
                    with overlay_lock(overlay_path):
                        up_now = _upstream_handoff(app, proj["id"])
                        if up_now is None:
                            raise ScriptSheetError(409, "version_conflict", "分镜状态已变化，请重新读取。")
                        ctx_now, proj_now = up_now
                        parsed_now = _parse_handoff_shots(ctx_now, proj_now)
                        cur_job_id = str(ctx_now["identity"]["jobId"])
                        _require_handoff_job_id(handoff_job_id, cur_job_id)
                        meta = parsed_now["byShotId"].get(shot_id)
                        if meta is None or meta["planItemRef"] != lock_ref:
                            raise ScriptSheetError(409, "shot_ref_mismatch", "分镜顺序已变化，请重新读取后再操作。")
                        overlay = _read_overlay(app, proj["id"]) or {
                            "schema": OVERLAY_SCHEMA,
                            "projectId": proj["id"],
                            "handoffJobId": cur_job_id,
                            "version": int(proj_now.get("revision") or 1),
                            "shots": {},
                            "unmatched": [],
                            "editGens": {},
                        }
                        if _effective_overlay_version(overlay, cur_job_id) != base_version:
                            raise ScriptSheetError(409, "version_conflict", "分镜版本已变化，请重新读取。")
                        entry = dict(overlay["shots"].get(lock_ref) or {})
                        prev_conflict = entry.get("conflict")
                        adopted_web: dict[str, Any] | None = None
                        if isinstance(prev_conflict, Mapping) and isinstance(prev_conflict.get("web"), Mapping):
                            web_side = copy.deepcopy(dict(prev_conflict["web"]))
                            ad_bid = (
                                web_side.get("footageBindingId")
                                if isinstance(web_side.get("footageBindingId"), str)
                                else None
                            )
                            adopted_web = {
                                "side": web_side,
                                "handoffJobId": cur_job_id,
                                "bindingId": ad_bid,
                            }
                            if isinstance(prev_conflict.get("webFingerprint"), str):
                                adopted_web["fingerprint"] = prev_conflict["webFingerprint"]
                        _clear_asset_override_fields(entry)
                        _clear_confirmed_fields(entry)
                        next_gen = _next_edit_gen(overlay, lock_ref, entry)
                        if adopted_web is not None:
                            entry["adoptedWeb"] = adopted_web
                            entry["editGen"] = next_gen
                            overlay["shots"][lock_ref] = entry
                        elif _entry_is_empty(entry):
                            overlay["shots"].pop(lock_ref, None)
                        else:
                            entry["editGen"] = next_gen
                            overlay["shots"][lock_ref] = entry
                        overlay["handoffJobId"] = cur_job_id
                        overlay["version"] = base_version + 1
                        _write_overlay(app, proj["id"], overlay)
                return _read_shots_with_proposals(app, proj)

            if action == "choose_desk":
                asset_index = _load_asset_index(app)
                just_applied: dict[str, tuple[dict[str, Any], str]] = {}
                with _shot_send_locks(Path(app.store.state_dir), proj["id"], [lock_ref]):
                    # Step 1: validate and snapshot under overlay_lock without running external CLI.
                    with overlay_lock(overlay_path):
                        up_now = _upstream_handoff(app, proj["id"])
                        if up_now is None:
                            raise ScriptSheetError(409, "version_conflict", "分镜状态已变化，请重新读取。")
                        ctx_now, proj_now = up_now
                        parsed_now = _parse_handoff_shots(ctx_now, proj_now)
                        cur_job_id = str(ctx_now["identity"]["jobId"])
                        _require_handoff_job_id(handoff_job_id, cur_job_id)
                        meta_snap = parsed_now["byShotId"].get(shot_id)
                        if meta_snap is None or meta_snap["planItemRef"] != lock_ref:
                            raise ScriptSheetError(409, "shot_ref_mismatch", "分镜顺序已变化，请重新读取后再操作。")
                        overlay_snap = _read_overlay(app, proj["id"])
                        if overlay_snap is None or _effective_overlay_version(overlay_snap, cur_job_id) != base_version:
                            raise ScriptSheetError(409, "version_conflict", "分镜版本已变化，请重新读取。")
                        entry_snap = copy.deepcopy(dict(overlay_snap["shots"].get(lock_ref) or {}))
                        if entry_snap.get("asset") is None:
                            raise ScriptSheetError(409, "no_local_candidate", "这一镜没有可重发的电脑端选段。")

                    # Step 2: verify current handoff web segment outside overlay_lock.
                    ok_verify, new_base_bid, err_code, err_msg = _verify_choose_desk_handoff(
                        app, asset_index, meta_snap, entry_snap, cur_job_id,
                    )

                    # Step 3: re-check version and commit state transition under overlay_lock.
                    should_send = False
                    send_job_id: str | None = None
                    with overlay_lock(overlay_path):
                        up_commit = _upstream_handoff(app, proj["id"])
                        if up_commit is None:
                            raise ScriptSheetError(409, "version_conflict", "分镜状态已变化，请重新读取。")
                        ctx_commit, proj_commit = up_commit
                        commit_job_id = str(ctx_commit["identity"]["jobId"])
                        if commit_job_id != cur_job_id:
                            raise ScriptSheetError(409, "handoff_changed", "交接已更新，请重新读取分镜。")
                        parsed_commit = _parse_handoff_shots(ctx_commit, proj_commit)
                        meta_commit = parsed_commit["byShotId"].get(shot_id)
                        if meta_commit is None or meta_commit["planItemRef"] != lock_ref:
                            raise ScriptSheetError(409, "shot_ref_mismatch", "分镜顺序已变化，请重新读取后再操作。")
                        overlay = _read_overlay(app, proj["id"])
                        if overlay is None or _effective_overlay_version(overlay, commit_job_id) != base_version:
                            raise ScriptSheetError(409, "version_conflict", "分镜版本已变化，请重新读取。")
                        entry = dict(overlay["shots"].get(lock_ref) or {})
                        if entry.get("asset") is None:
                            raise ScriptSheetError(409, "no_local_candidate", "这一镜没有可重发的电脑端选段。")
                        if not ok_verify:
                            entry["syncError"] = {
                                "code": err_code or "refresh_handoff_required",
                                "message": err_msg or REFRESH_HANDOFF_FOR_DESK_MESSAGE,
                            }
                            overlay["shots"][lock_ref] = entry
                            overlay["handoffJobId"] = commit_job_id
                            overlay["version"] = base_version + 1
                            _write_overlay(app, proj["id"], overlay)
                        else:
                            entry["assetOrigin"] = "manual"
                            entry["baseBindingId"] = new_base_bid
                            entry["baseBindingKnown"] = True
                            entry["baseHandoffJobId"] = commit_job_id
                            entry["pendingWriteback"] = True
                            entry["requestKey"] = secrets.token_hex(16)
                            entry["editGen"] = _next_edit_gen(overlay, lock_ref, entry)
                            entry.pop("supersededBindingIds", None)
                            entry.pop("adoptedWeb", None)
                            entry.pop("syncError", None)
                            entry.pop("skippedReason", None)
                            entry.pop("needsConfirmation", None)
                            overlay["shots"][lock_ref] = entry
                            overlay["handoffJobId"] = commit_job_id
                            overlay["version"] = base_version + 1
                            _write_overlay(app, proj["id"], overlay)
                            should_send = True
                            send_job_id = commit_job_id
                    if should_send:
                        just_applied = _send_writeback_batch(
                            app,
                            proj["id"],
                            [lock_ref],
                            expected_handoff_job_id=send_job_id,
                            hold_send_locks=False,
                        )
                return _read_shots_with_proposals(app, proj, _just_applied=just_applied)

            # action == "retry"
            just_applied_retry: dict[str, tuple[dict[str, Any], str]] = {}
            with _shot_send_locks(Path(app.store.state_dir), proj["id"], [lock_ref]):
                send_job_id = None
                should_send = False
                promote_snap: tuple[dict[str, Any], dict[str, Any], str] | None = None
                with overlay_lock(overlay_path):
                    up_now = _upstream_handoff(app, proj["id"])
                    if up_now is None:
                        raise ScriptSheetError(409, "version_conflict", "分镜状态已变化，请重新读取。")
                    ctx_now, proj_now = up_now
                    parsed_now = _parse_handoff_shots(ctx_now, proj_now)
                    cur_job_id = str(ctx_now["identity"]["jobId"])
                    _require_handoff_job_id(handoff_job_id, cur_job_id)
                    meta = parsed_now["byShotId"].get(shot_id)
                    if meta is None or meta["planItemRef"] != lock_ref:
                        raise ScriptSheetError(409, "shot_ref_mismatch", "分镜顺序已变化，请重新读取后再操作。")
                    overlay = _read_overlay(app, proj["id"])
                    if overlay is None or _effective_overlay_version(overlay, cur_job_id) != base_version:
                        raise ScriptSheetError(409, "version_conflict", "分镜版本已变化，请重新读取。")
                    entry = dict(overlay["shots"].get(lock_ref) or {})
                    if entry.get("asset") is None:
                        raise ScriptSheetError(409, "no_local_candidate", "这一镜没有待写回的选段。")
                    if entry.get("needsConfirmation"):
                        if not meta["bindingKnown"]:
                            entry["syncError"] = {
                                "code": "missing_base_binding",
                                "message": "缺少原绑定号，请刷新交接后重试",
                            }
                            overlay["shots"][lock_ref] = entry
                            overlay["handoffJobId"] = cur_job_id
                            overlay["version"] = base_version + 1
                            _write_overlay(app, proj["id"], overlay)
                        else:
                            entry["assetOrigin"] = "manual"
                            entry["baseBindingId"] = meta["footageBindingId"]
                            entry["baseBindingKnown"] = True
                            entry["baseHandoffJobId"] = cur_job_id
                            entry["pendingWriteback"] = True
                            entry["requestKey"] = secrets.token_hex(16)
                            entry["editGen"] = _next_edit_gen(overlay, lock_ref, entry)
                            entry.pop("needsConfirmation", None)
                            entry.pop("syncError", None)
                            entry.pop("skippedReason", None)
                            overlay["shots"][lock_ref] = entry
                            overlay["handoffJobId"] = cur_job_id
                            overlay["version"] = base_version + 1
                            _write_overlay(app, proj["id"], overlay)
                            should_send = True
                            send_job_id = cur_job_id
                    elif not entry.get("baseBindingKnown"):
                        if meta["bindingKnown"]:
                            if not entry.get("conflict"):
                                promote_snap = (copy.deepcopy(meta), copy.deepcopy(entry), cur_job_id)
                        else:
                            entry["syncError"] = {
                                "code": "missing_base_binding",
                                "message": "缺少原绑定号，请刷新交接后重试",
                            }
                            overlay["shots"][lock_ref] = entry
                            overlay["handoffJobId"] = cur_job_id
                            overlay["version"] = base_version + 1
                            _write_overlay(app, proj["id"], overlay)
                    else:
                        if entry.get("assetOrigin") != "manual":
                            entry["assetOrigin"] = "manual"
                        entry["pendingWriteback"] = True
                        if not entry.get("requestKey"):
                            entry["requestKey"] = secrets.token_hex(16)
                        entry.pop("syncError", None)
                        entry.pop("skippedReason", None)
                        overlay["shots"][lock_ref] = entry
                        overlay["handoffJobId"] = cur_job_id
                        overlay["version"] = base_version + 1
                        _write_overlay(app, proj["id"], overlay)
                        should_send = True
                        send_job_id = cur_job_id

                if promote_snap is not None:
                    meta_p, entry_p, job_p = promote_snap
                    asset_index_p = _load_asset_index(app)
                    conflict_obj = _build_missing_base_conflict(
                        app,
                        asset_index_p,
                        meta_p,
                        entry_p,
                        job_p,
                        port_holder=[],
                        trip_show_cache={},
                    )
                    with overlay_lock(overlay_path):
                        overlay_p = _read_overlay(app, proj["id"])
                        if overlay_p is None or _effective_overlay_version(overlay_p, job_p) != base_version:
                            raise ScriptSheetError(409, "version_conflict", "分镜版本已变化，请重新读取。")
                        entry_cur = dict(overlay_p["shots"].get(lock_ref) or {})
                        entry_cur["conflict"] = conflict_obj
                        entry_cur.pop("syncError", None)
                        entry_cur.pop("skippedReason", None)
                        overlay_p["shots"][lock_ref] = entry_cur
                        overlay_p["handoffJobId"] = job_p
                        overlay_p["version"] = base_version + 1
                        _write_overlay(app, proj["id"], overlay_p)

                if should_send:
                    just_applied_retry = _send_writeback_batch(
                        app,
                        proj["id"],
                        [lock_ref],
                        expected_handoff_job_id=send_job_id,
                        hold_send_locks=False,
                    )
            return _read_shots_with_proposals(app, proj, _just_applied=just_applied_retry)

        # Normal change (asset and/or reshoot) on upstream project.
        assert change is not None
        if not parsed_pre["usesPlanItemRefs"]:
            # Legacy pre-1.3.4 handoff without planItemRef: keep local overlay behavior without writeback.
            shot_ids = set(parsed_pre["byShotId"].keys())
            if shot_id not in shot_ids:
                raise ScriptSheetError(404, "shot_not_found", "没找到这一镜。")
            with overlay_lock(overlay_path):
                overlay = _read_overlay(app, proj["id"]) or {
                    "schema": OVERLAY_SCHEMA_V1,
                    "projectId": proj["id"],
                    "handoffJobId": context_pre["identity"]["jobId"],
                    "version": int(projection_pre.get("revision") or 1),
                    "shots": {},
                }
                if int(overlay.get("version") or 1) != base_version:
                    raise ScriptSheetError(409, "version_conflict", "分镜版本已变化，请重新读取。")
                entry = dict(overlay["shots"].get(shot_id) or {})
                if "asset" in change:
                    entry["asset"] = _normalize_asset(change["asset"])
                if "reshoot" in change:
                    if not isinstance(change["reshoot"], bool):
                        raise ScriptSheetError(422, "invalid_parameters", "补拍标记必须是布尔值。")
                    entry["reshoot"] = change["reshoot"]
                overlay["shots"][shot_id] = entry
                overlay["version"] = base_version + 1
                _write_overlay(app, proj["id"], overlay)
            return _read_shots_with_proposals(app, proj)

        # 1.3.4+ handoff with planItemRef: save under overlay_lock, then send manual asset edit outside lock.
        pre_meta = parsed_pre["byShotId"].get(shot_id)
        if pre_meta is None:
            raise ScriptSheetError(404, "shot_not_found", "没找到这一镜。")
        target_ref = _require_plan_item_ref(plan_item_ref, pre_meta["planItemRef"])

        if "asset" in change and change["asset"] is not None:
            norm_asset = _normalize_asset(change["asset"])
            assert norm_asset is not None
            s_ms = norm_asset.get("startMs")
            e_ms = norm_asset.get("endMs")
            if type(s_ms) is not int or type(e_ms) is not int or s_ms < 0 or e_ms <= s_ms:
                raise ScriptSheetError(422, "invalid_parameters", "素材起止时间无效。")
            asset_index_chk = _load_asset_index(app)
            exact_ver = _find_exact_asset_version(asset_index_chk, norm_asset["assetId"], norm_asset["version"])
            if exact_ver is not None:
                dur_ms = _duration_ms_of(exact_ver[0], exact_ver[1])
                if dur_ms is not None and e_ms > dur_ms:
                    raise ScriptSheetError(422, "span_out_of_range", DESK_OWN_FOOTAGE_OUT_OF_RANGE_MESSAGE)
        else:
            norm_asset = None

        if "reshoot" in change and not isinstance(change["reshoot"], bool):
            raise ScriptSheetError(422, "invalid_parameters", "补拍标记必须是布尔值。")

        should_writeback = False
        send_job_id_norm: str | None = None
        with overlay_lock(overlay_path):
            up_now = _upstream_handoff(app, proj["id"])
            if up_now is None:
                raise ScriptSheetError(409, "version_conflict", "分镜状态已变化，请重新读取。")
            ctx_now, proj_now = up_now
            parsed_now = _parse_handoff_shots(ctx_now, proj_now)
            cur_job_id = str(ctx_now["identity"]["jobId"])
            _require_handoff_job_id(handoff_job_id, cur_job_id)
            meta = parsed_now["byShotId"].get(shot_id)
            if meta is None or meta["planItemRef"] != target_ref:
                raise ScriptSheetError(409, "shot_ref_mismatch", "分镜顺序已变化，请重新读取后再操作。")
            overlay = _read_overlay(app, proj["id"]) or {
                "schema": OVERLAY_SCHEMA,
                "projectId": proj["id"],
                "handoffJobId": cur_job_id,
                "version": int(proj_now.get("revision") or 1),
                "shots": {},
                "unmatched": [],
                "editGens": {},
            }
            if _effective_overlay_version(overlay, cur_job_id) != base_version:
                raise ScriptSheetError(409, "version_conflict", "分镜版本已变化，请重新读取。")
            entry = dict(overlay["shots"].get(target_ref) or {})
            if "asset" in change:
                if norm_asset is None:
                    # Explicit local clear: never write back, never treat as choose_web.
                    _clear_asset_override_fields(entry)
                    entry.pop("adoptedWeb", None)
                    _clear_confirmed_fields(entry)
                    entry["asset"] = None
                    entry["assetOrigin"] = "manual"
                    entry["clearedLocally"] = True
                    entry["pendingWriteback"] = False
                    entry["editGen"] = _next_edit_gen(overlay, target_ref, entry)
                else:
                    # Keep existing baseBindingId if already pending a manual edit (never silently swap base).
                    already_pending = (
                        entry.get("assetOrigin") == "manual"
                        and entry.get("asset") is not None
                        and bool(entry.get("pendingWriteback") or entry.get("conflict"))
                        and bool(entry.get("baseBindingKnown"))
                    )
                    if not already_pending:
                        if entry.get("confirmedBindingId"):
                            entry["baseBindingId"] = entry["confirmedBindingId"]
                            entry["baseBindingKnown"] = True
                            entry["baseHandoffJobId"] = cur_job_id
                            prev_sup = entry.get("confirmedSupersededBindingIds")
                            if isinstance(prev_sup, list) and prev_sup:
                                entry["supersededBindingIds"] = list(prev_sup)
                            else:
                                entry.pop("supersededBindingIds", None)
                        elif isinstance(entry.get("adoptedWeb"), Mapping):
                            ad_bid = entry["adoptedWeb"].get("bindingId")
                            if isinstance(ad_bid, str) and _FOOTAGE_BINDING_ID_RE.fullmatch(ad_bid):
                                entry["baseBindingId"] = ad_bid
                                entry["baseBindingKnown"] = True
                            else:
                                entry["baseBindingId"] = None
                                entry["baseBindingKnown"] = False
                            entry["baseHandoffJobId"] = cur_job_id
                            entry.pop("supersededBindingIds", None)
                        elif meta["bindingKnown"]:
                            entry["baseBindingId"] = meta["footageBindingId"]
                            entry["baseBindingKnown"] = True
                            entry["baseHandoffJobId"] = cur_job_id
                            entry.pop("supersededBindingIds", None)
                        else:
                            entry["baseBindingId"] = None
                            entry["baseBindingKnown"] = False
                            entry["baseHandoffJobId"] = cur_job_id
                            entry.pop("supersededBindingIds", None)
                    entry["asset"] = norm_asset
                    entry["assetOrigin"] = "manual"
                    entry["pendingWriteback"] = True
                    entry["requestKey"] = secrets.token_hex(16)
                    entry["editGen"] = _next_edit_gen(overlay, target_ref, entry)
                    entry.pop("publicSourceId", None)
                    entry.pop("conflict", None)
                    entry.pop("syncError", None)
                    entry.pop("skippedReason", None)
                    entry.pop("needsConfirmation", None)
                    entry.pop("clearedLocally", None)
                    entry.pop("adoptedWeb", None)
                    _clear_confirmed_fields(entry)
                    should_writeback = True
                    send_job_id_norm = cur_job_id
            if "reshoot" in change:
                entry["reshoot"] = change["reshoot"]
            overlay["shots"][target_ref] = entry
            overlay["handoffJobId"] = cur_job_id
            overlay["version"] = base_version + 1
            _write_overlay(app, proj["id"], overlay)

        just_applied_write: dict[str, tuple[dict[str, Any], str]] = {}
        if should_writeback:
            just_applied_write = _send_writeback_batch(
                app,
                proj["id"],
                [target_ref],
                expected_handoff_job_id=send_job_id_norm,
            )
        return _read_shots_with_proposals(app, proj, _just_applied=just_applied_write)

    if action is not None:
        raise ScriptSheetError(400, "not_upstream_project", "本机分镜不需要核对策划台冲突。")
    assert change is not None

    doc = proj["documents"][BOARD_DOC]
    current_version = int(doc["version"])
    if base_version != current_version:
        raise ScriptSheetError(409, "version_conflict", "分镜版本已变化，请重新读取。")

    blocks = copy.deepcopy(doc.get("blocks", []))
    target_idx = next((i for i, b in enumerate(blocks) if b["id"] == shot_id), -1)
    if target_idx < 0:
        raise ScriptSheetError(404, "shot_not_found", "没找到这一镜。")
    target = blocks[target_idx]
    original = copy.deepcopy(target)
    if target.get("locked") and any(field in change for field in TEXT_FIELDS):
        raise ScriptSheetError(409, "block_locked", "这一镜已锁住，不能改文字。")

    if "title" in change:
        if not isinstance(change["title"], str):
            raise ScriptSheetError(422, "invalid_parameters", "标题必须是字符串。")
        target["title"] = change["title"].strip()

    body_updates = {k: change[k] for k in BODY_TEXT_FIELDS if k in change}
    if body_updates:
        target["body"] = _replace_body_fields(target.get("body") or "", body_updates)

    if "asset" in change or "reshoot" in change:
        link = copy.deepcopy(target["link"]) if isinstance(target.get("link"), dict) else {}
        if "asset" in change:
            link["asset"] = _normalize_asset(change["asset"])
        if "reshoot" in change:
            if not isinstance(change["reshoot"], bool):
                raise ScriptSheetError(422, "invalid_parameters", "补拍标记必须是布尔值。")
            link["reshoot"] = change["reshoot"]
        target["link"] = link

    if target == original:
        return _read_shots_with_proposals(app, proj)

    try:
        updated = app.store.save_blocks(
            proj["id"], BOARD_DOC, blocks,
            base_version=current_version, actor=actor, reason="storyboard_shot",
        )
    except ProjectStoreError as exc:
        raise service._from_store_error(exc) from exc
    return _read_shots_with_proposals(app, updated)


def follow_script(
    app: StudioApplication,
    project_id: str,
    *,
    shot_ids: list[str] | None = None,
    all_shots: bool = False,
    base_version: int,
    actor: str = "user",
    handoff_job_id: str | None = None,
    plan_item_refs: Mapping[str, str] | None = None,
) -> JsonRecord:
    if isinstance(base_version, bool) or not isinstance(base_version, int) or base_version < 1:
        raise ScriptSheetError(422, "version_invalid", "版本号必须是正整数。")
    if not all_shots and not shot_ids:
        raise ScriptSheetError(400, "invalid_parameters", "请选择要跟着换的镜。")

    proj = _load_project(app, project_id)
    upstream = _upstream_handoff(app, proj["id"])
    script_segments, script_version = _read_script_segments(app, proj, is_upstream=upstream is not None)
    seg_by_id = {str(s["id"]): str(s.get("text") or "").strip() for s in script_segments}

    if upstream is not None:
        context_pre, projection_pre = upstream
        parsed_pre = _parse_handoff_shots(context_pre, projection_pre)
        pre_job_id = str(context_pre["identity"]["jobId"])
        if parsed_pre["usesPlanItemRefs"]:
            _require_handoff_job_id(handoff_job_id, pre_job_id)
        if all_shots:
            raise ScriptSheetError(423, "upstream_owned", "策划台交来的分镜不能重排。")
        _ensure_overlay_ready(app, proj["id"], context_pre, parsed_pre)
        overlay_path = _overlay_path(app, proj["id"])
        with overlay_lock(overlay_path):
            up_now = _upstream_handoff(app, proj["id"])
            if up_now is None:
                raise ScriptSheetError(409, "version_conflict", "分镜状态已变化，请重新读取。")
            ctx_now, proj_now = up_now
            parsed_now = _parse_handoff_shots(ctx_now, proj_now)
            cur_job_id = str(ctx_now["identity"]["jobId"])
            uses_refs = parsed_now["usesPlanItemRefs"]
            if uses_refs:
                _require_handoff_job_id(handoff_job_id, cur_job_id)
            elif handoff_job_id is not None and handoff_job_id != cur_job_id:
                raise ScriptSheetError(409, "handoff_changed", "交接已更新，请重新读取分镜。")
            known_ids = set(parsed_now["byShotId"].keys())
            missing_ids = [sid for sid in (shot_ids or []) if sid not in known_ids]
            if missing_ids:
                raise ScriptSheetError(404, "shot_not_found", "没找到要换的镜。")
            if uses_refs:
                if not isinstance(plan_item_refs, Mapping):
                    raise ScriptSheetError(409, "shot_ref_mismatch", "缺少分镜行号，请重新读取后再操作。")
                for sid in shot_ids or []:
                    meta = parsed_now["byShotId"][sid]
                    _require_plan_item_ref(plan_item_refs.get(sid), meta["planItemRef"])
            overlay = _read_overlay(app, proj["id"]) or {
                "schema": OVERLAY_SCHEMA if uses_refs else OVERLAY_SCHEMA_V1,
                "projectId": proj["id"],
                "handoffJobId": cur_job_id,
                "version": int(proj_now.get("revision") or 1),
                "shots": {},
                **({"unmatched": [], "editGens": {}} if uses_refs else {}),
            }
            if _effective_overlay_version(overlay, cur_job_id) != base_version:
                raise ScriptSheetError(409, "version_conflict", "分镜版本已变化，请重新读取。")
            for sid in shot_ids or []:
                if uses_refs:
                    meta = parsed_now["byShotId"][sid]
                    ov_key = _require_plan_item_ref(
                        plan_item_refs.get(sid) if isinstance(plan_item_refs, Mapping) else None,
                        meta["planItemRef"],
                    )
                else:
                    ov_key = sid
                entry = dict(overlay["shots"].get(ov_key) or {})
                link_segs = entry.get("segments") if isinstance(entry.get("segments"), list) else None
                if link_segs is None:
                    continue
                new_links = []
                parts = []
                for item in link_segs:
                    if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                        continue
                    seg_id = item["id"]
                    if seg_id in seg_by_id:
                        text = seg_by_id[seg_id]
                        parts.append(text)
                        new_links.append({"id": seg_id, "digest": _text_digest(text)})
                next_narration = "".join(parts)
                entry["segments"] = new_links
                entry["narration"] = next_narration
                entry["seconds"] = estimate_seconds([next_narration])
                entry["scriptVersion"] = script_version
                overlay["shots"][ov_key] = entry
            overlay["handoffJobId"] = cur_job_id
            overlay["version"] = base_version + 1
            _write_overlay(app, proj["id"], overlay)
        return _read_shots_with_proposals(app, proj)

    doc = proj["documents"][BOARD_DOC]
    current_version = int(doc["version"])
    if base_version != current_version:
        raise ScriptSheetError(409, "version_conflict", "分镜版本已变化，请重新读取。")

    existing_blocks = copy.deepcopy(doc.get("blocks", []))
    real_blocks = [b for b in existing_blocks if not _is_placeholder_block(b)]

    if all_shots:
        if real_blocks:
            raise ScriptSheetError(409, "shots_already_exist", "已经有分镜了，不能重排覆盖。")
        new_blocks: list[dict[str, Any]] = []
        for idx, seg in enumerate(script_segments, 1):
            text = str(seg.get("text") or "").strip()
            secs = estimate_seconds([text])
            body = "\n".join([
                f"时长：{_format_seconds(secs)}",
                "画面：",
                f"旁白：{text}",
                "屏幕字：",
                "声音：",
            ])
            new_blocks.append({
                "id": f"sh_{idx}",
                "title": "",
                "body": body,
                "locked": False,
                "link": {
                    "segments": [{"id": str(seg["id"]), "digest": _text_digest(text)}],
                    "asset": None,
                    "reshoot": False,
                    "scriptVersion": script_version,
                },
            })
        try:
            updated = app.store.save_blocks(
                proj["id"], BOARD_DOC, new_blocks,
                base_version=current_version, actor=actor, reason="storyboard_follow_all",
            )
        except ProjectStoreError as exc:
            raise service._from_store_error(exc) from exc
        return _read_shots_with_proposals(app, updated)

    target_set = set(shot_ids or [])
    by_id = {b["id"]: b for b in existing_blocks}
    missing_ids = [sid for sid in (shot_ids or []) if sid not in by_id]
    if missing_ids:
        raise ScriptSheetError(404, "shot_not_found", "没找到要换的镜。")

    for block in existing_blocks:
        if block["id"] not in target_set:
            continue
        if block.get("locked"):
            raise ScriptSheetError(409, "block_locked", "这一镜已锁住，不能改旁白。")
        link = copy.deepcopy(block["link"]) if isinstance(block.get("link"), dict) else {}
        link_segs = link.get("segments") if isinstance(link.get("segments"), list) else None
        if link_segs is None:
            continue
        new_links = []
        parts = []
        for item in link_segs:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                continue
            seg_id = item["id"]
            if seg_id in seg_by_id:
                text = seg_by_id[seg_id]
                parts.append(text)
                new_links.append({"id": seg_id, "digest": _text_digest(text)})
        next_narration = "".join(parts)
        block["body"] = _replace_body_fields(
            block.get("body") or "",
            {"narration": next_narration, "seconds": estimate_seconds([next_narration])},
        )
        link["segments"] = new_links
        link["scriptVersion"] = script_version
        block["link"] = link

    try:
        updated = app.store.save_blocks(
            proj["id"], BOARD_DOC, existing_blocks,
            base_version=current_version, actor=actor, reason="storyboard_follow",
        )
    except ProjectStoreError as exc:
        raise service._from_store_error(exc) from exc
    return _read_shots_with_proposals(app, updated)


def add_part(app: StudioApplication, project: JsonRecord, page: str, sheet: JsonRecord) -> JsonRecord:
    if page == "board":
        board = _read_shots_with_proposals(app, project, sheet=sheet, script_sheet=sheet)
    else:
        board = read_shots(app, project["id"], project=project, script_sheet=sheet)
    tabs = sheet.setdefault("tabs", {})
    missing_or_conflict = set(board["missing"]) | {
        s["no"]
        for s in board["shots"]
        if s.get("assetMissing")
        or (s.get("syncStatus") == "conflict" and isinstance(s.get("conflict"), Mapping))
    }
    tabs["board"] = {
        "shots": len(board["shots"]),
        "missing": len(missing_or_conflict),
        "due": len(board["due"]),
    }
    if board["shots"]:
        plan_tab = tabs.setdefault("plan", {})
        plan_tab["seconds"] = board["seconds"]
    return sheet


def diff_ai_fields(
    base_body: str,
    cur_body: str,
    raw_value: JsonValue,
    *,
    base_title: str = "",
    cur_title: str = "",
) -> dict[str, JsonRecord]:
    """Diff an AI storyboard suggestion against base/current using `_parse_body`."""
    base_parsed = _parse_body(base_body)
    cur_parsed = _parse_body(cur_body)
    updates: dict[str, Any] = {}

    if isinstance(raw_value, dict):
        if "title" in raw_value and isinstance(raw_value["title"], str):
            updates["title"] = raw_value["title"].strip()
        for field in BODY_TEXT_FIELDS:
            if field in raw_value:
                updates[field] = raw_value[field]
    elif isinstance(raw_value, str):
        new_parsed = _parse_body(raw_value)
        base_unread = set(base_parsed["unread"])
        extra_unread = [ln for ln in new_parsed["unread"] if ln not in base_unread]
        if not new_parsed["field_line_idx"] and new_parsed["unread"]:
            updates["visual"] = " ".join(ln.strip() for ln in raw_value.splitlines() if ln.strip())
        else:
            for field in BODY_TEXT_FIELDS:
                if field in new_parsed["field_line_idx"]:
                    updates[field] = new_parsed["fields"][field]
            if extra_unread:
                extra_text = " ".join(ln.strip() for ln in extra_unread if ln.strip())
                if extra_text:
                    if updates.get("visual"):
                        updates["visual"] = f"{updates['visual']} {extra_text}"
                    else:
                        updates["visual"] = extra_text
    else:
        return {}

    fields: dict[str, dict[str, Any]] = {}
    for field in TEXT_FIELDS:
        if field not in updates:
            continue
        new_val = updates[field]
        if field == "seconds":
            if isinstance(new_val, bool) or not isinstance(new_val, (int, float)) or not math.isfinite(new_val) or new_val < 0:
                continue
            new_sec = round(float(new_val), 1)
            base_sec = round(float(base_parsed["fields"]["seconds"]), 1)
            cur_sec = round(float(cur_parsed["fields"]["seconds"]), 1)
            if new_sec != base_sec:
                fields["seconds"] = {"was": cur_sec, "text": new_sec}
        elif field == "title":
            norm_new = str(new_val or "").strip()
            norm_base = str(base_title or "").strip()
            norm_cur = str(cur_title or "").strip()
            if norm_new != norm_base:
                fields["title"] = {"was": norm_cur, "text": norm_new, "runs": runs(norm_cur, norm_new)}
        else:
            norm_new = str(new_val or "").strip()
            norm_base = str(base_parsed["fields"][field]).strip()
            norm_cur = str(cur_parsed["fields"][field]).strip()
            if norm_new != norm_base:
                fields[field] = {"was": norm_cur, "text": norm_new, "runs": runs(norm_cur, norm_new)}
    return fields


def ai_blocks(app: StudioApplication, project: JsonRecord) -> list[JsonRecord]:
    upstream = _upstream_handoff(app, project["id"])
    if upstream is not None:
        _, projection = upstream
        return [
            {
                "id": str(row["shotId"]),
                "title": str(row.get("visual") or ""),
                "body": str(row.get("dialogue") or ""),
                "text": str(row.get("dialogue") or ""),
                "locked": True,
            }
            for row in projection.get("shots", [])
        ]
    doc = project["documents"][BOARD_DOC]
    return [
        {
            "id": str(block["id"]),
            "title": str(block.get("title") or ""),
            "body": str(block.get("body") or ""),
            "text": str(block.get("body") or ""),
            "locked": bool(block.get("locked", False)),
        }
        for block in doc.get("blocks", [])
        if not _is_placeholder_block(block)
    ]


def save_ai(
    app: StudioApplication,
    project_id: str,
    replacements: JsonRecord,
    *,
    base_version: int,
    actor: str = "ai",
    reason: str = "ai_selected_blocks",
) -> JsonRecord:
    if not isinstance(replacements, dict) or not replacements:
        raise ScriptSheetError(400, "invalid_parameters", "没有要写入的改法。")
    proj = _load_project(app, project_id)
    if _upstream_handoff(app, proj["id"]) is not None:
        raise ScriptSheetError(423, "upstream_owned", "文字在策划台改，不能用 AI 改分镜。")

    doc = proj["documents"][BOARD_DOC]
    current_version = int(doc["version"])
    if base_version != current_version:
        raise ScriptSheetError(409, "version_conflict", "分镜版本已变化，请重新读取。")

    blocks = copy.deepcopy(doc.get("blocks", []))
    by_id = {b["id"]: b for b in blocks}
    unknown = [sid for sid in replacements if sid not in by_id]
    if unknown:
        raise ScriptSheetError(404, "shot_not_found", "没找到要改的镜。")

    for sid, value in replacements.items():
        block = by_id[sid]
        if block.get("locked"):
            raise ScriptSheetError(409, "block_locked", "这一镜已锁住，不能改。")
        if isinstance(value, dict):
            if "title" in value and isinstance(value["title"], str):
                block["title"] = value["title"].strip()
            body_updates = {k: value[k] for k in BODY_TEXT_FIELDS if k in value}
            if body_updates:
                block["body"] = _replace_body_fields(block.get("body") or "", body_updates)
        elif isinstance(value, str):
            block["body"] = value.strip()
        else:
            raise ScriptSheetError(422, "invalid_parameters", "AI 改法格式无效。")

    try:
        updated = app.store.save_blocks(
            proj["id"], BOARD_DOC, blocks,
            base_version=current_version, actor=actor, reason=reason,
        )
    except ProjectStoreError as exc:
        raise service._from_store_error(exc) from exc
    return _read_shots_with_proposals(app, updated)


def _handle(ctx, op: str, value: JsonRecord):
    from studio.routes.script import _actor, _failure

    app = ctx.app
    project_id = value["projectId"]
    actor = _actor(ctx)
    try:
        if op == "script.shot":
            data = write_shot(
                app,
                project_id,
                value["shotId"],
                value.get("change"),
                base_version=value["baseVersion"],
                actor=actor,
                plan_item_ref=value.get("planItemRef"),
                handoff_job_id=value.get("handoffJobId"),
                action=value.get("action"),
                legacy_key=value.get("legacyKey"),
            )
        elif op == "script.follow":
            data = follow_script(
                app, project_id,
                shot_ids=value.get("shotIds"),
                all_shots=bool(value.get("all", False)),
                base_version=value["baseVersion"],
                actor=actor,
                handoff_job_id=value.get("handoffJobId"),
                plan_item_refs=value.get("planItemRefs"),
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
        **{code: failure for code in ("400", "403", "404", "409", "422", "423", "500", "503")},
    }
    asset_schema = {
        "oneOf": [
            {"type": "null"},
            {
                "type": "object",
                "additionalProperties": False,
                "required": ["assetId"],
                "properties": {
                    "assetId": nonempty,
                    "version": {"type": "integer", "minimum": 1},
                    "label": text,
                    "startMs": {"type": ["integer", "null"], "minimum": 0},
                    "endMs": {"type": ["integer", "null"], "minimum": 0},
                },
            },
        ]
    }
    shot_spec = {
        "op": "script.shot",
        "authorization": "browser",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId", "shotId", "baseVersion"],
            "oneOf": [
                {"required": ["change"]},
                {"required": ["action"]},
            ],
            "properties": {
                "projectId": nonempty,
                "shotId": nonempty,
                "baseVersion": version,
                "planItemRef": {"type": "string", "minLength": 1, "maxLength": _PLAN_ITEM_REF_MAX_LEN},
                "handoffJobId": nonempty,
                "action": {"enum": sorted(_SHOT_ACTIONS)},
                "legacyKey": nonempty,
                "change": {
                    "type": "object",
                    "additionalProperties": False,
                    "minProperties": 1,
                    "properties": {
                        "title": text,
                        "visual": text,
                        "narration": text,
                        "screenText": text,
                        "sound": text,
                        "seconds": {"type": "number", "minimum": 0},
                        "asset": asset_schema,
                        "reshoot": {"type": "boolean"},
                    },
                },
                **common_props,
            },
        },
        "responses": responses,
    }
    follow_spec = {
        "op": "script.follow",
        "authorization": "browser",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId", "baseVersion"],
            "oneOf": [{"required": ["shotIds"]}, {"required": ["all"]}],
            "properties": {
                "projectId": nonempty,
                "baseVersion": version,
                "handoffJobId": nonempty,
                "planItemRefs": {
                    "type": "object",
                    "additionalProperties": {"type": "string", "minLength": 1, "maxLength": _PLAN_ITEM_REF_MAX_LEN},
                },
                "shotIds": {"type": "array", "items": nonempty},
                "all": {"type": "boolean"},
                **common_props,
            },
        },
        "responses": responses,
    }
    yield shot_spec, _handle
    yield follow_spec, _handle

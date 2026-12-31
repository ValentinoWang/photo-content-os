"""Local per-trip line-by-line footage text review service (never transmits externally)."""
from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
import re
import unicodedata
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Sequence

from scripts.atomic_write import write_json_atomic
from scripts.constants import ALLOWED_SHOTS
from scripts.intake import asset_library_index, segment_actions, text_search
from scripts.media import now_iso
from studio.desk.policy import is_trusted_web

from typing import TypeVar
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue
    from studio.routes import RequestContext
    from studio.server import StudioApplication


_T = TypeVar("_T")

_log = logging.getLogger("intake.trip_text")

_trip_id_re = re.compile(r"^[0-9a-f]{16}$")
_row_id_re = re.compile(r"^[0-9a-f]{32}$")
_digest_re = re.compile(r"^[0-9a-f]{32}$")
_sha64_re = re.compile(r"^[0-9a-f]{64}$")
_date_re = re.compile(r"(20\d{2})[-年/.]?(\d{2})[-月/.]?(\d{2})")
_date_token_re = re.compile(r"20\d{2}[-年/.]?\d{1,2}[-月/.]?\d{1,2}日?|20\d{6}")
_camera_span_re = re.compile(
    r"(?<![A-Za-z0-9])(?:img|vid|dsc|dji|mvi|mov|pxl|gopr|gx|gh|c|p)[_\-]?\d{2,}(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_camera_code_re = re.compile(r"^(?:img|vid|dsc|dji|mvi|mov|pxl|gopr|gx|gh|c|p)?[_\-]?\d{2,}$", re.IGNORECASE)
_video_suffix_re = re.compile(r"\.(?:mp4|mov|m4v|mkv|avi|webm|lrf|lrv)$", re.IGNORECASE)
_place_split_re = re.compile(r"[\s,，、/]+")
_named_place_re = re.compile(r"[\u4e00-\u9fff]{2,}(?:大学|中学|小学|小区|大厦|公寓)")
_flag_order = ("child", "looks", "place")
_selection_modes = ("auto", "manual")
_delivery_origins = ("auto", "backfill", "retry", "manual")
_identity_keys = frozenset({"service", "tenantId", "userId"})
_TERMS_PATH = Path(__file__).with_name("trip_text_terms.json")
_terms_cache: dict[str, Any] = {"sig": None, "terms": None}


class TripTextError(RuntimeError):
    """Domain error with fixed HTTP status, stable code, and safe Chinese message."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _state_dir(app: StudioApplication) -> Path:
    store = getattr(app, "store", None)
    if store is not None and getattr(store, "state_dir", None) is not None:
        return Path(store.state_dir).expanduser().resolve()
    settings_dir = getattr(app, "settings_dir", None)
    if settings_dir is not None:
        return Path(settings_dir).expanduser().resolve().parent
    raise TripTextError(503, "trip_text_unreadable", "制作台状态目录读不到，先没有改动。")


def _index_path(app: StudioApplication) -> Path:
    explicit = getattr(app, "asset_index_path", None)
    if explicit is not None:
        return Path(explicit)
    return _state_dir(app) / "asset-library" / asset_library_index.INDEX_NAME


def _trip_dir(app: StudioApplication) -> Path:
    return _state_dir(app) / "trip-text"


def _trip_state_path(app: StudioApplication, trip_id: str) -> Path:
    if not isinstance(trip_id, str) or not _trip_id_re.fullmatch(trip_id):
        raise TripTextError(404, "trip_missing", "没找到这一趟拍摄，请刷新后再试。")
    return _trip_dir(app) / f"{trip_id}.json"


@contextmanager
def _trip_lock(app: StudioApplication, trip_id: str):
    if not isinstance(trip_id, str) or not _trip_id_re.fullmatch(trip_id):
        raise TripTextError(404, "trip_missing", "没找到这一趟拍摄，请刷新后再试。")
    lock_dir = _trip_dir(app) / ".locks"
    try:
        lock_dir.mkdir(parents=True, exist_ok=True)
        lock_path = lock_dir / f"{trip_id}.lock"
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    except PermissionError as exc:
        raise TripTextError(403, "folder_denied", "状态目录没有读写权限。") from exc
    except OSError as exc:
        raise TripTextError(503, "trip_text_unreadable", "勾选记录暂时无法加锁，先没有改动。") from exc
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(fd)


def _empty_trip_state() -> JsonRecord:
    return {"version": 1, "name": "", "picks": {}, "clips": {}, "edits": {}, "sent": None, "sending": None}


def _validate_optional_sha64(raw: JsonValue, *, allow_none: bool = True) -> str | None:
    if raw is None:
        if allow_none:
            return None
        raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
    if not isinstance(raw, str):
        raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
    clean = raw.strip().lower()
    if not _sha64_re.fullmatch(clean):
        raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
    return clean


def _validate_optional_identity(raw: JsonValue, *, allow_none: bool = True) -> dict[str, str] | None:
    if raw is None:
        if allow_none:
            return None
        raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
    if not isinstance(raw, dict) or set(raw.keys()) != _identity_keys:
        raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
    out: dict[str, str] = {}
    for key in ("service", "tenantId", "userId"):
        val = raw[key]
        if type(val) is not str or not val.strip():
            raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
        out[key] = val.strip()
    return out


def _validate_sending_record(raw: JsonValue) -> JsonRecord | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
    op = raw.get("op")
    at = raw.get("at")
    if op not in ("send", "withdraw") or not isinstance(at, str) or not at.strip():
        raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
    out: dict[str, Any] = {"op": op, "at": at}
    if "origin" in raw and raw["origin"] is not None:
        if raw["origin"] not in _delivery_origins:
            raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
        out["origin"] = raw["origin"]
    if "pendingDigest" in raw and raw["pendingDigest"] is not None:
        out["pendingDigest"] = _validate_optional_sha64(raw["pendingDigest"], allow_none=False)
    if "textDigest" in raw and raw["textDigest"] is not None:
        out["textDigest"] = _validate_optional_sha64(raw["textDigest"], allow_none=False)
    if "token" in raw and raw["token"] is not None:
        if not isinstance(raw["token"], str) or not raw["token"].strip():
            raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
        out["token"] = raw["token"]
    if "hasThumbs" in raw and raw["hasThumbs"] is not None:
        if type(raw["hasThumbs"]) is not bool:
            raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
        out["hasThumbs"] = raw["hasThumbs"]
    if "withThumb" in raw and raw["withThumb"] is not None:
        if type(raw["withThumb"]) is not bool:
            raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
        out["withThumb"] = raw["withThumb"]
    if "thumbCount" in raw and raw["thumbCount"] is not None:
        if type(raw["thumbCount"]) is not int or raw["thumbCount"] < 0:
            raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
        out["thumbCount"] = raw["thumbCount"]
    if "failedThumbCount" in raw and raw["failedThumbCount"] is not None:
        if type(raw["failedThumbCount"]) is not int or raw["failedThumbCount"] < 0:
            raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
        out["failedThumbCount"] = raw["failedThumbCount"]
    if "omittedThumbCount" in raw and raw["omittedThumbCount"] is not None:
        if type(raw["omittedThumbCount"]) is not int or raw["omittedThumbCount"] < 0:
            raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
        out["omittedThumbCount"] = raw["omittedThumbCount"]
    if "indexRevision" in raw and raw["indexRevision"] is not None:
        if type(raw["indexRevision"]) is not int or raw["indexRevision"] < 0:
            raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
        out["indexRevision"] = raw["indexRevision"]
    if "identity" in raw and raw["identity"] is not None:
        out["identity"] = _validate_optional_identity(raw["identity"], allow_none=False)
    return out


def _validate_sent_record(raw: JsonValue) -> JsonRecord | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
    at = raw.get("at")
    name = raw.get("name")
    receipt = raw.get("receipt")
    clips_in = raw.get("clips")
    rows_in = raw.get("rows")
    if (
        not isinstance(at, str)
        or not at.strip()
        or not isinstance(name, str)
        or not isinstance(receipt, dict)
        or not isinstance(clips_in, dict)
        or not isinstance(rows_in, dict)
    ):
        raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
    if (
        not isinstance(receipt.get("tripId"), str)
        or not receipt["tripId"].strip()
        or not isinstance(receipt.get("result"), str)
        or type(receipt.get("revision")) is not int
        or receipt["revision"] < 0
        or type(receipt.get("clipCount")) is not int
        or receipt["clipCount"] < 0
        or type(receipt.get("lineCount")) is not int
        or receipt["lineCount"] < 0
        or not isinstance(receipt.get("receivedAt"), str)
        or not receipt["receivedAt"].strip()
    ):
        raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
    clips_out: dict[str, dict[str, str]] = {}
    for ckey, item in clips_in.items():
        if not isinstance(ckey, str) or not isinstance(item, dict):
            raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
        stitle = item.get("sendTitle")
        who = item.get("who")
        fp = item.get("fingerprint", "")
        if not isinstance(stitle, str) or not isinstance(who, str) or not isinstance(fp, str):
            raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
        rec: dict[str, str] = {"sendTitle": stitle, "who": who}
        if fp:
            rec["fingerprint"] = fp.lower()
        clips_out[ckey] = rec
    rows_out: dict[str, str] = {}
    for rid, dig in rows_in.items():
        if (
            not isinstance(rid, str)
            or not _row_id_re.fullmatch(rid)
            or not isinstance(dig, str)
            or not _digest_re.fullmatch(dig)
        ):
            raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
        rows_out[rid] = dig
    out: dict[str, Any] = {
        "at": at,
        "receipt": deepcopy(receipt),
        "name": name,
        "clips": clips_out,
        "rows": rows_out,
    }
    if "payloadDigest" in raw and raw["payloadDigest"] is not None:
        out["payloadDigest"] = _validate_optional_sha64(raw["payloadDigest"], allow_none=False)
    if "textDigest" in raw and raw["textDigest"] is not None:
        out["textDigest"] = _validate_optional_sha64(raw["textDigest"], allow_none=False)
    if "withThumb" in raw and raw["withThumb"] is not None:
        if type(raw["withThumb"]) is not bool:
            raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
        out["withThumb"] = raw["withThumb"]
    if "origin" in raw and raw["origin"] is not None:
        if raw["origin"] not in _delivery_origins:
            raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
        out["origin"] = raw["origin"]
    if "thumbCount" in raw and raw["thumbCount"] is not None:
        if type(raw["thumbCount"]) is not int or raw["thumbCount"] < 0:
            raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
        out["thumbCount"] = raw["thumbCount"]
    if "failedThumbCount" in raw and raw["failedThumbCount"] is not None:
        if type(raw["failedThumbCount"]) is not int or raw["failedThumbCount"] < 0:
            raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
        out["failedThumbCount"] = raw["failedThumbCount"]
    if "omittedThumbCount" in raw and raw["omittedThumbCount"] is not None:
        if type(raw["omittedThumbCount"]) is not int or raw["omittedThumbCount"] < 0:
            raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
        out["omittedThumbCount"] = raw["omittedThumbCount"]
    if "identity" in raw and raw["identity"] is not None:
        out["identity"] = _validate_optional_identity(raw["identity"], allow_none=False)
    return out


def _validate_trip_state(raw: JsonValue) -> JsonRecord:
    if not isinstance(raw, dict):
        raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
    name = raw.get("name", "")
    if not isinstance(name, str):
        raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
    picks_in = raw.get("picks", {})
    if not isinstance(picks_in, dict):
        raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
    picks: dict[str, dict[str, Any]] = {}
    for row_id, item in picks_in.items():
        if not isinstance(row_id, str) or not isinstance(item, dict):
            raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
        dig = item.get("digest")
        if not isinstance(dig, str) or not _digest_re.fullmatch(dig):
            raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
        entry: dict[str, Any] = {"digest": dig}
        if isinstance(item.get("at"), str):
            entry["at"] = item["at"]
        picks[row_id] = entry
    clips_in = raw.get("clips", {})
    if not isinstance(clips_in, dict):
        raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
    clips: dict[str, dict[str, str]] = {}
    for clip_key, item in clips_in.items():
        if not isinstance(clip_key, str) or not isinstance(item, dict):
            raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
        meta: dict[str, str] = {}
        for field in ("title", "who"):
            if field in item:
                if not isinstance(item[field], str):
                    raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
                meta[field] = item[field]
        clips[clip_key] = meta
    edits_in = raw.get("edits", {})
    if not isinstance(edits_in, dict):
        raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
    edits: dict[str, dict[str, Any]] = {}
    for row_id, item in edits_in.items():
        if not isinstance(row_id, str) or not isinstance(item, dict):
            raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
        orig = item.get("original")
        if not isinstance(orig, str):
            raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
        rec: dict[str, Any] = {"original": orig}
        prev_by = item.get("prevBy")
        if prev_by is None or isinstance(prev_by, str):
            rec["prevBy"] = prev_by
        edits[row_id] = rec
    sent = _validate_sent_record(raw.get("sent"))
    sending = _validate_sending_record(raw.get("sending"))
    out: dict[str, Any] = {
        "version": 1,
        "name": name,
        "picks": picks,
        "clips": clips,
        "edits": edits,
        "sent": sent,
        "sending": sending,
    }
    if "keeps" in raw:
        keeps_in = raw.get("keeps")
        if not isinstance(keeps_in, dict):
            raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
        keeps: dict[str, dict[str, Any]] = {}
        for row_id, item in keeps_in.items():
            if not isinstance(row_id, str) or not isinstance(item, dict):
                raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
            dig = item.get("digest")
            if not isinstance(dig, str) or not _digest_re.fullmatch(dig):
                raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
            entry = {"digest": dig}
            if isinstance(item.get("at"), str):
                entry["at"] = item["at"]
            keeps[row_id] = entry
        out["keeps"] = keeps
    if "selectionMode" in raw:
        sel_mode = raw.get("selectionMode")
        if sel_mode not in _selection_modes:
            raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
        out["selectionMode"] = sel_mode
    if "origin" in raw:
        origin_val = raw.get("origin")
        if origin_val is not None and origin_val not in _delivery_origins:
            raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
        out["origin"] = origin_val
    if "pendingDigest" in raw:
        out["pendingDigest"] = _validate_optional_sha64(raw.get("pendingDigest"), allow_none=True)
    if "sentDigest" in raw:
        out["sentDigest"] = _validate_optional_sha64(raw.get("sentDigest"), allow_none=True)
    if "nextRetryAt" in raw:
        next_retry = raw.get("nextRetryAt")
        if next_retry is not None and (not isinstance(next_retry, str) or not next_retry.strip()):
            raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
        out["nextRetryAt"] = next_retry
    if "withdrawnByUser" in raw:
        withdrawn_flag = raw.get("withdrawnByUser")
        if type(withdrawn_flag) is not bool:
            raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
        out["withdrawnByUser"] = withdrawn_flag
    if "withdrawnAt" in raw:
        withdrawn_at = raw.get("withdrawnAt")
        if withdrawn_at is not None and (not isinstance(withdrawn_at, str) or not withdrawn_at.strip()):
            raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
        out["withdrawnAt"] = withdrawn_at
    if "retryCount" in raw:
        retry_count = raw.get("retryCount")
        if type(retry_count) is not int or retry_count < 0:
            raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
        out["retryCount"] = retry_count
    if "lastError" in raw:
        last_error = raw.get("lastError")
        if last_error is not None and (not isinstance(last_error, str) or not last_error.strip()):
            raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
        out["lastError"] = last_error
    if "deliveryIdentity" in raw:
        out["deliveryIdentity"] = _validate_optional_identity(raw.get("deliveryIdentity"), allow_none=True)
    return out


def _read_trip_state_with_meta(app: StudioApplication, trip_id: str) -> tuple[JsonRecord, bool]:
    """Read trip state and preserve whether the state file existed on disk."""
    path = _trip_state_path(app, trip_id)
    try:
        if path.is_symlink():
            raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。")
        raw_text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return _empty_trip_state(), False
    except PermissionError as exc:
        raise TripTextError(403, "folder_denied", "状态目录没有读取权限。") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。") from exc
    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise TripTextError(503, "trip_text_unreadable", "勾选记录读不到，先没有改动。") from exc
    return _validate_trip_state(parsed), True


def _read_trip_state(app: StudioApplication, trip_id: str) -> JsonRecord:
    state, _ = _read_trip_state_with_meta(app, trip_id)
    return state


def _write_trip_state(app: StudioApplication, trip_id: str, state: JsonRecord) -> None:
    path = _trip_state_path(app, trip_id)
    validated = _validate_trip_state(state)
    try:
        write_json_atomic(
            path,
            validated,
            sort_keys=True,
            ensure_ascii=False,
            indent=2,
            allow_nan=False,
            random_temp=True,
            fsync=True,
            cleanup="error",
            mode=0o600,
        )
    except PermissionError as exc:
        raise TripTextError(403, "folder_denied", "状态目录没有写入权限。") from exc
    except OSError as exc:
        raise TripTextError(503, "trip_text_unreadable", "勾选记录没有存下来，请再试一次。") from exc


def _load_index(app: StudioApplication) -> JsonRecord:
    path = _index_path(app)
    try:
        return asset_library_index.load_index(path)
    except PermissionError as exc:
        raise TripTextError(403, "folder_denied", "素材库所在的文件夹没有读取权限。") from exc
    except (asset_library_index.AssetIndexError, OSError, ValueError, KeyError, TypeError) as exc:
        if isinstance(exc.__cause__, PermissionError):
            raise TripTextError(403, "folder_denied", "素材库所在的文件夹没有读取权限。") from exc
        raise TripTextError(503, "index_unreadable", "素材索引读不到，原片没有动。") from exc


def _load_terms() -> dict[str, tuple[str, ...]]:
    path = Path(_TERMS_PATH)
    try:
        st = path.stat()
        sig = (str(path), st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size)
        if _terms_cache["sig"] == sig and _terms_cache["terms"] is not None:
            return _terms_cache["terms"]
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise TripTextError(503, "trip_text_unreadable", "提醒词表读不到，请检查后再试。") from exc
    if not isinstance(data, dict):
        raise TripTextError(503, "trip_text_unreadable", "提醒词表格式有误，请检查后再试。")
    result: dict[str, tuple[str, ...]] = {}
    for cat in _flag_order:
        words = data.get(cat)
        if not isinstance(words, list) or not all(isinstance(w, str) and w.strip() for w in words):
            raise TripTextError(503, "trip_text_unreadable", "提醒词表格式有误，请检查后再试。")
        result[cat] = tuple(unicodedata.normalize("NFKC", w).strip().casefold() for w in words)
    _terms_cache["sig"] = sig
    _terms_cache["terms"] = result
    return result


def _normalize_skip_words(extra_skip_words: Sequence[str] | None) -> tuple[str, ...]:
    if extra_skip_words is None:
        return ()
    if isinstance(extra_skip_words, (str, bytes)) or not isinstance(extra_skip_words, (list, tuple, set, frozenset)):
        raise TripTextError(422, "invalid_parameters", "跳过词列表格式有误。")
    seen: set[str] = set()
    normalized: list[str] = []
    for item in extra_skip_words:
        if not isinstance(item, str):
            raise TripTextError(422, "invalid_parameters", "跳过词列表格式有误。")
        token = unicodedata.normalize("NFKC", item).strip().casefold()
        if token and token not in seen:
            seen.add(token)
            normalized.append(token)
    return tuple(normalized)


def _match_extra_words(text: str, extra_words: tuple[str, ...]) -> list[str]:
    if not text or not extra_words:
        return []
    norm = unicodedata.normalize("NFKC", text).casefold()
    return [word for word in extra_words if word in norm]


def _has_sensitive_match(
    text: str,
    terms: dict[str, tuple[str, ...]],
    extra_words: tuple[str, ...],
    *,
    place_tokens: tuple[str, ...] = (),
) -> bool:
    if not text:
        return False
    if _compute_flags(text, terms, place_tokens=place_tokens):
        return True
    return bool(_match_extra_words(text, extra_words))


def _sanitize_title(
    candidate: str,
    fallbacks: Sequence[str],
    terms: dict[str, tuple[str, ...]],
    extra_words: tuple[str, ...],
    *,
    place_tokens: tuple[str, ...] = (),
) -> str:
    if candidate and not _has_sensitive_match(candidate, terms, extra_words, place_tokens=place_tokens):
        return candidate
    for fb in fallbacks:
        if fb and not _has_sensitive_match(fb, terms, extra_words, place_tokens=place_tokens):
            return fb
    return ""


def _place_candidates(place: str) -> tuple[str, ...]:
    if not isinstance(place, str):
        return ()
    whole = unicodedata.normalize("NFKC", place).strip().casefold()
    if not whole:
        return ()
    items = [whole]
    for part in _place_split_re.split(whole):
        clean = part.strip()
        if len(clean) >= 2 and clean not in items:
            items.append(clean)
    return tuple(items)


def _compute_flags(
    text: str,
    terms: dict[str, tuple[str, ...]],
    *,
    place_tokens: tuple[str, ...] = (),
) -> list[str]:
    if not text:
        return []
    nfkc = unicodedata.normalize("NFKC", text)
    norm = nfkc.casefold()
    flags: list[str] = []
    for cat in _flag_order:
        matched = any(word in norm for word in terms[cat])
        if not matched and cat == "place":
            if place_tokens and any(tok in norm for tok in place_tokens):
                matched = True
            elif _named_place_re.search(nfkc):
                matched = True
        if matched:
            flags.append(cat)
    return flags


def _trip_id_for(archive_dir: str) -> str:
    return hashlib.sha256(archive_dir.encode("utf-8")).hexdigest()[:16]


def _default_trip_label(archive_dir: str) -> str:
    if not archive_dir:
        return "没分趟的"
    leaf = PurePosixPath(archive_dir).name
    return leaf or archive_dir


def _extract_date(raw: str) -> str:
    if not isinstance(raw, str) or not raw:
        return ""
    m = _date_re.search(raw)
    if not m:
        return ""
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"


def _default_trip_title(date_str: str) -> str:
    m = re.fullmatch(r"\d{4}-(\d{2})-(\d{2})", date_str or "")
    if m:
        return f"{int(m.group(1))} 月 {int(m.group(2))} 日那趟"
    return "没写日期的一趟"


def _row_id_for(file_sha: str, start_ms: int, end_ms: int, kind: str) -> str:
    payload = f"{file_sha}:{start_ms}:{end_ms}:{kind}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:32]


def _row_digest(kind: str, *, text: str, shot: str = "", best_ms: int | None = None) -> str:
    if kind == "visual":
        obj: dict[str, Any] = {"bestMs": best_ms, "shot": shot, "text": text}
    else:
        obj = {"text": text}
    canonical = json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]


def _clip_key(asset_id: str, version: int) -> str:
    return f"{asset_id}:{version}"


def _default_send_title(title: str, place: str, archive_dir: str, index_1based: int) -> str:
    raw = (title or "").strip()
    if not raw or raw == "未命名素材":
        return f"第 {index_1based} 条"
    cleaned = _video_suffix_re.sub("", raw)
    cleaned = _date_token_re.sub(" ", cleaned)
    cleaned = _camera_span_re.sub(" ", cleaned)
    drop_tokens = set()
    if isinstance(place, str) and place.strip():
        drop_tokens.add(place.strip().casefold())
    if archive_dir:
        leaf = PurePosixPath(archive_dir).name
        if leaf:
            drop_tokens.add(leaf.casefold())
            leaf_no_date = _date_token_re.sub(" ", leaf).strip(" _-·/")
            if leaf_no_date:
                drop_tokens.add(leaf_no_date.casefold())
    tokens = [t.strip() for t in re.split(r"[_\-·/\s]+", cleaned) if t.strip()]
    kept: list[str] = []
    for tok in tokens:
        low = tok.casefold()
        if low in drop_tokens:
            continue
        if _camera_code_re.fullmatch(tok):
            continue
        kept.append(tok)
    if not kept:
        return f"第 {index_1based} 条"
    candidate = " ".join(kept).strip()
    if not candidate:
        return f"第 {index_1based} 条"
    return candidate[:30]


def _clean_text_limit(value: JsonValue, *, max_len: int, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise TripTextError(422, "invalid_text", "请填写文字内容。")
    clean = value.strip()
    if len(clean) > max_len:
        raise TripTextError(422, "too_long", f"字数超过 {max_len} 字上限，请精简后再试。")
    if not allow_empty and not clean:
        raise TripTextError(422, "invalid_text", "内容不能为空。")
    return clean


def _group_trips(index: JsonRecord) -> dict[str, JsonRecord]:
    """Collect visible clips and hidden counters per archiveDir using text_search primitives."""
    raw_rows = list(text_search._versions(index, None))
    entries = [(text_search._card(row), row) for row in raw_rows]

    # Exclude old files that already have a repaired replacement AND long video originals already split.
    repaired_originals = {c["originalAssetId"] for c, _ in entries if c["originalAssetId"]}
    split_originals = {c["sourceAssetId"] for c, _ in entries if c["partNo"] and c["sourceAssetId"]}
    superseded_ids = repaired_originals | split_originals

    groups: dict[str, dict[str, Any]] = {}
    for card, row in entries:
        if card["assetId"] in superseded_ids:
            continue
        archive_dir = card["archiveDir"] if isinstance(card["archiveDir"], str) else ""
        trip_id = _trip_id_for(archive_dir)
        bucket = groups.setdefault(
            trip_id,
            {
                "tripId": trip_id,
                "archiveDir": archive_dir,
                "entries": [],
                "private": 0,
                "photos": 0,
            },
        )
        if card["publicStatus"] == "先别公开":
            bucket["private"] += 1
            continue
        if card["kind"] == "photo":
            bucket["photos"] += 1
            continue
        bucket["entries"].append((card, row))

    # Only keep trips that have at least one visible video; never expose purely private/photo directories.
    return {tid: grp for tid, grp in groups.items() if grp["entries"]}


def _build_clip_rows(
    card: JsonRecord,
    row: JsonRecord,
    *,
    picks: dict[str, JsonRecord],
    keeps: dict[str, JsonRecord] | None = None,
    edits: dict[str, JsonRecord],
    terms: dict[str, tuple[str, ...]],
    sent_rows: dict[str, str] | None = None,
) -> tuple[list[JsonRecord], bool, bool, int, dict[str, JsonRecord]]:
    """Return (rows, has_visual, has_people, unreadable_count, row_meta_map)."""
    version = row.get("version")
    file_sha = row.get("sha256") or row.get("source_sha256")
    raw_segments = row.get("segments")
    raw_speech = row.get("speech")
    seg_list = raw_segments if isinstance(raw_segments, list) else []
    sp_list = raw_speech if isinstance(raw_speech, list) else []

    if type(version) is not int or version < 1 or not isinstance(file_sha, str) or not file_sha.strip():
        dropped = max(1, len(seg_list) + len(sp_list))
        _log.warning("trip_text skipped unreadable clip metadata dropped=%d", dropped)
        return [], False, False, dropped, {}

    file_sha = file_sha.strip()
    unreadable = 0
    if raw_segments is not None and not isinstance(raw_segments, list):
        unreadable += 1
        _log.warning("trip_text unreadable segments container dropped=1")
    if raw_speech is not None and not isinstance(raw_speech, list):
        unreadable += 1
        _log.warning("trip_text unreadable speech container dropped=1")

    # Visual rows deduplicated by (startMs, endMs).
    best_visual: dict[tuple[int, int], tuple[tuple[int, str, int], dict[str, Any]]] = {}
    for pos, seg in enumerate(seg_list):
        if not isinstance(seg, dict):
            unreadable += 1
            _log.warning("trip_text skipped unreadable visual row reason=not_dict")
            continue
        start_ms = seg.get("startMs")
        end_ms = seg.get("endMs")
        if type(start_ms) is not int or type(end_ms) is not int or start_ms < 0 or end_ms <= start_ms:
            unreadable += 1
            _log.warning("trip_text skipped unreadable visual row reason=bad_range")
            continue
        raw_text = seg.get("visual") if "visual" in seg and seg.get("visual") is not None else seg.get("text")
        if raw_text is None:
            continue
        if not isinstance(raw_text, str):
            unreadable += 1
            _log.warning("trip_text skipped unreadable visual row reason=bad_text")
            continue
        text_val = raw_text.strip()
        if not text_val:
            continue
        rank = (1 if seg.get("by") == "human" else 0, str(seg.get("updatedAt") or seg.get("at") or ""), pos)
        key = (start_ms, end_ms)
        prev = best_visual.get(key)
        if prev is None or rank > prev[0]:
            best_visual[key] = (rank, seg)

    # Speech rows deduplicated by (startMs, endMs).
    best_speech: dict[tuple[int, int], tuple[tuple[int, str, int], dict[str, Any]]] = {}
    for pos, sp in enumerate(sp_list):
        if not isinstance(sp, dict):
            unreadable += 1
            _log.warning("trip_text skipped unreadable speech row reason=not_dict")
            continue
        start_ms = sp.get("startMs")
        end_ms = sp.get("endMs")
        if type(start_ms) is not int or type(end_ms) is not int or start_ms < 0 or end_ms <= start_ms:
            unreadable += 1
            _log.warning("trip_text skipped unreadable speech row reason=bad_range")
            continue
        raw_text = sp.get("text")
        if not isinstance(raw_text, str):
            unreadable += 1
            _log.warning("trip_text skipped unreadable speech row reason=bad_text")
            continue
        text_val = raw_text.strip()
        if not text_val:
            continue
        rank = (1 if sp.get("by") == "human" else 0, str(sp.get("updatedAt") or sp.get("at") or ""), pos)
        key = (start_ms, end_ms)
        prev = best_speech.get(key)
        if prev is None or rank > prev[0]:
            best_speech[key] = (rank, sp)

    built_rows: list[dict[str, Any]] = []
    row_meta: dict[str, dict[str, Any]] = {}
    has_people = False
    place_tokens = _place_candidates(card.get("place") or "")

    for (start_ms, end_ms), (_, seg) in best_visual.items():
        raw_text = seg.get("visual") if "visual" in seg and seg.get("visual") is not None else seg.get("text")
        text_val = str(raw_text).strip()
        raw_shot = seg.get("shot")
        shot = raw_shot if isinstance(raw_shot, str) and raw_shot in ALLOWED_SHOTS else ""
        raw_best = seg.get("bestMs")
        best_ms = raw_best if type(raw_best) is int and start_ms <= raw_best <= end_ms else None
        if seg.get("people") is True:
            has_people = True
        row_id = _row_id_for(file_sha, start_ms, end_ms, "visual")
        digest = _row_digest("visual", text=text_val, shot=shot, best_ms=best_ms)
        edited = seg.get("by") == "human"
        original: str | None = None
        if edited:
            if isinstance(seg.get("original"), str):
                original = seg["original"]
            elif row_id in edits:
                original = edits[row_id]["original"]
        frame = seg.get("frame") if isinstance(seg.get("frame"), str) and seg.get("frame") else card["frame"]
        picked = row_id in picks and picks[row_id].get("digest") == digest
        kept = bool(keeps and row_id in keeps and keeps[row_id].get("digest") == digest)
        if sent_rows and row_id in sent_rows:
            sent_status = "yes" if sent_rows[row_id] == digest else "changed"
        else:
            sent_status = "no"
        out_row = {
            "rowId": row_id,
            "digest": digest,
            "kind": "visual",
            "startMs": start_ms,
            "endMs": end_ms,
            "text": text_val,
            "shot": shot,
            "bestMs": best_ms,
            "frame": frame,
            "flags": _compute_flags(text_val, terms, place_tokens=place_tokens),
            "edited": edited,
            "original": original,
            "picked": picked,
            "kept": kept,
            "sent": sent_status,
        }
        built_rows.append(out_row)
        row_meta[row_id] = {
            "assetId": card["assetId"],
            "version": version,
            "kind": "visual",
            "startMs": start_ms,
            "endMs": end_ms,
            "row": out_row,
            "raw": seg,
        }

    for (start_ms, end_ms), (_, sp) in best_speech.items():
        text_val = str(sp["text"]).strip()
        row_id = _row_id_for(file_sha, start_ms, end_ms, "speech")
        digest = _row_digest("speech", text=text_val)
        edited = sp.get("by") == "human"
        original = None
        if edited:
            if isinstance(sp.get("original"), str):
                original = sp["original"]
            elif row_id in edits:
                original = edits[row_id]["original"]
        picked = row_id in picks and picks[row_id].get("digest") == digest
        kept = bool(keeps and row_id in keeps and keeps[row_id].get("digest") == digest)
        if sent_rows and row_id in sent_rows:
            sent_status = "yes" if sent_rows[row_id] == digest else "changed"
        else:
            sent_status = "no"
        out_row = {
            "rowId": row_id,
            "digest": digest,
            "kind": "speech",
            "startMs": start_ms,
            "endMs": end_ms,
            "text": text_val,
            "shot": "",
            "bestMs": None,
            "frame": card["frame"],
            "flags": _compute_flags(text_val, terms, place_tokens=place_tokens),
            "edited": edited,
            "original": original,
            "picked": picked,
            "kept": kept,
            "sent": sent_status,
        }
        built_rows.append(out_row)
        row_meta[row_id] = {
            "assetId": card["assetId"],
            "version": version,
            "kind": "speech",
            "startMs": start_ms,
            "endMs": end_ms,
            "row": out_row,
            "raw": sp,
        }

    built_rows.sort(key=lambda r: (r["startMs"], 0 if r["kind"] == "visual" else 1, r["endMs"]))
    return built_rows, bool(best_visual), has_people, unreadable, row_meta


def _assemble_trip(
    group: JsonRecord,
    state: JsonRecord,
    terms: dict[str, tuple[str, ...]],
    revision: int,
) -> tuple[JsonRecord, dict[str, JsonRecord], dict[tuple[str, int], JsonRecord]]:
    """Build full trip view, row_id index, and (assetId, version) index."""
    archive_dir = group["archiveDir"]
    trip_id = group["tripId"]
    picks = state["picks"]
    keeps = state.get("keeps") or {}
    clip_overrides = state["clips"]
    edits = state["edits"]
    sent_rec = state.get("sent")
    sent_rows = sent_rec["rows"] if isinstance(sent_rec, dict) else None

    sorted_entries = sorted(
        group["entries"],
        key=lambda pair: (str(pair[0].get("capturedAt") or ""), pair[0]["assetId"], pair[0]["version"]),
    )

    clips_out: list[dict[str, Any]] = []
    unseen_versions: list[dict[str, Any]] = []
    unseen_count = 0
    with_speech = 0
    asks_who_count = 0
    flagged_count = 0
    picked_rows = 0
    picked_clips = 0
    unreadable_total = 0
    latest_date = ""
    row_index: dict[str, dict[str, Any]] = {}
    clip_index: dict[tuple[str, int], dict[str, Any]] = {}

    for card, row in sorted_entries:
        version = row.get("version")
        file_sha = row.get("sha256") or row.get("source_sha256")
        built_rows, has_visual, has_people, unreadable, meta_map = _build_clip_rows(
            card, row, picks=picks, keeps=keeps, edits=edits, terms=terms, sent_rows=sent_rows,
        )
        unreadable_total += unreadable
        if type(version) is not int or version < 1 or not isinstance(file_sha, str) or not file_sha.strip():
            continue

        clip_date = _extract_date(card.get("capturedAt") or "")
        if clip_date and clip_date > latest_date:
            latest_date = clip_date

        key = _clip_key(card["assetId"], version)
        saved_meta = clip_overrides.get(key) or {}
        who = saved_meta.get("who", "")
        asks_who = has_people and not who
        idx_1based = len(clips_out) + 1
        custom_title = saved_meta.get("title", "")
        send_title = custom_title if custom_title else _default_send_title(
            card["title"], card.get("place") or "", archive_dir, idx_1based,
        )

        has_speech = any(r["kind"] == "speech" for r in built_rows)
        clip_picked = sum(1 for r in built_rows if r["picked"])
        has_flag = any(r["flags"] for r in built_rows)

        if not has_visual:
            unseen_count += 1
            if len(unseen_versions) < 50:
                unseen_versions.append({"assetId": card["assetId"], "version": version})
        if has_speech:
            with_speech += 1
        if asks_who:
            asks_who_count += 1
        if has_flag:
            flagged_count += 1
        picked_rows += clip_picked
        if clip_picked > 0:
            picked_clips += 1

        clip_obj = {
            "assetId": card["assetId"],
            "version": version,
            "sha256": file_sha.strip(),
            "title": card["title"],
            "sendTitle": send_title,
            "durationMs": card["durationMs"],
            "capturedAt": card["capturedAt"],
            "orientation": card["orientation"],
            "frame": card["frame"],
            "who": who,
            "asksWho": asks_who,
            "rows": built_rows,
        }
        clips_out.append(clip_obj)
        row_index.update(meta_map)
        clip_index[(card["assetId"], version)] = clip_obj

    if not latest_date:
        latest_date = _extract_date(archive_dir)

    custom_name = state.get("name") or ""
    label = custom_name or _default_trip_label(archive_dir)
    trip_summary = {
        "tripId": trip_id,
        "label": label,
        "date": latest_date,
        "clips": len(clips_out),
        "unseen": unseen_count,
        "pickedRows": picked_rows,
    }
    sent_summary: dict[str, Any] | None = None
    if isinstance(sent_rec, dict):
        sent_clips = sent_rec["clips"]
        gone = sum(1 for rid in sent_rec["rows"] if rid not in row_index)
        effective_name = (custom_name or "").strip() or _default_trip_title(latest_date)
        labels_changed = effective_name != sent_rec["name"]
        if not labels_changed:
            by_fp = {c["sha256"].lower(): c for c in clips_out}
            for ckey, smeta in sent_clips.items():
                cur_clip = None
                if ":" in ckey and not ckey.startswith("fp:"):
                    aid, _, ver_s = ckey.rpartition(":")
                    if ver_s.isdigit():
                        cur_clip = clip_index.get((aid, int(ver_s)))
                if cur_clip is None and smeta.get("fingerprint"):
                    cur_clip = by_fp.get(smeta["fingerprint"].lower())
                if cur_clip is not None and (cur_clip["sendTitle"], cur_clip["who"]) != (
                    smeta["sendTitle"],
                    smeta["who"],
                ):
                    labels_changed = True
                    break
        sent_summary = {
            "rows": len(sent_rec["rows"]),
            "clips": len(sent_clips),
            "at": sent_rec["at"],
            "gone": gone,
            "labelsChanged": labels_changed,
        }

    payload = {
        "trip": trip_summary,
        "name": custom_name,
        "clips": clips_out,
        "counts": {
            "clips": len(clips_out),
            "withSpeech": with_speech,
            "asksWho": asks_who_count,
            "flagged": flagged_count,
            "pickedRows": picked_rows,
            "pickedClips": picked_clips,
            "unreadable": unreadable_total,
        },
        "hidden": {
            "private": group["private"],
            "photos": group["photos"],
        },
        "unseen": {
            "count": unseen_count,
            "assetVersions": unseen_versions,
        },
        "sent": sent_summary,
        "revision": revision,
    }
    return payload, row_index, clip_index


def _select_from_view(
    view: JsonRecord,
    group: JsonRecord,
    state: JsonRecord,
    terms: dict[str, tuple[str, ...]],
    *,
    state_existed: bool,
    extra_skip_words: Sequence[str] | None = None,
) -> JsonRecord:
    """Compute rows to send and skipped rows with reasons from an assembled trip view (read-only)."""
    extra_words = _normalize_skip_words(extra_skip_words)
    picks = state.get("picks") or {}
    keeps = state.get("keeps") or {}
    declared_mode = state.get("selectionMode")
    if declared_mode in _selection_modes:
        mode = declared_mode
    else:
        mode = "manual" if state_existed else "auto"

    place_tokens_by_clip: dict[tuple[str, int], tuple[str, ...]] = {}
    trip_place_list: list[str] = []
    trip_place_seen: set[str] = set()
    for card, row in group.get("entries") or []:
        ver = row.get("version")
        if type(ver) is not int:
            continue
        ptoks = _place_candidates(card.get("place") or "")
        place_tokens_by_clip[(card["assetId"], ver)] = ptoks
        for tok in ptoks:
            if tok not in trip_place_seen:
                trip_place_seen.add(tok)
                trip_place_list.append(tok)
    trip_place_tokens = tuple(trip_place_list)

    date_str = str((view.get("trip") or {}).get("date") or "")
    neutral_trip_title = _default_trip_title(date_str)
    raw_trip_title = (view.get("name") or "").strip() or neutral_trip_title
    effective_trip_title = _sanitize_title(
        raw_trip_title,
        (neutral_trip_title, "一次拍摄", "素材"),
        terms,
        extra_words,
        place_tokens=trip_place_tokens,
    )

    selected_clips: list[dict[str, Any]] = []
    selected_rows_flat: list[dict[str, Any]] = []
    skipped_rows: list[dict[str, Any]] = []

    for clip_idx, clip in enumerate(view.get("clips") or [], start=1):
        asset_id = clip["assetId"]
        version = clip["version"]
        clip_place_tokens = place_tokens_by_clip.get((asset_id, version), ())
        clip_selected: list[dict[str, Any]] = []

        for row in clip.get("rows") or []:
            row_id = row["rowId"]
            digest = row["digest"]

            if mode == "manual":
                pick_rec = picks.get(row_id)
                if pick_rec is None:
                    skipped_rows.append({
                        "rowId": row_id,
                        "digest": digest,
                        "assetId": asset_id,
                        "version": version,
                        "kind": row["kind"],
                        "startMs": row["startMs"],
                        "endMs": row["endMs"],
                        "reasons": ["unpicked"],
                        "flags": [],
                        "matchedWords": [],
                    })
                    continue
                if pick_rec.get("digest") != digest:
                    skipped_rows.append({
                        "rowId": row_id,
                        "digest": digest,
                        "assetId": asset_id,
                        "version": version,
                        "kind": row["kind"],
                        "startMs": row["startMs"],
                        "endMs": row["endMs"],
                        "reasons": ["stale_pick"],
                        "flags": [],
                        "matchedWords": [],
                    })
                    continue

            flags = list(row.get("flags") or [])
            matched_extra = _match_extra_words(row["text"], extra_words)
            is_kept = row_id in keeps and keeps[row_id].get("digest") == digest

            if (flags or matched_extra) and not is_kept:
                reasons = list(flags)
                if matched_extra:
                    reasons.append("skip_word")
                skipped_rows.append({
                    "rowId": row_id,
                    "digest": digest,
                    "assetId": asset_id,
                    "version": version,
                    "kind": row["kind"],
                    "startMs": row["startMs"],
                    "endMs": row["endMs"],
                    "reasons": reasons,
                    "flags": flags,
                    "matchedWords": matched_extra,
                })
                continue

            authored_by = "human" if row.get("edited") else "ai"
            selected_row = {
                "rowId": row_id,
                "digest": digest,
                "kind": row["kind"],
                "startMs": row["startMs"],
                "endMs": row["endMs"],
                "text": row["text"],
                "shot": row["shot"],
                "bestMs": row["bestMs"],
                "authoredBy": authored_by,
                "edited": bool(row.get("edited")),
                "kept": bool(is_kept and (flags or matched_extra)),
            }
            clip_selected.append(selected_row)
            selected_rows_flat.append({
                "assetId": asset_id,
                "version": version,
                **selected_row,
            })

        if not clip_selected:
            continue

        effective_send_title = _sanitize_title(
            clip["sendTitle"],
            (f"第 {clip_idx} 条", f"片段 {clip_idx}", f"#{clip_idx}"),
            terms,
            extra_words,
            place_tokens=clip_place_tokens,
        )
        raw_who = clip.get("who") or ""
        effective_who = (
            ""
            if raw_who and _has_sensitive_match(raw_who, terms, extra_words, place_tokens=clip_place_tokens)
            else raw_who
        )
        selected_clips.append({
            "assetId": asset_id,
            "version": version,
            "sha256": clip["sha256"],
            "sendTitle": effective_send_title,
            "durationMs": clip["durationMs"],
            "orientation": clip["orientation"],
            "who": effective_who,
            "rows": clip_selected,
        })

    hidden = dict(view.get("hidden") or {"private": 0, "photos": 0})
    return {
        "tripId": group["tripId"],
        "title": effective_trip_title,
        "mode": mode,
        "revision": view["revision"],
        "clips": selected_clips,
        "selected": selected_rows_flat,
        "skipped": skipped_rows,
        "hidden": hidden,
        "counts": {
            "selectedRows": len(selected_rows_flat),
            "selectedClips": len(selected_clips),
            "skippedRows": len(skipped_rows),
            "privateClips": int(hidden.get("private") or 0),
            "unreadable": int((view.get("counts") or {}).get("unreadable") or 0),
        },
    }


def select_trip_rows(
    app: StudioApplication,
    trip_id: str,
    *,
    extra_skip_words: Sequence[str] | None = None,
) -> JsonRecord:
    """Read-only selection of rows to send and skipped rows with reasons for a trip."""
    _trip_state_path(app, trip_id)
    extra_words = _normalize_skip_words(extra_skip_words)
    index = _load_index(app)
    groups = _group_trips(index)
    group = groups.get(trip_id)
    if group is None:
        raise TripTextError(404, "trip_missing", "没找到这一趟拍摄，请刷新后再试。")
    state, state_existed = _read_trip_state_with_meta(app, trip_id)
    terms = _load_terms()
    view, _, _ = _assemble_trip(group, state, terms, int(index.get("revision") or 0))
    return _select_from_view(
        view,
        group,
        state,
        terms,
        state_existed=state_existed,
        extra_skip_words=extra_words,
    )


def show_trip(app: StudioApplication, trip_id: str) -> JsonRecord:
    _trip_state_path(app, trip_id)
    index = _load_index(app)
    groups = _group_trips(index)
    group = groups.get(trip_id)
    if group is None:
        raise TripTextError(404, "trip_missing", "没找到这一趟拍摄，请刷新后再试。")
    state = _read_trip_state(app, trip_id)
    terms = _load_terms()
    view, _, _ = _assemble_trip(group, state, terms, int(index.get("revision") or 0))
    return view


def mark_rows(app: StudioApplication, trip_id: str, rows_req: list[JsonRecord], on: bool) -> JsonRecord:
    _trip_state_path(app, trip_id)
    if not isinstance(rows_req, list) or not (1 <= len(rows_req) <= 500) or type(on) is not bool:
        raise TripTextError(422, "invalid_parameters", "请检查勾选的行和状态。")
    terms = _load_terms()
    with _trip_lock(app, trip_id):
        index = _load_index(app)
        groups = _group_trips(index)
        group = groups.get(trip_id)
        if group is None:
            raise TripTextError(404, "trip_missing", "没找到这一趟拍摄，请刷新后再试。")
        state = _read_trip_state(app, trip_id)
        _, row_index, _ = _assemble_trip(group, state, terms, int(index.get("revision") or 0))

        # Validate all rowIds exist before mutating any state.
        for item in rows_req:
            row_id = item.get("rowId") if isinstance(item, dict) else None
            if not isinstance(row_id, str) or row_id not in row_index:
                raise TripTextError(404, "row_missing", "没找到这一行文字，请刷新后再试。")

        stale: list[str] = []
        stale_seen: set[str] = set()
        now = now_iso()
        for item in rows_req:
            row_id = item["rowId"]
            expected_digest = item.get("digest")
            current_digest = row_index[row_id]["row"]["digest"]
            if expected_digest != current_digest:
                if row_id not in stale_seen:
                    stale.append(row_id)
                    stale_seen.add(row_id)
                continue
            if on:
                state["picks"][row_id] = {"digest": current_digest, "at": now}
            else:
                state["picks"].pop(row_id, None)

        _write_trip_state(app, trip_id, state)
        picked_rows = sum(
            1
            for rid, meta in row_index.items()
            if rid in state["picks"] and state["picks"][rid].get("digest") == meta["row"]["digest"]
        )
        return {"pickedRows": picked_rows, "stale": stale}


def keep_row(app: StudioApplication, trip_id: str, row_id: str, digest: str, on: bool) -> JsonRecord:
    """Add or remove a flagged row in state['keeps'] so auto/manual delivery includes or skips it."""
    _trip_state_path(app, trip_id)
    if not isinstance(row_id, str) or not row_id or not isinstance(digest, str) or not digest or type(on) is not bool:
        raise TripTextError(422, "invalid_parameters", "请检查要保留的行和状态。")
    terms = _load_terms()
    with _trip_lock(app, trip_id):
        index = _load_index(app)
        groups = _group_trips(index)
        group = groups.get(trip_id)
        if group is None:
            raise TripTextError(404, "trip_missing", "没找到这一趟拍摄，请刷新后再试。")
        state, state_existed = _read_trip_state_with_meta(app, trip_id)
        _, row_index, _ = _assemble_trip(group, state, terms, int(index.get("revision") or 0))
        meta = row_index.get(row_id)
        if meta is None:
            raise TripTextError(404, "row_missing", "没找到这一行文字，请刷新后再试。")
        current_digest = meta["row"]["digest"]
        if digest != current_digest:
            raise TripTextError(409, "row_changed", "这一行文字刚刚变过了，请重新读取后再操作。")
        if not state_existed and "selectionMode" not in state:
            state["selectionMode"] = "auto"
        keeps = state.setdefault("keeps", {})
        if on:
            keeps[row_id] = {"digest": current_digest, "at": now_iso()}
        else:
            keeps.pop(row_id, None)
        _write_trip_state(app, trip_id, state)
        return {"tripId": trip_id, "rowId": row_id, "kept": on, "digest": current_digest}


def label_trip(
    app: StudioApplication,
    *,
    trip_id: str | None = None,
    name: JsonValue = None,
    asset_id: str | None = None,
    version: int | None = None,
    title: JsonValue = None,
    who: JsonValue = None,
) -> JsonRecord:
    has_name = name is not None
    has_title = title is not None
    has_who = who is not None
    has_asset = asset_id is not None

    if not has_name and not (has_asset and (has_title or has_who)):
        raise TripTextError(422, "invalid_parameters", "请提供要修改的名称或人物。")
    if has_asset and (type(version) is not int or version < 1):
        raise TripTextError(422, "invalid_parameters", "请提供正确的素材版本号。")

    clean_name = _clean_text_limit(name, max_len=30, allow_empty=True) if has_name else None
    clean_title = _clean_text_limit(title, max_len=30, allow_empty=True) if has_title else None
    clean_who = _clean_text_limit(who, max_len=12, allow_empty=True) if has_who else None

    index = _load_index(app)
    groups = _group_trips(index)
    resolved_trip_id = trip_id
    if resolved_trip_id is None:
        if not has_asset:
            raise TripTextError(404, "trip_missing", "没找到这一趟拍摄，请刷新后再试。")
        for tid, grp in groups.items():
            if any(c["assetId"] == asset_id and r.get("version") == version for c, r in grp["entries"]):
                resolved_trip_id = tid
                break
        if resolved_trip_id is None:
            raise TripTextError(404, "row_missing", "没找到这条视频，请刷新后再试。")

    _trip_state_path(app, resolved_trip_id)
    terms = _load_terms()
    with _trip_lock(app, resolved_trip_id):
        index = _load_index(app)
        groups = _group_trips(index)
        group = groups.get(resolved_trip_id)
        if group is None:
            raise TripTextError(404, "trip_missing", "没找到这一趟拍摄，请刷新后再试。")
        state = _read_trip_state(app, resolved_trip_id)
        _, _, clip_index = _assemble_trip(group, state, terms, int(index.get("revision") or 0))

        result: dict[str, Any] = {"tripId": resolved_trip_id}
        if clean_name is not None:
            state["name"] = clean_name
            result["name"] = clean_name

        if has_asset:
            assert version is not None
            if (asset_id, version) not in clip_index:
                raise TripTextError(404, "row_missing", "没找到这条视频，请刷新后再试。")
            ckey = _clip_key(asset_id, version)
            entry = dict(state["clips"].get(ckey) or {})
            if clean_title is not None:
                if clean_title:
                    entry["title"] = clean_title
                else:
                    entry.pop("title", None)
            if clean_who is not None:
                if clean_who:
                    entry["who"] = clean_who
                else:
                    entry.pop("who", None)
            if entry:
                state["clips"][ckey] = entry
            else:
                state["clips"].pop(ckey, None)

        _write_trip_state(app, resolved_trip_id, state)

        if has_asset:
            assert version is not None
            _, _, updated_clips = _assemble_trip(group, state, terms, int(index.get("revision") or 0))
            updated = updated_clips[(asset_id, version)]
            saved_entry = state["clips"].get(_clip_key(asset_id, version)) or {}
            result.update({
                "assetId": asset_id,
                "version": version,
                "title": saved_entry.get("title", ""),
                "sendTitle": updated["sendTitle"],
                "who": updated["who"],
                "asksWho": updated["asksWho"],
            })
        return result


def _update_index_row(
    app: StudioApplication,
    asset_id: str,
    version: int,
    start_ms: int,
    end_ms: int,
    *,
    array_key: str,
    transform: Callable[[JsonRecord], tuple[JsonRecord | None, _T]],
) -> _T:
    """Lock index, locate version and matching (startMs, endMs) row in array_key, transform, and write back."""
    idx_path = _index_path(app)
    with asset_library_index._locked(idx_path):
        index = _load_index(app)
        pos_by_id = {a["asset_id"]: i for i, a in enumerate(index.get("assets") or [])}
        asset = asset_library_index._lookup(index, asset_id)
        if asset is None:
            raise TripTextError(404, "row_missing", "没找到这一行文字，请刷新后再试。")
        asset_idx = pos_by_id[asset["asset_id"]]
        versions = deepcopy(asset["versions"])
        ver_matches = [i for i, v in enumerate(versions) if v.get("version") == version]
        if not ver_matches:
            raise TripTextError(404, "row_missing", "没找到这一行文字，请刷新后再试。")
        ver_idx = ver_matches[0]
        rows_list = list(versions[ver_idx].get(array_key) or [])
        matches = [
            (pos, item)
            for pos, item in enumerate(rows_list)
            if isinstance(item, dict) and item.get("startMs") == start_ms and item.get("endMs") == end_ms
        ]
        if not matches:
            raise TripTextError(409, "row_changed", "这一行文字刚刚变过了，请重新读取后再改。")
        target_pos, chosen = max(
            matches,
            key=lambda pair: (
                1 if pair[1].get("by") == "human" else 0,
                str(pair[1].get("updatedAt") or pair[1].get("at") or ""),
                pair[0],
            ),
        )
        updated_item, result = transform(chosen)
        if updated_item is None:
            return result
        rows_list[target_pos] = updated_item
        versions[ver_idx][array_key] = rows_list
        if ver_idx == len(versions) - 1:
            payload = {**asset, "versions": versions}
            updated_index, _ = asset_library_index.upsert_asset(index, payload)
        else:
            updated_asset = {**asset, "versions": versions}
            all_assets = [updated_asset if i == asset_idx else a for i, a in enumerate(index["assets"])]
            updated_index = deepcopy(asset_library_index._build_index(index, index["revision"] + 1, all_assets))
        try:
            asset_library_index._write(idx_path, updated_index)
        except PermissionError as exc:
            raise TripTextError(403, "folder_denied", "素材库所在的文件夹没有写入权限。") from exc
        except OSError as exc:
            raise TripTextError(503, "index_unreadable", "素材索引没有存下来，原片没有动。") from exc
        return result


def _mutate_index_speech(
    app: StudioApplication,
    asset_id: str,
    version: int,
    start_ms: int,
    end_ms: int,
    *,
    expected_digest: str | None,
    new_text: str | None,
    unfix: bool,
    fallback_original: str | None = None,
    fallback_prev_by: str | None = None,
) -> tuple[str, str | None]:
    """Update or restore one speech row via _update_index_row."""
    def _transform(chosen: JsonRecord) -> tuple[JsonRecord | None, tuple[str, str | None]]:
        old_text = str(chosen.get("text") or "").strip()
        old_by = chosen.get("by") if isinstance(chosen.get("by"), str) else None
        if expected_digest is not None and _row_digest("speech", text=old_text) != expected_digest:
            raise TripTextError(409, "row_changed", "这一行文字刚刚变过了，请重新读取后再改。")
        updated_item = deepcopy(chosen)
        if unfix:
            orig = updated_item.get("original") if isinstance(updated_item.get("original"), str) else fallback_original
            if not orig or updated_item.get("by") != "human":
                return None, (old_text, old_by)
            updated_item["text"] = orig
            updated_item.pop("original", None)
            prev_by = updated_item.pop("prevBy", fallback_prev_by)
            if isinstance(prev_by, str) and prev_by:
                updated_item["by"] = prev_by
            else:
                updated_item.pop("by", None)
            updated_item["updatedAt"] = now_iso()
            return updated_item, (old_text, old_by)
        assert new_text is not None
        if updated_item.get("by") != "human":
            updated_item["original"] = old_text
            if old_by is not None:
                updated_item["prevBy"] = old_by
        elif not isinstance(updated_item.get("original"), str):
            updated_item["original"] = fallback_original if fallback_original is not None else old_text
        updated_item["text"] = new_text
        updated_item["by"] = "human"
        updated_item["updatedAt"] = now_iso()
        return updated_item, (old_text, old_by)

    return _update_index_row(
        app, asset_id, version, start_ms, end_ms, array_key="speech", transform=_transform,
    )


def _restore_index_visual(
    app: StudioApplication,
    asset_id: str,
    version: int,
    start_ms: int,
    end_ms: int,
    *,
    original_text: str,
    prev_by: str | None,
) -> None:
    def _transform(chosen: JsonRecord) -> tuple[JsonRecord, None]:
        updated_seg = deepcopy(chosen)
        updated_seg["visual"] = original_text
        updated_seg.pop("original", None)
        if isinstance(prev_by, str) and prev_by and prev_by != "human":
            updated_seg["by"] = prev_by
        else:
            updated_seg["by"] = "ai"
        updated_seg["updatedAt"] = now_iso()
        return updated_seg, None

    _update_index_row(
        app, asset_id, version, start_ms, end_ms, array_key="segments", transform=_transform,
    )


def fix_row(
    app: StudioApplication,
    trip_id: str,
    row_id: str,
    digest: str,
    text: JsonValue,
    *,
    is_agent: bool,
) -> JsonRecord:
    _trip_state_path(app, trip_id)
    clean_text = _clean_text_limit(text, max_len=2000, allow_empty=False)
    terms = _load_terms()

    with _trip_lock(app, trip_id):
        index = _load_index(app)
        groups = _group_trips(index)
        group = groups.get(trip_id)
        if group is None:
            raise TripTextError(404, "trip_missing", "没找到这一趟拍摄，请刷新后再试。")
        state = _read_trip_state(app, trip_id)
        _, row_index, _ = _assemble_trip(group, state, terms, int(index.get("revision") or 0))
        meta = row_index.get(row_id)
        if meta is None:
            raise TripTextError(404, "row_missing", "没找到这一行文字，请刷新后再试。")
        current_row = meta["row"]
        if digest != current_row["digest"]:
            raise TripTextError(409, "row_changed", "这一行文字刚刚变过了，请重新读取后再改。")

        was_picked = current_row["picked"]
        old_text = current_row["text"]
        old_by = meta["raw"].get("by") if isinstance(meta["raw"].get("by"), str) else None

        if meta["kind"] == "visual":
            try:
                segment_actions.fix_segment(
                    app,
                    meta["assetId"],
                    meta["version"],
                    meta["startMs"],
                    meta["endMs"],
                    visual=clean_text,
                )
            except segment_actions.SegmentActionError as exc:
                if exc.code == "range_changed":
                    raise TripTextError(409, "row_changed", "这一行文字刚刚变过了，请重新读取后再改。") from exc
                if exc.code in ("asset_not_found", "version_not_found"):
                    raise TripTextError(404, "row_missing", "没找到这一行文字，请刷新后再试。") from exc
                if exc.status == 403:
                    raise TripTextError(403, "folder_denied", "素材库所在的文件夹没有读写权限。") from exc
                raise TripTextError(503, "index_unreadable", "素材索引没有存下来，原片没有动。") from exc
            if row_id not in state["edits"]:
                state["edits"][row_id] = {"original": old_text, "prevBy": old_by}
            new_digest = _row_digest(
                "visual", text=clean_text, shot=current_row["shot"], best_ms=current_row["bestMs"],
            )
        else:
            existing_edit = state["edits"].get(row_id)
            _mutate_index_speech(
                app,
                meta["assetId"],
                meta["version"],
                meta["startMs"],
                meta["endMs"],
                expected_digest=digest,
                new_text=clean_text,
                unfix=False,
                fallback_original=existing_edit["original"] if existing_edit else None,
                fallback_prev_by=existing_edit.get("prevBy") if existing_edit else None,
            )
            if row_id not in state["edits"]:
                state["edits"][row_id] = {"original": old_text, "prevBy": old_by}
            new_digest = _row_digest("speech", text=clean_text)

        if was_picked:
            if is_agent:
                state["picks"].pop(row_id, None)
            else:
                state["picks"][row_id] = {"digest": new_digest, "at": now_iso()}
        elif row_id in state["picks"]:
            state["picks"].pop(row_id, None)

        keeps = state.get("keeps")
        if isinstance(keeps, dict):
            keeps.pop(row_id, None)

        _write_trip_state(app, trip_id, state)

        fresh_index = _load_index(app)
        fresh_group = _group_trips(fresh_index).get(trip_id)
        if fresh_group is None:
            raise TripTextError(404, "trip_missing", "没找到这一趟拍摄，请刷新后再试。")
        view, fresh_rows, _ = _assemble_trip(fresh_group, state, terms, int(fresh_index.get("revision") or 0))
        if row_id not in fresh_rows:
            raise TripTextError(404, "row_missing", "没找到这一行文字，请刷新后再试。")
        return {"row": fresh_rows[row_id]["row"], "pickedRows": view["counts"]["pickedRows"]}


def unfix_row(app: StudioApplication, trip_id: str, row_id: str) -> JsonRecord:
    _trip_state_path(app, trip_id)
    terms = _load_terms()

    with _trip_lock(app, trip_id):
        index = _load_index(app)
        groups = _group_trips(index)
        group = groups.get(trip_id)
        if group is None:
            raise TripTextError(404, "trip_missing", "没找到这一趟拍摄，请刷新后再试。")
        state = _read_trip_state(app, trip_id)
        view, row_index, _ = _assemble_trip(group, state, terms, int(index.get("revision") or 0))
        meta = row_index.get(row_id)
        if meta is None:
            raise TripTextError(404, "row_missing", "没找到这一行文字，请刷新后再试。")

        current_row = meta["row"]
        edit_rec = state["edits"].get(row_id)
        original_text = current_row["original"] or (edit_rec["original"] if edit_rec else None)
        if not current_row["edited"] or original_text is None:
            return {"row": current_row, "pickedRows": view["counts"]["pickedRows"]}

        prev_by = edit_rec.get("prevBy") if edit_rec else None
        if meta["kind"] == "visual":
            _restore_index_visual(
                app,
                meta["assetId"],
                meta["version"],
                meta["startMs"],
                meta["endMs"],
                original_text=original_text,
                prev_by=prev_by,
            )
        else:
            _mutate_index_speech(
                app,
                meta["assetId"],
                meta["version"],
                meta["startMs"],
                meta["endMs"],
                expected_digest=None,
                new_text=None,
                unfix=True,
                fallback_original=original_text,
                fallback_prev_by=prev_by,
            )

        state["edits"].pop(row_id, None)
        state["picks"].pop(row_id, None)
        keeps = state.get("keeps")
        if isinstance(keeps, dict):
            keeps.pop(row_id, None)
        _write_trip_state(app, trip_id, state)

        fresh_index = _load_index(app)
        fresh_group = _group_trips(fresh_index).get(trip_id)
        if fresh_group is None:
            raise TripTextError(404, "trip_missing", "没找到这一趟拍摄，请刷新后再试。")
        fresh_view, fresh_rows, _ = _assemble_trip(fresh_group, state, terms, int(fresh_index.get("revision") or 0))
        if row_id not in fresh_rows:
            raise TripTextError(404, "row_missing", "没找到这一行文字，请刷新后再试。")
        return {"row": fresh_rows[row_id]["row"], "pickedRows": fresh_view["counts"]["pickedRows"]}


def _handle(ctx: RequestContext, op: str, value: JsonRecord) -> tuple[int, JsonRecord]:
    try:
        if op == "trip_text.mark":
            return 200, {"ok": True, "data": mark_rows(ctx.app, value["tripId"], value["rows"], value["on"])}
        if op == "trip_text.label":
            data = label_trip(
                ctx.app,
                trip_id=value.get("tripId"),
                name=value.get("name"),
                asset_id=value.get("assetId"),
                version=value.get("version"),
                title=value.get("title"),
                who=value.get("who"),
            )
            return 200, {"ok": True, "data": data}
        if op == "trip_text.fix":
            data = fix_row(
                ctx.app,
                value["tripId"],
                value["rowId"],
                value["digest"],
                value["text"],
                is_agent=not is_trusted_web(ctx, op),
            )
            return 200, {"ok": True, "data": data}
        if op == "trip_text.unfix":
            data = unfix_row(ctx.app, value["tripId"], value["rowId"])
            return 200, {"ok": True, "data": data}
        return 404, {"ok": False, "error": {"code": "route_not_found", "message": "接口不存在。"}}
    except TripTextError as exc:
        return exc.status, {"ok": False, "error": {"code": exc.code, "message": exc.message}}
    except PermissionError:
        return 403, {"ok": False, "error": {"code": "folder_denied", "message": "素材或状态目录没有读写权限。"}}
    except (asset_library_index.AssetIndexError, OSError) as exc:
        if isinstance(exc.__cause__, PermissionError):
            return 403, {"ok": False, "error": {"code": "folder_denied", "message": "素材或状态目录没有读写权限。"}}
        return 503, {"ok": False, "error": {"code": "index_unreadable", "message": "素材索引读不到，原片没有动。"}}


def footage_bindings():
    """Yield (spec, handler) pairs for trip_text.{mark,label,fix,unfix}."""
    text = {"type": "string"}
    nonempty = {"type": "string", "minLength": 1}
    version_num = {"type": "integer", "minimum": 1}
    common = {
        "key": {"type": "string", "minLength": 1, "maxLength": 200},
        "revision": {"type": ["integer", "string"]},
    }
    failure = {"type": "object", "required": ["ok", "error"], "properties": {"ok": {"const": False}}}

    def ok(*names: str) -> JsonRecord:
        return {
            "type": "object",
            "required": ["ok", "data"],
            "properties": {"ok": {"const": True}, "data": {"type": "object", "required": list(names)}},
        }

    err_responses = {code: failure for code in ("400", "403", "404", "409", "422", "503")}

    yield {
        "op": "trip_text.mark",
        "authorization": "browser",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["tripId", "rows", "on"],
            "properties": {
                **common,
                "tripId": nonempty,
                "rows": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 500,
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["rowId", "digest"],
                        "properties": {"rowId": nonempty, "digest": nonempty},
                    },
                },
                "on": {"type": "boolean"},
            },
        },
        "responses": {"200": ok("pickedRows", "stale"), **err_responses},
    }, _handle

    yield {
        "op": "trip_text.label",
        "authorization": "browser",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                **common,
                "tripId": nonempty,
                "name": text,
                "assetId": nonempty,
                "version": version_num,
                "title": text,
                "who": text,
            },
        },
        "responses": {"200": ok("tripId"), **err_responses},
    }, _handle

    yield {
        "op": "trip_text.fix",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["tripId", "rowId", "digest", "text"],
            "properties": {
                **common,
                "tripId": nonempty,
                "rowId": nonempty,
                "digest": nonempty,
                "text": text,
            },
        },
        "responses": {"200": ok("row", "pickedRows"), **err_responses},
    }, _handle

    yield {
        "op": "trip_text.unfix",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["tripId", "rowId"],
            "properties": {
                **common,
                "tripId": nonempty,
                "rowId": nonempty,
            },
        },
        "responses": {"200": ok("row", "pickedRows"), **err_responses},
    }, _handle


__all__ = [
    "TripTextError",
    "fix_row",
    "footage_bindings",
    "label_trip",
    "mark_rows",
    "select_trip_rows",
    "show_trip",
    "unfix_row",
]

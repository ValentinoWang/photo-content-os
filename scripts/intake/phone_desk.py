#!/usr/bin/env python3
"""One-command Mac orchestration for phone photo review: scan, view, apply opinions, pack, send, sync, and status."""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue


_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
_REPO_ROOT_DIR = str(_Path(__file__).resolve().parents[2])
for _dir in (_REPO_ROOT_DIR, _SCRIPTS_ROOT_DIR):
    if _dir not in _sys.path:
        _sys.path.insert(0, _dir)

import argparse
import hashlib
import json
import os
import re
import secrets
import shutil
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from intake import (
    phone_film,
    phone_originals,
    phone_pack,
    phone_port,
    phone_sync,
    phone_transfer,
    photos_album_pull,
    photos_folder,
    photos_triage,
    photos_viewing,
)
from media import path_inside
from runtime_paths import local_media_root
from studio.desk import device as studio_device
from studio.script_sheet.desk_port import (
    DeskAway,
    DeskDenied,
    DeskPortError,
    DeskUnreadable,
    DeskUnsupported,
)


STATE_SCHEMA_VERSION = 1
DEFAULT_LOOKBACK_DAYS = 7
OVERLAP_DAYS = 30
HOLD_MIN_NEW_PHOTOS = 30
HOLD_MIN_INTERVAL_DAYS = 7
MAX_RUN_ROUNDS = 6

DEVICE_NOT_PAIRED_MESSAGE = "先在制作台设置里填配对码。"
CONNECT_REQUIRED_MESSAGE = "先运行 phone_desk.py connect。"
CONNECT_EXPIRED_MESSAGE = "制作台连接已过期，先运行 phone_desk.py connect。"
BINDING_UNREADABLE_MESSAGE = "配对记录读不了，先停下来排查。"
WAIT_APPROVAL_MESSAGE = "在手机上核对后点允许，再跑一次这条命令"
DEFAULT_CONNECT_NAME = "制作台"
TAIPEI_TZ = timezone(timedelta(hours=8))
_DEVICE_ID_RE = re.compile(r"\Adev_[\w-]{1,120}\Z", re.ASCII)
_EXPIRED_CODES = frozenset({"expired", "auth_expired", "token_expired"})

_VALID_RUN_STAGES = frozenset({"scanned", "viewed", "opinions_applied", "packed"})
_HEX32_RE = re.compile(r"\A[0-9a-f]{32}\Z")
_HEX64_RE = re.compile(r"\A[0-9a-f]{64}\Z")
_PATH_TOKEN_RE = re.compile(r"(?:/[A-Za-z0-9._\-\u4e00-\u9fff]+){2,}")
_TRACEBACK_RE = re.compile(r"traceback|\bfile\s+\"", re.IGNORECASE)
_BATCH_TOKEN_RE = re.compile(r"(?:triage-[A-Za-z0-9._-]+|trip-[A-Za-z0-9._-]+|\b[0-9a-f]{32}\b)")

_UNPAIRED_CODES = frozenset({
    "unauthenticated",
    "unauthorized",
    "expired",
    "auth_expired",
    "token_expired",
    "revoked",
    "pairing_revoked",
    "unpaired",
    "not_logged_in",
    "scope_denied",
    "forbidden",
    "operation_not_allowed",
})

_QUOTA_CODES = frozenset({
    "quota_exhausted",
    "rate_limited",
    "too_many_requests",
    "resource_exhausted",
})

_TIMEOUT_CODES = frozenset({
    "timeout",
    "helper_timeout",
    "auth_timeout",
    "send_unsure",
    "result_unsure",
})

_AUTH_CODES: Mapping[str, str] = {
    "auth_not_determined": "照片访问权限还没授权，请先开启完全访问。",
    "auth_denied": "照片访问权限被拒绝了，请去系统设置开启完全访问。",
    "auth_restricted": "照片访问受系统限制，没法读取照片库。",
    "auth_limited": "照片访问只有部分权限，请改成完全访问后再跑。",
    "auth_timeout": "等照片访问授权超时了，稍后再试。",
    "auth_unknown": "暂时没法确认照片访问权限，先停下了。",
}

_VIEW_ERROR_MESSAGES: Mapping[str, str] = {
    "not_logged_in": "Antigravity 4 号没登录，停在看图没发给手机。",
    "quota_exhausted": "Antigravity 4 号额度满了，停在看图没发给手机。",
    "timeout": "Antigravity 4 号看图超时了，停在看图没发给手机。",
    "interrupted": "看图途中被中断了，停在看图没发给手机。",
    "canary_failed": "混入的核验假图没看对，停在看图没发给手机。",
    "account_disabled": "Antigravity 4 号已停用，停在看图没发给手机。",
    "account_crosstalk": "Antigravity 4 号有串号风险，停在看图没发给手机。",
    "cli_unavailable": "找不到看图程序，停在看图没发给手机。",
    "cli_failed": "Antigravity 4 号看图失败，停在看图没发给手机。",
    "output_missing": "看图没有给出结果文件，停在看图没发给手机。",
    "output_invalid_json": "看图结果格式不对，停在看图没发给手机。",
    "output_count_mismatch": "看图结果条数对不上，停在看图没发给手机。",
    "output_id_mismatch": "看图结果编号对不上，停在看图没发给手机。",
    "output_schema_invalid": "看图结果格式不合格，停在看图没发给手机。",
    "no_eligible_items": "没有可以给模型看的小图，停在看图没发给手机。",
    "rules_not_logged_in": "读用户判法时策划台没登录，停在看图没发给手机。",
    "rules_quota_exhausted": "读用户判法时策划台额度满了，停在看图没发给手机。",
    "rules_timeout": "读用户判法超时了，停在看图没发给手机。",
    "rules_unsupported": "策划台当前版本不支持读取用户判法，停在看图没发给手机。",
    "rules_unreadable": "用户判法读不了，停在看图没发给手机。",
    "rules_invalid": "用户判法格式不对，停在看图没发给手机。",
    "rules_account_mismatch": "策划台配对账号不一致，停在看图没发给手机。",
    "rules_unavailable": "暂时连不上策划台读用户判法，停在看图没发给手机。",
    "disk_disconnected": "外接盘没插上或已断开，停在看图没发给手机。",
    "batch_not_found": "找不到这一轮的扫描记录，先停下了。",
    "batch_unreadable": "扫描记录读不了，先停下了。",
    "viewing_progress_unreadable": "看图进度文件读不了，停在看图没发给手机。",
}

_STAGE_LABELS: Mapping[str, str] = {
    "scan": "取小图",
    "scanned": "看图",
    "view": "看图",
    "viewed": "并意见",
    "apply_opinions": "并意见",
    "opinions_applied": "打包",
    "pack": "打包",
    "packed": "发送",
    "send": "发送",
    "done": "已发完",
}


class _DeskStateError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _desk_state_root(media_root: Path) -> Path:
    return media_root / ".desk-state" / "phone-desk"


def _safe_one_line(text: JsonValue, fallback: str, *, excluded_albums: Sequence[str] = ()) -> str:
    if not isinstance(text, str):
        return fallback
    cleaned = " ".join(text.splitlines()).strip()
    if not cleaned:
        return fallback
    if _PATH_TOKEN_RE.search(cleaned) or _TRACEBACK_RE.search(cleaned) or _BATCH_TOKEN_RE.search(cleaned):
        return fallback
    for album in excluded_albums:
        if album and album in cleaned:
            return fallback
    if len(cleaned) > 120:
        return fallback
    return cleaned


def _describe_common_error(code: str, *, stage: str = "操作") -> str:
    if code == "disk_disconnected":
        return "外接盘没插上或已断开，先停下了。"
    if code in _AUTH_CODES:
        return _AUTH_CODES[code]
    if code == "busy":
        return "已经有一个整理任务在跑，等它结束再来。"
    if code in {"no_space", "desk_photo_storage_full"}:
        return "空间满了，先停下来了。"
    if code == "space_unreadable":
        return "读不到磁盘剩余空间，先停下来了。"
    if code == "settings_unreadable":
        return "设置文件读不了，先停下来排查。"
    if code == "state_unreadable":
        return "进度记录读不了，先停下来排查。"
    if code == phone_port.DESKTOP_OUTDATED_CODE:
        return phone_port.DESKTOP_OUTDATED_MESSAGE
    if code == phone_port.VERSION_UNREADABLE_CODE:
        return phone_port.VERSION_UNREADABLE_MESSAGE
    if code in {
        "unsupported",
        "unsupported_operation",
        "handler_missing",
        "not_implemented",
        "command_not_found",
        "unknown_command",
        "unknown_subcommand",
        "desk_unsupported",
    }:
        return phone_port.SERVER_PHOTOS_UNSUPPORTED_MESSAGE
    if code in {"transfer_state_unreadable", "pack_mapping_unreadable", "sync_state_unreadable"}:
        return "本机记录损坏或读不了，先停下来排查。"
    if code == "device_not_paired":
        return DEVICE_NOT_PAIRED_MESSAGE
    if code == "binding_unreadable":
        return BINDING_UNREADABLE_MESSAGE
    if code in _EXPIRED_CODES:
        return CONNECT_EXPIRED_MESSAGE
    if code in _UNPAIRED_CODES:
        return CONNECT_REQUIRED_MESSAGE
    if code == "account_mismatch":
        return "策划台配对账号变了，先停下来以免发错。"
    if code in _QUOTA_CODES:
        return "额度满了或触发限流，稍后再跑。"
    if code == "helper_timeout":
        return "读取照片库超时了，稍后再跑。"
    if code == "helper_outdated":
        return "照片导出小程序版本太旧，请重新编译小程序后再跑。"
    if code == "invalid_exclude_ids_file":
        return "已看过照片列表文件读不了，先停下来排查。"
    if code == "send_unsure":
        return "发送超时或远端结果未知，下次再跑会接着确认。"
    if code == "result_unsure":
        return "上报结果超时，下次同步会接着补报。"
    if code in _TIMEOUT_CODES:
        return f"{stage}超时或暂时连不上，稍后再跑。"
    if code in {"invalid_argument", "invalid_arguments"}:
        return "参数不对，请检查后再试。"
    if code == "batch_has_decisions":
        return "这一轮已有人工判断，不再重算。"
    if code == "batch_already_sent":
        return "这一轮已经发过，不再重算。"
    if code == "raw_items_missing":
        return "缺少原始扫描条目，没法重算。"
    if code in {"raw_items_unreadable", "batch_unreadable", "decisions_unreadable", "model_opinions_unreadable", "viewing_progress_unreadable"}:
        return "本机批次文件读不了，先停下来排查。"
    if code == "album_ownership_unreadable":
        return "照片所属相册读不了，为防漏发已停下。"
    if code == "desk_photo_stale":
        return "策划台上的批次版本变了，先停下来了。"
    if code == "batch_already_withdrawn":
        return "这批已经撤回过，需要先重新打包。"
    if code == "withdraw_pending":
        return "上一轮撤回还没确认，先处理完再发。"
    if code == "pending_digest_mismatch":
        return "上次发送结果未知且内容对不上，先停下来排查。"
    if code == "run_in_progress":
        return "上一轮还没跑完，先不带起始日期接着跑完。"
    if code == "unsupported_platform":
        return "当前系统不能直接访问照片库。"
    if code == "pagination_stalled":
        return "这一批照片时间没推进又没取完，先停下来以免死循环。"
    if code == "folder_not_found":
        return "找不到指定的文件夹，请检查后再试。"
    if code == "not_a_directory":
        return "指定的路径不是文件夹，请检查后再试。"
    if code == "folder_unreadable":
        return "指定的文件夹读不了或没有权限，先停下来了。"
    if code == "symlink_not_allowed":
        return "不支持直接扫描符号链接目录。"
    if code == "photos_library_not_allowed":
        return "不支持直接扫描照片图库包（.photoslibrary）。"
    if code == "folder_all_unreadable":
        return "文件夹里的照片文件都读不出来，先停下来了。"
    if code == "source_file_changed":
        return "判图前后核对发现原文件有变动，已停止。"
    if code == "source_paths_unreadable":
        return "批次里原文件来源记录读不了，先停下来排查。"
    if code == "folder_batch_no_album":
        return "文件夹来源批次不写照片库相册。"
    if code == "folder_item_no_original":
        return "文件夹来源照片不需要排队取原片。"
    return f"{stage}没完成，先停下来了。"


def _describe_desk_exception(exc: DeskPortError, *, stage: str) -> tuple[str, str]:
    if exc.code == "device_not_paired":
        return "device_not_paired", DEVICE_NOT_PAIRED_MESSAGE
    if isinstance(exc, DeskDenied):
        code = exc.code or "unauthenticated"
        if code in _EXPIRED_CODES:
            return code, CONNECT_EXPIRED_MESSAGE
        return code, CONNECT_REQUIRED_MESSAGE
    if isinstance(exc, DeskAway):
        if exc.code in _QUOTA_CODES:
            return exc.code, "策划台额度满了或触发限流，稍后再跑。"
        if exc.code == "timeout":
            return "timeout", f"{stage}超时了，稍后再跑。"
        if exc.code in {"service_unavailable", "upstream_unavailable"}:
            return exc.code, "策划台暂时连不上，稍后再跑。"
        return exc.code or "desk_away", f"{stage}时暂时连不上策划台，稍后再跑。"
    if isinstance(exc, DeskUnsupported):
        if exc.code == phone_port.DESKTOP_OUTDATED_CODE:
            return exc.code, phone_port.DESKTOP_OUTDATED_MESSAGE
        if exc.code == phone_port.SERVER_FOUR_TIER_UNSUPPORTED_CODE:
            return exc.code, phone_port.SERVER_FOUR_TIER_UNSUPPORTED_MESSAGE
        return exc.code or "unsupported", phone_port.SERVER_PHOTOS_UNSUPPORTED_MESSAGE
    if isinstance(exc, DeskUnreadable):
        if exc.code == phone_port.VERSION_UNREADABLE_CODE:
            return exc.code, phone_port.VERSION_UNREADABLE_MESSAGE
        return exc.code or "response_unreadable", "策划台返回的数据读不懂，先停下来了。"
    if exc.code in _EXPIRED_CODES:
        return exc.code, CONNECT_EXPIRED_MESSAGE
    if exc.code in _UNPAIRED_CODES:
        return exc.code, CONNECT_REQUIRED_MESSAGE
    if exc.code in _QUOTA_CODES:
        return exc.code, "策划台额度满了或触发限流，稍后再跑。"
    if exc.code in _TIMEOUT_CODES:
        return exc.code, f"{stage}超时了，稍后再跑。"
    return exc.code or "desk_error", _describe_common_error(exc.code or "desk_error", stage=stage)


def _read_settings_strict(media_root: Path) -> tuple[list[str] | None, str | None]:
    """Read .desk-state/phone-desk/settings.json strictly; missing means empty, unreadable stops (BE-11)."""
    desk_root = _desk_state_root(media_root)
    if desk_root.is_symlink():
        return None, "settings_unreadable"
    if not desk_root.exists():
        return [], None
    if not desk_root.is_dir():
        return None, "settings_unreadable"
    settings_path = desk_root / "settings.json"
    if settings_path.is_symlink():
        return None, "settings_unreadable"
    if not settings_path.exists():
        return [], None
    if not settings_path.is_file() or not path_inside(settings_path, desk_root):
        return None, "settings_unreadable"
    try:
        raw = json.loads(settings_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None, "settings_unreadable"
    if not isinstance(raw, dict):
        return None, "settings_unreadable"
    if "excludeAlbums" not in raw:
        return [], None
    albums = raw["excludeAlbums"]
    if not isinstance(albums, list):
        return None, "settings_unreadable"
    cleaned: list[str] = []
    for entry in albums:
        if not isinstance(entry, str) or not entry.strip():
            return None, "settings_unreadable"
        name = entry.strip()
        if name not in cleaned:
            cleaned.append(name)
    return cleaned, None


def _empty_state() -> JsonRecord:
    return {
        "schemaVersion": STATE_SCHEMA_VERSION,
        "firstSince": None,
        "lastSuccessUntil": None,
        "resumeSince": None,
        "resumeUntil": None,
        "lastRunAt": None,
        "lastStep": None,
        "lastStatus": None,
        "lastErrorCode": None,
        "lastErrorMessage": None,
        "currentRun": None,
    }


def _validate_current_run(raw: JsonValue) -> bool:
    if raw is None:
        return True
    if not isinstance(raw, dict):
        return False
    if raw.get("stage") not in _VALID_RUN_STAGES:
        return False
    if not isinstance(raw.get("runId"), str) or not _HEX32_RE.fullmatch(raw["runId"]):
        return False
    if not isinstance(raw.get("since"), str) or not isinstance(raw.get("until"), str):
        return False
    if type(raw.get("dryRun")) is not bool:
        return False
    if not isinstance(raw.get("triageBatchId"), str) or not photos_triage._validate_batch_id(raw["triageBatchId"]):
        return False
    if "truncated" in raw and type(raw["truncated"]) is not bool:
        return False
    if "screenshotCount" in raw and (type(raw["screenshotCount"]) is not int or raw["screenshotCount"] < 0):
        return False
    if "unreadableCount" in raw and (type(raw["unreadableCount"]) is not int or raw["unreadableCount"] < 0):
        return False
    if "sourceKind" in raw and raw["sourceKind"] not in photos_triage.VALID_SOURCE_KINDS:
        return False
    if "title" in raw and raw["title"] is not None and not isinstance(raw["title"], str):
        return False
    if "seenCountAtScan" in raw and (type(raw["seenCountAtScan"]) is not int or raw["seenCountAtScan"] < 0):
        return False
    for opt_key in ("nextSince", "lastCreationDate"):
        if opt_key in raw and raw[opt_key] is not None and not isinstance(raw[opt_key], str):
            return False
    for key in ("excludeAlbums", "trips", "packedTrips", "sentTrips", "skippedTrips"):
        val = raw.get(key)
        if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
            return False
    return True


def _folder_state_key(resolved_folder: Path) -> str:
    return hashlib.sha256(str(resolved_folder).encode("utf-8")).hexdigest()[:32]


def _read_state_strict(
    media_root: Path,
    *,
    folder_key: str | None = None,
) -> tuple[JsonRecord | None, str | None]:
    """Read .desk-state/phone-desk/state.json (or per-folder state) strictly (BE-11)."""
    desk_root = _desk_state_root(media_root)
    if desk_root.is_symlink():
        return None, "state_unreadable"
    if not desk_root.exists():
        return _empty_state(), None
    if not desk_root.is_dir():
        return None, "state_unreadable"
    if folder_key is not None:
        if not _HEX32_RE.fullmatch(folder_key):
            return None, "state_unreadable"
        folders_dir = desk_root / "folders"
        if folders_dir.is_symlink():
            return None, "state_unreadable"
        if not folders_dir.exists():
            return _empty_state(), None
        if not folders_dir.is_dir() or not path_inside(folders_dir, desk_root):
            return None, "state_unreadable"
        state_path = folders_dir / f"{folder_key}.json"
    else:
        state_path = desk_root / "state.json"
    if state_path.is_symlink():
        return None, "state_unreadable"
    if not state_path.exists():
        return _empty_state(), None
    if not state_path.is_file() or not path_inside(state_path, desk_root):
        return None, "state_unreadable"
    try:
        raw = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None, "state_unreadable"
    if not isinstance(raw, dict):
        return None, "state_unreadable"
    if type(raw.get("schemaVersion")) is not int or raw["schemaVersion"] != STATE_SCHEMA_VERSION:
        return None, "state_unreadable"
    if raw.get("lastSuccessUntil") is not None and not isinstance(raw.get("lastSuccessUntil"), str):
        return None, "state_unreadable"
    for opt_key in ("firstSince", "resumeSince", "resumeUntil"):
        if opt_key in raw and raw[opt_key] is not None and not isinstance(raw[opt_key], str):
            return None, "state_unreadable"
    if not _validate_current_run(raw.get("currentRun")):
        return None, "state_unreadable"
    return raw, None


def _ensure_desk_dir(media_root: Path, vol_identity: tuple[Path, int]) -> Path:
    desk_root = _desk_state_root(media_root)
    try:
        photos_album_pull.verify_volume_identity(media_root, vol_identity)
        photos_triage._ensure_private_dir(desk_root)
    except OSError as exc:
        if photos_album_pull.is_disk_disconnected_error(exc, media_root):
            raise _DeskStateError("disk_disconnected", "外接盘没插上或已断开，先停下了。") from exc
        raise
    return desk_root


def _save_folder_state(
    media_root: Path,
    vol_identity: tuple[Path, int],
    state: Mapping[str, JsonValue],
    folder_key: str,
) -> None:
    desk_root = _ensure_desk_dir(media_root, vol_identity)
    folders_dir = desk_root / "folders"
    try:
        photos_album_pull.verify_volume_identity(media_root, vol_identity)
        photos_triage._ensure_private_dir(folders_dir)
    except OSError as exc:
        if photos_album_pull.is_disk_disconnected_error(exc, media_root):
            raise _DeskStateError("disk_disconnected", "保存进度时外接盘已断开，先停下了。") from exc
        raise
    state_path = folders_dir / f"{folder_key}.json"
    try:
        photos_album_pull.write_json_checked(
            state_path,
            dict(state),
            media_root=media_root,
            volume_identity=vol_identity,
        )
        os.chmod(state_path, 0o600)
    except photos_album_pull.DiskDisconnectedError as exc:
        raise _DeskStateError("disk_disconnected", "保存进度时外接盘已断开，先停下了。") from exc
    except photos_album_pull.NoSpaceError as exc:
        raise _DeskStateError("no_space", "保存进度时磁盘空间不足，先停下了。") from exc


def _save_state(
    media_root: Path,
    vol_identity: tuple[Path, int],
    state: Mapping[str, JsonValue],
) -> None:
    desk_root = _ensure_desk_dir(media_root, vol_identity)
    state_path = desk_root / "state.json"
    try:
        photos_album_pull.write_json_checked(
            state_path,
            dict(state),
            media_root=media_root,
            volume_identity=vol_identity,
        )
        os.chmod(state_path, 0o600)
    except photos_album_pull.DiskDisconnectedError as exc:
        raise _DeskStateError("disk_disconnected", "保存进度时外接盘已断开，先停下了。") from exc
    except photos_album_pull.NoSpaceError as exc:
        raise _DeskStateError("no_space", "保存进度时磁盘空间不足，先停下了。") from exc


def _persist_run_state(
    media_root: Path,
    vol_identity: tuple[Path, int],
    state: Mapping[str, JsonValue],
    *,
    folder_key: str | None = None,
) -> None:
    if folder_key is not None:
        _save_folder_state(media_root, vol_identity, state, folder_key)
    else:
        _save_state(media_root, vol_identity, state)


def _resolve_since_bound(
    since: str | None,
    state: Mapping[str, JsonValue],
    until_dt: datetime,
    *,
    earliest_batch_since: str | None = None,
) -> tuple[str | None, str | None, str | None]:
    """Return (since_iso, next_first_since, error_message)."""
    stored_first = state.get("firstSince")
    base_first_iso: str | None = None
    base_first_dt: datetime | None = None
    if isinstance(stored_first, str) and stored_first:
        parsed_first = photos_triage._parse_datetime(stored_first)
        if parsed_first is None:
            return None, None, "首次起点时间读不了，请检查进度记录。"
        base_first_iso = stored_first
        base_first_dt = parsed_first
    elif isinstance(earliest_batch_since, str) and earliest_batch_since:
        parsed_earliest = photos_triage._parse_datetime(earliest_batch_since)
        if parsed_earliest is None:
            return None, None, "已有批次起始时间读不了，请检查批次记录。"
        base_first_iso = earliest_batch_since
        base_first_dt = parsed_earliest

    if since is not None:
        since_iso, since_dt = photos_triage._normalize_iso_bound(since, is_end=False)
        if since_iso is None or since_dt is None:
            return None, None, "起始日期格式不对，请检查后再试。"
        if since_dt > until_dt:
            return None, None, "起始日期不能晚于现在。"
        if base_first_dt is None or since_dt < base_first_dt:
            return since_iso, since_iso, None
        return since_iso, base_first_iso, None

    # Truncated backlog resumes strictly from resumeSince with NO overlap or clamping.
    resume_since = state.get("resumeSince")
    if isinstance(resume_since, str) and resume_since:
        resume_dt = photos_triage._parse_datetime(resume_since)
        if resume_dt is None:
            return None, None, "上次续跑时间读不了，请检查进度记录。"
        return resume_since, base_first_iso or resume_since, None

    last_until = state.get("lastSuccessUntil")
    if isinstance(last_until, str) and last_until:
        last_dt = photos_triage._parse_datetime(last_until)
        if last_dt is None:
            return None, None, "上次截止时间读不了，请检查进度记录。"
        since_dt = last_dt - timedelta(days=OVERLAP_DAYS)
        if base_first_dt is not None and since_dt < base_first_dt:
            return base_first_iso, base_first_iso, None
        since_iso = since_dt.isoformat()
        return since_iso, base_first_iso or since_iso, None

    default_since = (until_dt - timedelta(days=DEFAULT_LOOKBACK_DAYS)).isoformat()
    return default_since, base_first_iso or default_since, None


def _collect_seen_and_earliest_since(
    media_root: Path,
    *,
    source_kind: str = photos_triage.SOURCE_KIND_ICLOUD,
) -> tuple[set[str] | None, str | None, str | None]:
    """Collect seen localIdentifiers and earliest batch since strictly isolated by source_kind (BE-11)."""
    sent_ids, sent_err = phone_transfer._collect_sent_local_ids(media_root, source_kind=source_kind)
    if sent_err is not None or sent_ids is None:
        return None, None, sent_err or "transfer_state_unreadable"

    records, rec_err = phone_transfer._iter_transfer_batch_records_strict(media_root)
    if rec_err is not None or records is None:
        return None, None, rec_err or "transfer_state_unreadable"

    withdrawn_ids: set[str] = set()
    for rec in records:
        if rec.get("state") != "withdrawn":
            continue
        mapping, map_err = phone_transfer._read_pack_mapping_strict(media_root, rec["batchId"])
        if map_err is not None or mapping is None:
            return None, None, map_err or "pack_mapping_unreadable"
        mapping_kind, kind_err = phone_transfer._mapping_source_kind(mapping)
        if kind_err is not None or mapping_kind is None:
            return None, None, kind_err or "pack_mapping_unreadable"
        items_by_id = mapping.get("itemsByItemId")
        if not isinstance(items_by_id, dict):
            return None, None, "pack_mapping_unreadable"
        for entry in items_by_id.values():
            if not isinstance(entry, dict):
                return None, None, "pack_mapping_unreadable"
            lid = entry.get("localIdentifier")
            if not isinstance(lid, str) or not lid:
                return None, None, "pack_mapping_unreadable"
            if mapping_kind == source_kind:
                withdrawn_ids.add(lid)

    seen_not_sent: set[str] = set()
    earliest_since: str | None = None
    earliest_dt: datetime | None = None

    triage_root = photos_triage._triage_root(media_root)
    if triage_root.is_symlink():
        return None, None, "batch_unreadable"
    if triage_root.exists():
        if not triage_root.is_dir():
            return None, None, "batch_unreadable"
        try:
            entries = sorted(triage_root.iterdir(), key=lambda p: p.name)
        except OSError:
            return None, None, "batch_unreadable"
        for entry in entries:
            if entry.is_symlink():
                return None, None, "batch_unreadable"
            if not entry.is_dir():
                continue
            batch_file = entry / "batch.json"
            if batch_file.is_symlink():
                return None, None, "batch_unreadable"
            if not batch_file.exists():
                continue
            batch, batch_err = photos_triage._load_batch_file(entry)
            if batch_err is not None or batch is None:
                return None, None, batch_err or "batch_unreadable"

            if photos_triage.batch_source_kind(batch) != source_kind:
                continue

            b_since = batch.get("since")
            b_dt = photos_triage._parse_datetime(b_since)
            if b_dt is not None and (earliest_dt is None or b_dt < earliest_dt):
                earliest_dt = b_dt
                earliest_since = str(b_since)

            trip_ids: list[str] = []
            for it in batch["items"]:
                lid = it.get("localIdentifier")
                if not isinstance(lid, str) or not lid:
                    continue
                if (
                    it.get("modelAllowed") is False
                    or it.get("inExcludedAlbum") is True
                    or it.get("albumsReadable") is False
                ):
                    seen_not_sent.add(lid)
                if it.get("isScreenshot") is True:
                    continue
                if "tripId" in it and it["tripId"] is None:
                    continue
                tid = str(it.get("tripId") or "trip-undated")
                if tid not in trip_ids:
                    trip_ids.append(tid)

            for tid in trip_ids:
                packable, _, _ = photos_triage._select_trip_items(batch, tid)
                if not packable:
                    for it in batch["items"]:
                        if it.get("isScreenshot") is True:
                            continue
                        if "tripId" in it and it["tripId"] is None:
                            continue
                        if str(it.get("tripId") or "trip-undated") == tid:
                            lid = it.get("localIdentifier")
                            if isinstance(lid, str) and lid:
                                seen_not_sent.add(lid)

    seen_ids = set(sent_ids) | (seen_not_sent - withdrawn_ids)
    return seen_ids, earliest_since, None


def _check_cursor_advances(current_since: str, next_since: str | None) -> bool:
    """Return True only if next_since is strictly later than current_since (prevents infinite loops)."""
    cur_dt = photos_triage._parse_datetime(current_since)
    next_dt = photos_triage._parse_datetime(next_since)
    if cur_dt is None or next_dt is None:
        return False
    return next_dt > cur_dt


def _check_existing_opinions_ready(batch_dir: Path) -> tuple[bool, str | None]:
    opinions_path = batch_dir / "viewing" / "opinions.json"
    if opinions_path.is_symlink():
        return False, "model_opinions_unreadable"
    if not opinions_path.exists():
        return False, None
    opinions, err = photos_triage._load_model_opinions_file(opinions_path)
    if err is not None or opinions is None:
        return False, "model_opinions_unreadable"
    return True, None


def _append_screenshot_suffix(message: str, screenshot_count: int) -> str:
    if screenshot_count <= 0:
        return message
    base = message.rstrip("。")
    return f"{base}，另有 {screenshot_count} 张截屏没放进来。"


def _append_unreadable_suffix(message: str, unreadable_count: int) -> str:
    if unreadable_count <= 0:
        return message
    base = message.rstrip("。")
    return f"{base}，另有 {unreadable_count} 个文件读不出来。"


def _count_batch_items(batch_dir: Path) -> tuple[int | None, int | None, str | None]:
    batch, err = photos_triage._load_batch_file(batch_dir)
    if err is not None or batch is None:
        return None, None, err or "batch_unreadable"
    non_screenshots = 0
    screenshots = 0
    for item in batch["items"]:
        if item.get("isScreenshot") is True:
            screenshots += 1
        else:
            non_screenshots += 1
    return non_screenshots, screenshots, None


def _last_sent_at_strict(
    media_root: Path,
    *,
    source_kind: str | None = photos_triage.SOURCE_KIND_ICLOUD,
) -> tuple[datetime | None, str | None]:
    """Return latest sentReceipt.sentAt for matching source_kind, distinguishing unreadable from never-sent (BE-11)."""
    records, err = phone_transfer._iter_transfer_batch_records_strict(media_root)
    if err is not None or records is None:
        return None, err or "transfer_state_unreadable"
    latest: datetime | None = None
    for rec in records:
        if rec.get("state") != "sent":
            continue
        receipt = rec.get("sentReceipt")
        if not isinstance(receipt, dict):
            return None, "transfer_state_unreadable"
        sent_at = receipt.get("sentAt")
        if sent_at is None:
            continue
        parsed = photos_triage._parse_datetime(sent_at)
        if parsed is None:
            return None, "transfer_state_unreadable"
        if source_kind is not None:
            mapping, map_err = phone_transfer._read_pack_mapping_strict(media_root, rec["batchId"])
            if map_err is not None:
                return None, map_err
            if mapping is not None:
                mapping_kind, kind_err = phone_transfer._mapping_source_kind(mapping)
                if kind_err is not None or mapping_kind is None:
                    return None, kind_err or "pack_mapping_unreadable"
                if mapping_kind != source_kind:
                    continue
        if latest is None or parsed > latest:
            latest = parsed
    return latest, None


def _cleanup_held_batch_dir(batch_dir: Path, media_root: Path) -> None:
    triage_root = photos_triage._triage_root(media_root)
    if batch_dir.is_symlink() or not batch_dir.exists():
        return
    if path_inside(batch_dir, triage_root):
        shutil.rmtree(batch_dir, ignore_errors=True)


def _load_batch_trips(batch_dir: Path) -> tuple[list[str] | None, str | None]:
    batch, err = photos_triage._load_batch_file(batch_dir)
    if err is not None or batch is None:
        return None, err or "batch_unreadable"
    trips: list[str] = []
    for item in batch["items"]:
        if item.get("isScreenshot") is True:
            continue
        if "tripId" in item and item["tripId"] is None:
            continue
        tid = str(item.get("tripId") or "trip-undated")
        if tid not in trips:
            trips.append(tid)
    return trips, None


def _check_trip_already_sent(
    media_root: Path,
    *,
    batch_id: str,
    expected_digest: str,
) -> tuple[bool, str | None]:
    """Check the receipt for this pack or its reconciled pre-upgrade send (BE-11)."""
    transfer_root = phone_transfer._transfer_state_root(media_root)
    if transfer_root.is_symlink():
        return False, "transfer_state_unreadable"
    if not transfer_root.exists():
        return False, None
    batches_dir = transfer_root / "batches"
    if batches_dir.is_symlink():
        return False, "transfer_state_unreadable"
    if not batches_dir.exists():
        return False, None
    try:
        rec = phone_transfer._read_batch_record(transfer_root, batch_id)
    except phone_transfer.PhoneTransferError as exc:
        return False, exc.code
    if rec is None:
        return False, None
    receipt = rec.get("sentReceipt")
    if rec.get("state") == "sent" and isinstance(receipt, dict):
        if rec.get("digest") == expected_digest:
            return True, None
        if rec.get("pending") is None and receipt.get("rebuiltDigest") == expected_digest:
            return True, None
    return False, None


def _read_done_batch_ids_strict(media_root: Path) -> tuple[set[str] | None, str | None]:
    """Read completed batchIds strictly read-only from .desk-state/phone-sync/decisions/ (BE-11)."""
    sync_root = media_root / ".desk-state" / "phone-sync"
    if sync_root.is_symlink():
        return None, "sync_state_unreadable"
    if not sync_root.exists():
        return set(), None
    dec_dir = sync_root / "decisions"
    if dec_dir.is_symlink():
        return None, "sync_state_unreadable"
    if not dec_dir.exists():
        return set(), None
    if not dec_dir.is_dir() or not path_inside(dec_dir, sync_root):
        return None, "sync_state_unreadable"
    done_ids: set[str] = set()
    try:
        entries = sorted(dec_dir.iterdir(), key=lambda p: p.name)
    except OSError:
        return None, "sync_state_unreadable"
    for entry in entries:
        if entry.is_symlink():
            return None, "sync_state_unreadable"
        if not entry.name.endswith(".json") or not entry.is_file():
            continue
        try:
            raw = json.loads(entry.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return None, "sync_state_unreadable"
        if not isinstance(raw, dict) or raw.get("schemaVersion") != phone_sync.SYNC_SCHEMA_VERSION:
            return None, "sync_state_unreadable"
        bid = raw.get("batchId")
        if not isinstance(bid, str) or not _HEX32_RE.fullmatch(bid):
            return None, "sync_state_unreadable"
        if raw.get("status") == "done":
            done_ids.add(bid)
    return done_ids, None


def _record_step_failure(
    media_root: Path,
    vol_identity: tuple[Path, int],
    state: JsonRecord,
    *,
    step: str,
    code: str,
    message: str,
    now_iso: str,
    folder_key: str | None = None,
    extra: Mapping[str, JsonValue] | None = None,
) -> JsonRecord:
    state["lastRunAt"] = now_iso
    state["lastStep"] = step
    state["lastStatus"] = "failed"
    state["lastErrorCode"] = code
    state["lastErrorMessage"] = message
    current = state.get("currentRun")
    if isinstance(current, dict):
        current["lastErrorCode"] = code
        current["lastErrorMessage"] = message
        current["updatedAt"] = now_iso
    _persist_run_state(media_root, vol_identity, state, folder_key=folder_key)
    out: dict[str, Any] = {
        "ok": False,
        "code": code,
        "step": step,
        "message": message,
    }
    if extra:
        out.update(extra)
    return out


def run_once(
    *,
    since: str | None = None,
    folder: str | Path | None = None,
    title: str | None = None,
    dry_run: bool = False,
    people_db: Path | None = None,
    now: bool = False,
    limit: int = photos_triage.DEFAULT_SCAN_LIMIT,
    floor_bytes: int = photos_album_pull.DEFAULT_FLOOR_BYTES,
    media_root: str | Path | None = None,
    build_root: Path | None = None,
    port: phone_port.PhonePort | None = None,
    desk_command: Sequence[str] | str | Path | None = None,
    scan_launcher: photos_album_pull.HelperLauncher | None = None,
    view_cli_command: Sequence[str] | None = None,
    view_real_home: str | Path | None = None,
    view_temp_root: str | Path | None = None,
    view_timeout: float | None = None,
    free_bytes_fn: Callable[[Path], int | None] = photos_album_pull.disk_free_bytes,
    now_fn: Callable[[], datetime] = photos_triage._now_local,
    timeout: float | None = None,
) -> JsonRecord:
    """Run scan -> view -> apply_opinions -> pack (per trip) -> send (per trip) with full resume & single-run lock."""
    if folder is not None and since is not None:
        return {
            "ok": False,
            "code": "invalid_argument",
            "step": "init",
            "message": "--folder 不能和 --since 同时使用。",
        }
    if folder is None and title is not None:
        return {
            "ok": False,
            "code": "invalid_argument",
            "step": "init",
            "message": "--title 只能配合 --folder 使用。",
        }

    is_folder_mode = folder is not None
    source_kind = photos_triage.SOURCE_KIND_FOLDER if is_folder_mode else photos_triage.SOURCE_KIND_ICLOUD
    resolved_folder: Path | None = None
    resolved_title: str | None = None
    folder_key: str | None = None
    if is_folder_mode:
        resolved_folder, f_err_code, f_err_msg = photos_folder._validate_folder_root(folder)  # type: ignore[arg-type]
        if f_err_code or resolved_folder is None:
            return {
                "ok": False,
                "code": f_err_code or "folder_unreadable",
                "step": "init",
                "message": f_err_msg or _describe_common_error(f_err_code or "folder_unreadable", stage="读文件夹"),
            }
        resolved_title, t_err = photos_folder._validate_folder_title(title, fallback_name=resolved_folder.name)
        if t_err or resolved_title is None:
            return {
                "ok": False,
                "code": "invalid_argument",
                "step": "init",
                "message": t_err or "标题格式不对，请检查后再试。",
            }
        folder_key = _folder_state_key(resolved_folder)

    root = local_media_root(media_root)
    vol_identity, vol_err = photos_album_pull.capture_volume_identity(root)
    if vol_err or vol_identity is None:
        return {
            "ok": False,
            "code": "disk_disconnected",
            "step": "init",
            "message": "外接盘没插上或已断开，先停下了。",
        }

    try:
        desk_root = _ensure_desk_dir(root, vol_identity)
    except _DeskStateError as exc:
        return {"ok": False, "code": exc.code, "step": "init", "message": exc.message}

    lock_path = desk_root / ".desk.lock"
    with photos_album_pull.acquire_file_lock(lock_path) as acquired:
        if not acquired:
            return {
                "ok": False,
                "code": "busy",
                "step": "init",
                "message": "已经有一个整理任务在跑，等它结束再来。",
            }

        exclude_albums: list[str] = []
        if not is_folder_mode:
            loaded_excludes, settings_err = _read_settings_strict(root)
            if settings_err is not None or loaded_excludes is None:
                return {
                    "ok": False,
                    "code": settings_err or "settings_unreadable",
                    "step": "init",
                    "message": _describe_common_error(settings_err or "settings_unreadable", stage="读设置"),
                }
            exclude_albums = loaded_excludes

        state, state_err = _read_state_strict(root, folder_key=folder_key)
        if state_err is not None or state is None:
            return {
                "ok": False,
                "code": state_err or "state_unreadable",
                "step": "init",
                "message": _describe_common_error(state_err or "state_unreadable", stage="读进度"),
            }

        if not dry_run:
            probe_port = port if port is not None else phone_port.PhonePort(desk_command, timeout=timeout)
            try:
                probe_port.ensure_photos_supported(timeout=timeout)
            except DeskPortError as exc:
                err_code, err_msg = _describe_desk_exception(exc, stage="检查电脑端版本")
                return {"ok": False, "code": err_code, "step": "init", "message": err_msg}

        rounds_run = 0
        total_sent_trips = 0
        total_newly_sent_trips = 0
        total_skipped_trips = 0
        total_screenshots = 0
        total_unreadable = 0
        last_triage_batch_id: str | None = None
        round_since_arg = since

        while rounds_run < MAX_RUN_ROUNDS:
            now_dt = now_fn()
            now_iso = now_dt.isoformat()
            current_run = state.get("currentRun")

            if isinstance(current_run, dict):
                if is_folder_mode:
                    if title is not None and resolved_title != current_run.get("title"):
                        return {
                            "ok": False,
                            "code": "run_in_progress",
                            "step": "init",
                            "message": _describe_common_error("run_in_progress", stage="启动"),
                        }
                elif round_since_arg is not None:
                    req_since_iso, req_since_dt = photos_triage._normalize_iso_bound(round_since_arg, is_end=False)
                    if req_since_iso is None or req_since_dt is None:
                        return {
                            "ok": False,
                            "code": "invalid_argument",
                            "step": "init",
                            "message": "起始日期格式不对，请检查后再试。",
                        }
                    if req_since_iso != current_run.get("since"):
                        return {
                            "ok": False,
                            "code": "run_in_progress",
                            "step": "init",
                            "message": _describe_common_error("run_in_progress", stage="启动"),
                        }
                # Allow transitioning from a completed --dry-run directly into sending without re-viewing.
                if not dry_run and current_run.get("dryRun") is True:
                    current_run["dryRun"] = False
                    current_run["updatedAt"] = now_iso
                    try:
                        _persist_run_state(root, vol_identity, state, folder_key=folder_key)
                    except _DeskStateError as exc:
                        return {"ok": False, "code": exc.code, "step": "init", "message": exc.message}
            else:
                seen_local_ids, earliest_batch_since, seen_err = _collect_seen_and_earliest_since(
                    root,
                    source_kind=source_kind,
                )
                if seen_err is not None or seen_local_ids is None:
                    code = seen_err or "transfer_state_unreadable"
                    msg = _describe_common_error(code, stage="检查已看照片")
                    try:
                        return _record_step_failure(
                            root, vol_identity, state, step="scan", code=code, message=msg, now_iso=now_iso, folder_key=folder_key
                        )
                    except _DeskStateError as exc:
                        return {"ok": False, "code": exc.code, "step": "scan", "message": exc.message}

                seen_count_at_scan = len(seen_local_ids)
                round_unreadable = 0

                if is_folder_mode:
                    assert resolved_folder is not None and resolved_title is not None
                    since_iso = now_iso
                    next_first_since = None
                    scan_res = photos_folder.scan_photo_folder(
                        resolved_folder,
                        title=resolved_title,
                        limit=limit,
                        exclude_local_ids=seen_local_ids,
                        floor_bytes=floor_bytes,
                        media_root=root,
                        free_bytes_fn=free_bytes_fn,
                        now_fn=now_fn,
                    )
                    round_unreadable = int(scan_res.get("unreadable_count") or 0)
                else:
                    since_iso, next_first_since, since_err = _resolve_since_bound(
                        round_since_arg,
                        state,
                        now_dt,
                        earliest_batch_since=earliest_batch_since,
                    )
                    if since_err is not None or since_iso is None:
                        return {
                            "ok": False,
                            "code": "invalid_argument",
                            "step": "init",
                            "message": since_err or "起始日期格式不对。",
                        }

                    scan_res = photos_triage.scan_library(
                        since=since_iso,
                        until=now_iso,
                        limit=limit,
                        exclude_albums=exclude_albums,
                        exclude_local_ids=seen_local_ids,
                        floor_bytes=floor_bytes,
                        media_root=root,
                        build_root=build_root,
                        launcher=scan_launcher,
                        free_bytes_fn=free_bytes_fn,
                        now_fn=now_fn,
                    )
                if not scan_res.get("ok"):
                    code = str(scan_res.get("code") or "scan_failed")
                    msg = _describe_common_error(code, stage="取小图")
                    if is_folder_mode and round_unreadable > 0 and code == "folder_all_unreadable":
                        msg = f"文件夹里有 {round_unreadable} 个文件读不出来，没有可扫描的照片。"
                    extra_fail = {"sourceKind": source_kind, "unreadableCount": round_unreadable} if is_folder_mode else None
                    try:
                        return _record_step_failure(
                            root,
                            vol_identity,
                            state,
                            step="scan",
                            code=code,
                            message=msg,
                            now_iso=now_iso,
                            folder_key=folder_key,
                            extra=extra_fail,
                        )
                    except _DeskStateError as exc:
                        return {"ok": False, "code": exc.code, "step": "scan", "message": exc.message}

                if not is_folder_mode and next_first_since is not None:
                    state["firstSince"] = next_first_since

                truncated = bool(scan_res.get("truncated", False))
                next_since = scan_res.get("next_since") if isinstance(scan_res.get("next_since"), str) else None
                last_creation_date = (
                    scan_res.get("last_creation_date") if isinstance(scan_res.get("last_creation_date"), str) else None
                )

                if not is_folder_mode and truncated and not _check_cursor_advances(since_iso, next_since):
                    msg = _describe_common_error("pagination_stalled", stage="取小图")
                    try:
                        return _record_step_failure(
                            root, vol_identity, state, step="scan", code="pagination_stalled", message=msg, now_iso=now_iso
                        )
                    except _DeskStateError as exc:
                        return {"ok": False, "code": exc.code, "step": "scan", "message": exc.message}

                scan_batch_dir = photos_triage._resolve_batch_dir(str(scan_res["batch_id"]), root)
                if scan_batch_dir is None or not scan_batch_dir.is_dir():
                    msg = _describe_common_error("batch_unreadable", stage="取小图")
                    try:
                        return _record_step_failure(
                            root, vol_identity, state, step="scan", code="batch_unreadable", message=msg, now_iso=now_iso, folder_key=folder_key
                        )
                    except _DeskStateError as exc:
                        return {"ok": False, "code": exc.code, "step": "scan", "message": exc.message}

                new_photo_count, round_screenshots, count_err = _count_batch_items(scan_batch_dir)
                if count_err is not None or new_photo_count is None or round_screenshots is None:
                    code = count_err or "batch_unreadable"
                    msg = _describe_common_error(code, stage="取小图")
                    try:
                        return _record_step_failure(
                            root, vol_identity, state, step="scan", code=code, message=msg, now_iso=now_iso, folder_key=folder_key
                        )
                    except _DeskStateError as exc:
                        return {"ok": False, "code": exc.code, "step": "scan", "message": exc.message}

                if new_photo_count == 0:
                    total_screenshots += round_screenshots
                    total_unreadable = max(total_unreadable, round_unreadable)
                    if truncated:
                        if is_folder_mode:
                            next_seen_ids, _, next_seen_err = _collect_seen_and_earliest_since(root, source_kind=source_kind)
                            if next_seen_err is not None or next_seen_ids is None or len(next_seen_ids) <= seen_count_at_scan:
                                msg = _describe_common_error("pagination_stalled", stage="取小图")
                                try:
                                    return _record_step_failure(
                                        root, vol_identity, state, step="scan", code="pagination_stalled", message=msg, now_iso=now_iso, folder_key=folder_key
                                    )
                                except _DeskStateError as exc:
                                    return {"ok": False, "code": exc.code, "step": "scan", "message": exc.message}
                        else:
                            state["resumeSince"] = next_since
                            state["resumeUntil"] = now_iso
                        state["lastRunAt"] = now_iso
                        state["lastStep"] = "scan"
                        state["lastStatus"] = "truncated"
                        state["lastErrorCode"] = None
                        state["lastErrorMessage"] = None
                        state["currentRun"] = None
                        try:
                            _persist_run_state(root, vol_identity, state, folder_key=folder_key)
                        except _DeskStateError as exc:
                            return {"ok": False, "code": exc.code, "step": "scan", "message": exc.message}
                        rounds_run += 1
                        round_since_arg = None
                        continue

                    state["lastSuccessUntil"] = now_iso
                    state["resumeSince"] = None
                    state["resumeUntil"] = None
                    state["lastRunAt"] = now_iso
                    state["lastStep"] = "done"
                    state["lastStatus"] = "ok" if total_sent_trips > 0 else "no_new_photos"
                    state["lastErrorCode"] = None
                    state["lastErrorMessage"] = None
                    state["currentRun"] = None
                    try:
                        _persist_run_state(root, vol_identity, state, folder_key=folder_key)
                    except _DeskStateError as exc:
                        return {"ok": False, "code": exc.code, "step": "scan", "message": exc.message}
                    rounds_run += 1
                    if total_sent_trips > 0:
                        done_msg = _append_screenshot_suffix(f"这次已发 {total_sent_trips} 趟给手机。", total_screenshots)
                        if is_folder_mode:
                            done_msg = _append_unreadable_suffix(done_msg, total_unreadable)
                        res_done: dict[str, Any] = {
                            "ok": True,
                            "code": "ok",
                            "step": "done",
                            "triageBatchId": last_triage_batch_id,
                            "sentTrips": total_sent_trips,
                            "newlySentTrips": total_newly_sent_trips,
                            "skippedTrips": total_skipped_trips,
                            "screenshotCount": total_screenshots,
                            "roundsRun": rounds_run,
                            "morePending": False,
                            "message": done_msg,
                        }
                        if is_folder_mode:
                            res_done["sourceKind"] = source_kind
                            res_done["unreadableCount"] = total_unreadable
                        return res_done
                    no_new_msg = _append_screenshot_suffix("没有新照片。", total_screenshots)
                    if is_folder_mode:
                        no_new_msg = _append_unreadable_suffix(no_new_msg, total_unreadable)
                    res_empty: dict[str, Any] = {
                        "ok": True,
                        "code": "no_new_photos",
                        "step": "done",
                        "scannedCount": 0,
                        "alreadySentSkipped": int(scan_res.get("already_sent_count") or 0),
                        "sentTrips": 0,
                        "screenshotCount": total_screenshots,
                        "roundsRun": rounds_run,
                        "morePending": False,
                        "message": no_new_msg,
                    }
                    if is_folder_mode:
                        res_empty["sourceKind"] = source_kind
                        res_empty["unreadableCount"] = total_unreadable
                    return res_empty

                # Hold back small batches when sent recently (iCloud Photos only; explicit --folder runs immediately).
                if (
                    not is_folder_mode
                    and not now
                    and rounds_run == 0
                    and not state.get("resumeSince")
                    and not truncated
                    and new_photo_count < HOLD_MIN_NEW_PHOTOS
                ):
                    last_sent_dt, sent_err = _last_sent_at_strict(root, source_kind=photos_triage.SOURCE_KIND_ICLOUD)
                    if sent_err is not None:
                        _cleanup_held_batch_dir(scan_batch_dir, root)
                        msg = _describe_common_error(sent_err, stage="查上次发送")
                        return {"ok": False, "code": sent_err, "step": "scan", "message": msg}
                    if last_sent_dt is not None and (now_dt - last_sent_dt) < timedelta(days=HOLD_MIN_INTERVAL_DAYS):
                        _cleanup_held_batch_dir(scan_batch_dir, root)
                        return {
                            "ok": True,
                            "code": "held",
                            "step": "scan",
                            "newPhotoCount": new_photo_count,
                            "screenshotCount": round_screenshots,
                            "sentTrips": 0,
                            "message": _append_screenshot_suffix(
                                f"才 {new_photo_count} 张新照片，先攒着。",
                                round_screenshots,
                            ),
                        }

                current_run = {
                    "runId": secrets.token_hex(16),
                    "sourceKind": source_kind,
                    "title": resolved_title if is_folder_mode else None,
                    "since": since_iso,
                    "until": now_iso,
                    "dryRun": bool(dry_run),
                    "excludeAlbums": list(exclude_albums),
                    "stage": "scanned",
                    "triageBatchId": str(scan_res["batch_id"]),
                    "truncated": truncated,
                    "nextSince": next_since,
                    "lastCreationDate": last_creation_date,
                    "screenshotCount": round_screenshots,
                    "unreadableCount": round_unreadable,
                    "seenCountAtScan": seen_count_at_scan,
                    "trips": [],
                    "packedTrips": [],
                    "sentTrips": [],
                    "skippedTrips": [],
                    "lastErrorCode": None,
                    "lastErrorMessage": None,
                    "updatedAt": now_iso,
                }
                state["currentRun"] = current_run
                state["lastRunAt"] = now_iso
                state["lastStep"] = "scan"
                state["lastStatus"] = "running"
                state["lastErrorCode"] = None
                state["lastErrorMessage"] = None
                try:
                    _persist_run_state(root, vol_identity, state, folder_key=folder_key)
                except _DeskStateError as exc:
                    return {"ok": False, "code": exc.code, "step": "scan", "message": exc.message}

            round_since_arg = None
            triage_batch_id = str(current_run["triageBatchId"])
            last_triage_batch_id = triage_batch_id
            batch_dir = photos_triage._resolve_batch_dir(triage_batch_id, root)
            if batch_dir is None or not batch_dir.is_dir():
                msg = "找不到上一轮的扫描记录，先停下来了。"
                try:
                    return _record_step_failure(
                        root, vol_identity, state, step="view", code="batch_not_found", message=msg, now_iso=now_fn().isoformat(), folder_key=folder_key
                    )
                except _DeskStateError as exc:
                    return {"ok": False, "code": exc.code, "step": "view", "message": exc.message}

            # Step 2: View previews with Antigravity account 4 (folder mode verifies source hashes before & after).
            if current_run["stage"] == "scanned":
                if is_folder_mode:
                    pre_verify = photos_folder.verify_folder_batch_hashes(batch_dir)
                    if not pre_verify.get("ok"):
                        v_code = str(pre_verify.get("code") or "source_file_changed")
                        v_msg = _describe_common_error(v_code, stage="看图")
                        try:
                            return _record_step_failure(
                                root, vol_identity, state, step="view", code=v_code, message=v_msg, now_iso=now_fn().isoformat(), folder_key=folder_key
                            )
                        except _DeskStateError as exc:
                            return {"ok": False, "code": exc.code, "step": "view", "message": exc.message}

                opinions_ready, opinions_err = _check_existing_opinions_ready(batch_dir)
                if opinions_err is not None:
                    msg = _describe_common_error(opinions_err, stage="看图")
                    try:
                        return _record_step_failure(
                            root, vol_identity, state, step="view", code=opinions_err, message=msg, now_iso=now_fn().isoformat(), folder_key=folder_key
                        )
                    except _DeskStateError as exc:
                        return {"ok": False, "code": exc.code, "step": "view", "message": exc.message}

                if not opinions_ready:
                    view_res = photos_viewing.view_batch(
                        triage_batch_id,
                        media_root=root,
                        timeout_sec=view_timeout,
                        cli_command=view_cli_command,
                        rules_port=port,
                        desk_command=desk_command,
                        real_home=view_real_home,
                        temp_root=view_temp_root,
                    )
                    if not view_res.get("ok"):
                        code = str(view_res.get("code") or "cli_failed")
                        chunks_completed = view_res.get("chunks_completed")
                        if type(chunks_completed) is int and chunks_completed > 0:
                            if code == "canary_failed":
                                msg = f"看图没通过核对，已看完 {chunks_completed} 份，下次接着看。"
                            else:
                                base = (_VIEW_ERROR_MESSAGES.get(code) or _describe_common_error(code, stage="看图")).rstrip("。")
                                msg = f"{base}，已看完 {chunks_completed} 份，下次接着看。"
                        else:
                            msg = _VIEW_ERROR_MESSAGES.get(code) or _describe_common_error(code, stage="看图")
                        try:
                            return _record_step_failure(
                                root, vol_identity, state, step="view", code=code, message=msg, now_iso=now_fn().isoformat(), folder_key=folder_key
                            )
                        except _DeskStateError as exc:
                            return {"ok": False, "code": exc.code, "step": "view", "message": exc.message}

                if is_folder_mode:
                    post_verify = photos_folder.verify_folder_batch_hashes(batch_dir)
                    if not post_verify.get("ok"):
                        v_code = str(post_verify.get("code") or "source_file_changed")
                        v_msg = _describe_common_error(v_code, stage="看图")
                        try:
                            return _record_step_failure(
                                root, vol_identity, state, step="view", code=v_code, message=v_msg, now_iso=now_fn().isoformat(), folder_key=folder_key
                            )
                        except _DeskStateError as exc:
                            return {"ok": False, "code": exc.code, "step": "view", "message": exc.message}

                current_run["stage"] = "viewed"
                current_run["lastErrorCode"] = None
                current_run["lastErrorMessage"] = None
                current_run["updatedAt"] = now_fn().isoformat()
                state["lastRunAt"] = current_run["updatedAt"]
                state["lastStep"] = "view"
                state["lastStatus"] = "running"
                state["lastErrorCode"] = None
                state["lastErrorMessage"] = None
                try:
                    _persist_run_state(root, vol_identity, state, folder_key=folder_key)
                except _DeskStateError as exc:
                    return {"ok": False, "code": exc.code, "step": "view", "message": exc.message}

            # Step 3: Merge viewing opinions back into batch.json without touching Photos.
            if current_run["stage"] == "viewed":
                apply_res = photos_triage.apply_opinions(triage_batch_id, media_root=root)
                if not apply_res.get("ok"):
                    code = str(apply_res.get("code") or "apply_opinions_failed")
                    msg = _describe_common_error(code, stage="并意见")
                    try:
                        return _record_step_failure(
                            root,
                            vol_identity,
                            state,
                            step="apply_opinions",
                            code=code,
                            message=msg,
                            now_iso=now_fn().isoformat(),
                            folder_key=folder_key,
                        )
                    except _DeskStateError as exc:
                        return {"ok": False, "code": exc.code, "step": "apply_opinions", "message": exc.message}

                trips, trips_err = _load_batch_trips(batch_dir)
                if trips_err is not None or trips is None:
                    code = trips_err or "batch_unreadable"
                    msg = _describe_common_error(code, stage="并意见")
                    try:
                        return _record_step_failure(
                            root,
                            vol_identity,
                            state,
                            step="apply_opinions",
                            code=code,
                            message=msg,
                            now_iso=now_fn().isoformat(),
                            folder_key=folder_key,
                        )
                    except _DeskStateError as exc:
                        return {"ok": False, "code": exc.code, "step": "apply_opinions", "message": exc.message}

                current_run["trips"] = trips
                current_run["stage"] = "opinions_applied"
                current_run["lastErrorCode"] = None
                current_run["lastErrorMessage"] = None
                current_run["updatedAt"] = now_fn().isoformat()
                state["lastRunAt"] = current_run["updatedAt"]
                state["lastStep"] = "apply_opinions"
                state["lastStatus"] = "running"
                state["lastErrorCode"] = None
                state["lastErrorMessage"] = None
                try:
                    _persist_run_state(root, vol_identity, state, folder_key=folder_key)
                except _DeskStateError as exc:
                    return {"ok": False, "code": exc.code, "step": "apply_opinions", "message": exc.message}

            # Step 4: Pack trip by trip (idempotent across retries).
            pack_title = current_run.get("title") if is_folder_mode and isinstance(current_run.get("title"), str) else None
            built_packs: dict[str, dict[str, Any]] = {}
            if current_run["stage"] in {"opinions_applied", "packed"}:
                trips = list(current_run["trips"])
                packed_trips = list(current_run["packedTrips"])
                skipped_trips = list(current_run["skippedTrips"])
                for trip_id in trips:
                    if trip_id in skipped_trips or trip_id in packed_trips:
                        continue
                    pack_res = phone_pack.build_pack(
                        triage_batch_id,
                        trip_id=trip_id,
                        title=pack_title,
                        **({"people_db": people_db} if people_db else {}),
                        media_root=root,
                        now_fn=now_fn,
                    )
                    if not pack_res.get("ok"):
                        code = str(pack_res.get("code") or "pack_failed")
                        if code == "no_packable_items":
                            if trip_id not in skipped_trips:
                                skipped_trips.append(trip_id)
                                current_run["skippedTrips"] = skipped_trips
                                current_run["updatedAt"] = now_fn().isoformat()
                                try:
                                    _persist_run_state(root, vol_identity, state, folder_key=folder_key)
                                except _DeskStateError as exc:
                                    return {"ok": False, "code": exc.code, "step": "pack", "message": exc.message}
                            continue
                        msg = _describe_common_error(code, stage="打包")
                        try:
                            return _record_step_failure(
                                root, vol_identity, state, step="pack", code=code, message=msg, now_iso=now_fn().isoformat(), folder_key=folder_key
                            )
                        except _DeskStateError as exc:
                            return {"ok": False, "code": exc.code, "step": "pack", "message": exc.message}

                    built_packs[trip_id] = pack_res
                    if trip_id not in packed_trips:
                        packed_trips.append(trip_id)
                        current_run["packedTrips"] = packed_trips
                        current_run["updatedAt"] = now_fn().isoformat()
                        try:
                            _persist_run_state(root, vol_identity, state, folder_key=folder_key)
                        except _DeskStateError as exc:
                            return {"ok": False, "code": exc.code, "step": "pack", "message": exc.message}

                if current_run["stage"] != "packed":
                    current_run["stage"] = "packed"
                    current_run["lastErrorCode"] = None
                    current_run["lastErrorMessage"] = None
                    current_run["updatedAt"] = now_fn().isoformat()
                    state["lastRunAt"] = current_run["updatedAt"]
                    state["lastStep"] = "pack"
                    state["lastStatus"] = "running"
                    state["lastErrorCode"] = None
                    state["lastErrorMessage"] = None
                    try:
                        _persist_run_state(root, vol_identity, state, folder_key=folder_key)
                    except _DeskStateError as exc:
                        return {"ok": False, "code": exc.code, "step": "pack", "message": exc.message}

            packable_trips = [t for t in current_run["packedTrips"] if t not in current_run["skippedTrips"]]
            round_truncated = bool(current_run.get("truncated", False))
            round_next_since = current_run.get("nextSince") if isinstance(current_run.get("nextSince"), str) else None

            if not packable_trips:
                total_skipped_trips += len(current_run["skippedTrips"])
                total_screenshots += int(current_run.get("screenshotCount") or 0)
                total_unreadable = max(total_unreadable, int(current_run.get("unreadableCount") or 0))
                done_iso = now_fn().isoformat()
                if round_truncated:
                    if is_folder_mode:
                        prev_seen_count = int(current_run.get("seenCountAtScan") or 0)
                        next_seen_ids, _, next_seen_err = _collect_seen_and_earliest_since(root, source_kind=source_kind)
                        if next_seen_err is not None or next_seen_ids is None or len(next_seen_ids) <= prev_seen_count:
                            state["currentRun"] = None
                            msg = _describe_common_error("pagination_stalled", stage="打包")
                            try:
                                return _record_step_failure(
                                    root, vol_identity, state, step="pack", code="pagination_stalled", message=msg, now_iso=done_iso, folder_key=folder_key
                                )
                            except _DeskStateError as exc:
                                return {"ok": False, "code": exc.code, "step": "pack", "message": exc.message}
                    else:
                        if not _check_cursor_advances(str(current_run["since"]), round_next_since):
                            state["currentRun"] = None
                            msg = _describe_common_error("pagination_stalled", stage="打包")
                            try:
                                return _record_step_failure(
                                    root, vol_identity, state, step="pack", code="pagination_stalled", message=msg, now_iso=done_iso
                                )
                            except _DeskStateError as exc:
                                return {"ok": False, "code": exc.code, "step": "pack", "message": exc.message}
                        state["resumeSince"] = round_next_since
                        state["resumeUntil"] = current_run["until"]
                    state["lastRunAt"] = done_iso
                    state["lastStep"] = "done"
                    state["lastStatus"] = "truncated"
                    state["lastErrorCode"] = None
                    state["lastErrorMessage"] = None
                    state["currentRun"] = None
                    try:
                        _persist_run_state(root, vol_identity, state, folder_key=folder_key)
                    except _DeskStateError as exc:
                        return {"ok": False, "code": exc.code, "step": "pack", "message": exc.message}
                    rounds_run += 1
                    continue

                state["lastSuccessUntil"] = current_run["until"]
                state["resumeSince"] = None
                state["resumeUntil"] = None
                state["lastRunAt"] = done_iso
                state["lastStep"] = "done"
                state["lastStatus"] = "ok" if total_sent_trips > 0 else "no_new_photos"
                state["lastErrorCode"] = None
                state["lastErrorMessage"] = None
                state["currentRun"] = None
                try:
                    _persist_run_state(root, vol_identity, state, folder_key=folder_key)
                except _DeskStateError as exc:
                    return {"ok": False, "code": exc.code, "step": "pack", "message": exc.message}
                rounds_run += 1
                if total_sent_trips > 0:
                    done_msg = _append_screenshot_suffix(f"这次已发 {total_sent_trips} 趟给手机。", total_screenshots)
                    if is_folder_mode:
                        done_msg = _append_unreadable_suffix(done_msg, total_unreadable)
                    out_done: dict[str, Any] = {
                        "ok": True,
                        "code": "ok",
                        "step": "done",
                        "triageBatchId": last_triage_batch_id,
                        "sentTrips": total_sent_trips,
                        "newlySentTrips": total_newly_sent_trips,
                        "skippedTrips": total_skipped_trips,
                        "screenshotCount": total_screenshots,
                        "roundsRun": rounds_run,
                        "morePending": False,
                        "message": done_msg,
                    }
                    if is_folder_mode:
                        out_done["sourceKind"] = source_kind
                        out_done["unreadableCount"] = total_unreadable
                    return out_done
                no_new_msg = _append_screenshot_suffix("没有新照片。", total_screenshots)
                if is_folder_mode:
                    no_new_msg = _append_unreadable_suffix(no_new_msg, total_unreadable)
                out_empty: dict[str, Any] = {
                    "ok": True,
                    "code": "no_new_photos",
                    "step": "done",
                    "sentTrips": 0,
                    "screenshotCount": total_screenshots,
                    "roundsRun": rounds_run,
                    "morePending": False,
                    "message": no_new_msg,
                }
                if is_folder_mode:
                    out_empty["sourceKind"] = source_kind
                    out_empty["unreadableCount"] = total_unreadable
                return out_empty

            if dry_run:
                dry_screenshots = total_screenshots + int(current_run.get("screenshotCount") or 0)
                dry_unreadable = max(total_unreadable, int(current_run.get("unreadableCount") or 0))
                dry_msg = _append_screenshot_suffix(f"已准备好 {len(packable_trips)} 趟，演练模式未发送。", dry_screenshots)
                if is_folder_mode:
                    dry_msg = _append_unreadable_suffix(dry_msg, dry_unreadable)
                out_dry: dict[str, Any] = {
                    "ok": True,
                    "code": "dry_run_done",
                    "step": "packed",
                    "triageBatchId": triage_batch_id,
                    "packedTrips": len(packable_trips),
                    "sentTrips": 0,
                    "screenshotCount": dry_screenshots,
                    "morePending": round_truncated,
                    "message": dry_msg,
                }
                if is_folder_mode:
                    out_dry["sourceKind"] = source_kind
                    out_dry["unreadableCount"] = dry_unreadable
                return out_dry

            # Step 5: Send trip by trip (skip trips already confirmed sent in phone-transfers).
            sent_trips = list(current_run["sentTrips"])
            newly_sent = 0
            for trip_id in packable_trips:
                if trip_id in sent_trips:
                    continue
                pack_res = built_packs.get(trip_id)
                if pack_res is None:
                    pack_res = phone_pack.build_pack(
                        triage_batch_id,
                        trip_id=trip_id,
                        title=pack_title,
                        **({"people_db": people_db} if people_db else {}),
                        media_root=root,
                        now_fn=now_fn,
                    )
                    if not pack_res.get("ok"):
                        code = str(pack_res.get("code") or "pack_failed")
                        msg = _describe_common_error(code, stage="打包")
                        try:
                            return _record_step_failure(
                                root, vol_identity, state, step="pack", code=code, message=msg, now_iso=now_fn().isoformat(), folder_key=folder_key
                            )
                        except _DeskStateError as exc:
                            return {"ok": False, "code": exc.code, "step": "pack", "message": exc.message}

                already_sent, sent_check_err = _check_trip_already_sent(
                    root,
                    batch_id=str(pack_res["batchId"]),
                    expected_digest=str(pack_res["digest"]),
                )
                if sent_check_err is not None:
                    msg = _describe_common_error(sent_check_err, stage="发送")
                    try:
                        return _record_step_failure(
                            root,
                            vol_identity,
                            state,
                            step="send",
                            code=sent_check_err,
                            message=msg,
                            now_iso=now_fn().isoformat(),
                            folder_key=folder_key,
                        )
                    except _DeskStateError as exc:
                        return {"ok": False, "code": exc.code, "step": "send", "message": exc.message}

                if not already_sent:
                    try:
                        phone_transfer.send_pack(
                            pack_res,
                            port=port,
                            command=desk_command,
                            media_root=root,
                            timeout=timeout,
                            now_fn=now_fn,
                        )
                        newly_sent += 1
                    except DeskPortError as exc:
                        code, msg = _describe_desk_exception(exc, stage="发送")
                        try:
                            return _record_step_failure(
                                root, vol_identity, state, step="send", code=code, message=msg, now_iso=now_fn().isoformat(), folder_key=folder_key
                            )
                        except _DeskStateError as save_exc:
                            return {"ok": False, "code": save_exc.code, "step": "send", "message": save_exc.message}

                sent_trips.append(trip_id)
                current_run["sentTrips"] = sent_trips
                current_run["updatedAt"] = now_fn().isoformat()
                try:
                    _persist_run_state(root, vol_identity, state, folder_key=folder_key)
                except _DeskStateError as exc:
                    return {"ok": False, "code": exc.code, "step": "send", "message": exc.message}

            total_sent_trips += len(sent_trips)
            total_newly_sent_trips += newly_sent
            total_skipped_trips += len(current_run["skippedTrips"])
            total_screenshots += int(current_run.get("screenshotCount") or 0)
            total_unreadable = max(total_unreadable, int(current_run.get("unreadableCount") or 0))
            done_iso = now_fn().isoformat()
            rounds_run += 1

            if round_truncated:
                if is_folder_mode:
                    prev_seen_count = int(current_run.get("seenCountAtScan") or 0)
                    next_seen_ids, _, next_seen_err = _collect_seen_and_earliest_since(root, source_kind=source_kind)
                    if next_seen_err is not None or next_seen_ids is None or len(next_seen_ids) <= prev_seen_count:
                        state["currentRun"] = None
                        msg = _describe_common_error("pagination_stalled", stage="发送")
                        try:
                            return _record_step_failure(
                                root, vol_identity, state, step="send", code="pagination_stalled", message=msg, now_iso=done_iso, folder_key=folder_key
                            )
                        except _DeskStateError as exc:
                            return {"ok": False, "code": exc.code, "step": "send", "message": exc.message}
                else:
                    if not _check_cursor_advances(str(current_run["since"]), round_next_since):
                        state["currentRun"] = None
                        msg = _describe_common_error("pagination_stalled", stage="发送")
                        try:
                            return _record_step_failure(
                                root, vol_identity, state, step="send", code="pagination_stalled", message=msg, now_iso=done_iso
                            )
                        except _DeskStateError as exc:
                            return {"ok": False, "code": exc.code, "step": "send", "message": exc.message}
                    state["resumeSince"] = round_next_since
                    state["resumeUntil"] = current_run["until"]
                state["lastRunAt"] = done_iso
                state["lastStep"] = "done"
                state["lastStatus"] = "truncated"
                state["lastErrorCode"] = None
                state["lastErrorMessage"] = None
                state["currentRun"] = None
                try:
                    _persist_run_state(root, vol_identity, state, folder_key=folder_key)
                except _DeskStateError as exc:
                    return {"ok": False, "code": exc.code, "step": "send", "message": exc.message}
                continue

            state["lastSuccessUntil"] = current_run["until"]
            state["resumeSince"] = None
            state["resumeUntil"] = None
            state["lastRunAt"] = done_iso
            state["lastStep"] = "done"
            state["lastStatus"] = "ok"
            state["lastErrorCode"] = None
            state["lastErrorMessage"] = None
            state["currentRun"] = None
            try:
                _persist_run_state(root, vol_identity, state, folder_key=folder_key)
            except _DeskStateError as exc:
                return {"ok": False, "code": exc.code, "step": "send", "message": exc.message}

            final_msg = _append_screenshot_suffix(f"这次已发 {total_sent_trips} 趟给手机。", total_screenshots)
            if is_folder_mode:
                final_msg = _append_unreadable_suffix(final_msg, total_unreadable)
            out_ok: dict[str, Any] = {
                "ok": True,
                "code": "ok",
                "step": "done",
                "triageBatchId": last_triage_batch_id,
                "sentTrips": total_sent_trips,
                "newlySentTrips": total_newly_sent_trips,
                "skippedTrips": total_skipped_trips,
                "screenshotCount": total_screenshots,
                "roundsRun": rounds_run,
                "morePending": False,
                "message": final_msg,
            }
            if is_folder_mode:
                out_ok["sourceKind"] = source_kind
                out_ok["unreadableCount"] = total_unreadable
            return out_ok

        more_msg = _append_screenshot_suffix("还有照片没看完，再跑一次接着来。", total_screenshots)
        if is_folder_mode:
            more_msg = _append_unreadable_suffix(more_msg, total_unreadable)
        out_more: dict[str, Any] = {
            "ok": True,
            "code": "more_pending",
            "step": "done",
            "triageBatchId": last_triage_batch_id,
            "sentTrips": total_sent_trips,
            "newlySentTrips": total_newly_sent_trips,
            "skippedTrips": total_skipped_trips,
            "screenshotCount": total_screenshots,
            "roundsRun": rounds_run,
            "morePending": True,
            "message": more_msg,
        }
        if is_folder_mode:
            out_more["sourceKind"] = source_kind
            out_more["unreadableCount"] = total_unreadable
        return out_more


def sync(
    *,
    only_batch: str | None = None,
    media_root: str | Path | None = None,
    port: phone_port.PhonePort | None = None,
    desk_command: Sequence[str] | str | Path | None = None,
    originals_state_dir: Path | None = None,
    originals_media_root: Path | None = None,
    originals_limit: int | None = None,
    originals_floor_bytes: int = phone_originals.DEFAULT_FLOOR_BYTES,
    local_disk_path: Path | None = None,
    build_root: Path | None = None,
    launcher: photos_album_pull.HelperLauncher | None = None,
    originals_launcher: photos_album_pull.HelperLauncher | None = None,
    volume_probe_fn: phone_originals.VolumeProbeFn | None = None,
    free_bytes_fn: Callable[[Path], int | None] = photos_album_pull.disk_free_bytes,
    timeout: float | None = None,
    now_fn: Callable[[], datetime] = photos_triage._now_local,
) -> JsonRecord:
    """Run one serialized phone decision sync pass under the phone-desk single-run lock."""
    root = local_media_root(media_root)
    vol_identity, vol_err = photos_album_pull.capture_volume_identity(root)
    if vol_err or vol_identity is None:
        return {
            "ok": False,
            "code": "disk_disconnected",
            "message": "外接盘没插上或已断开，先停下了。",
        }

    try:
        desk_root = _ensure_desk_dir(root, vol_identity)
    except _DeskStateError as exc:
        return {"ok": False, "code": exc.code, "message": exc.message}

    lock_path = desk_root / ".desk.lock"
    with photos_album_pull.acquire_file_lock(lock_path) as acquired:
        if not acquired:
            return {
                "ok": False,
                "code": "busy",
                "message": "已经有一个整理任务在跑，等它结束再来。",
            }

        probe_port = port if port is not None else phone_port.PhonePort(desk_command, timeout=timeout)
        try:
            probe_port.ensure_photos_supported(timeout=timeout)
        except DeskPortError as exc:
            err_code, err_msg = _describe_desk_exception(exc, stage="检查电脑端版本")
            return {
                "ok": False,
                "code": err_code,
                "completed": 0,
                "partial": 0,
                "failed": 0,
                "alreadyDone": 0,
                "message": err_msg,
            }

        res = phone_sync.sync_once(
            **({"only_batch": only_batch} if only_batch else {}),
            port=port,
            command=desk_command,
            media_root=root,
            originals_state_dir=originals_state_dir,
            originals_media_root=originals_media_root,
            originals_limit=originals_limit,
            originals_floor_bytes=originals_floor_bytes,
            local_disk_path=local_disk_path,
            build_root=build_root,
            launcher=launcher,
            originals_launcher=originals_launcher,
            volume_probe_fn=volume_probe_fn,
            free_bytes_fn=free_bytes_fn,
            timeout=timeout,
            now_fn=now_fn,
        )

        code = str(res.get("code") or ("ok" if res.get("ok") else "sync_failed"))
        if res.get("ok"):
            if code == "empty":
                msg = "没有待执行的决定。"
            else:
                completed = int(res.get("completed") or 0)
                msg = f"同步完成，已办妥 {completed} 趟。"
        else:
            if code == "partial":
                msg = "同步跑完了一部分，还有没补齐的。"
            else:
                msg = _describe_common_error(code, stage="同步")

        return {
            "ok": bool(res.get("ok")),
            "code": code,
            "completed": int(res.get("completed") or 0),
            "partial": int(res.get("partial") or 0),
            "failed": int(res.get("failed") or 0),
            "alreadyDone": int(res.get("alreadyDone") or 0),
            "message": _safe_one_line(msg, "同步完成。" if res.get("ok") else "同步没完成，先停下来了。"),
            "detail": res,
        }


def status(
    *,
    media_root: str | Path | None = None,
    port: phone_port.PhonePort | None = None,
    desk_command: Sequence[str] | str | Path | None = None,
    timeout: float | None = None,
) -> JsonRecord:
    """Read-only progress summary: last step, waiting-review trips, waiting-execute trips, and current blocker."""
    root = local_media_root(media_root)
    vol_identity, vol_err = photos_album_pull.capture_volume_identity(root)
    if vol_err or vol_identity is None:
        return {
            "ok": False,
            "code": "disk_disconnected",
            "lastStep": None,
            "lastStatus": None,
            "waitingReviewTrips": None,
            "waitingExecuteTrips": None,
            "blockedReason": "外接盘没插上或已断开",
            "message": "外接盘没插上，暂时看不了进度。",
        }

    state, state_err = _read_state_strict(root)
    if state_err is not None or state is None:
        return {
            "ok": False,
            "code": state_err or "state_unreadable",
            "lastStep": None,
            "lastStatus": None,
            "waitingReviewTrips": None,
            "waitingExecuteTrips": None,
            "blockedReason": "进度记录读不了",
            "message": "进度记录读不了，先停下来排查。",
        }

    _, settings_err = _read_settings_strict(root)
    records, transfer_err = phone_transfer._iter_transfer_batch_records_strict(root)
    done_batch_ids, sync_err = _read_done_batch_ids_strict(root)

    transfer_root = phone_transfer._transfer_state_root(root)
    account_path = transfer_root / "account.json"
    paired = account_path.exists() or account_path.is_symlink()

    desk_error_code: str | None = None
    desk_error_msg: str | None = None
    waiting_execute_ids: set[str] | None = None

    if paired or port is not None or desk_command is not None:
        try:
            listed = phone_transfer.list_decisions(
                port=port,
                command=desk_command,
                media_root=root,
                timeout=timeout,
            )
            waiting_execute_ids = {str(b["batchId"]) for b in listed["batches"]}
            paired = True
        except DeskPortError as exc:
            desk_error_code, desk_error_msg = _describe_desk_exception(exc, stage="查待执行")
            if desk_error_code in _UNPAIRED_CODES or desk_error_code == "device_not_paired":
                paired = False

    waiting_execute_count: int | None = len(waiting_execute_ids) if waiting_execute_ids is not None else None
    waiting_review_count: int | None = None
    if records is not None and done_batch_ids is not None:
        active_sent_ids: set[str] = set()
        for rec in records:
            if rec.get("state") != "sent" or not isinstance(rec.get("sentReceipt"), dict):
                continue
            bid = str(rec["batchId"])
            if bid in done_batch_ids:
                continue
            receipts = rec.get("resultReceipts")
            if isinstance(receipts, dict) and any(
                isinstance(r, dict) and r.get("status") == "done" for r in receipts.values()
            ):
                continue
            active_sent_ids.add(bid)
        if waiting_execute_ids is not None:
            waiting_review_count = len(active_sent_ids - waiting_execute_ids)
        else:
            waiting_review_count = len(active_sent_ids)

    current_run = state.get("currentRun")
    last_step = state.get("lastStep")
    last_status = state.get("lastStatus")
    last_error_code = state.get("lastErrorCode")
    last_error_message = state.get("lastErrorMessage")

    blocker: str | None = None
    if settings_err is not None:
        blocker = "设置文件读不了"
    elif transfer_err is not None or sync_err is not None:
        blocker = "本机记录读不了"
    elif isinstance(current_run, dict) and current_run.get("lastErrorCode"):
        blocker = _safe_one_line(current_run.get("lastErrorMessage"), _describe_common_error(str(current_run["lastErrorCode"])))
    elif last_status == "failed" and isinstance(last_error_code, str):
        blocker = _safe_one_line(last_error_message, _describe_common_error(last_error_code))
    elif desk_error_msg is not None:
        blocker = desk_error_msg.rstrip("。")
    elif not paired:
        blocker = "策划台还没配对"

    if isinstance(current_run, dict):
        stage_label = _STAGE_LABELS.get(str(current_run.get("stage")), "进行中")
        if current_run.get("stage") == "packed" and current_run.get("dryRun"):
            progress_text = "上次演练已打包还没发"
        elif current_run.get("lastErrorCode"):
            progress_text = f"上次卡在{stage_label}"
        else:
            progress_text = f"上次跑到待{stage_label}"
    elif last_status == "truncated" or state.get("resumeSince"):
        progress_text = "还有照片没看完"
    elif last_status == "no_new_photos":
        progress_text = "上次没有新照片"
    elif last_step == "done" and last_status == "ok":
        progress_text = "上次已经发完"
    elif last_status == "failed" and isinstance(last_step, str):
        progress_text = f"上次卡在{_STAGE_LABELS.get(last_step, '操作')}"
    else:
        progress_text = "还没跑过"

    review_part = f"等你看 {waiting_review_count} 趟" if waiting_review_count is not None else "待看趟数暂时读不到"
    if waiting_execute_count is not None:
        exec_part = f"等执行 {waiting_execute_count} 趟"
    elif not paired and desk_error_code is None:
        exec_part = "待执行趟数未查询"
    else:
        exec_part = "待执行趟数暂时读不到"

    if blocker:
        message = f"{progress_text}（{blocker.rstrip('。')}），{review_part}，{exec_part}。"
    else:
        message = f"{progress_text}，{review_part}，{exec_part}。"

    return {
        "ok": True,
        "code": "ok",
        "paired": paired,
        "lastStep": last_step,
        "lastStatus": last_status,
        "lastSuccessUntil": state.get("lastSuccessUntil"),
        "lastRunAt": state.get("lastRunAt"),
        "currentStage": current_run.get("stage") if isinstance(current_run, dict) else None,
        "morePending": bool(state.get("resumeSince")),
        "waitingReviewTrips": waiting_review_count,
        "waitingExecuteTrips": waiting_execute_count,
        "blockedReason": blocker,
        "deskErrorCode": desk_error_code,
        "settingsError": settings_err,
        "transferError": transfer_err,
        "syncError": sync_err,
        "message": _safe_one_line(message, "暂时看不了完整进度。"),
    }


def _read_studio_binding(state_dir: Path | str | None = None) -> tuple[JsonRecord | None, str | None]:
    """Read Studio device/binding.json via phone_film state dir and studio.desk.device helpers (BE-11)."""
    root = phone_film._resolve_state_dir(state_dir)
    device_dir = root / "device"
    path = device_dir / "binding.json"
    if device_dir.is_symlink() or path.is_symlink():
        return None, "binding_unreadable"
    try:
        current = studio_device._read(path)
    except (OSError, ValueError, TypeError):
        return None, "binding_unreadable"
    if current is None:
        return None, "device_not_paired"
    try:
        agent_dir = current["agentDir"]
        workspace = current["workspace"]
        destination = current["destination"]
        device_id = current["deviceId"]
        enabled = current["enabled"]
        if (
            not isinstance(agent_dir, str)
            or not agent_dir.strip()
            or not Path(agent_dir).is_absolute()
            or not isinstance(workspace, str)
            or not workspace.strip()
            or not Path(workspace).is_absolute()
            or not isinstance(device_id, str)
            or not _DEVICE_ID_RE.fullmatch(device_id)
            or studio_device._destination(destination) != destination
            or type(enabled) is not bool
        ):
            return None, "binding_unreadable"
    except (KeyError, TypeError, ValueError):
        return None, "binding_unreadable"
    return current, None


def _taipei_date_from_iso(expires_at: str) -> str | None:
    if not isinstance(expires_at, str) or not expires_at.strip():
        return None
    normalized = expires_at.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return dt.astimezone(TAIPEI_TZ).strftime("%Y-%m-%d")


def _contains_sensitive_binding_value(text: str, *, agent_dir: str, device_id: str | None) -> bool:
    if agent_dir and agent_dir in text:
        return True
    if device_id and device_id in text:
        return True
    return False


def connect(
    *,
    state_dir: str | Path | None = None,
    agent_dir: str | Path | None = None,
    name: str = DEFAULT_CONNECT_NAME,
    port: phone_port.PhonePort | None = None,
    desk_command: Sequence[str] | str | Path | None = None,
    timeout: float | None = None,
) -> JsonRecord:
    """Connect the production desk to the Planning Desk via ``login --studio``."""
    binding_device_id: str | None = None
    if agent_dir is not None:
        raw_agent_dir = str(agent_dir).strip()
        if not raw_agent_dir or not Path(raw_agent_dir).is_absolute():
            return {
                "ok": False,
                "code": "invalid_argument",
                "exitCode": 1,
                "message": "参数不对，请检查后再试。",
            }
        resolved_agent_dir = raw_agent_dir
    else:
        binding, bind_err = _read_studio_binding(state_dir)
        if bind_err == "device_not_paired":
            return {
                "ok": False,
                "code": "device_not_paired",
                "exitCode": 1,
                "message": DEVICE_NOT_PAIRED_MESSAGE,
            }
        if bind_err is not None or binding is None:
            return {
                "ok": False,
                "code": "binding_unreadable",
                "exitCode": 1,
                "message": BINDING_UNREADABLE_MESSAGE,
            }
        resolved_agent_dir = str(binding["agentDir"])
        binding_device_id = str(binding["deviceId"])

    active_port = port if port is not None else phone_port.PhonePort(desk_command, timeout=timeout)
    try:
        active_port.ensure_photos_supported(timeout=timeout)
        res = active_port.login_studio(agent_dir=resolved_agent_dir, name=name, timeout=timeout)
    except DeskPortError as exc:
        err_code, err_msg = _describe_desk_exception(exc, stage="连接制作台")
        return {
            "ok": False,
            "code": err_code,
            "exitCode": 1,
            "message": err_msg,
        }

    state = res.get("state")
    if state == "waiting":
        url = str(res.get("url") or "")
        user_code = str(res.get("userCode") or "")
        if _contains_sensitive_binding_value(url, agent_dir=resolved_agent_dir, device_id=binding_device_id):
            return {
                "ok": False,
                "code": "response_unreadable",
                "exitCode": 1,
                "message": "策划台返回的数据读不懂，先停下来了。",
            }
        if _contains_sensitive_binding_value(user_code, agent_dir=resolved_agent_dir, device_id=binding_device_id):
            return {
                "ok": False,
                "code": "response_unreadable",
                "exitCode": 1,
                "message": "策划台返回的数据读不懂，先停下来了。",
            }
        return {
            "ok": False,
            "code": "waiting_approval",
            "exitCode": 3,
            "url": url,
            "userCode": user_code,
            "message": f"请在手机上打开：{url}\n核对码：{user_code}\n{WAIT_APPROVAL_MESSAGE}",
        }

    if state == "connected":
        account = res.get("account")
        expires_at = account.get("expiresAt") if isinstance(account, Mapping) else None
        expires_date = _taipei_date_from_iso(expires_at) if isinstance(expires_at, str) else None
        if expires_date is None:
            return {
                "ok": False,
                "code": "response_unreadable",
                "exitCode": 1,
                "message": "策划台返回的数据读不懂，先停下来了。",
            }
        return {
            "ok": True,
            "code": "connected",
            "exitCode": 0,
            "expiresDate": expires_date,
            "message": f"已连接，到期日期：{expires_date}（台北时间）。",
        }

    return {
        "ok": False,
        "code": "response_unreadable",
        "exitCode": 1,
        "message": "策划台返回的数据读不懂，先停下来了。",
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="制作台手机版一条命令入口：连接制作台、取小图、看图、并意见、打包发送、同步和查看进度。"
    )
    parser.add_argument("--media-root", type=Path, default=None, help="本机素材根目录")
    parser.add_argument("--json", dest="top_json", action="store_true", help="输出结构化 JSON")
    sub = parser.add_subparsers(dest="command", required=True)

    p_connect = sub.add_parser("connect", help="连接制作台到策划台（授权手机照片通道）")
    p_connect.add_argument("--agent-dir", type=Path, default=None, help="直接指定配对代理目录（不读配对记录）")
    p_connect.add_argument("--state-dir", type=Path, default=None, help="可选：制作台状态目录")
    p_connect.add_argument("--name", default=DEFAULT_CONNECT_NAME, help="连接名称（默认：制作台）")
    p_connect.add_argument("--timeout", type=float, default=None, help="远端命令超时秒数")
    p_connect.add_argument("--json", action="store_true", help="输出结构化 JSON")

    p_run = sub.add_parser("run", help="取小图 → 看图 → 并意见 → 逐趟打包 → 逐趟发送")
    p_run.add_argument("--since", default=None, help="起始日期或时间（不写则从上次截止往前看 30 天且不早于首次起点，首次取最近 7 天）")
    p_run.add_argument("--folder", type=Path, default=None, help="只读扫描一个本机文件夹（不能和 --since 同用）")
    p_run.add_argument("--title", default=None, help="文件夹批次标题（配合 --folder 使用，不写默认用文件夹名）")
    p_run.add_argument("--people-db", type=Path, help="从本机照片库为本趟出人物题")
    p_run.add_argument("--dry-run", action="store_true", help="走到打包为止，不发给手机")
    p_run.add_argument("--now", action="store_true", help="不等凑够 30 张或满 7 天，立刻看图并发送")
    p_run.add_argument("--limit", type=int, default=photos_triage.DEFAULT_SCAN_LIMIT, help="单次最多扫描张数")
    p_run.add_argument("--floor-bytes", type=int, default=photos_album_pull.DEFAULT_FLOOR_BYTES, help="磁盘最低保留字节数")
    p_run.add_argument("--json", action="store_true", help="输出结构化 JSON")

    p_sync = sub.add_parser("sync", help="拉取手机确认决定并执行同步")
    p_sync.add_argument("--originals-state-dir", type=Path, default=None, help="原片续取队列状态目录")
    p_sync.add_argument("--originals-limit", type=int, default=None, help="单次最多拉取原片张数")
    p_sync.add_argument("--timeout", type=float, default=None, help="远端命令超时秒数")
    p_sync.add_argument("--json", action="store_true", help="输出结构化 JSON")

    p_status = sub.add_parser("status", help="查看上次进度、待看/待执行趟数和卡点")
    p_status.add_argument("--timeout", type=float, default=None, help="远端命令超时秒数")
    p_status.add_argument("--json", action="store_true", help="输出结构化 JSON")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    as_json = bool(getattr(args, "json", False) or getattr(args, "top_json", False))

    if args.command == "connect":
        result = connect(
            state_dir=args.state_dir,
            agent_dir=args.agent_dir,
            name=args.name,
            timeout=args.timeout,
        )
    elif args.command == "run":
        result = run_once(
            since=args.since,
            folder=args.folder,
            title=args.title,
            dry_run=args.dry_run,
            people_db=args.people_db,
            now=args.now,
            limit=args.limit,
            floor_bytes=args.floor_bytes,
            media_root=args.media_root,
        )
    elif args.command == "sync":
        result = sync(
            media_root=args.media_root,
            originals_state_dir=args.originals_state_dir,
            originals_limit=args.originals_limit,
            timeout=args.timeout,
        )
    elif args.command == "status":
        result = status(
            media_root=args.media_root,
            timeout=args.timeout,
        )
    else:
        result = {"ok": False, "code": "invalid_argument", "message": "未知命令。"}

    if as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif args.command == "connect" and result.get("code") == "waiting_approval":
        print(f"请在手机上打开：{result.get('url', '')}")
        print(f"核对码：{result.get('userCode', '')}")
        print(WAIT_APPROVAL_MESSAGE)
    else:
        print(_safe_one_line(result.get("message"), "完成。" if result.get("ok") else "失败。"))
    exit_code = result.get("exitCode")
    if isinstance(exit_code, int) and not isinstance(exit_code, bool):
        return exit_code
    return 0 if result.get("ok") else 1


__all__ = [
    "connect",
    "main",
    "run_once",
    "status",
    "sync",
]


if __name__ == "__main__":
    raise SystemExit(main())

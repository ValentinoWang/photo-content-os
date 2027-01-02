#!/usr/bin/env python3
"""Mac active phone-decision sync, trip-isolated album apply, originals drain, and result reporting (P06).

Reuses:
- ``intake.phone_transfer`` (``list_decisions``, ``report_result``) for paired CLI transport and account checks
- ``intake.phone_pack`` private per-trip ``by-batch/<batchId>.json`` mappings
- ``intake.photos_triage`` (``record_decisions``, ``apply_batch``) for one-file-per-submission logging & trip-scoped album writes
- ``intake.phone_originals`` (``queue_originals``, ``drain_originals``) for ``toEdit``-only resumable external-disk pulls
- ``intake.photos_album_pull`` file locks and volume-identity-checked atomic JSON writes

Persists stage receipts under ``<media_root>/.desk-state/phone-sync/`` (0700 dirs, 0600 files).
Every stage mutation goes through ``_save_receipt`` which is the single writer of ``lastReportDelivered`` and
``doneReported``: any change to reportable stage state automatically marks the receipt undelivered.
"""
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
import logging
import math
import os
import re
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from intake import (
    footage_tiers,
    phone_archive,
    phone_originals,
    phone_pack,
    phone_port,
    phone_transfer,
    photos_album_pull,
    photos_triage,
)
from media import path_inside
from runtime_paths import local_media_root
from studio.script_sheet.desk_port import (
    DeskChanged,
    DeskDenied,
    DeskNotFound,
    DeskPortError,
    DeskRefused,
)


logger = logging.getLogger("intake.phone_sync")

SYNC_SCHEMA_VERSION = 1

DEFAULT_POLL_INTERVAL_SECONDS = 30.0
DEFAULT_POLL_MAX_RUNS = 10
MAX_POLL_RUNS = 1000
MAX_POLL_DURATION_SECONDS = 86400.0

_HEX32_RE = re.compile(r"\A[0-9a-f]{32}\Z")
_HEX64_RE = re.compile(r"\A[0-9a-f]{64}\Z")

_WIRE_TIER_TO_CN: Mapping[str, str] = {
    "cut": footage_tiers.TIER_CUT,
    "keep": footage_tiers.TIER_MAYBE,
    "good": footage_tiers.TIER_BEST,
}

_WIRE_TIER4_TO_CN: Mapping[str, str] = {
    "cut": photos_triage.TIER4_CUT,
    "cold": photos_triage.TIER4_COLD,
    "fine": photos_triage.TIER4_GOOD,
    "good": photos_triage.TIER4_BEST,
}

_UNREADABLE_ORIGINALS_CODES = frozenset({
    "queue_unreadable",
    "config_unreadable",
    "volume_identity_unreadable",
    "ledger_unreadable",
    "recovery_unreadable",
})

_FATAL_LOOP_CODES = frozenset({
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
    "account_mismatch",
    "sync_state_unreadable",
    "transfer_state_unreadable",
    "pack_mapping_unreadable",
})

_SAFE_CODE_MESSAGES: Mapping[str, str] = {
    "ok": "本轮同步已完成。",
    "empty": "当前没有待执行的已确认批次。",
    "partial": "部分步骤已完成，仍有待补齐项。",
    "failed": "本趟执行未完成，请检查原因后重试。",
    "busy": "已有另一个同步任务正在执行，请稍后再试。",
    "disk_disconnected": "素材盘未挂载或已断开连接，已停止同步。",
    "no_space": "磁盘空间不足，已停止写入。",
    "account_mismatch": "当前配对账号与本机绑定记录不一致，已拒绝执行。",
    "batch_withdrawn": "该批次已撤回，已拒绝执行。",
    "stale_revision": "收到的决定版本过旧，已拒绝执行。",
    "revision_conflict": "同一决定编号对应了不同版本，已拒绝执行。",
    "decision_conflict": "同一决定编号对应了不同内容，已拒绝执行。",
    "mapping_not_found": "本机找不到该批次的私有映射，已拒绝执行。",
    "pack_mapping_unreadable": "本机私有映射损坏或不可读，已停止执行。",
    "sync_state_unreadable": "本机同步阶段回执损坏或不可读，已停止执行。",
    "transfer_state_unreadable": "本机传输状态记录损坏或不可读，已停止执行。",
    "batch_not_found": "本机找不到对应的分档批次，已拒绝执行。",
    "batch_unreadable": "本机分档批次文件损坏或不可读，已停止执行。",
    "decisions_unreadable": "本机判断记录损坏或不可读，已停止执行。",
    "people_unreadable": "人物答案与本机名册无法核对，已停止执行。",
    "unknown_item_id": "确认决定包含不属于本趟映射的项目，已拒绝执行。",
    "trip_mismatch": "确认决定与本趟隔离映射不一致，已拒绝执行。",
    "modification_mismatch": "映射中的修改时间与本机扫描记录不一致，已拒绝执行。",
    "incomplete_decisions": "确认决定未覆盖本趟全部项目，已拒绝执行。",
    "submission_conflict": "该决定编号已存在不同内容的本机判断记录，已拒绝执行。",
    "cut_album_not_empty": "待清理目标相册尚未清空，已暂缓写入并等待重试。",
    "readback_mismatch": "目标相册写后核对不一致，未输出预期张数。",
    "album_ambiguous": "存在同名冲突相册，已拒绝写入。",
    "previous_write_running": "上一次目标相册写入尚未结束，请稍后重试。",
    "helper_timeout": "照片库执行超时，已保留阶段状态以便续跑。",
    "auth_denied": "照片库访问权限被拒绝，请在系统设置开启完全访问后重试。",
    "auth_limited": "照片库仅授予部分权限，已拒绝写入并保留待执行项。",
    "auth_restricted": "照片库访问受限，已暂停执行。",
    "auth_not_determined": "尚未授予照片库访问权限，已暂停执行。",
    "auth_timeout": "等待照片库授权超时，请稍后重试。",
    "auth_unknown": "无法确认照片库访问权限，已暂停执行。",
    "queue_unreadable": "原片队列文件损坏或不可读，已停止执行。",
    "config_unreadable": "外接盘配置文件损坏或不可读，已停止执行。",
    "volume_identity_unreadable": "外接盘卷身份标记损坏或不可读，已停止执行。",
    "ledger_unreadable": "外接盘已取台账损坏或不可读，已停止执行。",
    "recovery_unreadable": "外接盘恢复清单损坏或不可读，已停止执行。",
    "result_unsure": "上报结果超时或远端状态未知，将在下次重试补报。",
    "invalid_argument": "同步参数不合法。",
    "unauthenticated": "尚未连接策划台账号，请先完成配对登录。",
    "expired": "策划台配对已过期，请重新连接。",
    "scope_denied": "当前配对没有照片同步权限。",
    "not_found": "策划台找不到对应批次或决定记录。",
    "desk_photo_stale": "远端批次版本已变化，已停止本次执行。",
    "idempotency_conflict": "远端报告请求编号冲突，已停止本次执行。",
    "info_archive_unreadable": "本机信息库文件损坏或不可读，已停止且未覆盖原文件。",
    "info_archive_write_failed": "本机信息库写入失败，已停止执行。",
    "index_unreadable": "本机素材索引损坏或不可读，已停止归档。",
    "file_corrupted": "原件内容和扫描时不一致，已停在当前步骤。",
    "source_missing": "找不到原件文件，已停在当前步骤。",
    "source_unreadable": "原件暂时读不到，已停在当前步骤。",
    "target_unreadable": "归档目标位置暂时读不到，已停在当前步骤。",
    "location_unreadable": "已登记的归档盘配置损坏或不可读，已停止归档。",
    "location_not_found": "找不到指定的归档盘位置，已停止归档。",
    "journal_unreadable": "归档进度记录损坏或不可读，已停止归档。",
    "receipt_unreadable": "归档回执损坏或不可读，已停止归档。",
    "publish_failed": "发布归档目录未完成，可稍后重试。",
    "copy_failed": "复制原件到归档目录未完成，可稍后重试。",
    "target_occupied": "目标归档目录已存在，已停在当前步骤。",
    "verify_failed": "归档读回核对未通过，未发布目录。",
    "permission_denied": "没有读写权限，已停在当前步骤。",
}

_inflight_lock = threading.Lock()
_inflight_keys: set[tuple[str, ...]] = set()


class _SyncStateError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _safe_message(code: str, raw: JsonValue = None) -> str:
    if code in _SAFE_CODE_MESSAGES:
        return _SAFE_CODE_MESSAGES[code]
    return phone_port.sanitize_error_say(raw, fallback="同步操作未完成。")


def _sync_state_root(media_root: Path) -> Path:
    return media_root / ".desk-state" / "phone-sync"


@contextmanager
def _inflight_guard(*parts: str) -> Iterator[bool]:
    key = tuple(parts)
    with _inflight_lock:
        if key in _inflight_keys:
            acquired = False
        else:
            _inflight_keys.add(key)
            acquired = True
    try:
        yield acquired
    finally:
        if acquired:
            with _inflight_lock:
                _inflight_keys.discard(key)


def _ensure_sync_dirs(sync_root: Path, media_root: Path, vol_identity: tuple[Path, int]) -> None:
    try:
        photos_album_pull.verify_volume_identity(media_root, vol_identity)
        for sub in (sync_root, sync_root / "locks", sync_root / "batches", sync_root / "decisions"):
            photos_triage._ensure_private_dir(sub)
    except OSError as exc:
        if photos_album_pull.is_disk_disconnected_error(exc, media_root):
            raise _SyncStateError("disk_disconnected") from exc
        raise


def _write_sync_json(path: Path, payload: Mapping[str, JsonValue], *, media_root: Path, vol_identity: tuple[Path, int]) -> None:
    try:
        photos_album_pull.write_json_checked(path, dict(payload), media_root=media_root, volume_identity=vol_identity)
        os.chmod(path, 0o600)
    except photos_album_pull.DiskDisconnectedError as exc:
        raise _SyncStateError("disk_disconnected") from exc
    except photos_album_pull.NoSpaceError as exc:
        raise _SyncStateError("no_space") from exc


def _read_sync_json_strict(path: Path, *, root_dir: Path) -> JsonRecord | None:
    """Read a persisted sync JSON file, strictly separating absent vs unreadable (BE-11)."""
    if path.is_symlink():
        raise _SyncStateError("sync_state_unreadable")
    if not path.exists():
        return None
    if not path.is_file() or not path_inside(path, root_dir):
        raise _SyncStateError("sync_state_unreadable")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise _SyncStateError("sync_state_unreadable") from exc
    if not isinstance(raw, dict) or raw.get("schemaVersion") != SYNC_SCHEMA_VERSION:
        raise _SyncStateError("sync_state_unreadable")
    return raw


def _read_batch_index(sync_root: Path, batch_id: str) -> JsonRecord | None:
    batches_dir = sync_root / "batches"
    if not batches_dir.exists():
        return None
    data = _read_sync_json_strict(batches_dir / f"{batch_id}.json", root_dir=batches_dir)
    if data is None:
        return None
    if (
        data.get("batchId") != batch_id
        or not isinstance(data.get("accountKey"), str)
        or ":" not in data["accountKey"]
        or type(data.get("latestRevision")) is not int
        or data["latestRevision"] < 1
        or not isinstance(data.get("decisionIds"), list)
    ):
        raise _SyncStateError("sync_state_unreadable")
    return data


def _read_decision_receipt(sync_root: Path, batch_id: str, decision_id: str) -> JsonRecord | None:
    dec_dir = sync_root / "decisions"
    if not dec_dir.exists():
        return None
    data = _read_sync_json_strict(dec_dir / f"{batch_id}-{decision_id}.json", root_dir=dec_dir)
    if data is None:
        return None
    if (
        data.get("batchId") != batch_id
        or data.get("decisionId") != decision_id
        or not isinstance(data.get("accountKey"), str)
        or ":" not in data["accountKey"]
        or type(data.get("revision")) is not int
        or data["revision"] < 1
        or not isinstance(data.get("decisionDigest"), str)
        or not _HEX64_RE.fullmatch(data["decisionDigest"])
        or data.get("status") not in phone_port.PHOTO_RESULT_STATUSES
        or not isinstance(data.get("stages"), dict)
        or not isinstance(data.get("skipped"), list)
        or not isinstance(data.get("originals"), list)
    ):
        raise _SyncStateError("sync_state_unreadable")
    return data


def _load_pack_mapping_by_batch(media_root: Path, batch_id: str) -> tuple[JsonRecord | None, str | None]:
    """Load private per-trip pack mapping from phone-packs/by-batch/<batchId>.json (BE-11)."""
    by_batch_dir = phone_pack._pack_state_root(media_root) / "by-batch"
    mapping_path = by_batch_dir / f"{batch_id}.json"

    if mapping_path.is_symlink():
        return None, "pack_mapping_unreadable"
    if not mapping_path.exists():
        return None, "mapping_not_found"
    if not mapping_path.is_file() or not path_inside(mapping_path, by_batch_dir):
        return None, "pack_mapping_unreadable"

    try:
        data = json.loads(mapping_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None, "pack_mapping_unreadable"
    if (
        not isinstance(data, dict)
        or data.get("schemaVersion") != phone_pack.PACK_MAPPING_SCHEMA_VERSION
        or data.get("batchId") != batch_id
    ):
        return None, "pack_mapping_unreadable"
    triage_batch_id, trip_id = data.get("triageBatchId"), data.get("tripId")
    if (
        not isinstance(triage_batch_id, str)
        or not photos_triage._validate_batch_id(triage_batch_id)
        or not isinstance(trip_id, str)
        or not trip_id.strip()
    ):
        return None, "pack_mapping_unreadable"

    items_by_item_id = data.get("itemsByItemId")
    if not isinstance(items_by_item_id, dict) or not items_by_item_id:
        return None, "pack_mapping_unreadable"

    seen_lids: set[str] = set()
    for iid, row in items_by_item_id.items():
        if not isinstance(iid, str) or not _HEX32_RE.fullmatch(iid) or not isinstance(row, dict) or row.get("itemId") != iid:
            return None, "pack_mapping_unreadable"
        lid = row.get("localIdentifier")
        mod = row.get("modificationDate")
        if not isinstance(lid, str) or not lid or lid in seen_lids or (mod is not None and not isinstance(mod, str)):
            return None, "pack_mapping_unreadable"
        seen_lids.add(lid)
    return data, None


def _compute_decision_digest(items: Sequence[Mapping[str, JsonValue]]) -> str:
    ordered = sorted(
        (
            {"itemId": r["itemId"], "tier": r["tier"], "reason": r["reason"], "reviewed": r["reviewed"], "toEdit": bool(r["toEdit"]),
             **({"people": r["people"]} if "people" in r else {}),
             **({"naming": r["naming"]} if "naming" in r else {})}
            for r in items
        ),
        key=lambda x: x["itemId"],
    )
    return hashlib.sha256(phone_pack._canonical_json_bytes(ordered)).hexdigest()


def _receipt_state_digest(receipt: Mapping[str, JsonValue]) -> str:
    """Canonical digest of stage progress & reportable outputs; any change invalidates prior delivery."""
    raw_stages = receipt["stages"]
    stages_snap = {
        k: bool(raw_stages.get(k, False))
        for k in (
            "decisionsRecorded",
            "albumsApplied",
            "albumGoodDone",
            "albumCutDone",
            "originalsQueued",
            "originalsDrained",
        )
    }
    for opt_stage in ("infoStored", "archived"):
        if opt_stage in raw_stages:
            stages_snap[opt_stage] = bool(raw_stages[opt_stage])
    snap = {
        "stages": stages_snap,
        "albumGood": receipt.get("albumGood"),
        "albumCut": receipt.get("albumCut"),
        "cutExpectedCount": receipt.get("cutExpectedCount"),
        "skipped": receipt.get("skipped", []),
        "originals": receipt.get("originals", []),
        "lastErrorCode": receipt.get("lastErrorCode"),
    }
    return hashlib.sha256(phone_pack._canonical_json_bytes(snap)).hexdigest()


def _order_originals(originals: Sequence[Mapping[str, JsonValue]], ordinal_by_item_id: Mapping[str, int]) -> list[dict[str, str]]:
    dedup = {
        row["itemId"]: row["state"]
        for row in originals
        if isinstance(row.get("itemId"), str) and isinstance(row.get("state"), str) and row["state"] in phone_port.PHOTO_ORIGINAL_STATES
    }
    return [{"itemId": iid, "state": dedup[iid]} for iid in sorted(dedup, key=lambda x: (ordinal_by_item_id.get(x, 10**9), x))]


def _order_skipped(entries: Mapping[str, str], ordinal_by_item_id: Mapping[str, int]) -> list[dict[str, str]]:
    return [{"itemId": iid, "reason": entries[iid]} for iid in sorted(entries, key=lambda x: (ordinal_by_item_id.get(x, 10**9), x))]


def _build_result_payload(receipt: Mapping[str, JsonValue], *, status_override: str | None = None) -> JsonRecord:
    payload = {
        "batchId": receipt["batchId"],
        "decisionId": receipt["decisionId"],
        "status": status_override or receipt["status"],
        "albumGood": dict(receipt["albumGood"]) if isinstance(receipt.get("albumGood"), Mapping) else None,
        "albumCut": dict(receipt["albumCut"]) if isinstance(receipt.get("albumCut"), Mapping) else None,
        "cutExpectedCount": receipt.get("cutExpectedCount"),
        "skipped": [dict(x) for x in receipt.get("skipped", [])],
        "originals": [dict(x) for x in receipt.get("originals", [])],
    }
    return phone_port.validate_photo_result_payload(payload)


def _public_stage_view(receipt: Mapping[str, JsonValue] | None) -> dict[str, bool]:
    st = receipt["stages"] if receipt is not None else {}
    view = {
        "decisionsRecorded": bool(st.get("decisionsRecorded", False)),
        "albumsApplied": bool(st.get("albumsApplied", False)),
        "albumGoodDone": bool(st.get("albumGoodDone", False)),
        "albumCutDone": bool(st.get("albumCutDone", False)),
        "originalsQueued": bool(st.get("originalsQueued", False)),
        "originalsDrained": bool(st.get("originalsDrained", False)),
        "reportDelivered": bool(receipt.get("lastReportDelivered", False)) if receipt is not None else False,
        "doneReported": bool(receipt.get("doneReported", False)) if receipt is not None else False,
    }
    if "infoStored" in st or "archived" in st:
        view["infoStored"] = bool(st.get("infoStored", False))
        view["archived"] = bool(st.get("archived", False))
    return view


def _public_snapshot(receipt: Mapping[str, JsonValue]) -> JsonRecord:
    return {
        "batchId": receipt["batchId"],
        "decisionId": receipt["decisionId"],
        "revision": receipt["revision"],
        "status": receipt["status"],
        "stages": _public_stage_view(receipt),
        "result": _build_result_payload(receipt),
    }


def _public_archive_view(receipt: Mapping[str, JsonValue]) -> JsonRecord | None:
    """Allowlisted external archive summary: counts, pendingOriginals, skippedAsk, infoIncomplete only."""
    arch = receipt.get("archive")
    if not isinstance(arch, Mapping):
        return None
    return {
        "infoStoredCount": int(arch.get("infoStoredCount") or 0),
        "infoUpdatedCount": int(arch.get("infoUpdatedCount") or 0),
        "infoUnchangedCount": int(arch.get("infoUnchangedCount") or 0),
        "archivedCount": int(arch.get("archivedCount") or 0),
        "alreadyArchivedCount": int(arch.get("alreadyArchivedCount") or 0),
        "infoIncompleteCount": int(arch.get("infoIncompleteCount") or 0),
        "pendingOriginals": [
            {"itemId": str(row["itemId"]), "reason": str(row["reason"])}
            for row in (arch.get("pendingOriginals") or ())
            if isinstance(row, Mapping) and isinstance(row.get("itemId"), str) and isinstance(row.get("reason"), str)
        ],
        "skippedAsk": [
            {"itemId": str(row["itemId"]), "reason": str(row.get("reason") or "去处是问你，先不归档")}
            for row in (arch.get("skippedAsk") or ())
            if isinstance(row, Mapping) and isinstance(row.get("itemId"), str)
        ],
        "infoIncomplete": [
            {"itemId": str(row["itemId"]), "reason": str(row.get("reason") or phone_archive.INFO_INCOMPLETE_REASON)}
            for row in (arch.get("infoIncomplete") or ())
            if isinstance(row, Mapping) and isinstance(row.get("itemId"), str)
        ],
    }


def _public_deletable_view(receipt: Mapping[str, JsonValue]) -> list[JsonRecord] | None:
    """Allowlisted external deletable list: itemId and infoStored only."""
    raw = receipt.get("deletable")
    if not isinstance(raw, list):
        return None
    return [
        {"itemId": str(row["itemId"]), "infoStored": bool(row.get("infoStored", False))}
        for row in raw
        if isinstance(row, Mapping) and isinstance(row.get("itemId"), str)
    ]


def _batch_outcome(
    *,
    batch_id: str,
    decision_id: str,
    revision: int,
    status: str,
    code: str,
    already_done: bool = False,
    receipt: Mapping[str, JsonValue] | None = None,
    error_type: str | None = None,
) -> JsonRecord:
    out: dict[str, Any] = {
        "batchId": batch_id,
        "decisionId": decision_id,
        "revision": revision,
        "status": status,
        "code": code,
        "alreadyDone": already_done,
        "stages": _public_stage_view(receipt),
        "result": _build_result_payload(receipt) if receipt is not None else None,
        "message": _safe_message(code),
    }
    if receipt is not None:
        pub_archive = _public_archive_view(receipt)
        if pub_archive is not None:
            out["archive"] = pub_archive
        pub_deletable = _public_deletable_view(receipt)
        if pub_deletable is not None:
            out["deletable"] = pub_deletable
    if error_type is not None:
        out["errorType"] = error_type
    return out


def _verify_existing_submission_matches(existing_path: Path, expected_rows: Sequence[Mapping[str, JsonValue]]) -> bool:
    try:
        doc = json.loads(existing_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False
    rows = doc.get("decisions")
    if not isinstance(rows, list) or len(rows) != len(expected_rows):
        return False
    by_id = {r.get("localIdentifier"): r for r in rows if isinstance(r, dict)}
    for expected in expected_rows:
        saved = by_id.get(expected["localIdentifier"])
        if saved is None or saved.get("naming") != expected.get("naming"):
            return False
        if any(saved.get(k) != v for k, v in expected.items()
               if k in saved or k not in ("shownTier", "toEdit")):
            return False
    return True


def _collect_album_skips(
    album_raw: Mapping[str, JsonValue],
    local_to_item_id: Mapping[str, str],
    skipped_map: dict[str, str],
) -> None:
    for field, reason in (("skipped_modified_ids", "modified"), ("not_found_ids", "not_found")):
        for lid in album_raw.get(field, []):
            if lid in local_to_item_id:
                skipped_map[local_to_item_id[lid]] = reason


def _extract_album_summary(album_raw: Mapping[str, JsonValue]) -> dict[str, int]:
    return {
        "added": int(album_raw.get("added_count", 0)),
        "skippedExisting": int(album_raw.get("skipped_existing_count", 0)),
        "skippedModified": int(album_raw.get("skipped_modified_count", 0)),
        "notFound": int(album_raw.get("not_found_count", 0)),
        "total": int(album_raw.get("requested_count", 0)),
    }


def _has_auto_archive_stages(receipt: Mapping[str, JsonValue]) -> bool:
    st = receipt.get("stages")
    return isinstance(st, Mapping) and ("infoStored" in st or "archived" in st)


def _pending_originals_list(receipt: Mapping[str, JsonValue] | None) -> list[JsonRecord]:
    if not isinstance(receipt, Mapping):
        return []
    arch = receipt.get("archive")
    if not isinstance(arch, Mapping):
        return []
    pending = arch.get("pendingOriginals")
    return [row for row in pending if isinstance(row, Mapping)] if isinstance(pending, list) else []


def _compute_final_status(
    receipt: Mapping[str, JsonValue],
    *,
    good_target_count: int,
    cut_target_count: int,
    to_edit_count: int,
    source_kind: str = photos_triage.SOURCE_KIND_ICLOUD,
) -> str:
    stages = receipt["stages"]
    has_auto_archive = _has_auto_archive_stages(receipt)
    archive_ok = (bool(stages.get("infoStored", False)) and bool(stages.get("archived", False))) if has_auto_archive else True

    if source_kind == photos_triage.SOURCE_KIND_FOLDER:
        dec_ok = bool(stages.get("decisionsRecorded", False))
        if dec_ok and archive_ok and not receipt.get("skipped"):
            return "done"
        if dec_ok and has_auto_archive:
            return "partial"
        return "failed"

    albums_ok = bool(stages.get("albumsApplied", False))
    originals = receipt.get("originals", [])
    orig_ok = (to_edit_count == 0) or (
        bool(stages.get("originalsDrained", False))
        and len(originals) == to_edit_count
        and all(o.get("state") == "done" for o in originals)
    )
    unreadable_orig = receipt.get("lastErrorCode") in _UNREADABLE_ORIGINALS_CODES

    if albums_ok and orig_ok and archive_ok and not receipt.get("skipped") and not unreadable_orig:
        return "done"

    good_landed = isinstance(receipt.get("albumGood"), dict) and (receipt["albumGood"]["added"] + receipt["albumGood"]["skippedExisting"]) > 0
    cut_landed = isinstance(receipt.get("albumCut"), dict) and (receipt["albumCut"]["added"] + receipt["albumCut"]["skippedExisting"]) > 0
    orig_landed = any(o.get("state") == "done" for o in originals)
    albums_clean_zero = albums_ok and (good_target_count + cut_target_count == 0)
    if good_landed or cut_landed or orig_landed or (albums_clean_zero and not unreadable_orig):
        return "partial"
    return "failed"


def _save_receipt(
    sync_root: Path,
    receipt: JsonRecord,
    batch_index: JsonRecord,
    *,
    media_root: Path,
    vol_identity: tuple[Path, int],
    now_iso: str,
    delivered_status: str | None = None,
    delivered_payload_digest: str | None = None,
    mark_undelivered: bool = False,
) -> None:
    """Single writer for persisted stage receipts and report-delivery flags.

    Any change to stage/reportable receipt state automatically invalidates
    ``lastReportDelivered`` / ``doneReported`` unless this call records a fresh
    remote delivery matching the current state digest. No other function may
    assign those delivery fields directly.
    """
    state_digest = _receipt_state_digest(receipt)
    if delivered_status is not None:
        receipt["lastReportStatus"] = delivered_status
        receipt["lastReportDigest"] = delivered_payload_digest
        receipt["lastReportedStateDigest"] = state_digest
        receipt["lastReportDelivered"] = True
        receipt["doneReported"] = delivered_status == "done"
    elif mark_undelivered or state_digest != receipt.get("lastReportedStateDigest"):
        receipt["lastReportDelivered"] = False
        receipt["doneReported"] = False

    receipt["updatedAt"] = now_iso
    batch_index["updatedAt"] = now_iso
    if receipt["revision"] > batch_index["latestRevision"]:
        batch_index["latestRevision"] = receipt["revision"]
        batch_index["latestDecisionId"] = receipt["decisionId"]
    if receipt["decisionId"] not in batch_index["decisionIds"]:
        batch_index["decisionIds"].append(receipt["decisionId"])

    _write_sync_json(
        sync_root / "decisions" / f"{receipt['batchId']}-{receipt['decisionId']}.json",
        receipt,
        media_root=media_root,
        vol_identity=vol_identity,
    )
    _write_sync_json(
        sync_root / "batches" / f"{receipt['batchId']}.json",
        batch_index,
        media_root=media_root,
        vol_identity=vol_identity,
    )


def _deliver_final_report(
    receipt: JsonRecord,
    batch_index: JsonRecord,
    *,
    good_target_count: int,
    cut_target_count: int,
    to_edit_count: int,
    source_kind: str = photos_triage.SOURCE_KIND_ICLOUD,
    port: phone_port.PhonePort,
    root: Path,
    vol_identity: tuple[Path, int],
    sync_root: Path,
    timeout: float | None,
    now_fn: Callable[[], datetime],
    on_stage: Callable[[str, JsonRecord], None] | None,
) -> JsonRecord:
    """Recompute final status from current stages, deliver reportPhotoResult, and persist receipt."""
    batch_id = receipt["batchId"]
    decision_id = receipt["decisionId"]
    revision = receipt["revision"]

    final_status = _compute_final_status(
        receipt,
        good_target_count=good_target_count,
        cut_target_count=cut_target_count,
        to_edit_count=to_edit_count,
        source_kind=source_kind,
    )
    receipt["status"] = final_status
    if final_status == "done":
        receipt["lastErrorCode"] = None

    final_payload = _build_result_payload(receipt)
    final_digest = hashlib.sha256(phone_pack._canonical_json_bytes(final_payload)).hexdigest()

    try:
        phone_transfer.report_result(final_payload, port=port, media_root=root, timeout=timeout, now_fn=now_fn)
    except DeskPortError as exc:
        receipt["lastErrorCode"] = exc.code
        _save_receipt(
            sync_root,
            receipt,
            batch_index,
            media_root=root,
            vol_identity=vol_identity,
            now_iso=now_fn().isoformat(),
            mark_undelivered=True,
        )
        logger.warning(
            "phone_sync.final_report_failed batchId=%s decisionId=%s status=%s code=%s",
            batch_id, decision_id, final_status, exc.code,
        )
        return _batch_outcome(
            batch_id=batch_id,
            decision_id=decision_id,
            revision=revision,
            status=final_status,
            code=exc.code,
            receipt=receipt,
            error_type=type(exc).__name__,
        )

    _save_receipt(
        sync_root,
        receipt,
        batch_index,
        media_root=root,
        vol_identity=vol_identity,
        now_iso=now_fn().isoformat(),
        delivered_status=final_status,
        delivered_payload_digest=final_digest,
    )
    if on_stage is not None:
        on_stage("result_reported", _public_snapshot(receipt))

    out_code = "ok" if final_status == "done" else str(receipt.get("lastErrorCode") or final_status)
    logger.info(
        "phone_sync.batch_finished batchId=%s decisionId=%s rev=%s status=%s code=%s",
        batch_id, decision_id, revision, final_status, out_code,
    )
    return _batch_outcome(
        batch_id=batch_id,
        decision_id=decision_id,
        revision=revision,
        status=final_status,
        code=out_code,
        receipt=receipt,
    )


def _sync_people_albums() -> JsonRecord:
    # Local only. Never put names, album contents or error details on the wire.
    try:
        from intake import phone_people
        from studio.desk.people import commands
        result = commands.run(phone_people._state(), ["albums", "--apply"])[1]["data"]
        return {"ok": result["ok"], "why": result["why"]}
    except Exception as exc:
        logger.warning("phone_sync.people_albums_failed error=%s", type(exc).__name__)
        return {"ok": False, "why": "人物相册没能同步，下次会重试。"}


def _retry_people_albums(sync_root, root, vol_identity, account_key, only_batch, now_fn):
    """The phone can stop listing a decision once the normal report is delivered."""
    outcome = None
    for marker in sync_root.glob("people-albums-*.json"):
        try:
            pending = _read_sync_json_strict(marker, root_dir=sync_root)
            if not pending or pending.get("accountKey") != account_key:
                continue
            bid, did = pending["batchId"], pending["decisionId"]
            if not _HEX32_RE.fullmatch(bid) or not _HEX32_RE.fullmatch(did):
                raise _SyncStateError("sync_state_unreadable")
            if only_batch is not None and bid != only_batch:
                continue
            receipt = _read_decision_receipt(sync_root, bid, did)
            index = _read_batch_index(sync_root, bid)
            if not receipt or not index or receipt["accountKey"] != account_key or index["accountKey"] != account_key:
                raise _SyncStateError("sync_state_unreadable")
            # All failures share one roster. Reconcile it once under the root sync lock.
            if not receipt["peopleAlbums"]["ok"]:
                if outcome is None:
                    outcome = _sync_people_albums()
                if outcome != receipt["peopleAlbums"]:
                    receipt["peopleAlbums"] = outcome
                    _save_receipt(sync_root, receipt, index, media_root=root, vol_identity=vol_identity,
                                  now_iso=now_fn().isoformat())
            if receipt["peopleAlbums"]["ok"]:
                photos_album_pull.verify_volume_identity(root, vol_identity)
                marker.unlink()
        except (OSError, _SyncStateError, KeyError, TypeError) as exc:
            logger.warning("phone_sync.people_retry_unreadable error=%s", type(exc).__name__)


def _process_single_decision(
    decision: Mapping[str, JsonValue],
    *,
    live_account: Mapping[str, JsonValue],
    transfer_info: Mapping[str, JsonValue] | None,
    port: phone_port.PhonePort,
    root: Path,
    vol_identity: tuple[Path, int],
    sync_root: Path,
    originals_state_dir: Path | None,
    originals_media_root: Path | None,
    originals_limit: int | None,
    originals_floor_bytes: int,
    local_disk_path: Path | None,
    build_root: Path | None,
    launcher: photos_album_pull.HelperLauncher | None,
    originals_launcher: photos_album_pull.HelperLauncher | None,
    volume_probe_fn: phone_originals.VolumeProbeFn | None,
    free_bytes_fn: Callable[[Path], int | None],
    timeout: float | None,
    now_fn: Callable[[], datetime],
    on_stage: Callable[[str, JsonRecord], None] | None,
    on_before_ledger_write: Callable[[], None] | None,
    archive_state_dir: Path | None = None,
    archive_target_root: Path | None = None,
    archive_location_id: str | None = None,
    _archive_copy_hook: Callable[[str, Path], None] | None = None,
    _archive_publish_hook: Callable[[Path, Path], None] | None = None,
    _archive_disk_usage: Callable[[Path], Any] | None = None,
) -> JsonRecord:
    batch_id = str(decision["batchId"])
    decision_id = str(decision["decisionId"])
    revision = int(decision["revision"])
    dec_items = list(decision["items"])
    account_key = str(live_account["accountKey"])
    decision_digest = _compute_decision_digest(dec_items)

    def _reject(code: str, *, receipt_obj: Mapping[str, JsonValue] | None = None, error_type: str | None = None) -> JsonRecord:
        return _batch_outcome(
            batch_id=batch_id,
            decision_id=decision_id,
            revision=revision,
            status="rejected",
            code=code,
            receipt=receipt_obj,
            error_type=error_type,
        )

    # 1. Transfer record checks (account, withdrawn, sentRevision).
    if transfer_info is not None:
        if transfer_info.get("accountKey") != account_key:
            return _reject("account_mismatch")
        if transfer_info.get("state") == "withdrawn":
            return _reject("batch_withdrawn")
        sent_rev = transfer_info.get("sentRevision")
        if type(sent_rev) is int and revision < sent_rev:
            return _reject("stale_revision")

    # 2. Existing local sync state checks (BE-11).
    try:
        batch_index = _read_batch_index(sync_root, batch_id)
        receipt = _read_decision_receipt(sync_root, batch_id, decision_id)
    except _SyncStateError as exc:
        logger.warning("phone_sync.state_unreadable batchId=%s decisionId=%s code=%s", batch_id, decision_id, exc.code)
        return _reject(exc.code)

    if batch_index is not None:
        if batch_index["accountKey"] != account_key:
            return _reject("account_mismatch")
        if receipt is None and revision < batch_index["latestRevision"]:
            return _reject("stale_revision")

    if receipt is not None:
        if receipt["accountKey"] != account_key:
            return _reject("account_mismatch")
        if receipt["revision"] != revision:
            return _reject("revision_conflict")
        if receipt["decisionDigest"] != decision_digest:
            return _reject("decision_conflict")
        if (
            receipt.get("doneReported") is True
            and receipt.get("lastReportedStateDigest") == _receipt_state_digest(receipt)
            and not _pending_originals_list(receipt)
        ):
            return _batch_outcome(
                batch_id=batch_id,
                decision_id=decision_id,
                revision=revision,
                status="done",
                code="ok",
                already_done=True,
                receipt=receipt,
            )

    # 3. Private per-trip mapping & triage batch integrity checks (BE-11).
    mapping, map_err = _load_pack_mapping_by_batch(root, batch_id)
    if map_err or mapping is None:
        return _reject(map_err or "mapping_not_found")

    triage_batch_id, trip_id = str(mapping["triageBatchId"]), str(mapping["tripId"])
    items_by_item_id: dict[str, dict[str, Any]] = mapping["itemsByItemId"]

    batch_dir = photos_triage._resolve_batch_dir(triage_batch_id, root)
    if batch_dir is None or not batch_dir.is_dir():
        return _reject("batch_not_found")
    batch_doc, batch_err = photos_triage._load_batch_file(batch_dir)
    if batch_err or batch_doc is None:
        return _reject(batch_err or "batch_unreadable")

    source_kind = photos_triage.batch_source_kind(batch_doc)
    has_folder_ids = any(photos_triage.is_folder_local_id(m.get("localIdentifier")) for m in items_by_item_id.values())
    if source_kind == photos_triage.SOURCE_KIND_ICLOUD and has_folder_ids:
        return _reject("batch_unreadable")
    is_folder_source = source_kind == photos_triage.SOURCE_KIND_FOLDER

    batch_items_by_lid = {it["localIdentifier"]: it for it in batch_doc["items"]}
    ordinal_by_item_id = {iid: int(meta.get("ordinal", idx)) for idx, (iid, meta) in enumerate(items_by_item_id.items(), start=1)}
    local_to_item_id: dict[str, str] = {}
    mapped_decisions: list[tuple[dict[str, Any], dict[str, Any]]] = []
    seen_item_ids: set[str] = set()

    pack_is_four_tier = (
        mapping.get("tierMode") == "four"
        or photos_triage.is_four_tier_batch(batch_doc)
        or any(m.get("packTier") in ("fine", "cold") for m in items_by_item_id.values())
    )
    decisions_use_four_tier = pack_is_four_tier or any(d["tier"] in ("fine", "cold") for d in dec_items)
    pack_tier_map = _WIRE_TIER4_TO_CN if pack_is_four_tier else _WIRE_TIER_TO_CN
    dec_tier_map = _WIRE_TIER4_TO_CN if decisions_use_four_tier else _WIRE_TIER_TO_CN

    for dec_item in dec_items:
        iid = dec_item["itemId"]
        mapped = items_by_item_id.get(iid)
        if mapped is None:
            return _reject("unknown_item_id")
        lid = mapped["localIdentifier"]
        batch_item = batch_items_by_lid.get(lid)
        if batch_item is None or str(batch_item.get("tripId") or "trip-undated") != trip_id:
            return _reject("trip_mismatch")
        if mapped.get("modificationDate") != batch_item.get("modificationDate"):
            return _reject("modification_mismatch")
        if "packTier" in mapped and mapped["packTier"] not in pack_tier_map:
            return _reject("pack_mapping_unreadable")
        if dec_item["tier"] not in dec_tier_map:
            return _reject("invalid_decisions")
        seen_item_ids.add(iid)
        local_to_item_id[lid] = iid
        mapped_decisions.append((dec_item, mapped))

    if set(items_by_item_id.keys()) != seen_item_ids:
        return _reject("incomplete_decisions")

    mapped_decisions.sort(key=lambda pair: (ordinal_by_item_id.get(pair[0]["itemId"], 10**9), pair[0]["itemId"]))
    good_target_item_ids = [d["itemId"] for d, _ in mapped_decisions if d["tier"] == "good"]
    cut_target_item_ids = [d["itemId"] for d, _ in mapped_decisions if d["tier"] == "cut"]
    to_edit_specs = [
        {
            "itemId": d["itemId"],
            "localIdentifier": m["localIdentifier"],
            "modificationDate": m.get("modificationDate"),
            "toEdit": True,
            "batchId": batch_id,
            "decisionId": decision_id,
            "tripId": trip_id,
            "revision": revision,
        }
        for d, m in mapped_decisions
        if bool(d["toEdit"])
    ]

    # 4. Acquire per-decision lock and execute only missing stages.
    with _inflight_guard("decision", str(sync_root.expanduser().resolve()), batch_id, decision_id) as dec_ok:
        if not dec_ok:
            return _reject("busy")
        try:
            _ensure_sync_dirs(sync_root, root, vol_identity)
        except _SyncStateError as exc:
            return _reject(exc.code)

        with photos_album_pull.acquire_file_lock(sync_root / "locks" / f"{batch_id}-{decision_id}.lock") as acquired:
            if not acquired:
                return _reject("busy")

            now_iso = now_fn().isoformat()
            if batch_index is None:
                batch_index = {
                    "schemaVersion": SYNC_SCHEMA_VERSION,
                    "accountKey": account_key,
                    "batchId": batch_id,
                    "latestRevision": revision,
                    "latestDecisionId": decision_id,
                    "decisionIds": [decision_id],
                    "updatedAt": now_iso,
                }
            if receipt is None:
                receipt = {
                    "schemaVersion": SYNC_SCHEMA_VERSION,
                    "accountKey": account_key,
                    "batchId": batch_id,
                    "decisionId": decision_id,
                    "revision": revision,
                    "triageBatchId": triage_batch_id,
                    "tripId": trip_id,
                    "sourceKind": source_kind,
                    "decisionDigest": decision_digest,
                    "status": "running",
                    "stages": {
                        "decisionsRecorded": False,
                        "albumsApplied": False,
                        "albumGoodDone": False,
                        "albumCutDone": False,
                        "originalsQueued": False,
                        "originalsDrained": False,
                        "infoStored": False,
                        "archived": False,
                    },
                    "albumGood": None,
                    "albumCut": None,
                    "cutExpectedCount": None,
                    "skipped": [],
                    "originals": [],
                    "archive": None,
                    "deletable": [],
                    "lastErrorCode": None,
                    "lastReportStatus": None,
                    "lastReportDigest": None,
                    "lastReportedStateDigest": None,
                    "lastReportDelivered": False,
                    "doneReported": False,
                    "createdAt": now_iso,
                    "updatedAt": now_iso,
                }

            stages = receipt["stages"]
            report_ctx = {
                "good_target_count": len(good_target_item_ids),
                "cut_target_count": len(cut_target_item_ids),
                "to_edit_count": len(to_edit_specs),
                "source_kind": source_kind,
                "port": port,
                "root": root,
                "vol_identity": vol_identity,
                "sync_root": sync_root,
                "timeout": timeout,
                "now_fn": now_fn,
                "on_stage": on_stage,
            }

            def _persist_stage(stage_name: str | None = None, *, mark_undelivered: bool = False) -> None:
                _save_receipt(
                    sync_root,
                    receipt,
                    batch_index,
                    media_root=root,
                    vol_identity=vol_identity,
                    now_iso=now_fn().isoformat(),
                    mark_undelivered=mark_undelivered,
                )
                if stage_name is not None and on_stage is not None:
                    on_stage(stage_name, _public_snapshot(receipt))

            # Fast-path when all retryable local stages already completed.
            has_auto_archive = _has_auto_archive_stages(receipt)
            archive_stages_done = (
                bool(stages.get("infoStored") and stages.get("archived"))
                if has_auto_archive
                else True
            )
            pending_arrived = (
                has_auto_archive
                and not is_folder_source
                and phone_archive._has_newly_arrived_originals(
                    _pending_originals_list(receipt),
                    items_by_item_id=items_by_item_id,
                    batch_items_by_lid=batch_items_by_lid,
                    root=root,
                    originals_media_root=originals_media_root,
                    originals_state_dir=originals_state_dir,
                    volume_probe_fn=volume_probe_fn,
                )
            )
            local_stages_done = (
                (
                    bool(stages.get("decisionsRecorded"))
                    if is_folder_source
                    else bool(stages.get("decisionsRecorded") and stages.get("albumsApplied") and stages.get("originalsDrained"))
                )
                and archive_stages_done
                and not pending_arrived
            )
            if local_stages_done:
                already_reported_current = (
                    receipt.get("lastReportDelivered") is True
                    and receipt.get("lastReportedStateDigest") == _receipt_state_digest(receipt)
                )
                if already_reported_current:
                    st_val = str(receipt["status"])
                    return _batch_outcome(
                        batch_id=batch_id,
                        decision_id=decision_id,
                        revision=revision,
                        status=st_val,
                        code="ok" if st_val == "done" else str(receipt.get("lastErrorCode") or st_val),
                        already_done=(st_val == "done"),
                        receipt=receipt,
                    )
                # State changed since last report (e.g. crash right after albums_applied) or report dropped:
                # recompute final status and deliver directly without re-running helpers or flickering to running.
                return _deliver_final_report(receipt, batch_index, **report_ctx)

            def _run_auto_archive_stages() -> None:
                if not has_auto_archive:
                    return
                if bool(stages.get("infoStored")) and bool(stages.get("archived")) and not pending_arrived:
                    return

                def _on_info_stored(info_snap: JsonRecord) -> None:
                    receipt["archive"] = info_snap
                    stages["infoStored"] = True
                    receipt["lastErrorCode"] = None
                    _persist_stage("info_stored")

                def _on_archive_progress(arch_snap: JsonRecord) -> None:
                    receipt["archive"] = arch_snap
                    receipt["deletable"] = list(arch_snap.get("deletable") or [])
                    _persist_stage()

                arch_res = phone_archive.archive_phone_decision(
                    batch_id=batch_id,
                    decision_id=decision_id,
                    triage_batch_id=triage_batch_id,
                    mapped_decisions=mapped_decisions,
                    batch_doc=batch_doc,
                    media_root=root,
                    archive_state_dir=archive_state_dir,
                    target_root=archive_target_root,
                    location_id=archive_location_id,
                    originals_media_root=originals_media_root,
                    originals_state_dir=originals_state_dir,
                    volume_probe_fn=volume_probe_fn,
                    already_info_stored=bool(stages.get("infoStored")) and not pending_arrived,
                    prior_archive_state=receipt.get("archive") if isinstance(receipt.get("archive"), Mapping) else None,
                    on_info_stored=_on_info_stored,
                    on_archive_progress=_on_archive_progress,
                    now_fn=now_fn,
                    _copy_hook=_archive_copy_hook,
                    _publish_hook=_archive_publish_hook,
                    _disk_usage=_archive_disk_usage,
                )
                if isinstance(arch_res.get("archive"), Mapping):
                    receipt["archive"] = dict(arch_res["archive"])
                if isinstance(arch_res.get("deletable"), list):
                    receipt["deletable"] = list(arch_res["deletable"])

                if arch_res.get("ok") is True:
                    stages["infoStored"] = True
                    stages["archived"] = True
                    receipt["lastErrorCode"] = None
                    _persist_stage("archived")
                else:
                    if arch_res.get("stage") == "infoStored":
                        stages["infoStored"] = False
                    stages["archived"] = False
                    receipt["lastErrorCode"] = str(arch_res.get("code") or "archive_failed")
                    _persist_stage(mark_undelivered=True)

            if any("people" in d for d in dec_items):
                from intake import phone_people
                from studio.desk.people import answers
                if not mapping.get("people"):
                    return _reject("pack_mapping_unreadable")
                try:
                    result = answers.receive(phone_people._state(), mapping, decision_id, revision, dec_items)
                except (phone_people.DeskError, OSError, ValueError, TypeError, KeyError, IndexError):
                    return _reject("people_unreadable")
                if result.get("stale"):
                    return _reject("stale_revision")
                if "peopleAlbums" not in receipt and not is_folder_source:
                    receipt["peopleAlbums"] = _sync_people_albums()
                    try:
                        _persist_stage()
                        if not receipt["peopleAlbums"]["ok"]:
                            marker = sync_root / f"people-albums-{batch_id}-{decision_id}.json"
                            _write_sync_json(marker, {
                                "schemaVersion": SYNC_SCHEMA_VERSION, "accountKey": account_key,
                                "batchId": batch_id, "decisionId": decision_id,
                            }, media_root=root, vol_identity=vol_identity)
                    except (OSError, _SyncStateError) as exc:
                        logger.warning("phone_sync.people_receipt_failed error=%s", type(exc).__name__)

            # Stage 1: Record human decisions into one-file-per-submission triage history.
            if not stages.get("decisionsRecorded"):
                history = photos_triage._read_history(batch_dir, batch_doc)
                if history is None:
                    return _reject("decisions_unreadable")
                expected_rows = [
                    {
                        "localIdentifier": m["localIdentifier"],
                        "modificationDate": m.get("modificationDate"),
                        "humanTier": dec_tier_map[d["tier"]],
                        "toEdit": d["toEdit"],
                        **({"naming": d["naming"]} if "naming" in d else {}),
                        **({"shownTier": pack_tier_map[m["packTier"]]} if "packTier" in m else {}),
                        "reviewMode": d["reviewed"],
                        "overrideReason": (d["reason"] or "").strip(),
                    }
                    for d, m in mapped_decisions
                ]
                prev_sub = history.submissions.get(decision_id)
                if prev_sub is not None:
                    if not _verify_existing_submission_matches(prev_sub[0], expected_rows):
                        return _reject("submission_conflict")
                    stages["decisionsRecorded"] = True
                else:
                    rec_payload = {
                        "batchId": triage_batch_id,
                        "submissionId": decision_id,
                        "decisions": [
                            {**row, "basedOn": history.latest.get(row["localIdentifier"], {}).get("decisionFingerprint")}
                            for row in expected_rows
                        ],
                    }
                    rec_res = photos_triage.record_decisions(triage_batch_id, rec_payload, media_root=root, now_fn=now_fn)
                    if not rec_res.get("ok"):
                        return _reject(str(rec_res.get("code") or "record_failed"))
                    stages["decisionsRecorded"] = True
                _persist_stage("decisions_recorded")

            # Folder source never touches Photos albums or queues originals; runs infoStored -> archived -> report.
            if is_folder_source:
                receipt["albumGood"] = None
                receipt["albumCut"] = None
                receipt["cutExpectedCount"] = None
                receipt["originals"] = []
                _run_auto_archive_stages()
                return _deliver_final_report(receipt, batch_index, **report_ctx)

            # Stage 2: Enqueue ONLY toEdit=True items into P02 resumable originals queue.
            if not to_edit_specs:
                stages["originalsQueued"] = True
                stages["originalsDrained"] = True
                receipt["originals"] = []
            elif not stages.get("originalsQueued"):
                q_res = phone_originals.queue_originals(
                    to_edit_specs,
                    batch_id=batch_id,
                    decision_id=decision_id,
                    trip_id=trip_id,
                    only_to_edit=True,
                    state_dir=originals_state_dir,
                    now_fn=now_fn,
                )
                if not q_res.get("ok"):
                    err_code = str(q_res.get("code") or "queue_unreadable")
                    receipt["lastErrorCode"] = err_code
                    receipt["status"] = "failed"
                    _persist_stage(mark_undelivered=True)
                    return _batch_outcome(
                        batch_id=batch_id,
                        decision_id=decision_id,
                        revision=revision,
                        status="failed",
                        code=err_code,
                        receipt=receipt,
                    )
                receipt["originals"] = _order_originals(q_res.get("originals", []), ordinal_by_item_id)
                stages["originalsQueued"] = True
                _persist_stage("originals_queued")

            # Stage 3: Report running status before mutating albums / pulling originals.
            need_photos_or_originals = not stages.get("albumsApplied") or (
                bool(to_edit_specs) and not stages.get("originalsDrained")
            )
            if need_photos_or_originals:
                try:
                    phone_transfer.report_result(
                        _build_result_payload(receipt, status_override="running"),
                        port=port,
                        media_root=root,
                        timeout=timeout,
                        now_fn=now_fn,
                    )
                    receipt["lastReportStatus"] = "running"
                    _persist_stage("running_reported", mark_undelivered=True)
                except (DeskDenied, DeskNotFound, DeskChanged, DeskRefused) as exc:
                    receipt["lastErrorCode"] = exc.code
                    _persist_stage(mark_undelivered=True)
                    logger.warning("phone_sync.running_rejected batchId=%s decisionId=%s code=%s", batch_id, decision_id, exc.code)
                    return _reject(exc.code, receipt_obj=receipt, error_type=type(exc).__name__)
                except DeskPortError as exc:
                    logger.warning("phone_sync.running_report_transient batchId=%s decisionId=%s code=%s", batch_id, decision_id, exc.code)

            # Stage 4: Apply confirmed trip ONLY to the two albums via photos_triage.apply_batch.
            photos_auth_failed = False
            if not stages.get("albumsApplied"):
                app_res = photos_triage.apply_batch(
                    triage_batch_id,
                    confirm=True,
                    trip=trip_id,
                    media_root=root,
                    build_root=build_root,
                    launcher=launcher,
                    now_fn=now_fn,
                )
                raw_omitted = app_res.get("omitted_count")
                if type(raw_omitted) is int and raw_omitted >= 0:
                    receipt["omittedCount"] = raw_omitted
                albums = app_res.get("albums") if isinstance(app_res.get("albums"), dict) else {}
                good_raw = albums.get(footage_tiers.TIER_BEST)
                cut_raw = albums.get(footage_tiers.TIER_CUT)
                skipped_map: dict[str, str] = {}

                if isinstance(good_raw, dict) and good_raw.get("ok") is True:
                    new_good = _extract_album_summary(good_raw)
                    if not (stages.get("albumGoodDone") and receipt["albumGood"] is not None and new_good["added"] == 0):
                        receipt["albumGood"] = new_good
                    stages["albumGoodDone"] = True
                    _collect_album_skips(good_raw, local_to_item_id, skipped_map)
                elif not stages.get("albumGoodDone"):
                    receipt["albumGood"] = None
                    for iid in good_target_item_ids:
                        skipped_map[iid] = "error"

                if app_res.get("ok") is True and isinstance(cut_raw, dict) and cut_raw.get("ok") is True:
                    receipt["albumCut"] = _extract_album_summary(cut_raw)
                    raw_expected = app_res.get("cutExpectedCount")
                    receipt["cutExpectedCount"] = int(raw_expected) if type(raw_expected) is int else None
                    stages["albumCutDone"] = True
                    stages["albumsApplied"] = True
                    receipt["lastErrorCode"] = None
                    _collect_album_skips(cut_raw, local_to_item_id, skipped_map)
                else:
                    err_code = str(app_res.get("code") or "album_write_failed")
                    receipt["albumCut"] = None
                    receipt["cutExpectedCount"] = None
                    stages["albumCutDone"] = False
                    stages["albumsApplied"] = False
                    receipt["lastErrorCode"] = err_code
                    if err_code.startswith("auth_"):
                        photos_auth_failed = True
                        if not stages.get("albumGoodDone"):
                            receipt["albumGood"] = None
                    for iid in cut_target_item_ids:
                        skipped_map[iid] = "error"

                receipt["skipped"] = _order_skipped(skipped_map, ordinal_by_item_id)
                _persist_stage("albums_applied")

            # Stage 5: Drain queued toEdit originals onto the verified external disk.
            if to_edit_specs and not stages.get("originalsDrained") and not photos_auth_failed:
                drain_res = phone_originals.drain_originals(
                    batch_id=batch_id,
                    decision_id=decision_id,
                    limit=originals_limit,
                    retry_failed=True,
                    floor_bytes=originals_floor_bytes,
                    state_dir=originals_state_dir,
                    media_root=originals_media_root,
                    local_disk_path=local_disk_path,
                    build_root=build_root,
                    launcher=originals_launcher if originals_launcher is not None else launcher,
                    volume_probe_fn=volume_probe_fn,
                    free_bytes_fn=free_bytes_fn,
                    now_fn=now_fn,
                    on_before_ledger_write=on_before_ledger_write,
                )
                d_code = str(drain_res.get("code") or ("ok" if drain_res.get("ok") else "export_failed"))
                if isinstance(drain_res.get("originals"), list):
                    receipt["originals"] = _order_originals(drain_res["originals"], ordinal_by_item_id)

                if d_code in _UNREADABLE_ORIGINALS_CODES:
                    stages["originalsDrained"] = False
                    receipt["lastErrorCode"] = d_code
                else:
                    stages["originalsDrained"] = (
                        len(receipt["originals"]) == len(to_edit_specs)
                        and all(o["state"] == "done" for o in receipt["originals"])
                    )
                    if not drain_res.get("ok") and receipt.get("lastErrorCode") is None:
                        receipt["lastErrorCode"] = d_code
                _persist_stage("originals_drained")

            # Stage 5.5: Auto-store info and archive locally-available originals once albums & originals are done.
            if (
                has_auto_archive
                and bool(stages.get("albumsApplied"))
                and (not to_edit_specs or bool(stages.get("originalsDrained")))
                and not photos_auth_failed
            ):
                _run_auto_archive_stages()

            # Stage 6: Recompute final status and deliver reportPhotoResult.
            return _deliver_final_report(receipt, batch_index, **report_ctx)


def _sync_response(
    *,
    ok: bool,
    code: str,
    account_key: str | None = None,
    batches: list[JsonRecord] | None = None,
    completed: int = 0,
    partial: int = 0,
    failed: int = 0,
    already_done: int = 0,
    error_type: str | None = None,
    retry: str | None = None,
    raw_say: JsonValue = None,
) -> JsonRecord:
    rows = batches or []
    res: dict[str, Any] = {
        "ok": ok,
        "code": code,
        "accountKey": account_key,
        "processedCount": len(rows),
        "completedCount": completed,
        "partialCount": partial,
        "failedCount": failed,
        "skippedAlreadyDoneCount": already_done,
        "batches": rows,
        "message": _safe_message(code, raw_say),
    }
    if error_type is not None:
        res["errorType"] = error_type
    if retry is not None:
        res["retry"] = retry
    return res


def sync_once(
    *,
    only_batch: str | None = None,
    port: phone_port.PhonePort | None = None,
    command: Sequence[str] | str | Path | None = None,
    media_root: str | Path | None = None,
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
    on_stage: Callable[[str, JsonRecord], None] | None = None,
    on_before_ledger_write: Callable[[], None] | None = None,
    archive_state_dir: Path | None = None,
    archive_target_root: Path | None = None,
    archive_location_id: str | None = None,
    _archive_copy_hook: Callable[[str, Path], None] | None = None,
    _archive_publish_hook: Callable[[Path, Path], None] | None = None,
    _archive_disk_usage: Callable[[Path], Any] | None = None,
) -> JsonRecord:
    """Run one serialized Mac sync pass: fetch confirmed decisions, apply albums, drain toEdit originals, and report."""
    root = local_media_root(media_root)
    vol_identity, vol_err = photos_album_pull.capture_volume_identity(root)
    if vol_err or vol_identity is None:
        return _sync_response(ok=False, code="disk_disconnected")

    sync_root = _sync_state_root(root)
    with _inflight_guard("root", str(sync_root.expanduser().resolve())) as root_ok:
        if not root_ok:
            return _sync_response(ok=False, code="busy")

        active_port = port if port is not None else phone_port.PhonePort(command, timeout=timeout)
        with ExitStack() as stack:
            lock_held = False
            if sync_root.exists():
                if not stack.enter_context(photos_album_pull.acquire_file_lock(sync_root / ".sync.lock")):
                    return _sync_response(ok=False, code="busy")
                lock_held = True

            try:
                listed = phone_transfer.list_decisions(port=active_port, media_root=root, timeout=timeout)
            except DeskPortError as exc:
                logger.warning("phone_sync.list_decisions_failed code=%s", exc.code)
                return _sync_response(ok=False, code=exc.code, error_type=type(exc).__name__, retry=exc.retry, raw_say=exc.say)

            live_account = listed["account"]
            account_key = str(live_account["accountKey"])
            pending_batches = [entry for entry in listed["batches"]
                               if only_batch is None or entry["batchId"] == only_batch]
            transfers = listed.get("transfers") or {}

            if lock_held:
                _retry_people_albums(sync_root, root, vol_identity, account_key, only_batch, now_fn)
            if not pending_batches:
                return _sync_response(ok=True, code="empty", account_key=account_key)

            try:
                _ensure_sync_dirs(sync_root, root, vol_identity)
            except _SyncStateError as exc:
                return _sync_response(ok=False, code=exc.code, account_key=account_key)

            if not lock_held and not stack.enter_context(photos_album_pull.acquire_file_lock(sync_root / ".sync.lock")):
                return _sync_response(ok=False, code="busy", account_key=account_key)

            results = [
                _process_single_decision(
                    entry,
                    live_account=live_account,
                    transfer_info=transfers.get(entry["batchId"]),
                    port=active_port,
                    root=root,
                    vol_identity=vol_identity,
                    sync_root=sync_root,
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
                    on_stage=on_stage,
                    on_before_ledger_write=on_before_ledger_write,
                    archive_state_dir=archive_state_dir,
                    archive_target_root=archive_target_root,
                    archive_location_id=archive_location_id,
                    _archive_copy_hook=_archive_copy_hook,
                    _archive_publish_hook=_archive_publish_hook,
                    _archive_disk_usage=_archive_disk_usage,
                )
                for entry in pending_batches
            ]

            completed = sum(1 for r in results if r["status"] == "done" and r["stages"]["doneReported"])
            already_done = sum(1 for r in results if r["alreadyDone"])
            partial_list = [r for r in results if r["status"] == "partial" or (r["status"] == "done" and not r["stages"]["doneReported"])]
            failed_list = [r for r in results if r["status"] in {"failed", "rejected"}]

            all_ok = not failed_list and not partial_list
            if all_ok:
                overall_code = "ok"
            elif failed_list:
                overall_code = failed_list[0]["code"]
            else:
                overall_code = partial_list[0]["code"] if partial_list[0]["code"] not in {"ok", ""} else "partial"

            return _sync_response(
                ok=all_ok,
                code=overall_code,
                account_key=account_key,
                batches=results,
                completed=completed,
                partial=len(partial_list),
                failed=len(failed_list),
                already_done=already_done,
            )


def _invalid_loop_result(max_runs: JsonValue) -> JsonRecord:
    return {
        "ok": False,
        "code": "invalid_argument",
        "runsExecuted": 0,
        "maxRuns": max_runs if type(max_runs) is int else 0,
        "stopReason": "invalid_argument",
        "runs": [],
        "message": _safe_message("invalid_argument"),
    }


def sync_loop(
    *,
    max_runs: int = DEFAULT_POLL_MAX_RUNS,
    interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
    max_duration_seconds: float | None = None,
    stop_when_idle: bool = False,
    stop_on_auth_error: bool = True,
    sleep_fn: Callable[[float], None] = time.sleep,
    monotonic_fn: Callable[[], float] = time.monotonic,
    **sync_kwargs: JsonValue | Path | phone_port.PhonePort | photos_album_pull.HelperLauncher | phone_originals.VolumeProbeFn | Callable[[Path], int | None] | Callable[[], datetime] | Callable[[str, JsonRecord], None] | Callable[[], None],
) -> JsonRecord:
    """Bounded periodic decision polling loop (never unbounded)."""
    bad_runs = type(max_runs) is not int or max_runs < 1 or max_runs > MAX_POLL_RUNS
    bad_interval = (
        isinstance(interval_seconds, bool)
        or not isinstance(interval_seconds, (int, float))
        or not math.isfinite(interval_seconds)
        or interval_seconds < 0
    )
    bad_duration = max_duration_seconds is not None and (
        isinstance(max_duration_seconds, bool)
        or not isinstance(max_duration_seconds, (int, float))
        or not math.isfinite(max_duration_seconds)
        or max_duration_seconds <= 0
        or max_duration_seconds > MAX_POLL_DURATION_SECONDS
    )
    if bad_runs or bad_interval or bad_duration:
        return _invalid_loop_result(max_runs)

    start_ts = float(monotonic_fn())
    runs: list[dict[str, Any]] = []
    stop_reason = "max_runs_reached"
    last_code = "ok"
    overall_ok = True

    for run_idx in range(max_runs):
        if run_idx > 0 and max_duration_seconds is not None and (float(monotonic_fn()) - start_ts) >= max_duration_seconds:
            stop_reason = "max_duration_reached"
            break

        res = sync_once(**sync_kwargs)
        runs.append(res)
        last_code = str(res.get("code") or ("ok" if res.get("ok") else "failed"))

        if not res.get("ok"):
            overall_ok = False
            if stop_on_auth_error and last_code in _FATAL_LOOP_CODES:
                stop_reason = "fatal_error"
                break
        elif stop_when_idle and last_code == "empty":
            stop_reason = "idle"
            break

        if len(runs) >= max_runs:
            stop_reason = "max_runs_reached"
            break

        sleep_for = float(interval_seconds)
        if max_duration_seconds is not None:
            remaining = float(max_duration_seconds) - (float(monotonic_fn()) - start_ts)
            if remaining <= 0:
                stop_reason = "max_duration_reached"
                break
            sleep_for = min(sleep_for, remaining)
        if sleep_for > 0:
            sleep_fn(sleep_for)

    final_ok = overall_ok or (bool(runs) and bool(runs[-1].get("ok")) and stop_reason != "fatal_error")
    final_code = "ok" if final_ok else last_code
    return {
        "ok": final_ok,
        "code": final_code,
        "runsExecuted": len(runs),
        "maxRuns": max_runs,
        "stopReason": stop_reason,
        "runs": runs,
        "message": _safe_message(final_code),
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Mac 主动拉取手机确认决定，写入两本目标相册、排队续取勾选原片并回报进度。"
    )
    parser.add_argument("--media-root", type=Path, default=None, help="本机素材根目录")
    parser.add_argument("--originals-state-dir", type=Path, default=None, help="原片续取队列状态目录")
    parser.add_argument("--timeout", type=float, default=None, help="远端命令超时秒数")
    parser.add_argument("--json", dest="top_json", action="store_true", help="输出结构化 JSON")
    sub = parser.add_subparsers(dest="command", required=True)

    p_once = sub.add_parser("once", help="执行一次主动同步")
    p_once.add_argument("--originals-limit", type=int, default=None, help="单次最多拉取原片张数")
    p_once.add_argument("--json", action="store_true", help="输出结构化 JSON")

    p_poll = sub.add_parser("poll", help="按有界次数与时长定时取件")
    p_poll.add_argument("--max-runs", type=int, default=DEFAULT_POLL_MAX_RUNS, help=f"最多轮询次数（1..{MAX_POLL_RUNS}）")
    p_poll.add_argument("--interval-seconds", type=float, default=DEFAULT_POLL_INTERVAL_SECONDS, help="轮询间隔秒数")
    p_poll.add_argument("--max-duration-seconds", type=float, default=None, help="总时长上限秒数")
    p_poll.add_argument("--stop-when-idle", action="store_true", help="无待执行批次时提前停止")
    p_poll.add_argument("--originals-limit", type=int, default=None, help="单次最多拉取原片张数")
    p_poll.add_argument("--json", action="store_true", help="输出结构化 JSON")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    as_json = bool(getattr(args, "json", False) or getattr(args, "top_json", False))
    common_kwargs: dict[str, Any] = {
        "media_root": args.media_root,
        "originals_state_dir": args.originals_state_dir,
        "originals_limit": getattr(args, "originals_limit", None),
        "timeout": args.timeout,
    }
    if args.command == "once":
        result = sync_once(**common_kwargs)
    elif args.command == "poll":
        result = sync_loop(
            max_runs=args.max_runs,
            interval_seconds=args.interval_seconds,
            max_duration_seconds=args.max_duration_seconds,
            stop_when_idle=args.stop_when_idle,
            **common_kwargs,
        )
    else:
        result = _sync_response(ok=False, code="invalid_argument")

    if as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(result.get("message") or ("完成。" if result.get("ok") else "失败。"))
    return 0 if result.get("ok") else 1


__all__ = [
    "DEFAULT_POLL_INTERVAL_SECONDS",
    "DEFAULT_POLL_MAX_RUNS",
    "MAX_POLL_DURATION_SECONDS",
    "MAX_POLL_RUNS",
    "SYNC_SCHEMA_VERSION",
    "main",
    "sync_loop",
    "sync_once",
]


if __name__ == "__main__":
    raise SystemExit(main())

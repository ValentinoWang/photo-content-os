#!/usr/bin/env python3
"""Transfer orchestration for sending phone photo packs, reading decisions, reporting results, and withdrawing (P05).

Persists account binding and send/result/withdraw receipts under
``<media_root>/.desk-state/phone-transfers/`` (0700 dirs, 0600 files) using
volume-identity-checked atomic JSON writes, supports idempotent same-batch +
same-digest retry after timeout/restart, and clears the trip batch slot on
withdraw so subsequent sends allocate a fresh batchId.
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

import hashlib
import json
import logging
import os
import re
import threading
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from intake import phone_pack, phone_port, photos_album_pull, photos_triage
from media import path_inside
from runtime_paths import local_media_root
from studio.script_sheet.desk_port import (
    DeskAway,
    DeskNotFound,
    DeskPortError,
    DeskRefused,
    DeskUnreadable,
)


logger = logging.getLogger("intake.phone_transfer")

TRANSFER_SCHEMA_VERSION = 1
_HEX32_RE = re.compile(r"\A[0-9a-f]{32}\Z")
_HEX64_RE = re.compile(r"\A[0-9a-f]{64}\Z")

_inflight_lock = threading.Lock()
_inflight_ops: dict[tuple[str, str], str] = {}


class PhoneTransferError(DeskPortError):
    """Transfer-layer error inheriting from DeskPortError for uniform caller handling."""

    def __init__(
        self,
        say: str,
        *,
        code: str = "transfer_error",
        retry: str | None = None,
        exit_code: int | None = None,
        data: JsonRecord | None = None,
    ) -> None:
        clean = phone_port.sanitize_error_say(say, fallback="照片传输操作未完成。")
        super().__init__(clean, code=code, retry=retry, exit_code=exit_code, data=data)
        self.message = self.say


def _transfer_state_root(media_root: Path) -> Path:
    return media_root / ".desk-state" / "phone-transfers"


def _op_key(transfer_root: Path, batch_id: str) -> tuple[str, str]:
    return (str(transfer_root.expanduser().resolve()), batch_id)


def _try_begin_op(transfer_root: Path, batch_id: str, op: str) -> str | None:
    key = _op_key(transfer_root, batch_id)
    with _inflight_lock:
        active = _inflight_ops.get(key)
        if active is not None:
            return active
        _inflight_ops[key] = op
        return None


def _end_op(transfer_root: Path, batch_id: str) -> None:
    key = _op_key(transfer_root, batch_id)
    with _inflight_lock:
        _inflight_ops.pop(key, None)


def _resolve_port(
    port: phone_port.PhonePort | None,
    command: Sequence[str] | str | Path | None,
    timeout: float | None,
) -> phone_port.PhonePort:
    if port is not None:
        return port
    return phone_port.PhonePort(command, timeout=timeout)


def _is_uncertain_error(exc: DeskPortError) -> bool:
    if isinstance(exc, DeskUnreadable):
        return True
    if isinstance(exc, DeskAway) and exc.code == "timeout":
        return True
    return False


def _read_private_json_strict(path: Path, *, root_dir: Path) -> JsonRecord | None:
    """Read a persisted JSON state object, strictly distinguishing missing vs unreadable (BE-11)."""
    if path.is_symlink():
        raise PhoneTransferError("本机传输状态文件为符号链接，已拒绝读取。", code="transfer_state_unreadable")
    if not path.exists():
        return None
    if not path.is_file() or not path_inside(path, root_dir):
        raise PhoneTransferError("本机传输状态文件路径异常，已停止。", code="transfer_state_unreadable")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PhoneTransferError("本机传输状态文件损坏或不可读，已停止。", code="transfer_state_unreadable") from exc
    if not isinstance(raw, dict):
        raise PhoneTransferError("本机传输状态文件结构损坏，已停止。", code="transfer_state_unreadable")
    if raw.get("schemaVersion") != TRANSFER_SCHEMA_VERSION:
        raise PhoneTransferError("本机传输状态文件版本不兼容，已停止。", code="transfer_state_unreadable")
    return raw


def _read_account_binding(transfer_root: Path) -> JsonRecord | None:
    path = transfer_root / "account.json"
    data = _read_private_json_strict(path, root_dir=transfer_root)
    if data is None:
        return None
    account_key = data.get("accountKey")
    tenant_id = data.get("tenantId")
    user_id = data.get("userId")
    if (
        not isinstance(account_key, str)
        or not isinstance(tenant_id, str)
        or not isinstance(user_id, str)
        or not tenant_id.strip()
        or not user_id.strip()
        or account_key != f"{tenant_id}:{user_id}"
    ):
        raise PhoneTransferError("本机账号绑定记录损坏，已停止。", code="transfer_state_unreadable")
    return data


def _read_batch_record(transfer_root: Path, batch_id: str) -> JsonRecord | None:
    batches_dir = transfer_root / "batches"
    path = batches_dir / f"{batch_id}.json"
    data = _read_private_json_strict(path, root_dir=batches_dir)
    if data is None:
        return None
    if data.get("batchId") != batch_id:
        raise PhoneTransferError("本机批次传输记录编号不一致，已停止。", code="transfer_state_unreadable")
    if data.get("state") not in {"sending", "sent", "withdrawn"}:
        raise PhoneTransferError("本机批次传输记录状态不合法，已停止。", code="transfer_state_unreadable")
    acct = data.get("accountKey")
    if not isinstance(acct, str) or ":" not in acct:
        raise PhoneTransferError("本机批次传输记录缺少有效账号绑定，已停止。", code="transfer_state_unreadable")
    if data.get("resultReceipts") is not None and not isinstance(data.get("resultReceipts"), dict):
        raise PhoneTransferError("本机批次结果回执记录损坏，已停止。", code="transfer_state_unreadable")
    return data


def _read_trip_index(transfer_root: Path, triage_batch_id: str, trip_id: str) -> JsonRecord | None:
    trips_dir = transfer_root / "trips"
    slot = phone_pack._trip_slot_key(triage_batch_id, trip_id)
    path = trips_dir / f"{slot}.json"
    data = _read_private_json_strict(path, root_dir=trips_dir)
    if data is None:
        return None
    if data.get("triageBatchId") != triage_batch_id or data.get("tripId") != trip_id:
        raise PhoneTransferError("本机趟次传输索引损坏，已停止。", code="transfer_state_unreadable")
    return data


def _ensure_transfer_dirs(transfer_root: Path, media_root: Path, vol_identity: tuple[Path, int]) -> None:
    try:
        photos_album_pull.verify_volume_identity(media_root, vol_identity)
        photos_triage._ensure_private_dir(transfer_root)
        photos_triage._ensure_private_dir(transfer_root / "batches")
        photos_triage._ensure_private_dir(transfer_root / "trips")
    except OSError as exc:
        if photos_album_pull.is_disk_disconnected_error(exc, media_root):
            raise PhoneTransferError("素材盘已断开连接，已停止。", code="disk_disconnected") from exc
        raise


def _write_state_json(path: Path, payload: Mapping[str, JsonValue], *, media_root: Path, vol_identity: tuple[Path, int]) -> None:
    try:
        photos_album_pull.write_json_checked(
            path,
            dict(payload),
            media_root=media_root,
            volume_identity=vol_identity,
        )
        os.chmod(path, 0o600)
    except photos_album_pull.DiskDisconnectedError as exc:
        raise PhoneTransferError("保存传输回执时素材盘已断开连接。", code="disk_disconnected") from exc
    except photos_album_pull.NoSpaceError as exc:
        raise PhoneTransferError("保存传输回执时磁盘空间不足。", code="no_space") from exc


def _assert_account_matches(
    live_account: Mapping[str, JsonValue],
    bound_account: Mapping[str, JsonValue] | None,
    record: Mapping[str, JsonValue] | None = None,
) -> None:
    live_key = str(live_account["accountKey"])
    if bound_account is not None and bound_account.get("accountKey") != live_key:
        raise PhoneTransferError(
            "当前配对账号与本机已绑定账号不一致，已拒绝操作。",
            code="account_mismatch",
        )
    if record is not None and record.get("accountKey") != live_key:
        raise PhoneTransferError(
            "当前配对账号与该批次发送账号不一致，已拒绝操作。",
            code="account_mismatch",
        )


def _write_account_binding_if_missing(
    transfer_root: Path,
    live_account: Mapping[str, JsonValue],
    *,
    now_str: str,
    media_root: Path,
    vol_identity: tuple[Path, int],
) -> None:
    existing = _read_account_binding(transfer_root)
    if existing is not None:
        _assert_account_matches(live_account, existing)
        return
    payload = {
        "schemaVersion": TRANSFER_SCHEMA_VERSION,
        "accountKey": live_account["accountKey"],
        "tenantId": live_account["tenantId"],
        "userId": live_account["userId"],
        "grantId": live_account["grantId"],
        "deviceName": live_account["deviceName"],
        "boundAt": now_str,
        "updatedAt": now_str,
    }
    _write_state_json(transfer_root / "account.json", payload, media_root=media_root, vol_identity=vol_identity)


def _update_trip_index(
    transfer_root: Path,
    *,
    triage_batch_id: str,
    trip_id: str,
    batch_id: str,
    withdrawn: bool,
    now_str: str,
    media_root: Path,
    vol_identity: tuple[Path, int],
) -> None:
    slot = phone_pack._trip_slot_key(triage_batch_id, trip_id)
    path = transfer_root / "trips" / f"{slot}.json"
    existing = _read_trip_index(transfer_root, triage_batch_id, trip_id)
    withdrawn_ids: list[str] = []
    if existing is not None and isinstance(existing.get("withdrawnBatchIds"), list):
        withdrawn_ids = [x for x in existing["withdrawnBatchIds"] if isinstance(x, str) and _HEX32_RE.fullmatch(x)]
    if withdrawn and batch_id not in withdrawn_ids:
        withdrawn_ids.append(batch_id)
    payload = {
        "schemaVersion": TRANSFER_SCHEMA_VERSION,
        "triageBatchId": triage_batch_id,
        "tripId": trip_id,
        "lastBatchId": batch_id,
        "withdrawnBatchIds": withdrawn_ids,
        "updatedAt": now_str,
    }
    _write_state_json(path, payload, media_root=media_root, vol_identity=vol_identity)


def _clear_pack_trip_slot(
    media_root: Path,
    vol_identity: tuple[Path, int],
    *,
    triage_batch_id: str | None,
    trip_id: str | None,
    expected_batch_id: str,
) -> bool:
    """Drop phone-packs/trips/<slot>.json for a withdrawn batchId while retaining by-batch/<id>.json."""
    if not triage_batch_id or not trip_id:
        return False
    pack_root = phone_pack._pack_state_root(media_root)
    trips_dir = pack_root / "trips"
    slot_path = trips_dir / f"{phone_pack._trip_slot_key(triage_batch_id, trip_id)}.json"
    if not pack_root.exists() or not slot_path.exists():
        return False
    if slot_path.is_symlink() or not path_inside(slot_path, trips_dir):
        raise PhoneTransferError("打包趟次索引路径异常，已停止清理。", code="transfer_state_unreadable")

    pack_lock_path = pack_root / ".pack.lock"
    with photos_album_pull.acquire_file_lock(pack_lock_path) as acquired:
        if not acquired:
            raise PhoneTransferError("打包目录正被占用，请稍后重试撤回。", code="busy")
        try:
            photos_album_pull.verify_volume_identity(media_root, vol_identity)
        except OSError as exc:
            if photos_album_pull.is_disk_disconnected_error(exc, media_root):
                raise PhoneTransferError("清理批次编号时素材盘已断开连接。", code="disk_disconnected") from exc
            raise
        if not slot_path.exists():
            return False
        try:
            slot_data = json.loads(slot_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise PhoneTransferError("打包趟次索引文件损坏，已停止清理。", code="transfer_state_unreadable") from exc
        if isinstance(slot_data, dict) and slot_data.get("batchId") == expected_batch_id:
            slot_path.unlink()
            return True
        return False


def _resolve_pack_input(
    pack_or_triage_batch_id: Mapping[str, JsonValue] | str,
    *,
    trip_id: str | None,
    title: str | None,
    media_root: Path,
    now_fn: Callable[[], datetime],
    people_db: Path | None,
) -> tuple[Mapping[str, JsonValue], str | None, str | None, str | None]:
    if isinstance(pack_or_triage_batch_id, str):
        built = phone_pack.build_pack(
            pack_or_triage_batch_id,
            **({"people_db": people_db} if people_db else {}),
            trip_id=trip_id,
            title=title,
            media_root=media_root,
            now_fn=now_fn,
        )
        if not built.get("ok"):
            raise PhoneTransferError(
                built.get("message") or "打包失败，无法发送。",
                code=str(built.get("code") or "pack_failed"),
            )
        return (
            built["pack"],
            built.get("triageBatchId"),
            built.get("tripId"),
            built.get("digest"),
        )
    if isinstance(pack_or_triage_batch_id, Mapping):
        if "pack" in pack_or_triage_batch_id and isinstance(pack_or_triage_batch_id["pack"], Mapping):
            if pack_or_triage_batch_id.get("ok") is False:
                raise PhoneTransferError(
                    pack_or_triage_batch_id.get("message") or "打包结果未成功，无法发送。",
                    code=str(pack_or_triage_batch_id.get("code") or "pack_failed"),
                )
            return (
                pack_or_triage_batch_id["pack"],
                pack_or_triage_batch_id.get("triageBatchId"),
                pack_or_triage_batch_id.get("tripId"),
                pack_or_triage_batch_id.get("digest"),
            )
        return (pack_or_triage_batch_id, None, trip_id, None)
    raise DeskRefused("发送参数必须是分档批次编号或图包对象。", code="invalid_arguments")


def _lookup_pack_trip_meta(media_root: Path, batch_id: str) -> tuple[str | None, str | None]:
    pack_root = phone_pack._pack_state_root(media_root)
    by_batch_dir = pack_root / "by-batch"
    mapping_path = by_batch_dir / f"{batch_id}.json"
    if mapping_path.is_symlink() or not mapping_path.is_file() or not path_inside(mapping_path, by_batch_dir):
        return None, None
    try:
        data = json.loads(mapping_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None, None
    if not isinstance(data, dict) or data.get("batchId") != batch_id:
        return None, None
    triage_id = data.get("triageBatchId")
    trip_id = data.get("tripId")
    return (
        triage_id if isinstance(triage_id, str) and triage_id else None,
        trip_id if isinstance(trip_id, str) and trip_id else None,
    )


def _read_pack_mapping_strict(media_root: Path, batch_id: str) -> tuple[JsonRecord | None, str | None]:
    """Read phone-packs/by-batch/<batchId>.json strictly (BE-11)."""
    if not _HEX32_RE.fullmatch(batch_id):
        return None, "pack_mapping_unreadable"
    by_batch_dir = phone_pack._pack_state_root(media_root) / "by-batch"
    mapping_path = by_batch_dir / f"{batch_id}.json"
    if mapping_path.is_symlink():
        return None, "pack_mapping_unreadable"
    if not mapping_path.exists():
        return None, None
    if not mapping_path.is_file() or not path_inside(mapping_path, by_batch_dir):
        return None, "pack_mapping_unreadable"
    try:
        data = json.loads(mapping_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None, "pack_mapping_unreadable"
    if not isinstance(data, dict) or data.get("schemaVersion") != phone_pack.PACK_MAPPING_SCHEMA_VERSION:
        return None, "pack_mapping_unreadable"
    if data.get("batchId") != batch_id:
        return None, "pack_mapping_unreadable"
    return data, None


def _iter_transfer_batch_records_strict(media_root: Path) -> tuple[list[JsonRecord] | None, str | None]:
    """Read all transfer batch records strictly read-only, separating absent vs unreadable (BE-11)."""
    transfer_root = _transfer_state_root(media_root)
    if transfer_root.is_symlink():
        return None, "transfer_state_unreadable"
    if not transfer_root.exists():
        return [], None
    batches_dir = transfer_root / "batches"
    if batches_dir.is_symlink():
        return None, "transfer_state_unreadable"
    if not batches_dir.exists():
        return [], None
    if not batches_dir.is_dir() or not path_inside(batches_dir, transfer_root):
        return None, "transfer_state_unreadable"
    records: list[dict[str, Any]] = []
    try:
        entries = sorted(batches_dir.iterdir(), key=lambda p: p.name)
    except OSError:
        return None, "transfer_state_unreadable"
    for entry in entries:
        if entry.is_symlink():
            return None, "transfer_state_unreadable"
        if not entry.name.endswith(".json") or not entry.is_file():
            continue
        batch_id = entry.stem
        if not _HEX32_RE.fullmatch(batch_id):
            return None, "transfer_state_unreadable"
        try:
            rec = _read_batch_record(transfer_root, batch_id)
        except PhoneTransferError as exc:
            return None, exc.code
        if rec is None:
            return None, "transfer_state_unreadable"
        records.append(rec)
    return records, None


def _has_sent_or_pending_triage_batch(media_root: Path, triage_batch_id: str) -> tuple[bool, str | None]:
    """Return True if any transfer record for triage_batch_id was sent or has a pending send (BE-11)."""
    records, err = _iter_transfer_batch_records_strict(media_root)
    if err is not None or records is None:
        return False, err or "transfer_state_unreadable"
    for rec in records:
        rec_triage = rec.get("triageBatchId")
        if not isinstance(rec_triage, str) or not rec_triage:
            mapping, map_err = _read_pack_mapping_strict(media_root, rec["batchId"])
            if map_err is not None:
                return False, map_err
            rec_triage = mapping.get("triageBatchId") if isinstance(mapping, dict) else None
        if rec_triage != triage_batch_id:
            continue
        pending = rec.get("pending")
        has_pending_send = isinstance(pending, dict) and pending.get("op") == "send"
        if rec.get("state") in {"sending", "sent"} or rec.get("sentReceipt") is not None or has_pending_send:
            return True, None
    return False, None


def _mapping_source_kind(mapping: Mapping[str, JsonValue]) -> tuple[str | None, str | None]:
    """Resolve sourceKind from a persisted pack mapping (BE-11; legacy mappings default by localIdentifier)."""
    raw_kind = mapping.get("sourceKind")
    if raw_kind is not None:
        if raw_kind not in photos_triage.VALID_SOURCE_KINDS:
            return None, "pack_mapping_unreadable"
        return str(raw_kind), None
    items_by_id = mapping.get("itemsByItemId")
    if isinstance(items_by_id, Mapping):
        for entry in items_by_id.values():
            if isinstance(entry, Mapping) and photos_triage.is_folder_local_id(entry.get("localIdentifier")):
                return photos_triage.SOURCE_KIND_FOLDER, None
    return photos_triage.SOURCE_KIND_ICLOUD, None


def _collect_sent_local_ids(
    media_root: Path,
    *,
    source_kind: str | None = None,
) -> tuple[set[str] | None, str | None]:
    """Collect localIdentifiers belonging to active sent (non-withdrawn) batches strictly read-only (BE-11)."""
    records, err = _iter_transfer_batch_records_strict(media_root)
    if err is not None or records is None:
        return None, err or "transfer_state_unreadable"
    sent_ids: set[str] = set()
    for rec in records:
        if rec.get("state") != "sent" or not isinstance(rec.get("sentReceipt"), dict):
            continue
        mapping, map_err = _read_pack_mapping_strict(media_root, rec["batchId"])
        if map_err is not None:
            return None, map_err
        if mapping is None:
            return None, "pack_mapping_unreadable"
        items_by_id = mapping.get("itemsByItemId")
        if not isinstance(items_by_id, dict):
            return None, "pack_mapping_unreadable"
        mapping_kind, kind_err = _mapping_source_kind(mapping)
        if kind_err is not None or mapping_kind is None:
            return None, kind_err or "pack_mapping_unreadable"
        batch_lids: list[str] = []
        for entry in items_by_id.values():
            if not isinstance(entry, dict):
                return None, "pack_mapping_unreadable"
            lid = entry.get("localIdentifier")
            if not isinstance(lid, str) or not lid:
                return None, "pack_mapping_unreadable"
            batch_lids.append(lid)
        if source_kind is None or mapping_kind == source_kind:
            sent_ids.update(batch_lids)
    return sent_ids, None


def send_pack(
    pack_or_triage_batch_id: Mapping[str, JsonValue] | str,
    *,
    trip_id: str | None = None,
    title: str | None = None,
    people_db: Path | None = None,
    port: phone_port.PhonePort | None = None,
    command: Sequence[str] | str | Path | None = None,
    media_root: str | Path | None = None,
    timeout: float | None = None,
    now_fn: Callable[[], datetime] = photos_triage._now_local,
) -> JsonRecord:
    """Send one trip's sanitized two-tier JPEG pack to the bound paired account."""
    root = local_media_root(media_root)
    vol_identity, vol_err = photos_album_pull.capture_volume_identity(root)
    if vol_err or vol_identity is None:
        raise PhoneTransferError("素材盘未挂载或已断开连接，已停止发送。", code="disk_disconnected")

    raw_pack, triage_batch_id, selected_trip, expected_digest = _resolve_pack_input(
        pack_or_triage_batch_id,
        people_db=people_db,
        trip_id=trip_id,
        title=title,
        media_root=root,
        now_fn=now_fn,
    )
    normalized_pack, batch_digest = phone_port.validate_photo_batch_payload(raw_pack)
    if expected_digest is not None and expected_digest != batch_digest:
        raise DeskRefused("图包摘要与打包结果不一致，已拒绝发送。", code="desk_photo_digest_mismatch")

    batch_id = normalized_pack["batchId"]
    if any("people" in item for item in normalized_pack["items"]):
        mapping, error = _read_pack_mapping_strict(root, batch_id)
        if error or not mapping or not mapping.get("people") or mapping.get("digest") != batch_digest:
            raise PhoneTransferError("本机人物映射与图包不一致，已停止发送。", code="pack_mapping_unreadable")
    if triage_batch_id is None or selected_trip is None:
        looked_triage, looked_trip = _lookup_pack_trip_meta(root, batch_id)
        triage_batch_id = triage_batch_id or looked_triage
        selected_trip = selected_trip or looked_trip

    transfer_root = _transfer_state_root(root)
    active = _try_begin_op(transfer_root, batch_id, "send")
    if active is not None:
        raise PhoneTransferError("该批次正在传输或撤回，请等待当前操作完成。", code="busy")

    try:
        active_port = _resolve_port(port, command, timeout)
        live_account = active_port.whoami(timeout=timeout)
        now_str = now_fn().isoformat()

        if transfer_root.exists():
            _assert_account_matches(live_account, _read_account_binding(transfer_root))
        _ensure_transfer_dirs(transfer_root, root, vol_identity)
        lock_path = transfer_root / ".transfer.lock"

        with photos_album_pull.acquire_file_lock(lock_path) as acquired:
            if not acquired:
                raise PhoneTransferError("传输状态正在被另一个操作占用，请稍后再试。", code="busy")
            bound_account = _read_account_binding(transfer_root)
            existing = _read_batch_record(transfer_root, batch_id)
            _assert_account_matches(live_account, bound_account, existing)

            if existing is not None and existing.get("state") == "withdrawn":
                raise PhoneTransferError(
                    "该批次已撤回，30 天内不可复用原批次编号，请重新打包生成新编号。",
                    code="batch_already_withdrawn",
                )

            resumed_from_pending = False
            rebuilt_digest: str | None = None
            prev_sent_receipt: dict[str, Any] | None = None
            prev_result_receipts: dict[str, Any] = {}
            if existing is not None:
                pending = existing.get("pending")
                if isinstance(pending, dict):
                    if pending.get("op") == "withdraw":
                        raise PhoneTransferError(
                            "该批次有未确认的撤回操作，请先重试撤回确认远端状态。",
                            code="withdraw_pending",
                        )
                    if pending.get("op") == "send":
                        if pending.get("digest") != batch_digest:
                            prior_pack = phone_port._strip_naming_fields(normalized_pack)
                            legacy_pack, legacy_digest = phone_port.validate_photo_batch_payload(prior_pack)
                            if pending.get("digest") != legacy_digest:
                                legacy_pack, legacy_digest = phone_port.validate_photo_batch_payload(
                                    phone_port._legacy_photo_batch(prior_pack)
                                )
                            if pending.get("digest") != legacy_digest:
                                raise PhoneTransferError(
                                    "上一次发送结果未知，必须使用同一批次与同一摘要重试对账。",
                                    code="pending_digest_mismatch",
                                )
                            rebuilt_digest = batch_digest
                            normalized_pack, batch_digest = legacy_pack, legacy_digest
                        resumed_from_pending = True
                if isinstance(existing.get("sentReceipt"), dict):
                    prev_sent_receipt = dict(existing["sentReceipt"])
                if isinstance(existing.get("resultReceipts"), dict):
                    prev_result_receipts = dict(existing["resultReceipts"])
                triage_batch_id = triage_batch_id or existing.get("triageBatchId")
                selected_trip = selected_trip or existing.get("tripId")

            _write_account_binding_if_missing(
                transfer_root, live_account, now_str=now_str, media_root=root, vol_identity=vol_identity
            )

            pre_record = {
                "schemaVersion": TRANSFER_SCHEMA_VERSION,
                "batchId": batch_id,
                "triageBatchId": triage_batch_id,
                "tripId": selected_trip,
                "accountKey": live_account["accountKey"],
                "digest": batch_digest,
                "state": "sent" if prev_sent_receipt is not None else "sending",
                "pending": {
                    "op": "send",
                    "batchId": batch_id,
                    "digest": batch_digest,
                    "accountKey": live_account["accountKey"],
                    "startedAt": now_str,
                },
                "sentReceipt": prev_sent_receipt,
                "withdrawnReceipt": None,
                "resultReceipts": prev_result_receipts,
                "updatedAt": now_str,
            }
            batch_path = transfer_root / "batches" / f"{batch_id}.json"
            _write_state_json(batch_path, pre_record, media_root=root, vol_identity=vol_identity)

        try:
            remote_receipt = active_port.send_photo_batch(
                normalized_pack,
                expected_digest=batch_digest,
                timeout=timeout,
            )
        except DeskPortError as exc:
            logger.warning("phone_transfer.send_pack failed batchId=%s code=%s", batch_id, exc.code)
            if _is_uncertain_error(exc):
                raise PhoneTransferError(
                    "发送超时或远端结果未知，已保留待补发状态，请用同一批次与摘要重试。",
                    code="send_unsure",
                    retry="later",
                ) from exc
            # A failed preflight, auth, or capacity check cannot resolve a prior uncertain send.
            _preserve_prior_pending = resumed_from_pending and isinstance(exc, (DeskAway, DeskPortError)) and exc.code in {
                phone_port.DESKTOP_OUTDATED_CODE,
                phone_port.SERVER_FOUR_TIER_UNSUPPORTED_CODE,
                phone_port.VERSION_UNREADABLE_CODE,
                "unauthenticated",
                "unauthorized",
                "expired",
                "auth_expired",
                "token_expired",
                "scope_denied",
                "forbidden",
                "desk_photo_storage_full",
                "rate_limited",
                "retry_later",
                "upstream_unavailable",
                "service_unavailable",
            }
            if not _preserve_prior_pending:
                with photos_album_pull.acquire_file_lock(lock_path) as acquired:
                    if acquired:
                        fresh = _read_batch_record(transfer_root, batch_id)
                        if fresh is not None:
                            if fresh.get("sentReceipt") is not None:
                                fresh["state"] = "sent"
                                fresh["pending"] = None
                                fresh["updatedAt"] = now_fn().isoformat()
                                _write_state_json(batch_path, fresh, media_root=root, vol_identity=vol_identity)
                            else:
                                try:
                                    batch_path.unlink(missing_ok=True)
                                except OSError:
                                    pass
            raise

        done_at = now_fn().isoformat()
        sent_receipt = {
            "batchId": remote_receipt["batchId"],
            "digest": batch_digest,
            "revision": remote_receipt["revision"],
            "state": remote_receipt["state"],
            "itemCount": normalized_pack["itemCount"],
            "accountKey": live_account["accountKey"],
            "sentAt": done_at,
        }
        idempotent = (
            prev_sent_receipt is not None
            and prev_sent_receipt.get("digest") == batch_digest
            and prev_sent_receipt.get("revision") == remote_receipt["revision"]
        )

        with photos_album_pull.acquire_file_lock(lock_path) as acquired:
            if not acquired:
                raise PhoneTransferError("已发送到策划台，但写回本地回执时被占用。", code="busy")
            fresh = _read_batch_record(transfer_root, batch_id) or pre_record
            fresh["state"] = "sent"
            fresh["digest"] = batch_digest
            fresh["pending"] = None
            fresh["sentReceipt"] = (
                {**sent_receipt, "rebuiltDigest": rebuilt_digest}
                if rebuilt_digest is not None else sent_receipt
            )
            fresh["updatedAt"] = done_at
            if triage_batch_id:
                fresh["triageBatchId"] = triage_batch_id
            if selected_trip:
                fresh["tripId"] = selected_trip
            _write_state_json(batch_path, fresh, media_root=root, vol_identity=vol_identity)
            if triage_batch_id and selected_trip:
                _update_trip_index(
                    transfer_root,
                    triage_batch_id=triage_batch_id,
                    trip_id=selected_trip,
                    batch_id=batch_id,
                    withdrawn=False,
                    now_str=done_at,
                    media_root=root,
                    vol_identity=vol_identity,
                )

        logger.info(
            "phone_transfer.send_pack ok batchId=%s rev=%s items=%s resumed=%s",
            batch_id,
            remote_receipt["revision"],
            normalized_pack["itemCount"],
            resumed_from_pending,
        )
        return {
            "ok": True,
            "batchId": batch_id,
            "digest": batch_digest,
            "revision": remote_receipt["revision"],
            "state": remote_receipt["state"],
            "itemCount": normalized_pack["itemCount"],
            "triageBatchId": triage_batch_id,
            "tripId": selected_trip,
            "accountKey": live_account["accountKey"],
            "resumedFromPending": resumed_from_pending,
            "idempotent": idempotent,
            "receipt": sent_receipt,
        }
    finally:
        _end_op(transfer_root, batch_id)


def list_decisions(
    *,
    port: phone_port.PhonePort | None = None,
    command: Sequence[str] | str | Path | None = None,
    media_root: str | Path | None = None,
    timeout: float | None = None,
) -> JsonRecord:
    """Read confirmed, unfinished photo decisions strictly read-only (zero disk writes)."""
    root = local_media_root(media_root)
    transfer_root = _transfer_state_root(root)

    # Strict read-only BE-11 check BEFORE remote call; never creates dirs or lock files.
    bound_account = _read_account_binding(transfer_root) if transfer_root.exists() else None
    active_port = _resolve_port(port, command, timeout)
    live_account = active_port.whoami(timeout=timeout)
    _assert_account_matches(live_account, bound_account)

    batches = active_port.list_photo_decisions(timeout=timeout)

    transfers: dict[str, dict[str, Any]] = {}
    if (transfer_root / "batches").is_dir():
        for entry in batches:
            bid = entry["batchId"]
            rec = _read_batch_record(transfer_root, bid)
            if rec is None:
                continue
            _assert_account_matches(live_account, bound_account, rec)
            sent_rc = rec.get("sentReceipt") if isinstance(rec.get("sentReceipt"), dict) else {}
            transfers[bid] = {
                "batchId": bid,
                "triageBatchId": rec.get("triageBatchId"),
                "tripId": rec.get("tripId"),
                "digest": rec.get("digest"),
                "sentRevision": sent_rc.get("revision"),
                "accountKey": rec.get("accountKey"),
                "state": rec.get("state"),
            }

    return {
        "ok": True,
        "account": live_account,
        "batches": batches,
        "transfers": transfers,
    }


def list_rules(
    *,
    port: phone_port.PhonePort | None = None,
    command: Sequence[str] | str | Path | None = None,
    media_root: str | Path | None = None,
    timeout: float | None = None,
) -> JsonRecord:
    """Read user photo-triage rules strictly read-only (zero disk writes)."""
    root = local_media_root(media_root)
    transfer_root = _transfer_state_root(root)

    # Strict read-only BE-11 check BEFORE remote call; never creates dirs or lock files.
    bound_account = _read_account_binding(transfer_root) if (transfer_root / "account.json").exists() or (transfer_root / "account.json").is_symlink() else None
    active_port = _resolve_port(port, command, timeout)
    live_account = active_port.whoami(timeout=timeout)
    _assert_account_matches(live_account, bound_account)

    rules = active_port.list_photo_rules(timeout=timeout)
    return {
        "ok": True,
        "account": live_account,
        "rules": rules,
    }


def report_result(
    result_payload: Mapping[str, JsonValue],
    *,
    port: phone_port.PhonePort | None = None,
    command: Sequence[str] | str | Path | None = None,
    media_root: str | Path | None = None,
    timeout: float | None = None,
    now_fn: Callable[[], datetime] = photos_triage._now_local,
) -> JsonRecord:
    """Validate and report execution progress/result to Planning Desk, persisting the receipt."""
    normalized = phone_port.validate_photo_result_payload(result_payload)
    batch_id = normalized["batchId"]
    decision_id = normalized["decisionId"]
    payload_digest = hashlib.sha256(phone_pack._canonical_json_bytes(normalized)).hexdigest()

    root = local_media_root(media_root)
    vol_identity, vol_err = photos_album_pull.capture_volume_identity(root)
    if vol_err or vol_identity is None:
        raise PhoneTransferError("素材盘未挂载或已断开连接，已停止上报。", code="disk_disconnected")

    transfer_root = _transfer_state_root(root)
    active_port = _resolve_port(port, command, timeout)
    live_account = active_port.whoami(timeout=timeout)

    existing: dict[str, Any] | None = None
    bound_account: dict[str, Any] | None = None
    if transfer_root.exists():
        bound_account = _read_account_binding(transfer_root)
        existing = _read_batch_record(transfer_root, batch_id)
    _assert_account_matches(live_account, bound_account, existing)

    if existing is not None and existing.get("state") == "withdrawn":
        raise DeskNotFound("该批次已撤回，不能再上报结果。", code="not_found")

    # Supplemental ruling: once a decision has been reported 'done', late non-done progress must not overwrite it.
    if existing is not None and isinstance(existing.get("resultReceipts"), dict):
        prev_res = existing["resultReceipts"].get(decision_id)
        if isinstance(prev_res, dict) and prev_res.get("status") == "done" and normalized["status"] != "done":
            return {
                "ok": True,
                "batchId": batch_id,
                "decisionId": decision_id,
                "status": "done",
                "accountKey": live_account["accountKey"],
                "receipt": dict(prev_res),
                "ignoredLateProgress": True,
            }

    try:
        active_port.report_photo_result(normalized, timeout=timeout)
    except DeskPortError as exc:
        logger.warning(
            "phone_transfer.report_result failed batchId=%s decisionId=%s code=%s",
            batch_id,
            decision_id,
            exc.code,
        )
        if _is_uncertain_error(exc):
            raise PhoneTransferError(
                "上报执行结果超时或远端状态未知，请重试上报。",
                code="result_unsure",
                retry="later",
            ) from exc
        raise

    now_str = now_fn().isoformat()
    result_receipt = {
        "batchId": batch_id,
        "decisionId": decision_id,
        "status": normalized["status"],
        "payloadDigest": payload_digest,
        "accountKey": live_account["accountKey"],
        "reportedAt": now_str,
        "ok": True,
    }

    _ensure_transfer_dirs(transfer_root, root, vol_identity)
    lock_path = transfer_root / ".transfer.lock"
    with photos_album_pull.acquire_file_lock(lock_path) as acquired:
        if not acquired:
            raise PhoneTransferError("已上报执行结果，但保存本地回执时被占用。", code="busy")
        _write_account_binding_if_missing(
            transfer_root, live_account, now_str=now_str, media_root=root, vol_identity=vol_identity
        )
        batch_path = transfer_root / "batches" / f"{batch_id}.json"
        fresh = _read_batch_record(transfer_root, batch_id)
        if fresh is None:
            triage_id, trip_id = _lookup_pack_trip_meta(root, batch_id)
            fresh = {
                "schemaVersion": TRANSFER_SCHEMA_VERSION,
                "batchId": batch_id,
                "triageBatchId": triage_id,
                "tripId": trip_id,
                "accountKey": live_account["accountKey"],
                "digest": None,
                "state": "sent",
                "pending": None,
                "sentReceipt": None,
                "withdrawnReceipt": None,
                "resultReceipts": {},
                "updatedAt": now_str,
            }
        receipts = dict(fresh.get("resultReceipts") or {})
        prev_rec = receipts.get(decision_id)
        if isinstance(prev_rec, dict) and prev_rec.get("status") == "done" and normalized["status"] != "done":
            return {
                "ok": True,
                "batchId": batch_id,
                "decisionId": decision_id,
                "status": "done",
                "accountKey": live_account["accountKey"],
                "receipt": dict(prev_rec),
                "ignoredLateProgress": True,
            }
        receipts[decision_id] = result_receipt
        fresh["resultReceipts"] = receipts
        fresh["updatedAt"] = now_str
        _write_state_json(batch_path, fresh, media_root=root, vol_identity=vol_identity)

    logger.info(
        "phone_transfer.report_result ok batchId=%s decisionId=%s status=%s",
        batch_id,
        decision_id,
        normalized["status"],
    )
    return {
        "ok": True,
        "batchId": batch_id,
        "decisionId": decision_id,
        "status": normalized["status"],
        "accountKey": live_account["accountKey"],
        "receipt": result_receipt,
        "ignoredLateProgress": False,
    }


def _resolve_withdraw_batch_id(
    batch_id: str | None,
    *,
    triage_batch_id: str | None,
    trip_id: str | None,
    media_root: Path,
    transfer_root: Path,
) -> tuple[str, str | None, str | None]:
    if batch_id is not None:
        if not isinstance(batch_id, str) or not _HEX32_RE.fullmatch(batch_id):
            raise DeskRefused("批次编号必须是 32 位小写十六进制。", code="invalid_arguments")
        t_id, tr_id = _lookup_pack_trip_meta(media_root, batch_id)
        return batch_id, triage_batch_id or t_id, trip_id or tr_id

    if not triage_batch_id or not trip_id:
        raise DeskRefused("撤回必须提供 batch_id 或 (triage_batch_id, trip_id)。", code="invalid_arguments")

    # Prefer active pack slot if present, else fall back to transfer trip index (for idempotent repeat withdraw).
    pack_root = phone_pack._pack_state_root(media_root)
    existing_map, map_err = phone_pack._load_existing_mapping(
        pack_root, triage_batch_id=triage_batch_id, trip_id=trip_id
    )
    if map_err:
        raise PhoneTransferError("本机打包映射损坏，无法定位批次编号。", code="transfer_state_unreadable")
    if existing_map is not None:
        return str(existing_map["batchId"]), triage_batch_id, trip_id

    if transfer_root.exists():
        trip_idx = _read_trip_index(transfer_root, triage_batch_id, trip_id)
        if trip_idx is not None:
            last_bid = trip_idx.get("lastBatchId")
            if isinstance(last_bid, str) and _HEX32_RE.fullmatch(last_bid):
                return last_bid, triage_batch_id, trip_id

    raise DeskNotFound("找不到该趟对应的已发送批次。", code="not_found")


def withdraw(
    batch_id: str | None = None,
    *,
    triage_batch_id: str | None = None,
    trip_id: str | None = None,
    port: phone_port.PhonePort | None = None,
    command: Sequence[str] | str | Path | None = None,
    media_root: str | Path | None = None,
    timeout: float | None = None,
    now_fn: Callable[[], datetime] = photos_triage._now_local,
) -> JsonRecord:
    """Withdraw a batch from Planning Desk, persist receipt, and clear the local trip batch slot."""
    root = local_media_root(media_root)
    vol_identity, vol_err = photos_album_pull.capture_volume_identity(root)
    if vol_err or vol_identity is None:
        raise PhoneTransferError("素材盘未挂载或已断开连接，已停止撤回。", code="disk_disconnected")

    transfer_root = _transfer_state_root(root)
    resolved_batch_id, resolved_triage_id, resolved_trip_id = _resolve_withdraw_batch_id(
        batch_id,
        triage_batch_id=triage_batch_id,
        trip_id=trip_id,
        media_root=root,
        transfer_root=transfer_root,
    )

    active = _try_begin_op(transfer_root, resolved_batch_id, "withdraw")
    if active is not None:
        raise PhoneTransferError("该批次正在传输或撤回，请等待当前操作完成。", code="busy")

    try:
        active_port = _resolve_port(port, command, timeout)
        live_account = active_port.whoami(timeout=timeout)
        now_str = now_fn().isoformat()

        if transfer_root.exists():
            _assert_account_matches(live_account, _read_account_binding(transfer_root))
        _ensure_transfer_dirs(transfer_root, root, vol_identity)
        lock_path = transfer_root / ".transfer.lock"
        batch_path = transfer_root / "batches" / f"{resolved_batch_id}.json"

        was_withdrawn = False
        had_pending_withdraw = False
        prev_record_exists = False
        prev_pending: dict[str, Any] | None = None
        with photos_album_pull.acquire_file_lock(lock_path) as acquired:
            if not acquired:
                raise PhoneTransferError("传输状态正在被另一个操作占用，请稍后再试。", code="busy")
            bound_account = _read_account_binding(transfer_root)
            existing = _read_batch_record(transfer_root, resolved_batch_id)
            _assert_account_matches(live_account, bound_account, existing)

            if existing is not None:
                prev_record_exists = True
                resolved_triage_id = resolved_triage_id or existing.get("triageBatchId")
                resolved_trip_id = resolved_trip_id or existing.get("tripId")
                was_withdrawn = existing.get("state") == "withdrawn"
                pending = existing.get("pending")
                prev_pending = dict(pending) if isinstance(pending, dict) else None
                had_pending_withdraw = isinstance(pending, dict) and pending.get("op") == "withdraw"
                if not was_withdrawn:
                    updated = dict(existing)
                    updated["pending"] = {
                        "op": "withdraw",
                        "batchId": resolved_batch_id,
                        "accountKey": live_account["accountKey"],
                        "startedAt": now_str,
                    }
                    updated["updatedAt"] = now_str
                    _write_state_json(batch_path, updated, media_root=root, vol_identity=vol_identity)

        already_withdrawn = was_withdrawn
        try:
            active_port.withdraw_photo_batch(resolved_batch_id, timeout=timeout)
        except DeskNotFound:
            if was_withdrawn or had_pending_withdraw:
                already_withdrawn = True
            else:
                if prev_record_exists:
                    with photos_album_pull.acquire_file_lock(lock_path) as acquired:
                        if acquired:
                            fresh = _read_batch_record(transfer_root, resolved_batch_id)
                            if fresh is not None and isinstance(fresh.get("pending"), dict):
                                if fresh["pending"].get("op") == "withdraw":
                                    fresh["pending"] = prev_pending if (prev_pending and prev_pending.get("op") != "withdraw") else None
                                    fresh["updatedAt"] = now_fn().isoformat()
                                    _write_state_json(batch_path, fresh, media_root=root, vol_identity=vol_identity)
                raise
        except DeskPortError as exc:
            logger.warning("phone_transfer.withdraw failed batchId=%s code=%s", resolved_batch_id, exc.code)
            if _is_uncertain_error(exc):
                raise PhoneTransferError(
                    "撤回超时或远端结果未知，请重试撤回确认结果。",
                    code="withdraw_unsure",
                    retry="later",
                ) from exc
            if prev_record_exists and not was_withdrawn and not had_pending_withdraw:
                with photos_album_pull.acquire_file_lock(lock_path) as acquired:
                    if acquired:
                        fresh = _read_batch_record(transfer_root, resolved_batch_id)
                        if fresh is not None and isinstance(fresh.get("pending"), dict):
                            if fresh["pending"].get("op") == "withdraw":
                                fresh["pending"] = prev_pending if (prev_pending and prev_pending.get("op") != "withdraw") else None
                                fresh["updatedAt"] = now_fn().isoformat()
                                _write_state_json(batch_path, fresh, media_root=root, vol_identity=vol_identity)
            raise

        done_at = now_fn().isoformat()
        withdrawn_receipt = {
            "batchId": resolved_batch_id,
            "accountKey": live_account["accountKey"],
            "withdrawnAt": done_at,
            "ok": True,
        }
        with photos_album_pull.acquire_file_lock(lock_path) as acquired:
            if not acquired:
                raise PhoneTransferError("远端已撤回，但保存本地回执时被占用。", code="busy")
            _write_account_binding_if_missing(
                transfer_root, live_account, now_str=done_at, media_root=root, vol_identity=vol_identity
            )
            fresh = _read_batch_record(transfer_root, resolved_batch_id)
            if fresh is None:
                fresh = {
                    "schemaVersion": TRANSFER_SCHEMA_VERSION,
                    "batchId": resolved_batch_id,
                    "triageBatchId": resolved_triage_id,
                    "tripId": resolved_trip_id,
                    "accountKey": live_account["accountKey"],
                    "digest": None,
                    "state": "withdrawn",
                    "pending": None,
                    "sentReceipt": None,
                    "withdrawnReceipt": withdrawn_receipt,
                    "resultReceipts": {},
                    "updatedAt": done_at,
                }
            else:
                if fresh.get("state") == "withdrawn" and isinstance(fresh.get("withdrawnReceipt"), dict):
                    withdrawn_receipt = dict(fresh["withdrawnReceipt"])
                    already_withdrawn = True
                else:
                    fresh["withdrawnReceipt"] = withdrawn_receipt
                fresh["state"] = "withdrawn"
                fresh["pending"] = None
                fresh["updatedAt"] = done_at
                if resolved_triage_id:
                    fresh["triageBatchId"] = resolved_triage_id
                if resolved_trip_id:
                    fresh["tripId"] = resolved_trip_id
            _write_state_json(batch_path, fresh, media_root=root, vol_identity=vol_identity)
            if resolved_triage_id and resolved_trip_id:
                _update_trip_index(
                    transfer_root,
                    triage_batch_id=resolved_triage_id,
                    trip_id=resolved_trip_id,
                    batch_id=resolved_batch_id,
                    withdrawn=True,
                    now_str=done_at,
                    media_root=root,
                    vol_identity=vol_identity,
                )

        # Supplemental ruling: drop local trip slot so re-sending allocates a brand-new batchId.
        slot_cleared = _clear_pack_trip_slot(
            root,
            vol_identity,
            triage_batch_id=resolved_triage_id,
            trip_id=resolved_trip_id,
            expected_batch_id=resolved_batch_id,
        )

        logger.info(
            "phone_transfer.withdraw ok batchId=%s alreadyWithdrawn=%s slotCleared=%s",
            resolved_batch_id,
            already_withdrawn,
            slot_cleared,
        )
        return {
            "ok": True,
            "batchId": resolved_batch_id,
            "triageBatchId": resolved_triage_id,
            "tripId": resolved_trip_id,
            "state": "withdrawn",
            "alreadyWithdrawn": already_withdrawn,
            "slotCleared": slot_cleared,
            "accountKey": live_account["accountKey"],
            "receipt": withdrawn_receipt,
        }
    finally:
        _end_op(transfer_root, resolved_batch_id)


__all__ = [
    "PhoneTransferError",
    "list_decisions",
    "list_rules",
    "report_result",
    "send_pack",
    "withdraw",
]

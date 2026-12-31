#!/usr/bin/env python3
"""External disk target selection and resumable queue for selected phone originals (P02)."""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue


_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT_DIR not in _sys.path:
    _sys.path.insert(0, _SCRIPTS_ROOT_DIR)

import argparse
import errno
import json
import os
import plistlib
import re
import secrets
import stat
import subprocess
import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from atomic_write import write_json_atomic
from intake import photos_album_pull
from runtime_paths import local_media_root


TARGET_SCHEMA_VERSION = 1
QUEUE_SCHEMA_VERSION = 1
VOLUME_MARKER_SCHEMA_VERSION = 1

DEFAULT_FLOOR_BYTES = photos_album_pull.DEFAULT_FLOOR_BYTES  # 8 GiB
STATE_DIR_ENV = "PHONE_ORIGINALS_STATE_DIR"
SOURCE_LABEL = "phone_selected"

STATE_QUEUED = "queued"
STATE_DOWNLOADING = "downloading"
STATE_DONE = "done"
STATE_FAILED = "failed"
STATE_DISK_MISSING = "disk_missing"
STATE_DISK_FULL = "disk_full"

FROZEN_ORIGINAL_STATES = frozenset(
    {
        STATE_QUEUED,
        STATE_DOWNLOADING,
        STATE_DONE,
        STATE_FAILED,
        STATE_DISK_MISSING,
        STATE_DISK_FULL,
    }
)

_PENDING_BASE_STATES = frozenset({STATE_QUEUED, STATE_DOWNLOADING, STATE_DISK_MISSING, STATE_DISK_FULL})
_HEX32_RE = re.compile(r"^[0-9a-f]{32}$")
_FOLDER_LOCAL_ID_RE = re.compile(r"^folder:sha256:[0-9a-f]{64}$")
_PHOTOS_ID_LEAK_RE = re.compile(r"(?:PHAsset|localIdentifier|/L0/001\b|folder:sha256:[0-9a-f]{64})", re.IGNORECASE)
_PATH_LEAK_RE = re.compile(r"/(?:Users|Volumes|private|tmp|var)/")

VolumeProbeFn = Callable[[Path], dict[str, str | bool | int | None]]

_SAFE_CODE_MESSAGES: dict[str, str] = {
    "ok": "已完成。",
    "nothing_pending": "队列中没有待取原片。",
    "nothing_new": "勾选的原片均已在外接盘上，无需重复下载。",
    "target_not_configured": "尚未选定外接盘位置，请先运行 set-target 选定外接盘。",
    "target_already_configured": "已选定外接盘位置，如需更换请运行 change-target。",
    "target_mismatch": "指定路径与当前已选定的外接盘位置不一致，请先确认或使用 change-target 切换。",
    "config_unreadable": "本机外接盘配置文件损坏或不可读，已停止且未按未配置处理。",
    "queue_unreadable": "本机原片队列文件损坏或不可读，已停止以免丢失排队项。",
    "disk_disconnected": "选定的外接盘未接上或中途断开，已保留队列且未写入本机。",
    "volume_mismatch": "检测到同名异盘，卷身份与已选外接盘不一致，已保留队列且未写入。",
    "volume_identity_unreadable": "外接盘卷身份标记损坏或不可读，已保留队列并停止。",
    "no_space": "磁盘可用空间低于 8 GB 底线，已停止下载并保留队列。",
    "space_unreadable": "无法读取磁盘可用空间，已停止下载并保留队列。",
    "busy": "已有另一个原片队列或拉取任务正在运行，请稍后再试。",
    "partial_failed": "部分原片已落地，仍有失败项保留在队列中等待重试。",
    "export_failed": "原片导出失败，已保留在队列中等待重试。",
    "asset_not_found": "照片库中找不到对应原片，已保留失败状态。",
    "live_pair_incomplete": "实况照片缺少静态图或动态视频，已保留失败状态。",
    "helper_timeout": "导出小程序超时，已保留现场与队列以便重试。",
    "move_incomplete": "落盘冲突或移动中断，已保留现场并停止。",
    "ledger_unreadable": "外接盘已取台账损坏或不可读，已停止以免重复落地。",
    "recovery_unreadable": "外接盘暂存恢复清单损坏或不可读，已保留现场并停止。",
    "auth_not_determined": "尚未授予照片访问权限，已保留队列。",
    "auth_denied": "照片访问权限已被拒绝，请在系统设置开启完全访问后重试。",
    "auth_restricted": "照片访问受系统策略限制，已保留队列。",
    "auth_limited": "当前仅为部分照片权限，已拒绝拉取并保留队列，请改为完全访问。",
    "auth_timeout": "等待照片授权超时，已保留队列。",
    "auth_unknown": "无法确认照片访问权限，已保留队列。",
    "folder_item_no_original": "文件夹来源照片本身在本机，不需要排队取原片。",
    "invalid_argument": "参数无效。",
}


def _now_local() -> datetime:
    return datetime.now().astimezone()


def default_state_dir(state_dir: Path | None = None) -> Path:
    if state_dir is not None:
        return Path(state_dir).expanduser().resolve()
    env_val = os.environ.get(STATE_DIR_ENV, "").strip()
    if env_val:
        return Path(env_val).expanduser().resolve()
    return (Path.home() / ".photo-content-os" / "phone-originals").resolve()


def _ensure_private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)


def _write_private_json(path: Path, data: JsonValue) -> None:
    _ensure_private_dir(path.parent)
    write_json_atomic(path, data, sort_keys=True, cleanup="error")
    os.chmod(path, 0o600)


def _safe_message(code: str, fallback: str | None = None) -> str:
    msg = _SAFE_CODE_MESSAGES.get(code) or fallback or "操作未完成。"
    if _PHOTOS_ID_LEAK_RE.search(msg) or _PATH_LEAK_RE.search(msg):
        return "操作未完成。"
    return msg


def _query_macos_volume_uuid(mount_root: Path) -> str | None:
    if sys.platform != "darwin":
        return None
    try:
        proc = subprocess.run(
            ["/usr/sbin/diskutil", "info", "-plist", str(mount_root)],
            capture_output=True,
            timeout=5,
        )
        if proc.returncode != 0 or not proc.stdout:
            return None
        info = plistlib.loads(proc.stdout)
        if isinstance(info, dict):
            uuid_val = info.get("VolumeUUID")
            if isinstance(uuid_val, str) and uuid_val.strip():
                return uuid_val.strip()
    except (OSError, subprocess.SubprocessError, plistlib.InvalidFileException, ValueError):
        return None
    return None


def probe_volume_identity(media_root: Path) -> JsonRecord:
    """Read-only probe of external volume mount and OS-level identity. Never creates directories."""
    vol_id, err = photos_album_pull.capture_volume_identity(media_root)
    if err or vol_id is None:
        return {"connected": False, "code": "disk_disconnected"}
    check_path, dev_id = vol_id
    mount_root = photos_album_pull.volume_mount_root(media_root)
    fsid: int | None = None
    try:
        vfs = os.statvfs(media_root)
        raw_fsid = getattr(vfs, "f_fsid", None)
        if isinstance(raw_fsid, int):
            fsid = raw_fsid
    except OSError:
        return {"connected": False, "code": "disk_disconnected"}

    volume_uuid = _query_macos_volume_uuid(mount_root) if mount_root is not None else None
    return {
        "connected": True,
        "mountRoot": str(mount_root) if mount_root is not None else str(check_path),
        "deviceId": int(dev_id),
        "fsid": fsid,
        "volumeUuid": volume_uuid,
    }


def _volume_marker_path(media_root: Path) -> Path:
    return media_root / ".desk-state" / "originals-volume-id.json"


def _read_volume_marker(media_root: Path) -> tuple[str | None, str | None]:
    """Return (volume_id, error_code). Distinguishes missing vs unreadable (BE-11)."""
    marker = _volume_marker_path(media_root)
    if marker.is_symlink():
        return None, "volume_identity_unreadable"
    if not marker.exists():
        return None, "missing"
    try:
        raw = json.loads(marker.read_text(encoding="utf-8"))
    except OSError as exc:
        if photos_album_pull.is_disk_disconnected_error(exc, media_root):
            return None, "disk_disconnected"
        return None, "volume_identity_unreadable"
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None, "volume_identity_unreadable"
    if not isinstance(raw, dict):
        return None, "volume_identity_unreadable"
    if type(raw.get("version")) is not int or raw.get("version") != VOLUME_MARKER_SCHEMA_VERSION:
        return None, "volume_identity_unreadable"
    vol_id = raw.get("volumeId")
    if not isinstance(vol_id, str) or not _HEX32_RE.match(vol_id):
        return None, "volume_identity_unreadable"
    return vol_id, None


def _ensure_volume_marker(
    media_root: Path,
    *,
    volume_identity: tuple[Path, int],
    now_iso: str,
) -> tuple[str | None, str | None]:
    """Reuse an existing valid volumeId on the disk or write a fresh 32-hex volumeId."""
    existing, err = _read_volume_marker(media_root)
    if err is None and existing is not None:
        return existing, None
    if err != "missing":
        return None, err

    new_id = secrets.token_hex(16)
    marker = _volume_marker_path(media_root)
    photos_album_pull.verify_volume_identity(media_root, volume_identity)
    marker.parent.mkdir(parents=True, exist_ok=True)
    try:
        photos_album_pull.write_json_checked(
            marker,
            {
                "version": VOLUME_MARKER_SCHEMA_VERSION,
                "volumeId": new_id,
                "createdAt": now_iso,
            },
            media_root=media_root,
            volume_identity=volume_identity,
        )
        os.chmod(marker, 0o600)
    except photos_album_pull.NoSpaceError:
        return None, "no_space"
    except photos_album_pull.DiskDisconnectedError:
        return None, "disk_disconnected"
    except OSError:
        return None, "volume_identity_unreadable"
    return new_id, None


def _target_config_path(state_root: Path) -> Path:
    return state_root / "target.json"


def _queue_path(state_root: Path) -> Path:
    return state_root / "queue.json"


def _queue_lock_path(state_root: Path) -> Path:
    return state_root / "queue.lock"


def _load_target_config(state_root: Path) -> tuple[JsonRecord | None, str | None]:
    """Load target.json strictly distinguishing missing vs unreadable (BE-11)."""
    cfg_path = _target_config_path(state_root)
    if cfg_path.is_symlink():
        return None, "config_unreadable"
    if not cfg_path.exists():
        return None, "target_not_configured"
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None, "config_unreadable"
    if not isinstance(raw, dict):
        return None, "config_unreadable"
    if type(raw.get("version")) is not int or raw.get("version") != TARGET_SCHEMA_VERSION:
        return None, "config_unreadable"
    media_root = raw.get("mediaRoot")
    volume_id = raw.get("volumeId")
    if not isinstance(media_root, str) or not media_root.strip():
        return None, "config_unreadable"
    if not isinstance(volume_id, str) or not _HEX32_RE.match(volume_id):
        return None, "config_unreadable"
    vol_uuid = raw.get("volumeUuid")
    if vol_uuid is not None and not isinstance(vol_uuid, str):
        return None, "config_unreadable"
    dev_id = raw.get("deviceId")
    if dev_id is not None and type(dev_id) is not int:
        return None, "config_unreadable"
    return raw, None


def verify_target_volume(
    target_cfg: JsonRecord,
    *,
    volume_probe_fn: VolumeProbeFn | None = None,
) -> tuple[Path | None, str | None]:
    """Verify the selected external disk is connected and matches its recorded volume identity."""
    probe_fn = volume_probe_fn or probe_volume_identity
    target_root = Path(target_cfg["mediaRoot"])
    probed = probe_fn(target_root)
    if not isinstance(probed, dict) or not probed.get("connected"):
        return None, "disk_disconnected"

    expected_uuid = target_cfg.get("volumeUuid")
    actual_uuid = probed.get("volumeUuid")
    if expected_uuid is not None:
        if actual_uuid != expected_uuid:
            return None, "volume_mismatch"

    marker_id, marker_err = _read_volume_marker(target_root)
    if marker_err == "missing":
        return None, "volume_mismatch"
    if marker_err == "disk_disconnected":
        return None, "disk_disconnected"
    if marker_err is not None or marker_id is None:
        return None, "volume_identity_unreadable"
    if marker_id != target_cfg["volumeId"]:
        return None, "volume_mismatch"

    return target_root, None


def _make_runtime_volume_check(
    target_cfg: JsonRecord,
    *,
    volume_probe_fn: VolumeProbeFn | None,
) -> Callable[[], None]:
    def _check() -> None:
        _, err = verify_target_volume(target_cfg, volume_probe_fn=volume_probe_fn)
        if err == "volume_mismatch":
            raise photos_album_pull.VolumeMismatchError(errno.ENXIO, "volume identity changed")
        if err == "disk_disconnected":
            raise photos_album_pull.DiskDisconnectedError(errno.ENXIO, "external disk disconnected")
        if err is not None:
            raise photos_album_pull.DiskDisconnectedError(errno.EIO, "volume identity unreadable")

    return _check


def _validate_queue_entry(entry: JsonValue) -> bool:
    if not isinstance(entry, dict):
        return False
    item_id = entry.get("itemId")
    local_id = entry.get("localIdentifier")
    state = entry.get("state")
    if not isinstance(item_id, str) or not _HEX32_RE.match(item_id):
        return False
    if not isinstance(local_id, str) or not local_id.strip():
        return False
    if _FOLDER_LOCAL_ID_RE.match(local_id) or local_id.startswith("folder:sha256:"):
        return False
    if not isinstance(state, str) or state not in FROZEN_ORIGINAL_STATES:
        return False
    mod = entry.get("modificationDate")
    if mod is not None and not isinstance(mod, str):
        return False
    attempts = entry.get("attempts")
    if type(attempts) is not int or attempts < 0:
        return False
    rev = entry.get("revision")
    if rev is not None and (type(rev) is not int or rev < 0):
        return False
    return True


def _load_queue(state_root: Path) -> tuple[JsonRecord | None, str | None]:
    """Load local private queue.json, distinguishing missing vs unreadable (BE-11)."""
    qpath = _queue_path(state_root)
    if qpath.is_symlink():
        return None, "queue_unreadable"
    if not qpath.exists():
        return {"version": QUEUE_SCHEMA_VERSION, "items": []}, None
    try:
        raw = json.loads(qpath.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None, "queue_unreadable"
    if not isinstance(raw, dict):
        return None, "queue_unreadable"
    if type(raw.get("version")) is not int or raw.get("version") != QUEUE_SCHEMA_VERSION:
        return None, "queue_unreadable"
    items = raw.get("items")
    if not isinstance(items, list):
        return None, "queue_unreadable"
    for entry in items:
        if not _validate_queue_entry(entry):
            return None, "queue_unreadable"
    return raw, None


def _save_queue(state_root: Path, queue_data: JsonRecord) -> None:
    _write_private_json(_queue_path(state_root), queue_data)


def _filter_entries(
    items: list[JsonRecord],
    *,
    batch_id: str | None = None,
    decision_id: str | None = None,
) -> list[JsonRecord]:
    matched: list[dict[str, Any]] = []
    for entry in items:
        if batch_id is not None and entry.get("batchId") != batch_id:
            continue
        if decision_id is not None and entry.get("decisionId") != decision_id:
            continue
        matched.append(entry)
    return matched


def _summarize_entries(entries: list[JsonRecord]) -> tuple[dict[str, int], list[dict[str, str]]]:
    counts = {
        STATE_QUEUED: 0,
        STATE_DOWNLOADING: 0,
        STATE_DONE: 0,
        STATE_FAILED: 0,
        STATE_DISK_MISSING: 0,
        STATE_DISK_FULL: 0,
        "total": 0,
    }
    originals: list[dict[str, str]] = []
    for entry in entries:
        st = entry["state"]
        counts[st] += 1
        counts["total"] += 1
        originals.append({"itemId": entry["itemId"], "state": st})
    return counts, originals


def _probe_dual_space_summary(
    *,
    external_root: Path | None,
    local_disk_path: Path,
    floor_bytes: int,
    free_bytes_fn: Callable[[Path], int | None],
) -> JsonRecord:
    local_free = free_bytes_fn(local_disk_path)
    local_info: dict[str, Any] = {
        "readable": local_free is not None,
        "availableBytes": local_free,
        "floorBytes": floor_bytes,
        "shortfallBytes": max(0, floor_bytes - local_free) if local_free is not None else None,
        "ok": (local_free is not None and local_free >= floor_bytes),
    }
    if external_root is None:
        ext_info: dict[str, Any] = {
            "readable": False,
            "availableBytes": None,
            "floorBytes": floor_bytes,
            "shortfallBytes": None,
            "ok": False,
        }
    else:
        ext_free = free_bytes_fn(external_root)
        ext_info = {
            "readable": ext_free is not None,
            "availableBytes": ext_free,
            "floorBytes": floor_bytes,
            "shortfallBytes": max(0, floor_bytes - ext_free) if ext_free is not None else None,
            "ok": (ext_free is not None and ext_free >= floor_bytes),
        }
    return {"external": ext_info, "local": local_info, "floorBytes": floor_bytes}


def _configure_target(
    target_path: str | Path,
    *,
    allow_change: bool,
    state_dir: Path | None = None,
    volume_probe_fn: VolumeProbeFn | None = None,
    now_fn: Callable[[], datetime] = _now_local,
) -> JsonRecord:
    state_root = default_state_dir(state_dir)
    _ensure_private_dir(state_root)
    probe_fn = volume_probe_fn or probe_volume_identity

    with photos_album_pull.acquire_file_lock(_queue_lock_path(state_root)) as acquired:
        if not acquired:
            return {"ok": False, "code": "busy", "message": _safe_message("busy")}

        existing_cfg, cfg_err = _load_target_config(state_root)
        if cfg_err == "config_unreadable":
            return {"ok": False, "code": "config_unreadable", "message": _safe_message("config_unreadable")}

        resolved = local_media_root(Path(target_path))
        probed = probe_fn(resolved)
        if not isinstance(probed, dict) or not probed.get("connected"):
            return {
                "ok": False,
                "code": "disk_disconnected",
                "message": "所选外接盘路径不存在或未挂载，未创建替代挂载点。",
            }

        vol_identity, cap_err = photos_album_pull.capture_volume_identity(resolved)
        if cap_err or vol_identity is None:
            return {
                "ok": False,
                "code": "disk_disconnected",
                "message": "所选外接盘路径不存在或未挂载，未创建替代挂载点。",
            }

        existing_marker_id, existing_marker_err = _read_volume_marker(resolved)
        if existing_marker_err not in (None, "missing"):
            return {
                "ok": False,
                "code": existing_marker_err or "volume_identity_unreadable",
                "message": _safe_message(existing_marker_err or "volume_identity_unreadable"),
            }

        if existing_cfg is not None:
            same_path = existing_cfg["mediaRoot"] == str(resolved)
            same_vol = (
                existing_marker_id is not None
                and existing_cfg["volumeId"] == existing_marker_id
                and existing_cfg.get("volumeUuid") == probed.get("volumeUuid")
            )
            if same_path and same_vol:
                return {
                    "ok": True,
                    "code": "ok",
                    "changed": False,
                    "mediaRoot": str(resolved),
                    "volumeId": existing_marker_id,
                    "volumeUuid": probed.get("volumeUuid"),
                    "message": "外接盘位置与卷身份未变化。",
                }
            if not allow_change:
                return {
                    "ok": False,
                    "code": "target_already_configured",
                    "message": _safe_message("target_already_configured"),
                }

        now_iso = now_fn().isoformat()
        volume_id, marker_err = _ensure_volume_marker(
            resolved,
            volume_identity=vol_identity,
            now_iso=now_iso,
        )
        if marker_err or volume_id is None:
            return {
                "ok": False,
                "code": marker_err or "volume_identity_unreadable",
                "message": _safe_message(marker_err or "volume_identity_unreadable"),
            }

        cfg_payload = {
            "version": TARGET_SCHEMA_VERSION,
            "mediaRoot": str(resolved),
            "mountRoot": probed.get("mountRoot"),
            "volumeId": volume_id,
            "volumeUuid": probed.get("volumeUuid"),
            "deviceId": probed.get("deviceId"),
            "updatedAt": now_iso,
        }
        _write_private_json(_target_config_path(state_root), cfg_payload)
        return {
            "ok": True,
            "code": "ok",
            "changed": True,
            "mediaRoot": str(resolved),
            "volumeId": volume_id,
            "volumeUuid": probed.get("volumeUuid"),
            "message": "已保存选定的外接盘位置与卷身份。",
        }


def set_target(
    target_path: str | Path,
    *,
    state_dir: Path | None = None,
    volume_probe_fn: VolumeProbeFn | None = None,
    now_fn: Callable[[], datetime] = _now_local,
) -> JsonRecord:
    """Set the external disk location for originals and record its volume identity."""
    return _configure_target(
        target_path,
        allow_change=False,
        state_dir=state_dir,
        volume_probe_fn=volume_probe_fn,
        now_fn=now_fn,
    )


def change_target(
    target_path: str | Path,
    *,
    state_dir: Path | None = None,
    volume_probe_fn: VolumeProbeFn | None = None,
    now_fn: Callable[[], datetime] = _now_local,
) -> JsonRecord:
    """Explicitly change the external disk location while preserving the local queue."""
    return _configure_target(
        target_path,
        allow_change=True,
        state_dir=state_dir,
        volume_probe_fn=volume_probe_fn,
        now_fn=now_fn,
    )


def show_target(
    *,
    state_dir: Path | None = None,
    volume_probe_fn: VolumeProbeFn | None = None,
    free_bytes_fn: Callable[[Path], int | None] = photos_album_pull.disk_free_bytes,
    local_disk_path: Path | None = None,
    floor_bytes: int = DEFAULT_FLOOR_BYTES,
) -> JsonRecord:
    """Inspect configured external disk location, volume match status, and dual-disk space."""
    state_root = default_state_dir(state_dir)
    cfg, cfg_err = _load_target_config(state_root)
    if cfg_err == "config_unreadable":
        return {
            "ok": False,
            "configured": None,
            "code": "config_unreadable",
            "message": _safe_message("config_unreadable"),
        }
    if cfg_err == "target_not_configured" or cfg is None:
        return {
            "ok": True,
            "configured": False,
            "connected": False,
            "volumeStatus": "not_configured",
            "code": "target_not_configured",
            "message": _safe_message("target_not_configured"),
        }

    target_root, vol_err = verify_target_volume(cfg, volume_probe_fn=volume_probe_fn)
    connected = vol_err is None and target_root is not None
    volume_status = "matched" if connected else str(vol_err)
    local_probe_path = local_disk_path if local_disk_path is not None else state_root
    space = _probe_dual_space_summary(
        external_root=target_root if connected else None,
        local_disk_path=local_probe_path,
        floor_bytes=floor_bytes,
        free_bytes_fn=free_bytes_fn,
    )
    return {
        "ok": True,
        "configured": True,
        "connected": connected,
        "volumeStatus": volume_status,
        "code": "ok" if connected else volume_status,
        "mediaRoot": cfg["mediaRoot"],
        "volumeId": cfg["volumeId"],
        "volumeUuid": cfg.get("volumeUuid"),
        "updatedAt": cfg.get("updatedAt"),
        "space": space,
        "message": "外接盘已连接且卷身份匹配。" if connected else _safe_message(volume_status),
    }


def queue_originals(
    items: list[JsonRecord],
    *,
    batch_id: str | None = None,
    decision_id: str | None = None,
    trip_id: str | None = None,
    only_to_edit: bool = True,
    state_dir: Path | None = None,
    now_fn: Callable[[], datetime] = _now_local,
) -> JsonRecord:
    """Persistently enqueue explicitly selected items for resumable original download."""
    if not isinstance(items, list):
        return {"ok": False, "code": "invalid_argument", "message": "入队项必须是列表。"}

    state_root = default_state_dir(state_dir)
    _ensure_private_dir(state_root)
    now_iso = now_fn().isoformat()

    with photos_album_pull.acquire_file_lock(_queue_lock_path(state_root)) as acquired:
        if not acquired:
            return {"ok": False, "code": "busy", "message": _safe_message("busy")}

        queue_data, q_err = _load_queue(state_root)
        if q_err or queue_data is None:
            return {"ok": False, "code": q_err or "queue_unreadable", "message": _safe_message("queue_unreadable")}

        entries: list[dict[str, Any]] = queue_data["items"]
        index_by_key: dict[tuple[str, str], int] = {
            (str(e.get("batchId") or ""), e["itemId"]): i for i, e in enumerate(entries)
        }

        queued_count = 0
        skipped_not_to_edit = 0
        skipped_stale = 0
        skipped_existing_done = 0

        for raw in items:
            if not isinstance(raw, dict):
                return {"ok": False, "code": "invalid_argument", "message": "入队项格式无效。"}

            if only_to_edit and "toEdit" in raw and not bool(raw["toEdit"]):
                skipped_not_to_edit += 1
                continue

            item_id = raw.get("itemId")
            local_id = raw.get("localIdentifier")
            if not isinstance(item_id, str) or not _HEX32_RE.match(item_id):
                return {"ok": False, "code": "invalid_argument", "message": "入队项缺少合法的 32 位十六进制 itemId。"}
            if not isinstance(local_id, str) or not local_id.strip():
                return {"ok": False, "code": "invalid_argument", "message": "入队项缺少有效的本机照片标识。"}
            if _FOLDER_LOCAL_ID_RE.match(local_id) or local_id.startswith("folder:sha256:"):
                return {
                    "ok": False,
                    "code": "folder_item_no_original",
                    "message": _safe_message("folder_item_no_original"),
                }

            has_mod = "modificationDate" in raw
            mod_val = raw.get("modificationDate")
            if mod_val is not None and not isinstance(mod_val, str):
                return {"ok": False, "code": "invalid_argument", "message": "修改时间字段类型无效。"}

            rev_val = raw.get("revision")
            if rev_val is not None and (type(rev_val) is not int or rev_val < 0):
                return {"ok": False, "code": "invalid_argument", "message": "版本号必须为非负整数。"}

            item_batch = raw.get("batchId") if isinstance(raw.get("batchId"), str) else batch_id
            item_decision = raw.get("decisionId") if isinstance(raw.get("decisionId"), str) else decision_id
            item_trip = raw.get("tripId") if isinstance(raw.get("tripId"), str) else trip_id

            qkey = (str(item_batch or ""), item_id)
            if qkey in index_by_key:
                existing = entries[index_by_key[qkey]]
                old_rev = existing.get("revision")
                if rev_val is not None and old_rev is not None and rev_val < old_rev:
                    skipped_stale += 1
                    continue
                if existing["state"] == STATE_DONE:
                    if existing["localIdentifier"] == local_id and existing.get("modificationDate") == mod_val:
                        skipped_existing_done += 1
                        continue
                    # Newer revision for a modified asset re-queues while underlying sha256 dedup avoids overwrite.
                    existing["state"] = STATE_QUEUED
                    existing["localIdentifier"] = local_id
                    existing["hasModificationDate"] = has_mod
                    existing["modificationDate"] = mod_val
                    existing["decisionId"] = item_decision
                    existing["revision"] = rev_val if rev_val is not None else old_rev
                    existing["updatedAt"] = now_iso
                    queued_count += 1
                    continue

                # Existing non-done entry: same decision is idempotent; newer decision refreshes metadata.
                if item_decision != existing.get("decisionId") or (
                    rev_val is not None and (old_rev is None or rev_val > old_rev)
                ):
                    existing["decisionId"] = item_decision
                    existing["revision"] = rev_val if rev_val is not None else old_rev
                    existing["localIdentifier"] = local_id
                    existing["hasModificationDate"] = has_mod
                    existing["modificationDate"] = mod_val
                    if existing["state"] != STATE_DOWNLOADING:
                        existing["state"] = STATE_QUEUED
                    existing["updatedAt"] = now_iso
                continue

            new_entry: dict[str, Any] = {
                "itemId": item_id,
                "localIdentifier": local_id,
                "hasModificationDate": has_mod,
                "modificationDate": mod_val,
                "batchId": item_batch,
                "decisionId": item_decision,
                "tripId": item_trip,
                "revision": rev_val,
                "state": STATE_QUEUED,
                "attempts": 0,
                "lastErrorCode": None,
                "landedFiles": [],
                "createdAt": now_iso,
                "updatedAt": now_iso,
            }
            index_by_key[qkey] = len(entries)
            entries.append(new_entry)
            queued_count += 1

        _save_queue(state_root, queue_data)
        scoped = _filter_entries(entries, batch_id=batch_id, decision_id=decision_id)
        counts, originals = _summarize_entries(scoped)
        return {
            "ok": True,
            "code": "ok",
            "queuedCount": queued_count,
            "skippedNotToEdit": skipped_not_to_edit,
            "skippedStale": skipped_stale,
            "skippedExistingDone": skipped_existing_done,
            "counts": counts,
            "originals": originals,
            "message": f"已登记 {queued_count} 项勾选原片进入本机续取队列。",
        }


def _map_error_to_frozen_state(code: str) -> str:
    if code in {"disk_disconnected", "volume_mismatch", "target_not_configured"}:
        return STATE_DISK_MISSING
    if code == "no_space":
        return STATE_DISK_FULL
    if code in {
        "busy",
        "space_unreadable",
        "auth_not_determined",
        "auth_denied",
        "auth_restricted",
        "auth_limited",
        "auth_timeout",
        "auth_unknown",
    }:
        return STATE_QUEUED
    return STATE_FAILED


def drain_originals(
    *,
    batch_id: str | None = None,
    decision_id: str | None = None,
    limit: int | None = None,
    retry_failed: bool = True,
    floor_bytes: int = DEFAULT_FLOOR_BYTES,
    state_dir: Path | None = None,
    media_root: Path | None = None,
    local_disk_path: Path | None = None,
    build_root: Path | None = None,
    launcher: photos_album_pull.HelperLauncher | None = None,
    volume_probe_fn: VolumeProbeFn | None = None,
    free_bytes_fn: Callable[[Path], int | None] = photos_album_pull.disk_free_bytes,
    now_fn: Callable[[], datetime] = _now_local,
    on_before_ledger_write: Callable[[], None] | None = None,
) -> JsonRecord:
    """Drain queued selected originals onto the verified external disk with resumability."""
    if limit is not None and limit <= 0:
        return {"ok": False, "code": "invalid_argument", "message": "--limit 必须大于 0。"}
    if floor_bytes < 0:
        return {"ok": False, "code": "invalid_argument", "message": "--floor-bytes 不能为负数。"}

    state_root = default_state_dir(state_dir)
    _ensure_private_dir(state_root)
    local_probe_path = local_disk_path if local_disk_path is not None else state_root

    with photos_album_pull.acquire_file_lock(_queue_lock_path(state_root)) as acquired:
        if not acquired:
            return {"ok": False, "code": "busy", "message": _safe_message("busy")}

        queue_data, q_err = _load_queue(state_root)
        if q_err or queue_data is None:
            return {"ok": False, "code": q_err or "queue_unreadable", "message": _safe_message("queue_unreadable")}

        entries: list[dict[str, Any]] = queue_data["items"]
        scoped = _filter_entries(entries, batch_id=batch_id, decision_id=decision_id)
        eligible_states = set(_PENDING_BASE_STATES)
        if retry_failed:
            eligible_states.add(STATE_FAILED)
        pending_entries = [e for e in scoped if e["state"] in eligible_states]

        if not pending_entries:
            counts, originals = _summarize_entries(scoped)
            return {
                "ok": True,
                "code": "nothing_pending",
                "counts": counts,
                "originals": originals,
                "message": _safe_message("nothing_pending"),
            }

        target_cfg, cfg_err = _load_target_config(state_root)
        if cfg_err == "config_unreadable":
            counts, originals = _summarize_entries(scoped)
            return {
                "ok": False,
                "code": "config_unreadable",
                "counts": counts,
                "originals": originals,
                "message": _safe_message("config_unreadable"),
            }
        if cfg_err == "target_not_configured" or target_cfg is None:
            now_iso = now_fn().isoformat()
            for entry in pending_entries:
                entry["state"] = STATE_DISK_MISSING
                entry["lastErrorCode"] = "target_not_configured"
                entry["updatedAt"] = now_iso
            _save_queue(state_root, queue_data)
            counts, originals = _summarize_entries(scoped)
            return {
                "ok": False,
                "code": "target_not_configured",
                "counts": counts,
                "originals": originals,
                "message": _safe_message("target_not_configured"),
            }

        if media_root is not None and str(local_media_root(media_root)) != target_cfg["mediaRoot"]:
            counts, originals = _summarize_entries(scoped)
            return {
                "ok": False,
                "code": "target_mismatch",
                "counts": counts,
                "originals": originals,
                "message": _safe_message("target_mismatch"),
            }

        target_root, vol_err = verify_target_volume(target_cfg, volume_probe_fn=volume_probe_fn)
        if vol_err is not None or target_root is None:
            now_iso = now_fn().isoformat()
            if vol_err in {"disk_disconnected", "volume_mismatch"}:
                for entry in pending_entries:
                    entry["state"] = STATE_DISK_MISSING
                    entry["lastErrorCode"] = vol_err
                    entry["updatedAt"] = now_iso
                _save_queue(state_root, queue_data)
            counts, originals = _summarize_entries(scoped)
            return {
                "ok": False,
                "code": vol_err or "disk_disconnected",
                "counts": counts,
                "originals": originals,
                "message": _safe_message(vol_err or "disk_disconnected"),
            }

        space_err = photos_album_pull._check_dual_disk_space(
            external_root=target_root,
            local_disk_path=local_probe_path,
            floor_bytes=floor_bytes,
            free_bytes_fn=free_bytes_fn,
        )
        if space_err is not None:
            now_iso = now_fn().isoformat()
            code = str(space_err["code"])
            if code == "no_space":
                for entry in pending_entries:
                    entry["state"] = STATE_DISK_FULL
                    entry["lastErrorCode"] = "no_space"
                    entry["updatedAt"] = now_iso
                _save_queue(state_root, queue_data)
            counts, originals = _summarize_entries(scoped)
            payload: dict[str, Any] = {
                "ok": False,
                "code": code,
                "disk": space_err.get("disk"),
                "floorBytes": floor_bytes,
                "counts": counts,
                "originals": originals,
                "message": _safe_message(code),
            }
            if "available_bytes" in space_err:
                payload["availableBytes"] = space_err["available_bytes"]
            if "shortfall_bytes" in space_err:
                payload["shortfallBytes"] = space_err["shortfall_bytes"]
            return payload

        batch_entries = pending_entries[:limit] if limit is not None else list(pending_entries)
        now_iso = now_fn().isoformat()
        for entry in batch_entries:
            entry["state"] = STATE_DOWNLOADING
            entry["updatedAt"] = now_iso
        _save_queue(state_root, queue_data)

        asset_items_payload: list[dict[str, Any]] = []
        for entry in batch_entries:
            spec: dict[str, Any] = {"localIdentifier": entry["localIdentifier"]}
            if entry.get("hasModificationDate", True):
                spec["modificationDate"] = entry.get("modificationDate")
            asset_items_payload.append(spec)

        runtime_vol_check = _make_runtime_volume_check(target_cfg, volume_probe_fn=volume_probe_fn)
        pull_res = photos_album_pull.pull_selected_assets(
            asset_items=asset_items_payload,
            source_label=SOURCE_LABEL,
            floor_bytes=floor_bytes,
            local_disk_path=local_probe_path,
            media_root=target_root,
            build_root=build_root,
            launcher=launcher,
            free_bytes_fn=free_bytes_fn,
            now_fn=now_fn,
            on_before_ledger_write=on_before_ledger_write,
            extra_volume_check=runtime_vol_check,
        )

        # Map pull results back to queued entries.
        done_by_lid: dict[str, list[str]] = {}
        for row in pull_res.get("pulled", []):
            lid = row.get("localIdentifier")
            if isinstance(lid, str):
                files = list(row.get("landedFiles", [])) + list(row.get("skippedSameHashFiles", []))
                done_by_lid[lid] = files
        for row in pull_res.get("already_pulled", []):
            lid = row.get("localIdentifier")
            if isinstance(lid, str):
                done_by_lid.setdefault(lid, list(row.get("landedFiles", [])))

        failed_by_lid: dict[str, str] = {}
        for row in pull_res.get("failed", []):
            lid = row.get("localIdentifier")
            if isinstance(lid, str):
                failed_by_lid[lid] = str(row.get("code") or "export_failed")

        overall_code = str(pull_res.get("code") or ("ok" if pull_res.get("ok") else "export_failed"))
        remaining_state = _map_error_to_frozen_state(overall_code)
        finish_iso = now_fn().isoformat()

        for entry in batch_entries:
            lid = entry["localIdentifier"]
            if lid in done_by_lid:
                entry["state"] = STATE_DONE
                entry["landedFiles"] = done_by_lid[lid]
                entry["lastErrorCode"] = None
                entry["updatedAt"] = finish_iso
            elif lid in failed_by_lid:
                fcode = failed_by_lid[lid]
                mapped = _map_error_to_frozen_state(fcode)
                entry["state"] = mapped
                entry["lastErrorCode"] = fcode
                if mapped == STATE_FAILED:
                    entry["attempts"] = int(entry.get("attempts", 0)) + 1
                entry["updatedAt"] = finish_iso
            else:
                entry["state"] = remaining_state
                entry["lastErrorCode"] = None if remaining_state == STATE_QUEUED else overall_code
                if remaining_state == STATE_FAILED:
                    entry["attempts"] = int(entry.get("attempts", 0)) + 1
                entry["updatedAt"] = finish_iso

        # If stopped due to disk_missing / disk_full, also reflect on unbatched pending items.
        if overall_code in {"disk_disconnected", "volume_mismatch"}:
            for entry in pending_entries:
                if entry["state"] != STATE_DONE:
                    entry["state"] = STATE_DISK_MISSING
                    entry["lastErrorCode"] = overall_code
                    entry["updatedAt"] = finish_iso
        elif overall_code == "no_space":
            for entry in pending_entries:
                if entry["state"] != STATE_DONE:
                    entry["state"] = STATE_DISK_FULL
                    entry["lastErrorCode"] = "no_space"
                    entry["updatedAt"] = finish_iso

        _save_queue(state_root, queue_data)
        counts, originals = _summarize_entries(scoped)

        result_ok = bool(pull_res.get("ok"))
        result_code = "ok" if result_ok else overall_code
        response: dict[str, Any] = {
            "ok": result_ok,
            "code": result_code,
            "pulledCount": len(pull_res.get("pulled", [])),
            "alreadyPulledCount": len(pull_res.get("already_pulled", [])),
            "failedCount": len(pull_res.get("failed", [])),
            "recoveredCount": len(pull_res.get("recovered", [])),
            "counts": counts,
            "originals": originals,
            "message": _safe_message(result_code),
        }
        if "disk" in pull_res:
            response["disk"] = pull_res["disk"]
        if "available_bytes" in pull_res:
            response["availableBytes"] = pull_res["available_bytes"]
        if "floor_bytes" in pull_res:
            response["floorBytes"] = pull_res["floor_bytes"]
        if "shortfall_bytes" in pull_res:
            response["shortfallBytes"] = pull_res["shortfall_bytes"]
        return response


def get_status(
    *,
    batch_id: str | None = None,
    decision_id: str | None = None,
    state_dir: Path | None = None,
    volume_probe_fn: VolumeProbeFn | None = None,
    free_bytes_fn: Callable[[Path], int | None] = photos_album_pull.disk_free_bytes,
    local_disk_path: Path | None = None,
    floor_bytes: int = DEFAULT_FLOOR_BYTES,
) -> JsonRecord:
    """Read-only status query for external target and resumable originals queue."""
    state_root = default_state_dir(state_dir)
    queue_data, q_err = _load_queue(state_root)
    if q_err or queue_data is None:
        return {"ok": False, "code": q_err or "queue_unreadable", "message": _safe_message("queue_unreadable")}

    target_info = show_target(
        state_dir=state_root,
        volume_probe_fn=volume_probe_fn,
        free_bytes_fn=free_bytes_fn,
        local_disk_path=local_disk_path,
        floor_bytes=floor_bytes,
    )
    scoped = _filter_entries(queue_data["items"], batch_id=batch_id, decision_id=decision_id)
    counts, originals = _summarize_entries(scoped)

    overall_ok = bool(target_info.get("ok"))
    code = "ok" if overall_ok else str(target_info.get("code") or "config_unreadable")
    return {
        "ok": overall_ok,
        "code": code,
        "target": target_info,
        "counts": counts,
        "originals": originals,
        "message": _safe_message(code),
    }


def _load_items_file(path: Path) -> tuple[list[JsonRecord] | None, str | None]:
    if not path.is_file() or path.is_symlink():
        return None, "invalid_argument"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None, "invalid_argument"
    if isinstance(raw, list):
        return raw, None
    if isinstance(raw, dict) and isinstance(raw.get("items"), list):
        return raw["items"], None
    return None, "invalid_argument"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="管理外接盘原片目标位置并执行勾选原片的断点续取队列。"
    )
    parser.add_argument("--state-dir", type=Path, default=None, help="本机私有状态目录（默认 ~/.photo-content-os/phone-originals）")
    parser.add_argument("--json", dest="top_json", action="store_true", help="输出结构化 JSON")
    sub = parser.add_subparsers(dest="command", required=True)

    p_set = sub.add_parser("set-target", help="选定外接盘位置并记录卷身份")
    p_set.add_argument("path", help="已挂载的外接盘目录路径")
    p_set.add_argument("--json", action="store_true", help="输出结构化 JSON")

    p_show = sub.add_parser("show-target", help="查看当前外接盘位置、卷匹配与双盘空间状态")
    p_show.add_argument("--floor-bytes", type=int, default=DEFAULT_FLOOR_BYTES, help="空间底线字节数（默认 8 GiB）")
    p_show.add_argument("--json", action="store_true", help="输出结构化 JSON")

    p_change = sub.add_parser("change-target", help="修改外接盘位置并保留现有队列")
    p_change.add_argument("path", help="新的已挂载外接盘目录路径")
    p_change.add_argument("--json", action="store_true", help="输出结构化 JSON")

    p_queue = sub.add_parser("queue", help="按指定项文件将勾选的原片写入本机续取队列")
    p_queue.add_argument("--items-file", type=Path, required=True, help="包含待取项列表的 JSON 文件路径")
    p_queue.add_argument("--batch-id", default=None, help="批次编号")
    p_queue.add_argument("--decision-id", default=None, help="确认决定编号")
    p_queue.add_argument("--trip-id", default=None, help="所属行程编号")
    p_queue.add_argument("--all-items", action="store_true", help="忽略 toEdit 过滤，将文件内全部项入队")
    p_queue.add_argument("--json", action="store_true", help="输出结构化 JSON")

    p_drain = sub.add_parser("drain", help="从本机队列续取勾选原片到已选外接盘")
    p_drain.add_argument("--batch-id", default=None, help="只拉取指定批次")
    p_drain.add_argument("--decision-id", default=None, help="只拉取指定确认决定")
    p_drain.add_argument("--limit", type=int, default=None, help="单次最多拉取项数")
    p_drain.add_argument("--floor-bytes", type=int, default=DEFAULT_FLOOR_BYTES, help="双盘空间底线字节数（默认 8 GiB）")
    p_drain.add_argument("--no-retry-failed", action="store_true", help="本次不重试已失败项")
    p_drain.add_argument("--json", action="store_true", help="输出结构化 JSON")

    p_status = sub.add_parser("status", help="查询外接盘连接状态与队列进度")
    p_status.add_argument("--batch-id", default=None, help="按批次过滤")
    p_status.add_argument("--decision-id", default=None, help="按确认决定过滤")
    p_status.add_argument("--floor-bytes", type=int, default=DEFAULT_FLOOR_BYTES, help="双盘空间底线字节数（默认 8 GiB）")
    p_status.add_argument("--json", action="store_true", help="输出结构化 JSON")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    as_json = bool(getattr(args, "json", False) or getattr(args, "top_json", False))
    state_dir: Path | None = args.state_dir

    if args.command == "set-target":
        result = set_target(args.path, state_dir=state_dir)
    elif args.command == "show-target":
        result = show_target(state_dir=state_dir, floor_bytes=args.floor_bytes)
    elif args.command == "change-target":
        result = change_target(args.path, state_dir=state_dir)
    elif args.command == "queue":
        items, load_err = _load_items_file(args.items_file)
        if load_err or items is None:
            result = {"ok": False, "code": "invalid_argument", "message": "无法读取待入队 JSON 文件或格式无效。"}
        else:
            result = queue_originals(
                items,
                batch_id=args.batch_id,
                decision_id=args.decision_id,
                trip_id=args.trip_id,
                only_to_edit=not args.all_items,
                state_dir=state_dir,
            )
    elif args.command == "drain":
        result = drain_originals(
            batch_id=args.batch_id,
            decision_id=args.decision_id,
            limit=args.limit,
            retry_failed=not args.no_retry_failed,
            floor_bytes=args.floor_bytes,
            state_dir=state_dir,
        )
    elif args.command == "status":
        result = get_status(
            batch_id=args.batch_id,
            decision_id=args.decision_id,
            state_dir=state_dir,
            floor_bytes=args.floor_bytes,
        )
    else:
        result = {"ok": False, "code": "invalid_argument", "message": "未知子命令。"}

    if as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(result.get("message") or ("完成。" if result.get("ok") else "失败。"))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())

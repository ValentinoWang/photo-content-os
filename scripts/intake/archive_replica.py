#!/usr/bin/env python3
"""Automatic second-copy replication engine for archived footage.

Copies verified local originals to a registered external volume determined
strictly by ``resolve_locations`` and ``resolve_archive_location_path``.
All mutual exclusion, watcher deduplication, progress, and copy ledgers live
on disk under ``<state_dir>/archive-replicas/`` so dual module imports
(``intake.*`` and ``scripts.intake.*``) and concurrent processes never race.
"""
from __future__ import annotations
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import TypedDict, Literal

    class ReplicaStatus(TypedDict):
        state: Literal["no_disk", "copying", "paused", "waiting", "no_space", "failed", "done"]
        disk: JsonRecord | None
        done: int
        total: int
        bytesDone: int
        bytesTotal: int
        currentTitle: str | None
        failed: list[JsonRecord]
        shortBytes: int
        checkedAt: str

    from scripts.json_types import JsonRecord, JsonValue
    from studio.routes import RequestContext
    from studio.server import StudioApplication


import errno
import fcntl
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import sys
import threading
import time
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from scripts.atomic_write import write_bytes_atomic, write_json_atomic
from scripts.intake import archive_batch, asset_library_index
from scripts.runtime_paths import local_media_root
from studio.settings.archive_location_config import (
    ArchiveLocationConfigError,
    _probe_path_volume,
    resolve_archive_location_path,
    resolve_locations,
)

LOGGER = logging.getLogger(__name__)

LEDGER_SCHEMA_VERSION = 1
STATE_SCHEMA_VERSION = 1
DEFAULT_POLL_INTERVAL_SECONDS = 5.0
_POLL_SLEEP_SLICE_SECONDS = 0.25
_COPY_CHUNK_SIZE = 1024 * 1024
_DISCONNECT_ERRNOS = frozenset({
    errno.EIO,
    errno.ENXIO,
    errno.ENODEV,
    errno.ESTALE,
    errno.ENOTCONN,
})
_NO_HARDLINK_ERRNOS = frozenset({
    errno.EPERM,
    errno.ENOTSUP,
    errno.EINVAL,
    getattr(errno, "EOPNOTSUPP", errno.ENOTSUP),
    getattr(errno, "EXDEV", errno.EINVAL),
})
_SAFE_LOCATION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
_SAFE_BATCH_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_VALID_STATES = frozenset({"no_disk", "waiting", "copying", "paused", "no_space", "failed", "done"})
_RETRYABLE_BATCH_CODES = frozenset({
    "source_offline",
    "source_missing",
    "source_unreadable",
    "disk_disconnected",
    "state_unavailable",
})


def _shared_watcher_registry() -> tuple[threading.Lock, dict[Path, tuple[threading.Event, threading.Thread]]]:
    for mod_name in ("scripts.intake.archive_replica", "intake.archive_replica"):
        existing = sys.modules.get(mod_name)
        if existing is not None:
            lock = getattr(existing, "_WATCHERS_LOCK", None)
            table = getattr(existing, "_WATCHERS", None)
            if lock is not None and table is not None:
                return lock, table
    return threading.Lock(), {}


_WATCHERS_LOCK, _WATCHERS = _shared_watcher_registry()


class ReplicaError(RuntimeError):
    """Fail-closed domain error carrying HTTP status, code, and safe Chinese text."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.error_code = code
        self.message = message


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _is_disconnect(exc: OSError) -> bool:
    return exc.errno in _DISCONNECT_ERRNOS


def _state_dir(app: StudioApplication) -> Path:
    store = getattr(app, "store", None)
    if store is not None and getattr(store, "state_dir", None) is not None:
        return Path(store.state_dir).expanduser().resolve()
    settings_dir = getattr(app, "settings_dir", None)
    if settings_dir is not None:
        return Path(settings_dir).expanduser().resolve().parent
    raise ReplicaError(503, "replica_unreadable", "制作台状态目录读不到，第二份先没动。")


def _replica_dir(app: StudioApplication) -> Path:
    return _state_dir(app) / "archive-replicas"


def _sync_lock_path(app: StudioApplication) -> Path:
    return _replica_dir(app) / ".lock"


def _watcher_lock_path(app: StudioApplication) -> Path:
    return _replica_dir(app) / ".watcher.lock"


def _state_file_path(app: StudioApplication) -> Path:
    return _replica_dir(app) / "state.json"


def _ledger_path(app: StudioApplication, location_id: str) -> Path:
    if not isinstance(location_id, str) or not _SAFE_LOCATION_ID_RE.fullmatch(location_id):
        raise ReplicaError(503, "replica_unreadable", "外接盘编号不对，第二份账本读不到。")
    return _replica_dir(app) / f"{location_id}.json"


def _index_path(app: StudioApplication) -> Path:
    explicit = getattr(app, "asset_index_path", None)
    if explicit is not None:
        return Path(explicit)
    return _state_dir(app) / "asset-library" / asset_library_index.INDEX_NAME


def _local_root(app: StudioApplication) -> Path:
    explicit = getattr(app, "media_root", None)
    if explicit is not None:
        return Path(explicit).expanduser().resolve(strict=False)
    return local_media_root().expanduser().resolve(strict=False)


def _ensure_replica_dir(app: StudioApplication) -> Path:
    rdir = _replica_dir(app)
    try:
        rdir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ReplicaError(503, "replica_unreadable", "第二份记录目录没法读写。") from exc
    return rdir


def _try_acquire_flock(lock_path: Path) -> int | None:
    """Acquire an exclusive non-blocking POSIX flock. Return fd or None if busy."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except BlockingIOError:
        os.close(fd)
        return None
    except OSError:
        os.close(fd)
        raise


def _release_flock(fd: int | None) -> None:
    if fd is None:
        return
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass
    try:
        os.close(fd)
    except OSError:
        pass


def _is_lock_busy(lock_path: Path) -> bool:
    if not lock_path.exists():
        return False
    try:
        fd = os.open(lock_path, os.O_RDONLY)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    except BlockingIOError:
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


@contextmanager
def _state_control_lock(app: StudioApplication):
    lock_path = _replica_dir(app) / ".state.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        _release_flock(fd)


def _default_state() -> JsonRecord:
    return {
        "schema": STATE_SCHEMA_VERSION,
        "paused": False,
        "retryFailed": False,
        "wakeNonce": 0,
        "state": "waiting",
        "diskId": None,
        "done": 0,
        "total": 0,
        "bytesDone": 0,
        "bytesTotal": 0,
        "currentTitle": None,
        "failed": [],
        "shortBytes": 0,
        "checkedAt": _now_iso(),
    }


def _read_state(app: StudioApplication) -> JsonRecord:
    path = _state_file_path(app)
    try:
        if path.is_symlink():
            raise ReplicaError(503, "replica_unreadable", "第二份进度记录异常，读不到。")
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return _default_state()
    except OSError as exc:
        raise ReplicaError(503, "replica_unreadable", "第二份进度记录读不到。") from exc
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, ValueError) as exc:
        raise ReplicaError(503, "replica_unreadable", "第二份进度记录损坏，读不到。") from exc
    if not isinstance(data, dict) or data.get("schema") != STATE_SCHEMA_VERSION:
        raise ReplicaError(503, "replica_unreadable", "第二份进度记录格式不对，读不到。")
    merged = _default_state()
    merged.update(data)
    if not isinstance(merged.get("failed"), list):
        raise ReplicaError(503, "replica_unreadable", "第二份失败记录格式不对，读不到。")
    return merged


def _write_state(app: StudioApplication, state: Mapping[str, JsonValue]) -> None:
    _ensure_replica_dir(app)
    path = _state_file_path(app)
    payload = dict(state)
    payload["schema"] = STATE_SCHEMA_VERSION
    payload["checkedAt"] = payload.get("checkedAt") or _now_iso()
    try:
        write_json_atomic(path, payload, random_temp=True, fsync=True, cleanup="error", allow_nan=False)
    except OSError as exc:
        raise ReplicaError(503, "replica_unreadable", "第二份进度记录没能保存。") from exc


def _update_state(app: StudioApplication, mutator: Callable[[JsonRecord], None]) -> JsonRecord:
    with _state_control_lock(app):
        state = _read_state(app)
        mutator(state)
        state["checkedAt"] = _now_iso()
        _write_state(app, state)
        return state


def _read_ledger(app: StudioApplication, location_id: str) -> JsonRecord:
    path = _ledger_path(app, location_id)
    try:
        if path.is_symlink():
            raise ReplicaError(503, "replica_unreadable", "第二份账本异常，读不到。")
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {"schema": LEDGER_SCHEMA_VERSION, "locationId": location_id, "entries": {}, "processedUndos": {}}
    except OSError as exc:
        raise ReplicaError(503, "replica_unreadable", "第二份账本读不到。") from exc
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, ValueError) as exc:
        raise ReplicaError(503, "replica_unreadable", "第二份账本损坏，读不到。") from exc
    if (
        not isinstance(data, dict)
        or data.get("schema") != LEDGER_SCHEMA_VERSION
        or not isinstance(data.get("entries"), dict)
    ):
        raise ReplicaError(503, "replica_unreadable", "第二份账本格式不对，读不到。")
    processed = data.get("processedUndos")
    if processed is None:
        data["processedUndos"] = {}
    elif not isinstance(processed, dict):
        raise ReplicaError(503, "replica_unreadable", "第二份撤回记录格式不对，读不到。")
    return data


def _write_ledger(app: StudioApplication, location_id: str, ledger: Mapping[str, JsonValue]) -> None:
    _ensure_replica_dir(app)
    path = _ledger_path(app, location_id)
    payload = {
        "schema": LEDGER_SCHEMA_VERSION,
        "locationId": location_id,
        "entries": dict(ledger.get("entries") or {}),
        "processedUndos": dict(ledger.get("processedUndos") or {}),
    }
    try:
        write_json_atomic(path, payload, random_temp=True, fsync=True, cleanup="error", allow_nan=False)
    except OSError as exc:
        raise ReplicaError(503, "replica_unreadable", "第二份账本没能保存。") from exc


def _load_locations(app: StudioApplication) -> JsonRecord:
    try:
        return resolve_locations(app)
    except ArchiveLocationConfigError as exc:
        raise ReplicaError(503, "replica_unreadable", "外接盘位置读不到，第二份先没动。") from exc
    except Exception as exc:
        raise ReplicaError(503, "replica_unreadable", "外接盘位置读不到，第二份先没动。") from exc


def _load_index(app: StudioApplication) -> JsonRecord:
    path = _index_path(app)
    try:
        return asset_library_index.load_index(path)
    except FileNotFoundError:
        return asset_library_index.empty_index()
    except (asset_library_index.AssetIndexError, OSError, ValueError, json.JSONDecodeError) as exc:
        raise ReplicaError(503, "replica_unreadable", "素材索引读不到，第二份先没动。") from exc


def _latest_version(asset: Mapping[str, JsonValue]) -> Mapping[str, JsonValue]:
    versions = asset.get("versions")
    if isinstance(versions, list) and versions and isinstance(versions[-1], Mapping):
        return versions[-1]
    return {}


def _asset_id(asset: Mapping[str, JsonValue]) -> str:
    return str(asset.get("assetId") or asset.get("asset_id") or "").strip()


def _asset_title(asset: Mapping[str, JsonValue], rel_path: str) -> str:
    raw = str(asset.get("title") or "").strip()
    if raw:
        return raw
    return Path(rel_path).name if rel_path else (_asset_id(asset) or "未命名素材")


def _is_external_location(
    loc_id: str,
    locations_by_id: Mapping[str, Mapping[str, JsonValue]],
    local_volume_id: str,
) -> bool:
    if not loc_id or loc_id == "local":
        return False
    info = locations_by_id.get(loc_id)
    if info is None:
        return False
    vid = str(info.get("volumeId") or "")
    if local_volume_id and vid and vid == local_volume_id:
        return False
    return True


def _safe_under_root(root: Path, rel_path: str) -> Path | None:
    try:
        safe_rel = asset_library_index.validate_relative_path(rel_path, "replica_path")
    except (asset_library_index.AssetIndexError, ValueError):
        return None
    candidate = root / safe_rel
    try:
        # Check every component from root to candidate for symlinks.
        cur = root
        for part in Path(safe_rel).parts:
            cur = cur / part
            if cur.is_symlink():
                return None
        resolved_root = root.resolve(strict=False)
        resolved = candidate.resolve(strict=False)
        if not resolved.is_relative_to(resolved_root):
            return None
        return resolved
    except (OSError, RuntimeError, ValueError):
        return None


def _disable_file_cache(fd: int, *, flush_write: bool = False) -> None:
    """Ask the OS to bypass page cache for writes/readbacks; degrade quietly if unsupported."""
    if sys.platform == "darwin":
        f_nocache = getattr(fcntl, "F_NOCACHE", 48)
        try:
            fcntl.fcntl(fd, f_nocache, 1)
        except OSError:
            pass
        if flush_write:
            f_fullfsync = getattr(fcntl, "F_FULLFSYNC", 51)
            try:
                fcntl.fcntl(fd, f_fullfsync)
            except OSError:
                try:
                    os.fsync(fd)
                except OSError:
                    pass
        return
    if flush_write:
        try:
            os.fsync(fd)
        except OSError:
            pass
    fadvise = getattr(os, "posix_fadvise", None)
    dontneed = getattr(os, "POSIX_FADV_DONTNEED", None)
    if callable(fadvise) and dontneed is not None:
        try:
            fadvise(fd, 0, 0, dontneed)
        except OSError:
            pass


def _file_sha256_streaming(
    path: Path,
    *,
    should_stop: Callable[[], bool] | None = None,
    chunk_size: int = _COPY_CHUNK_SIZE,
    bypass_cache: bool = False,
) -> str | None:
    hasher = hashlib.sha256()
    with path.open("rb") as fh:
        if bypass_cache:
            _disable_file_cache(fh.fileno(), flush_write=False)
        while True:
            if should_stop is not None and should_stop():
                return None
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            hasher.update(chunk)
        if bypass_cache:
            _disable_file_cache(fh.fileno(), flush_write=False)
    return hasher.hexdigest()


def _select_disk(loc_info: Mapping[str, JsonValue], location_id: str | None = None) -> JsonRecord | None:
    locations = list(loc_info.get("locations") or [])
    if not locations:
        return None
    local_volume_id = str((loc_info.get("local") or {}).get("volumeId") or "")
    if location_id is not None:
        for item in locations:
            if item.get("id") == location_id:
                return dict(item)
        return None
    # Prefer an online external disk on a different volume; otherwise first registered.
    for item in locations:
        vid = str(item.get("volumeId") or "")
        if item.get("online") and not item.get("volumeChanged") and not (local_volume_id and vid == local_volume_id):
            return dict(item)
    return dict(locations[0])


def _collect_replica_plan(
    index: Mapping[str, JsonValue],
    loc_info: Mapping[str, JsonValue],
) -> tuple[list[JsonRecord], int, int, int, int]:
    """Return ``(missing_items, missing_bytes, total_local, done_count, done_bytes)``.

    Matches ``studio.settings.second_copy.count_second_copy`` semantics:
    an asset needs a replica when its latest version has a verified local
    ``original`` copy and no copy on a registered, different-volume external
    disk whose volumeId has not changed.
    """
    locations = list(loc_info.get("locations") or [])
    locations_by_id = {str(item.get("id") or ""): item for item in locations}
    local_volume_id = str((loc_info.get("local") or {}).get("volumeId") or "")

    missing: list[JsonRecord] = []
    missing_bytes = 0
    total_local = 0
    done_count = 0
    done_bytes = 0

    for asset in index.get("assets") or ():
        if not isinstance(asset, Mapping):
            continue
        aid = _asset_id(asset)
        if not aid:
            continue
        latest = _latest_version(asset)
        locs = latest.get("locations") or ()
        local_original: Mapping[str, JsonValue] | None = None
        has_valid_ext = False

        for loc in locs:
            if not isinstance(loc, Mapping):
                continue
            rel = str(loc.get("path") or "").strip()
            if not rel:
                continue
            kind = str(loc.get("kind") or "original")
            if kind == "proxy":
                continue
            lid = str(loc.get("locationId") or "local").strip() or "local"
            if lid == "local":
                if kind == "original" and loc.get("verified") is True and local_original is None:
                    local_original = loc
                continue
            if _is_external_location(lid, locations_by_id, local_volume_id):
                meta = locations_by_id[lid]
                if not meta.get("volumeChanged"):
                    has_valid_ext = True

        if local_original is None:
            continue

        rel_path = str(local_original.get("path") or "").strip()
        try:
            rel_path = asset_library_index.validate_relative_path(rel_path, "relPath")
        except asset_library_index.AssetIndexError:
            continue
        sha = str(local_original.get("sha256") or latest.get("sha256") or asset.get("source_sha256") or "").strip()
        size = int(latest.get("size") or asset.get("source_size") or 0)
        version = int(latest.get("version") or asset.get("version") or 1)

        total_local += 1
        if has_valid_ext:
            done_count += 1
            done_bytes += size
        else:
            missing.append({
                "assetId": aid,
                "version": version,
                "sha256": sha,
                "size": size,
                "relPath": rel_path,
                "title": _asset_title(asset, rel_path),
                "batchId": str(asset.get("batchId") or ""),
                "renamed": bool(local_original.get("renamed", False)),
            })
            missing_bytes += size

    missing.sort(key=lambda item: item["assetId"])
    return missing, missing_bytes, total_local, done_count, done_bytes


def missing_replicas(app: StudioApplication) -> JsonRecord:
    """List verified local originals missing a different-volume external replica."""
    loc_info = _load_locations(app)
    index = _load_index(app)
    missing, missing_bytes, _total, _done, _done_bytes = _collect_replica_plan(index, loc_info)
    items = [
        {
            "assetId": item["assetId"],
            "version": item["version"],
            "sha256": item["sha256"],
            "size": item["size"],
            "relPath": item["relPath"],
        }
        for item in missing
    ]
    return {
        "revision": int(index.get("revision") or 0),
        "items": items,
        "bytes": missing_bytes,
    }


def _disk_summary(disk: Mapping[str, JsonValue] | None) -> JsonRecord | None:
    if disk is None:
        return None
    return {
        "id": str(disk.get("id") or ""),
        "label": str(disk.get("label") or "外接盘"),
        "online": bool(disk.get("online")),
        "volumeChanged": bool(disk.get("volumeChanged")),
    }


def _public_failed(entries: list[Mapping[str, JsonValue]]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        out.append({
            "assetId": str(entry.get("assetId") or ""),
            "title": str(entry.get("title") or "未命名素材"),
            "code": str(entry.get("code") or "copy_failed"),
            "message": str(entry.get("message") or "没存成功，稍后可以重试。"),
        })
    return out


def _disk_is_still_online(app: StudioApplication, disk_root: Path) -> bool:
    probe = getattr(app, "archive_volume_probe", None)
    online, _vid, _free = _probe_path_volume(disk_root, volume_probe=probe)
    return bool(online)


def _publish_no_overwrite(part_path: Path, target_path: Path) -> None:
    """Publish ``part_path`` to ``target_path`` without overwriting any existing entry."""
    try:
        os.link(part_path, target_path)
    except FileExistsError:
        raise
    except OSError as exc:
        if exc.errno not in _NO_HARDLINK_ERRNOS:
            raise
        # Filesystems without hardlinks (e.g. exFAT/FAT32): refuse if target exists.
        if target_path.exists() or target_path.is_symlink():
            raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(target_path)) from exc
        os.rename(part_path, target_path)
        return
    try:
        part_path.unlink(missing_ok=True)
    except OSError:
        # Target is already safely linked with verified bytes.
        pass


def _probe_disk_file(raw_path: str, disk_root: Path, manifest_dir: Path) -> bool:
    """Return True if raw_path points to an existing regular file on disk_root; raise OSError if disk unreadable."""
    st_root = os.stat(disk_root)
    if not stat.S_ISDIR(st_root.st_mode):
        raise OSError(errno.ENOTDIR, os.strerror(errno.ENOTDIR), str(disk_root))
    st_dir = os.stat(manifest_dir)
    if not stat.S_ISDIR(st_dir.st_mode):
        raise OSError(errno.ENOTDIR, os.strerror(errno.ENOTDIR), str(manifest_dir))

    candidates: list[Path] = []
    c_manifest = _safe_under_root(manifest_dir, raw_path)
    if c_manifest is not None:
        candidates.append(c_manifest)
    if "/" in raw_path:
        c_root = _safe_under_root(disk_root, raw_path)
        if c_root is not None and c_root not in candidates:
            candidates.append(c_root)

    for cand in candidates:
        try:
            st = os.lstat(cand)
        except (FileNotFoundError, NotADirectoryError):
            # Confirm disk and manifest directory are still online and readable.
            st_r2 = os.stat(disk_root)
            st_d2 = os.stat(manifest_dir)
            if not stat.S_ISDIR(st_r2.st_mode) or not stat.S_ISDIR(st_d2.st_mode):
                raise OSError(errno.ENOTDIR, os.strerror(errno.ENOTDIR), str(manifest_dir))
            continue
        if stat.S_ISREG(st.st_mode):
            return True
    return False


def _merge_manifest_bytes(
    src_bytes: bytes,
    dst_bytes: bytes,
    *,
    disk_root: Path | None = None,
    manifest_dir: Path | None = None,
) -> bytes | None:
    """Keep destination-only file entries and resolve path conflicts using actual files on disk."""
    try:
        src = json.loads(src_bytes.decode("utf-8"))
        dst = json.loads(dst_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(src, dict) or not isinstance(dst, dict):
        return None
    src_files = src.get("files")
    dst_files = dst.get("files")
    if not isinstance(src_files, list) or not isinstance(dst_files, list):
        return None

    def _key(row: JsonValue) -> str | None:
        if not isinstance(row, dict):
            return None
        aid = row.get("assetId") or row.get("asset_id")
        if isinstance(aid, str) and aid:
            return f"id:{aid}"
        p = row.get("path")
        if isinstance(p, str) and p:
            return f"path:{p}"
        return None

    out_files: list[JsonValue] = list(src_files)
    pos_by_key: dict[str, int] = {}
    for idx, row in enumerate(out_files):
        k = _key(row)
        if k is not None and k not in pos_by_key:
            pos_by_key[k] = idx
    changed = False
    dir_checked = False
    for row in dst_files:
        k = _key(row)
        if k is None:
            continue
        if k not in pos_by_key:
            pos_by_key[k] = len(out_files)
            out_files.append(row)
            changed = True
            continue
        src_row = out_files[pos_by_key[k]]
        if not isinstance(row, dict) or not isinstance(src_row, dict):
            continue
        src_path = src_row.get("path")
        dst_path = row.get("path")
        if isinstance(src_path, str) and isinstance(dst_path, str) and src_path != dst_path:
            if disk_root is None:
                raise OSError(errno.EIO, "disk root unavailable")
            mdir = manifest_dir if manifest_dir is not None else disk_root
            if not dir_checked:
                with os.scandir(mdir):
                    pass
                dir_checked = True
            src_exists = _probe_disk_file(src_path, disk_root, mdir)
            dst_exists = _probe_disk_file(dst_path, disk_root, mdir)
            if dst_exists and not src_exists:
                out_files[pos_by_key[k]] = row
                changed = True
    if not changed:
        return src_bytes
    merged = dict(src)
    merged["files"] = out_files
    return (json.dumps(merged, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _is_json_object(data: bytes) -> bool:
    try:
        return isinstance(json.loads(data.decode("utf-8")), dict)
    except (UnicodeDecodeError, ValueError):
        return False


def _keep_unreadable_manifest(path: Path, data: bytes) -> bool:
    """Put a damaged manifest aside under its own name; the same damage is kept only once."""
    kept = path.with_name(f"{path.stem}.broken-{hashlib.sha256(data).hexdigest()[:12]}{path.suffix}")
    try:
        if not os.path.lexists(kept):
            write_bytes_atomic(kept, data, random_temp=True, fsync=True, cleanup="error")
        return True
    except OSError as exc:
        LOGGER.warning("坏了的归档清单没能另存一份，先不动它：%s", type(exc).__name__)
        return False


def _copy_manifest_sidecar(
    local_root: Path,
    disk_root: Path,
    rel_path: str,
    *,
    app: StudioApplication | None = None,
) -> None:
    """Bring along sibling archive_manifest.json when present without dropping ext-only rows."""
    if app is not None and not _disk_is_still_online(app, disk_root):
        return
    try:
        st_root = os.stat(disk_root)
    except OSError:
        return
    if not stat.S_ISDIR(st_root.st_mode):
        return
    parent_rel = Path(rel_path).parent
    manifest_rel = (parent_rel / archive_batch.ARCHIVE_MANIFEST_FILENAME).as_posix()
    src = _safe_under_root(local_root, manifest_rel)
    if src is None or not src.is_file():
        return
    dst = _safe_under_root(disk_root, manifest_rel)
    if dst is None:
        return
    try:
        src_bytes = src.read_bytes()
    except OSError:
        return
    if not _is_json_object(src_bytes):
        LOGGER.warning("电脑上的归档清单读不懂，不往外接盘上写")
        return
    write_bytes = src_bytes
    dst_exists = False
    try:
        st_dst = os.lstat(dst)
        dst_exists = True
    except FileNotFoundError:
        dst_exists = False
    except OSError:
        # Cannot inspect destination manifest on disk -> leave untouched for next sync.
        return
    if dst_exists:
        if stat.S_ISLNK(st_dst.st_mode):
            return
        try:
            with os.scandir(dst.parent):
                pass
            dst_bytes = dst.read_bytes()
        except OSError:
            return
        if dst_bytes == src_bytes:
            return
        try:
            merged = _merge_manifest_bytes(src_bytes, dst_bytes, disk_root=disk_root, manifest_dir=dst.parent)
        except OSError:
            return
        if merged is not None:
            if merged == dst_bytes:
                return
            write_bytes = merged
        elif not _is_json_object(dst_bytes) and not _keep_unreadable_manifest(dst, dst_bytes):
            return
    if app is not None and not _disk_is_still_online(app, disk_root):
        return
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        write_bytes_atomic(dst, write_bytes, random_temp=True, fsync=True, cleanup="error")
    except OSError:
        # Sidecar copy errors do not invalidate a verified media replica;
        # disconnect errors are caught on the next file probe.
        pass


def _record_index_location(
    app: StudioApplication,
    *,
    asset_id: str,
    location_id: str,
    rel_path: str,
    sha256: str,
    verified_at: str,
    renamed: bool,
) -> None:
    """Append/update a verified external replica location inside index lock only."""
    idx_path = _index_path(app)
    with asset_library_index._locked(idx_path):
        try:
            raw = asset_library_index._read(idx_path)
            index = asset_library_index._upgrade(raw)
        except FileNotFoundError as exc:
            raise ReplicaError(503, "replica_unreadable", "素材索引不存在，没法记下第二份。") from exc
        except (asset_library_index.AssetIndexError, OSError, ValueError, TypeError) as exc:
            raise ReplicaError(503, "replica_unreadable", "素材索引读不到，没法记下第二份。") from exc

        existing = asset_library_index.get_asset(index, asset_id)
        if existing is None:
            return
        latest = existing["versions"][-1]
        locations = [dict(loc) for loc in (latest.get("locations") or []) if isinstance(loc, Mapping)]
        new_entry = {
            "path": rel_path,
            "locationId": location_id,
            "kind": "original",
            "verified": True,
            "sha256": sha256,
            "verifiedAt": verified_at,
            "renamed": bool(renamed),
        }
        updated_locations: list[JsonRecord] = []
        replaced = False
        for loc in locations:
            if loc.get("locationId") == location_id and loc.get("path") == rel_path:
                updated_locations.append({**loc, **new_entry})
                replaced = True
            else:
                updated_locations.append(loc)
        if not replaced:
            updated_locations.append(new_entry)
        payload = {**existing, "locations": updated_locations}
        working, changed = asset_library_index.upsert_asset(index, payload)
        if changed:
            asset_library_index._write(idx_path, working)


def _apply_pending_rename_in_index(
    app: StudioApplication,
    *,
    asset_id: str,
    location_id: str,
    old_rel: str,
    new_rel: str,
    sha256: str,
    verified_at: str,
) -> None:
    idx_path = _index_path(app)
    with asset_library_index._locked(idx_path):
        try:
            raw = asset_library_index._read(idx_path)
            index = asset_library_index._upgrade(raw)
        except FileNotFoundError:
            return
        except (asset_library_index.AssetIndexError, OSError, ValueError, TypeError) as exc:
            raise ReplicaError(503, "replica_unreadable", "素材索引读不到，改名进度没写回。") from exc
        existing = asset_library_index.get_asset(index, asset_id)
        if existing is None:
            return
        latest = existing["versions"][-1]
        updated_locations: list[JsonRecord] = []
        touched = False
        for loc in latest.get("locations") or []:
            if not isinstance(loc, Mapping):
                continue
            item = dict(loc)
            if (
                item.get("locationId") == location_id
                and item.get("path") == old_rel
                and item.get("pendingPath") == new_rel
            ):
                item["path"] = new_rel
                item.pop("pendingPath", None)
                item["verified"] = True
                item["sha256"] = sha256
                item["verifiedAt"] = verified_at
                touched = True
            updated_locations.append(item)
        if not touched:
            return
        payload = {**existing, "locations": updated_locations}
        working, changed = asset_library_index.upsert_asset(index, payload)
        if changed:
            asset_library_index._write(idx_path, working)


def _ledger_key(asset_id: str, rel_path: str) -> str:
    return f"{asset_id}:{rel_path}"


def _reconcile_pending_paths(
    app: StudioApplication,
    location_id: str,
    disk_root: Path,
    ledger: JsonRecord,
    *,
    should_stop: Callable[[], bool] | None = None,
) -> list[dict[str, str]]:
    """Apply ``locations[].pendingPath`` renames once the disk is back online."""
    index = _load_index(app)
    failed: list[dict[str, str]] = []
    ledger_dirty = False
    entries: JsonRecord = ledger["entries"]

    for asset in index.get("assets") or ():
        if should_stop is not None and should_stop():
            break
        if not isinstance(asset, Mapping):
            continue
        aid = _asset_id(asset)
        latest = _latest_version(asset)
        for loc in latest.get("locations") or ():
            if not isinstance(loc, Mapping):
                continue
            if loc.get("locationId") != location_id:
                continue
            pending = loc.get("pendingPath")
            if not isinstance(pending, str) or not pending.strip():
                continue
            old_rel = str(loc.get("path") or "").strip()
            new_rel = pending.strip()
            expected_sha = str(loc.get("sha256") or latest.get("sha256") or "").strip()
            title = _asset_title(asset, new_rel)

            old_path = _safe_under_root(disk_root, old_rel)
            new_path = _safe_under_root(disk_root, new_rel)
            if old_path is None or new_path is None or not _SHA256_RE.fullmatch(expected_sha):
                failed.append({
                    "assetId": aid,
                    "title": title,
                    "code": "target_conflict",
                    "message": "改名路径不合规，没有动盘上的文件。",
                })
                continue

            if new_path.exists() or new_path.is_symlink():
                if new_path.is_symlink() or not new_path.is_file():
                    failed.append({
                        "assetId": aid,
                        "title": title,
                        "code": "target_conflict",
                        "message": "外接盘新名字的位置已经被别的占用，没有覆盖。",
                    })
                    continue
                try:
                    existing_sha = _file_sha256_streaming(new_path, should_stop=should_stop)
                except OSError as exc:
                    if _is_disconnect(exc):
                        return failed
                    failed.append({
                        "assetId": aid,
                        "title": title,
                        "code": "target_unreadable",
                        "message": "外接盘上的新文件读不到，没有改名。",
                    })
                    continue
                if existing_sha is None:
                    return failed
                if existing_sha != expected_sha:
                    failed.append({
                        "assetId": aid,
                        "title": title,
                        "code": "target_conflict",
                        "message": "外接盘新名字已经有内容不同的文件，没有覆盖。",
                    })
                    continue
            else:
                if not old_path.is_file() or old_path.is_symlink():
                    failed.append({
                        "assetId": aid,
                        "title": title,
                        "code": "source_missing",
                        "message": "外接盘上没找到改名前的文件。",
                    })
                    continue
                try:
                    old_sha = _file_sha256_streaming(old_path, should_stop=should_stop)
                except OSError as exc:
                    if _is_disconnect(exc):
                        return failed
                    failed.append({
                        "assetId": aid,
                        "title": title,
                        "code": "target_unreadable",
                        "message": "外接盘上的旧文件读不到，没有改名。",
                    })
                    continue
                if old_sha is None:
                    return failed
                if old_sha != expected_sha:
                    failed.append({
                        "assetId": aid,
                        "title": title,
                        "code": "checksum_mismatch",
                        "message": "外接盘上的旧文件内容变了，没有改名。",
                    })
                    continue
                try:
                    new_path.parent.mkdir(parents=True, exist_ok=True)
                    _publish_no_overwrite(old_path, new_path)
                    verify_sha = _file_sha256_streaming(new_path, should_stop=should_stop)
                except FileExistsError:
                    failed.append({
                        "assetId": aid,
                        "title": title,
                        "code": "target_conflict",
                        "message": "外接盘新名字已经有文件，没有覆盖。",
                    })
                    continue
                except OSError as exc:
                    if _is_disconnect(exc):
                        return failed
                    failed.append({
                        "assetId": aid,
                        "title": title,
                        "code": "rename_failed",
                        "message": "外接盘上改名没成功，稍后重试。",
                    })
                    continue
                if verify_sha is None:
                    return failed
                if verify_sha != expected_sha:
                    failed.append({
                        "assetId": aid,
                        "title": title,
                        "code": "checksum_mismatch",
                        "message": "改名后读回指纹对不上。",
                    })
                    continue

            now = _now_iso()
            _apply_pending_rename_in_index(
                app,
                asset_id=aid,
                location_id=location_id,
                old_rel=old_rel,
                new_rel=new_rel,
                sha256=expected_sha,
                verified_at=now,
            )
            old_key = _ledger_key(aid, old_rel)
            if old_key in entries:
                old_entry = dict(entries.pop(old_key))
                old_entry["relPath"] = new_rel
                old_entry["writtenAt"] = now
                entries[_ledger_key(aid, new_rel)] = old_entry
                ledger_dirty = True

    if ledger_dirty:
        _write_ledger(app, location_id, ledger)
    return failed


def _reconcile_undone_batches(app: StudioApplication, location_id: str, disk_root: Path, ledger: JsonRecord) -> None:
    """Delete external replicas whose archive batch was undone, ONLY if in ledger and unchanged."""
    try:
        batches_root = archive_batch._store_root(app)
    except archive_batch.ArchiveBatchError:
        return
    undos_dir = batches_root / "undos"
    if not undos_dir.exists():
        return
    try:
        undo_files = sorted(p for p in undos_dir.iterdir() if p.suffix == ".json")
    except OSError:
        return

    processed_undos: dict[str, int] = ledger.setdefault("processedUndos", {})
    undone_batch_ids: set[str] = set()
    undone_asset_paths: set[tuple[str, str]] = set()
    newly_processed: dict[str, int] = {}
    for path in undo_files:
        if path.is_symlink():
            continue
        try:
            mtime_ns = path.stat().st_mtime_ns
        except OSError:
            continue
        if processed_undos.get(path.name) == mtime_ns:
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            LOGGER.warning("archive_replica skipped unreadable undo record")
            continue
        if not isinstance(data, Mapping) or data.get("phase") != "undone":
            continue
        newly_processed[path.name] = mtime_ns
        batch_id = str(data.get("batch_id") or "").strip()
        if batch_id:
            undone_batch_ids.add(batch_id)
        receipt_id = str(data.get("receipt_id") or path.stem).strip()
        if receipt_id and _SAFE_BATCH_ID_RE.fullmatch(receipt_id):
            receipt_path = batches_root / "receipts" / f"{receipt_id}.json"
            if receipt_path.is_file() and not receipt_path.is_symlink():
                try:
                    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
                    if isinstance(receipt, Mapping):
                        for item in receipt.get("copied_files") or ():
                            if isinstance(item, Mapping) and item.get("asset_id") and item.get("relative_path"):
                                undone_asset_paths.add((str(item["asset_id"]), str(item["relative_path"])))
                except (OSError, ValueError):
                    pass

    if not newly_processed:
        return

    entries: JsonRecord = ledger["entries"]
    dirty = False
    disconnected = False
    for key in list(entries.keys()):
        entry = entries.get(key)
        if not isinstance(entry, Mapping):
            continue
        if entry.get("adopted") is True:
            # Never auto-delete a file we did not write ourselves.
            continue
        bid = str(entry.get("batchId") or "")
        aid = str(entry.get("assetId") or "")
        rel_path = str(entry.get("relPath") or "")
        if bid:
            if bid not in undone_batch_ids:
                continue
        elif (aid, rel_path) not in undone_asset_paths:
            continue
        expected_sha = str(entry.get("sha256") or "")
        target = _safe_under_root(disk_root, rel_path)
        if target is None or not _SHA256_RE.fullmatch(expected_sha):
            continue
        if not target.exists() and not target.is_symlink():
            entries.pop(key, None)
            dirty = True
            continue
        if target.is_symlink() or not target.is_file():
            continue
        try:
            actual_sha = _file_sha256_streaming(target)
        except OSError as exc:
            if _is_disconnect(exc):
                disconnected = True
                break
            continue
        if actual_sha != expected_sha:
            # File on disk changed after we wrote it: never delete.
            continue
        try:
            target.unlink(missing_ok=True)
        except OSError as exc:
            if _is_disconnect(exc):
                disconnected = True
                break
            continue
        entries.pop(key, None)
        dirty = True

    if not disconnected:
        processed_undos.update(newly_processed)
        dirty = True

    if dirty:
        _write_ledger(app, location_id, ledger)


def _copy_to_part_and_verify(
    app: StudioApplication,
    *,
    source_path: Path,
    target_path: Path,
    part_path: Path,
    disk_root: Path,
    expected_sha: str,
    expected_size: int,
    should_stop: Callable[[], bool] | None,
    after_write_hook: Callable[[str, Path], None] | None,
    asset_id: str,
) -> tuple[str, str | None]:
    """Copy source -> part_path, fsync, read back SHA-256.

    Returns ``(status, digest_or_error)`` where status is one of:
    - ``"ok"`` (digest is verified sha256)
    - ``"stopped"``
    - ``"disconnected"`` (part file intentionally preserved)
    - ``"no_space"``
    - ``"checksum_mismatch"``
    - ``"copy_failed"``
    """
    try:
        target_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        if exc.errno == errno.ENOSPC:
            return "no_space", None
        if _is_disconnect(exc) or not _disk_is_still_online(app, disk_root):
            return "disconnected", None
        return "copy_failed", "目标文件夹创建不了。"

    try:
        with source_path.open("rb") as src_fh:
            fd = os.open(part_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
            try:
                with os.fdopen(fd, "wb") as dst_fh:
                    _disable_file_cache(dst_fh.fileno(), flush_write=False)
                    while True:
                        if should_stop is not None and should_stop():
                            dst_fh.flush()
                            _disable_file_cache(dst_fh.fileno(), flush_write=True)
                            return "stopped", None
                        chunk = src_fh.read(_COPY_CHUNK_SIZE)
                        if not chunk:
                            break
                        dst_fh.write(chunk)
                    dst_fh.flush()
                    _disable_file_cache(dst_fh.fileno(), flush_write=True)
            except BaseException:
                raise
    except OSError as exc:
        if exc.errno == errno.ENOSPC:
            try:
                part_path.unlink(missing_ok=True)
            except OSError:
                pass
            return "no_space", None
        if _is_disconnect(exc) or isinstance(exc, FileNotFoundError) and not _disk_is_still_online(app, disk_root):
            # Keep .part intact on unplug; after replug, this file is rewritten from scratch (not appended).
            return "disconnected", None
        return "copy_failed", "复制没有完成，稍后重试。"

    if after_write_hook is not None:
        after_write_hook(asset_id, part_path)

    # Re-read the written bytes directly from disk (bypassing page cache) to verify integrity.
    try:
        st = part_path.stat()
        if expected_size > 0 and st.st_size != expected_size:
            return "checksum_mismatch", "存完读回的大小对不上，没有算数。"
        readback_sha = _file_sha256_streaming(part_path, should_stop=should_stop, bypass_cache=True)
    except OSError as exc:
        if _is_disconnect(exc) or isinstance(exc, FileNotFoundError) and not _disk_is_still_online(app, disk_root):
            return "disconnected", None
        return "copy_failed", "存完读回时失败了，没有算数。"

    if readback_sha is None:
        return "stopped", None
    if readback_sha != expected_sha:
        try:
            part_path.unlink(missing_ok=True)
        except OSError:
            pass
        return "checksum_mismatch", "存完读回来的指纹对不上，没有算数。"
    return "ok", readback_sha


def _sync_replicas_locked(
    app: StudioApplication,
    *,
    location_id: str | None = None,
    should_stop: Callable[[], bool] | None = None,
    skip_failed_keys: set[tuple[str, str, str]] | None = None,
    _after_write_hook: Callable[[str, Path], None] | None = None,
    _per_item_hook: Callable[[int, Mapping[str, JsonValue]], None] | None = None,
) -> JsonRecord:
    loc_info = _load_locations(app)
    disk = _select_disk(loc_info, location_id=location_id)
    if disk is None:
        _update_state(app, lambda s: s.update({
            "state": "no_disk",
            "diskId": None,
            "done": 0,
            "total": 0,
            "bytesDone": 0,
            "bytesTotal": 0,
            "currentTitle": None,
            "failed": [],
            "shortBytes": 0,
        }))
        return {"state": "no_disk", "copied": 0, "failed": [], "remaining": 0, "shortBytes": 0}

    disk_id = str(disk.get("id") or "")
    if disk.get("volumeChanged"):
        _update_state(app, lambda s: s.update({
            "state": "waiting",
            "diskId": disk_id,
            "currentTitle": None,
            "shortBytes": 0,
        }))
        raise ReplicaError(409, "volume_changed", f"插着的那块盘不是「{disk.get('label') or '外接盘'}」，一个字节都没写。")

    if not disk.get("online"):
        index = _load_index(app)
        missing, missing_bytes, total_local, done_count, done_bytes = _collect_replica_plan(index, loc_info)
        _update_state(app, lambda s: s.update({
            "state": "waiting",
            "diskId": disk_id,
            "done": done_count,
            "total": total_local,
            "bytesDone": done_bytes,
            "bytesTotal": done_bytes + missing_bytes,
            "currentTitle": None,
            "shortBytes": 0,
        }))
        return {"state": "waiting", "copied": 0, "failed": [], "remaining": len(missing), "shortBytes": 0}

    disk_root = resolve_archive_location_path(app, disk_id)
    if disk_root is None:
        # Re-check whether volume changed between resolve_locations and resolve_archive_location_path.
        fresh_loc = _load_locations(app)
        fresh_disk = _select_disk(fresh_loc, location_id=disk_id)
        if fresh_disk and fresh_disk.get("volumeChanged"):
            raise ReplicaError(409, "volume_changed", f"插着的那块盘不是「{fresh_disk.get('label') or '外接盘'}」，一个字节都没写。")
        return {"state": "waiting", "copied": 0, "failed": [], "remaining": 0, "shortBytes": 0}

    ledger = _read_ledger(app, disk_id)
    ledger_entries: JsonRecord = ledger["entries"]

    # Step 1: apply any pendingPath renames from F07 and clean up undone batches.
    pending_failures = _reconcile_pending_paths(app, disk_id, disk_root, ledger, should_stop=should_stop)
    _reconcile_undone_batches(app, disk_id, disk_root, ledger)

    # Step 2: compute missing list after reconciliation.
    loc_info = _load_locations(app)
    index = _load_index(app)
    missing, missing_bytes, total_local, done_count, done_bytes = _collect_replica_plan(index, loc_info)

    # Filter out previously-failed entries when running automatically without retry_failed.
    if skip_failed_keys:
        work_items = [
            item for item in missing
            if (item["assetId"], item["sha256"], disk_id) not in skip_failed_keys
        ]
    else:
        work_items = list(missing)

    local_root = _local_root(app)
    bytes_total = done_bytes + missing_bytes
    copied = 0
    failed_entries: list[JsonRecord] = list(pending_failures)
    stopped_paused = False
    stopped_offline = False
    short_bytes = 0

    def _is_paused() -> bool:
        try:
            return bool(_read_state(app).get("paused"))
        except ReplicaError:
            return False

    def _should_abort() -> bool:
        if should_stop is not None and should_stop():
            return True
        return _is_paused()

    _update_state(app, lambda s: s.update({
        "state": "copying" if work_items else ("failed" if failed_entries else "done"),
        "diskId": disk_id,
        "done": done_count,
        "total": total_local,
        "bytesDone": done_bytes,
        "bytesTotal": bytes_total,
        "currentTitle": work_items[0]["title"] if work_items else None,
        "failed": failed_entries,
        "shortBytes": 0,
    }))

    for idx, item in enumerate(work_items):
        if _should_abort():
            stopped_paused = True
            break

        # Re-verify disk identity and online state before every single file.
        live_info = _load_locations(app)
        live_disk = _select_disk(live_info, location_id=disk_id)
        if live_disk is None:
            stopped_offline = True
            break
        if live_disk.get("volumeChanged"):
            _update_state(app, lambda s: s.update({
                "state": "waiting",
                "diskId": disk_id,
                "currentTitle": None,
                "failed": failed_entries,
                "shortBytes": 0,
            }))
            raise ReplicaError(409, "volume_changed", f"插着的那块盘不是「{live_disk.get('label') or '外接盘'}」，一个字节都没写。")
        if not live_disk.get("online"):
            stopped_offline = True
            break
        live_root = resolve_archive_location_path(app, disk_id)
        if live_root is None:
            stopped_offline = True
            break

        aid = item["assetId"]
        rel_path = item["relPath"]
        expected_sha = item["sha256"]
        expected_size = int(item["size"])
        title = item["title"]

        _update_state(app, lambda s, t=title, d=done_count, bd=done_bytes: s.update({
            "state": "copying",
            "diskId": disk_id,
            "done": d,
            "total": total_local,
            "bytesDone": bd,
            "bytesTotal": bytes_total,
            "currentTitle": t,
            "failed": failed_entries,
            "shortBytes": 0,
        }))

        target_path = _safe_under_root(live_root, rel_path)
        source_path = _safe_under_root(local_root, rel_path)
        if target_path is None or source_path is None or not _SHA256_RE.fullmatch(expected_sha):
            failed_entries.append({
                "assetId": aid,
                "title": title,
                "code": "invalid_path",
                "message": "文件路径或指纹不对，没有复制。",
                "sha256": expected_sha,
                "diskId": disk_id,
            })
            continue

        # Check existing destination file before touching disk.
        if target_path.exists() or target_path.is_symlink():
            if target_path.is_symlink() or not target_path.is_file():
                failed_entries.append({
                    "assetId": aid,
                    "title": title,
                    "code": "target_conflict",
                    "message": "盘上已经有同名项目，没有覆盖。",
                    "sha256": expected_sha,
                    "diskId": disk_id,
                })
                continue
            try:
                existing_sha = _file_sha256_streaming(target_path, should_stop=_should_abort)
            except OSError as exc:
                if _is_disconnect(exc) or not _disk_is_still_online(app, live_root):
                    stopped_offline = True
                    break
                failed_entries.append({
                    "assetId": aid,
                    "title": title,
                    "code": "target_unreadable",
                    "message": "盘上同名文件读不到，没有覆盖。",
                    "sha256": expected_sha,
                    "diskId": disk_id,
                })
                continue
            if existing_sha is None:
                stopped_paused = True
                break
            if existing_sha == expected_sha:
                # Identical content already present: adopt without rewriting.
                _copy_manifest_sidecar(local_root, live_root, rel_path, app=app)
                now = _now_iso()
                ledger_entries[_ledger_key(aid, rel_path)] = {
                    "assetId": aid,
                    "version": item["version"],
                    "sha256": existing_sha,
                    "size": expected_size,
                    "relPath": rel_path,
                    "batchId": item["batchId"],
                    "writtenAt": now,
                    "adopted": True,
                }
                _write_ledger(app, disk_id, ledger)
                _record_index_location(
                    app,
                    asset_id=aid,
                    location_id=disk_id,
                    rel_path=rel_path,
                    sha256=existing_sha,
                    verified_at=now,
                    renamed=item["renamed"],
                )
                copied += 1
                done_count += 1
                done_bytes += expected_size
                if _per_item_hook is not None:
                    _per_item_hook(idx, item)
                continue
            failed_entries.append({
                "assetId": aid,
                "title": title,
                "code": "target_conflict",
                "message": "盘上已经有同名但内容不同的文件，没有覆盖。",
                "sha256": expected_sha,
                "diskId": disk_id,
            })
            continue

        # Ensure source file exists and check available space.
        if not source_path.is_file() or source_path.is_symlink():
            failed_entries.append({
                "assetId": aid,
                "title": title,
                "code": "source_missing",
                "message": "电脑上没找到这份原片，没法存第二份。",
                "sha256": expected_sha,
                "diskId": disk_id,
            })
            continue
        try:
            actual_source_size = source_path.stat().st_size
        except OSError:
            failed_entries.append({
                "assetId": aid,
                "title": title,
                "code": "source_unreadable",
                "message": "电脑上这份原片读不到，没法存第二份。",
                "sha256": expected_sha,
                "diskId": disk_id,
            })
            continue
        need_bytes = max(expected_size, actual_source_size)
        avail = live_disk.get("availableBytes")
        if isinstance(avail, int) and avail < need_bytes:
            short_bytes = max(short_bytes, need_bytes - avail)
            break

        # Copy to <relPath>.part-<8 hex>, fsync, and read back SHA-256.
        part_path = target_path.with_name(f"{target_path.name}.part-{expected_sha[:8]}")
        status, result_val = _copy_to_part_and_verify(
            app,
            source_path=source_path,
            target_path=target_path,
            part_path=part_path,
            disk_root=live_root,
            expected_sha=expected_sha,
            expected_size=actual_source_size,
            should_stop=_should_abort,
            after_write_hook=_after_write_hook,
            asset_id=aid,
        )
        if status == "stopped":
            stopped_paused = True
            break
        if status == "disconnected":
            stopped_offline = True
            break
        if status == "no_space":
            short_bytes = max(short_bytes, max(1, need_bytes - (avail if isinstance(avail, int) else 0)))
            break
        if status != "ok" or result_val is None:
            failed_entries.append({
                "assetId": aid,
                "title": title,
                "code": status,
                "message": result_val or "没存成功，没有算数。",
                "sha256": expected_sha,
                "diskId": disk_id,
            })
            continue

        # Publish without overwriting any existing file.
        try:
            _publish_no_overwrite(part_path, target_path)
        except FileExistsError:
            failed_entries.append({
                "assetId": aid,
                "title": title,
                "code": "target_conflict",
                "message": "盘上刚出现了同名文件，没有覆盖。",
                "sha256": expected_sha,
                "diskId": disk_id,
            })
            continue
        except OSError as exc:
            if exc.errno == errno.ENOSPC:
                short_bytes = max(short_bytes, max(1, need_bytes - (avail if isinstance(avail, int) else 0)))
                break
            if _is_disconnect(exc) or not _disk_is_still_online(app, live_root):
                stopped_offline = True
                break
            failed_entries.append({
                "assetId": aid,
                "title": title,
                "code": "publish_failed",
                "message": "改成正式名时没成功，稍后重试。",
                "sha256": expected_sha,
                "diskId": disk_id,
            })
            continue

        _copy_manifest_sidecar(local_root, live_root, rel_path, app=app)
        now = _now_iso()
        ledger_entries[_ledger_key(aid, rel_path)] = {
            "assetId": aid,
            "version": item["version"],
            "sha256": result_val,
            "size": actual_source_size,
            "relPath": rel_path,
            "batchId": item["batchId"],
            "writtenAt": now,
            "adopted": False,
        }
        _write_ledger(app, disk_id, ledger)
        _record_index_location(
            app,
            asset_id=aid,
            location_id=disk_id,
            rel_path=rel_path,
            sha256=result_val,
            verified_at=now,
            renamed=item["renamed"],
        )

        copied += 1
        done_count += 1
        done_bytes += actual_source_size
        if _per_item_hook is not None:
            _per_item_hook(idx, item)

    # Recompute remaining directly from index + disk configuration.
    final_missing = _collect_replica_plan(_load_index(app), _load_locations(app))
    rem_items, rem_bytes, final_total, final_done, final_done_bytes = final_missing
    remaining = len(rem_items)

    if short_bytes > 0:
        final_state = "no_space"
    elif stopped_paused:
        final_state = "paused"
    elif stopped_offline:
        final_state = "waiting"
    elif failed_entries:
        final_state = "failed"
    elif remaining == 0:
        final_state = "done"
    else:
        final_state = "waiting"

    _update_state(app, lambda s: s.update({
        "state": final_state,
        "diskId": disk_id,
        "done": final_done,
        "total": final_total,
        "bytesDone": final_done_bytes,
        "bytesTotal": final_done_bytes + rem_bytes,
        "currentTitle": None,
        "failed": failed_entries,
        "retryFailed": False,
        "shortBytes": short_bytes,
    }))

    return {
        "state": final_state,
        "copied": copied,
        "failed": _public_failed(failed_entries),
        "remaining": remaining,
        "shortBytes": short_bytes,
    }


def sync_replicas(
    app: StudioApplication,
    *,
    location_id: str | None = None,
    should_stop: Callable[[], bool] | None = None,
    _after_write_hook: Callable[[str, Path], None] | None = None,
    _per_item_hook: Callable[[int, Mapping[str, JsonValue]], None] | None = None,
    _skip_failed_keys: set[tuple[str, str, str]] | None = None,
) -> JsonRecord:
    """Copy missing verified local originals to the registered external disk."""
    _ensure_replica_dir(app)
    fd = _try_acquire_flock(_sync_lock_path(app))
    if fd is None:
        # Another thread or process is already syncing this state_dir.
        st = _read_state(app)
        rem = max(0, int(st.get("total") or 0) - int(st.get("done") or 0))
        return {
            "state": "copying",
            "copied": 0,
            "failed": _public_failed(list(st.get("failed") or [])),
            "remaining": rem,
            "shortBytes": int(st.get("shortBytes") or 0),
        }
    try:
        return _sync_replicas_locked(
            app,
            location_id=location_id,
            should_stop=should_stop,
            skip_failed_keys=_skip_failed_keys,
            _after_write_hook=_after_write_hook,
            _per_item_hook=_per_item_hook,
        )
    finally:
        _release_flock(fd)


def replica_status(app: StudioApplication) -> ReplicaStatus:
    """Return honest replica sync status without hiding unreadable state."""
    loc_info = _load_locations(app)
    index = _load_index(app)
    saved = _read_state(app)
    disk = _select_disk(loc_info)
    missing, missing_bytes, total_local, done_count, done_bytes = _collect_replica_plan(index, loc_info)
    bytes_total = done_bytes + missing_bytes
    checked_at = _now_iso()

    if disk is None:
        return {
            "state": "no_disk",
            "disk": None,
            "done": done_count,
            "total": total_local,
            "bytesDone": done_bytes,
            "bytesTotal": bytes_total,
            "currentTitle": None,
            "failed": [],
            "shortBytes": 0,
            "checkedAt": checked_at,
        }

    disk_summary = _disk_summary(disk)
    busy = _is_lock_busy(_sync_lock_path(app))
    failed_list = _public_failed(list(saved.get("failed") or []))
    short_bytes = int(saved.get("shortBytes") or 0)

    if busy:
        state: Literal["copying", "paused", "waiting", "no_space", "failed", "done"] = "copying"
        current_title = saved.get("currentTitle")
    elif saved.get("paused"):
        state = "paused"
        current_title = None
    elif disk.get("volumeChanged") or not disk.get("online"):
        state = "waiting"
        current_title = None
    elif saved.get("state") == "no_space" and short_bytes > 0 and missing:
        state = "no_space"
        current_title = None
    elif isinstance(disk.get("availableBytes"), int) and missing and disk["availableBytes"] < missing[0]["size"]:
        state = "no_space"
        short_bytes = max(short_bytes, missing[0]["size"] - disk["availableBytes"])
        current_title = None
    elif failed_list and missing:
        state = "failed"
        current_title = None
    elif not missing:
        state = "done"
        current_title = None
        short_bytes = 0
    else:
        state = "waiting"
        current_title = None

    return {
        "state": state,
        "disk": disk_summary,
        "done": done_count,
        "total": total_local,
        "bytesDone": done_bytes,
        "bytesTotal": bytes_total,
        "currentTitle": current_title,
        "failed": failed_list,
        "shortBytes": short_bytes,
        "checkedAt": checked_at,
    }


def stop_replicas(app: StudioApplication) -> ReplicaStatus:
    """Pause automatic replication cleanly between files."""
    _update_state(app, lambda s: s.update({
        "paused": True,
        "state": "paused",
        "currentTitle": None,
        "wakeNonce": int(s.get("wakeNonce") or 0) + 1,
    }))
    return replica_status(app)


def start_replicas(app: StudioApplication, *, retry_failed: bool = False) -> ReplicaStatus:
    """Resume automatic replication and optionally clear previous failures."""
    if type(retry_failed) is not bool:
        raise ReplicaError(422, "invalid_parameters", "重试参数必须是布尔值。")

    def _mutate(s: JsonRecord) -> None:
        s["paused"] = False
        s["shortBytes"] = 0
        s["wakeNonce"] = int(s.get("wakeNonce") or 0) + 1
        if retry_failed:
            s["failed"] = []
            s["retryFailed"] = True
        if s.get("state") == "paused":
            s["state"] = "waiting"

    _update_state(app, _mutate)
    return replica_status(app)


def pick_archive_target(
    app: StudioApplication,
    needed_bytes: int,
    *,
    local_needed_bytes: int | None = None,
) -> JsonRecord:
    """Pick where a new archive batch fits: local (``None``) first, else online external disk."""
    need = max(0, int(needed_bytes))
    local_need = need if local_needed_bytes is None else max(0, int(local_needed_bytes))
    try:
        loc_info = _load_locations(app)
    except ReplicaError as exc:
        LOGGER.warning("pick_archive_target 外接盘位置读不到，改量本机空间: %s (%s)", exc.code, exc.message)
        usage_fn = getattr(app, "disk_usage", None)
        if not callable(usage_fn):
            usage_fn = shutil.disk_usage
        probe = _local_root(app)
        while not probe.exists() and probe.parent != probe:
            probe = probe.parent
        try:
            usage = usage_fn(probe)
            local_avail = int(usage.free if hasattr(usage, "free") else usage[2])
        except (OSError, TypeError, ValueError, IndexError) as disk_exc:
            LOGGER.warning("pick_archive_target 本机剩余空间也读不到: %s", disk_exc)
            raise ReplicaError(503, "replica_unreadable", "外接盘的位置读不到，这台电脑也放不下了") from exc
        if local_avail >= local_need:
            return {"locationId": None, "label": "这台电脑", "shortBytes": 0}
        raise ReplicaError(503, "replica_unreadable", "外接盘的位置读不到，这台电脑也放不下了") from exc
    local_meta = loc_info.get("local") or {}
    local_label = str(local_meta.get("label") or "这台电脑")
    local_avail = local_meta.get("availableBytes")
    if local_meta.get("online") and isinstance(local_avail, int) and local_avail >= local_need:
        return {"locationId": None, "label": local_label, "shortBytes": 0}

    shortfalls: list[tuple[int, str]] = []
    if local_meta.get("online") and isinstance(local_avail, int):
        shortfalls.append((local_need - local_avail, local_label))

    local_volume_id = str(local_meta.get("volumeId") or "")
    for disk in loc_info.get("locations") or ():
        if not disk.get("online") or disk.get("volumeChanged"):
            continue
        vid = str(disk.get("volumeId") or "")
        if local_volume_id and vid and vid == local_volume_id:
            continue
        avail = disk.get("availableBytes")
        label = str(disk.get("label") or "外接盘")
        if isinstance(avail, int):
            if avail >= need:
                return {"locationId": str(disk.get("id") or ""), "label": label, "shortBytes": 0}
            shortfalls.append((need - avail, label))

    if not shortfalls:
        raise ReplicaError(503, "replica_unreadable", "电脑和外接盘的剩余空间都读不到。")
    min_short, best_label = min(shortfalls, key=lambda pair: pair[0])
    return {"locationId": None, "label": best_label, "shortBytes": int(min_short)}


def _stat_sig(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _dir_json_sig(directory: Path) -> tuple[tuple[str, int, int], ...]:
    try:
        if not directory.exists():
            return ()
        items: list[tuple[str, int, int]] = []
        for entry in sorted(directory.iterdir(), key=lambda p: p.name):
            if entry.suffix != ".json" or entry.is_symlink():
                continue
            try:
                st = entry.stat()
                items.append((entry.name, st.st_mtime_ns, st.st_size))
            except OSError:
                continue
        return tuple(items)
    except OSError:
        return ()


def _disk_sig_from_locations(loc_info: Mapping[str, JsonValue] | None) -> tuple[JsonValue, ...]:
    if not isinstance(loc_info, Mapping):
        return ()
    local_meta = loc_info.get("local") or {}
    ext_items = tuple(
        (
            str(d.get("id") or ""),
            bool(d.get("online")),
            bool(d.get("volumeChanged")),
            str(d.get("volumeId") or ""),
        )
        for d in (loc_info.get("locations") or ())
    )
    return (bool(local_meta.get("online")), str(local_meta.get("volumeId") or ""), ext_items)


def _rename_journals_sig(app: StudioApplication) -> tuple[tuple[str, int, int], ...]:
    try:
        return _dir_json_sig(_state_dir(app) / "archive-renames")
    except ReplicaError:
        return ()


def _tick_signature(
    app: StudioApplication,
    loc_info: Mapping[str, JsonValue] | None = None,
) -> tuple[JsonValue, ...]:
    idx_sig = _stat_sig(_index_path(app))
    state_sig = _stat_sig(_state_file_path(app))
    try:
        batches_root = archive_batch._store_root(app)
        journals_sig = _dir_json_sig(batches_root / "journals")
        undos_sig = _dir_json_sig(batches_root / "undos")
    except archive_batch.ArchiveBatchError:
        journals_sig = ()
        undos_sig = ()
    renames_sig = _rename_journals_sig(app)
    disk_sig = _disk_sig_from_locations(loc_info)
    return (idx_sig, journals_sig, undos_sig, renames_sig, state_sig, disk_sig)


def _resume_unfinished_batches(
    app: StudioApplication,
    *,
    failed_resumes: dict[str, tuple[int, tuple[JsonValue, ...]]] | None = None,
    disk_sig: tuple[JsonValue, ...] = (),
) -> bool:
    """Resume unfinished archive batches that are not locked.

    Returns ``True`` if any batch was busy (so the watcher re-checks next tick).
    """
    try:
        journals_dir = archive_batch._store_root(app) / "journals"
    except archive_batch.ArchiveBatchError:
        return False
    if not journals_dir.exists():
        return False
    try:
        files = sorted(p for p in journals_dir.iterdir() if p.suffix == ".json")
    except OSError:
        return False

    had_busy = False
    for path in files:
        if path.is_symlink():
            continue
        batch_id = path.stem
        if not _SAFE_BATCH_ID_RE.fullmatch(batch_id):
            continue
        try:
            mtime_ns = path.stat().st_mtime_ns
        except OSError:
            continue
        fail_key = (mtime_ns, disk_sig)
        if failed_resumes is not None and failed_resumes.get(batch_id) == fail_key:
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            if failed_resumes is not None:
                failed_resumes[batch_id] = fail_key
            continue
        if not isinstance(data, Mapping):
            continue
        state = str(data.get("state") or "")
        if state in {"published", "undone", "done"}:
            if failed_resumes is not None:
                failed_resumes.pop(batch_id, None)
            continue
        media_root = getattr(app, "media_root", None)
        try:
            archive_batch.resume_archive(batch_id, app=app, local_root=media_root)
            if failed_resumes is not None:
                failed_resumes.pop(batch_id, None)
        except archive_batch.ArchiveBatchError as exc:
            if exc.code == "batch_busy":
                had_busy = True
                continue
            if failed_resumes is not None:
                try:
                    post_mtime = path.stat().st_mtime_ns
                except OSError:
                    post_mtime = mtime_ns
                failed_resumes[batch_id] = (post_mtime, disk_sig)
            if exc.code in _RETRYABLE_BATCH_CODES:
                continue
            LOGGER.warning("archive_boot resume skipped batch=%s code=%s", batch_id, exc.code)
        except Exception:
            if failed_resumes is not None:
                try:
                    post_mtime = path.stat().st_mtime_ns
                except OSError:
                    post_mtime = mtime_ns
                failed_resumes[batch_id] = (post_mtime, disk_sig)
            LOGGER.exception("archive_boot resume failed batch=%s", batch_id)
    return had_busy


def _skip_failed_set(state: Mapping[str, JsonValue]) -> set[tuple[str, str, str]]:
    if state.get("retryFailed"):
        return set()
    out: set[tuple[str, str, str]] = set()
    for entry in state.get("failed") or ():
        if not isinstance(entry, Mapping):
            continue
        aid = str(entry.get("assetId") or "")
        sha = str(entry.get("sha256") or "")
        did = str(entry.get("diskId") or "")
        if aid and sha and did:
            out.add((aid, sha, did))
    return out


def _watcher_poll_interval(app: StudioApplication) -> float:
    raw = getattr(app, "replica_poll_interval", None)
    if isinstance(raw, (int, float)) and raw > 0:
        return float(raw)
    return DEFAULT_POLL_INTERVAL_SECONDS


def _watcher_loop(
    app: StudioApplication,
    lock_fd: int,
    state_dir: Path,
    stop_event: threading.Event | None = None,
) -> None:
    if stop_event is None:
        stop_event = threading.Event()
    try:
        failed_resumes: dict[str, tuple[int, tuple[JsonValue, ...]]] = {}
        last_sig: tuple[JsonValue, ...] | None = None
        last_state_sig = _stat_sig(_state_file_path(app))
        while not stop_event.is_set() and state_dir.exists():
            try:
                loc_info: JsonRecord | None = _load_locations(app)
            except ReplicaError as exc:
                loc_info = None
                loc_err: str | None = exc.code
            else:
                loc_err = None

            disk_sig = _disk_sig_from_locations(loc_info)
            cur_sig = _tick_signature(app, loc_info)

            if last_sig is not None and cur_sig == last_sig:
                pass
            else:
                # 1. Resume any interrupted archive_batch journals (skipping busy/unchanged-failed batches).
                had_busy = False
                try:
                    had_busy = _resume_unfinished_batches(
                        app,
                        failed_resumes=failed_resumes,
                        disk_sig=disk_sig,
                    )
                except Exception:
                    LOGGER.exception("archive_replica batch resume failed")

                # 1b. Resume any unfinished archive_rename journals without blocking replicas.
                try:
                    from scripts.media_ops import archive_rename
                    rename_busy = bool(archive_rename.resume_unfinished_journals(app))
                    had_busy = had_busy or rename_busy
                except (OSError, ValueError, TypeError, RuntimeError) as exc:
                    LOGGER.warning("archive_replica rename resume failed error=%s", type(exc).__name__)

                # 2. Check registered external disk and sync if online and not paused.
                if loc_err is not None:
                    if loc_err != "volume_changed":
                        LOGGER.warning("archive_replica watcher skipped code=%s", loc_err)
                else:
                    try:
                        saved = _read_state(app)
                        if not saved.get("paused") and loc_info is not None:
                            disk = _select_disk(loc_info)
                            if disk is not None and disk.get("online") and not disk.get("volumeChanged"):
                                skip_keys = _skip_failed_set(saved)
                                index = _load_index(app)
                                missing, _bytes, _total, _done, _dbytes = _collect_replica_plan(index, loc_info)
                                disk_id = str(disk.get("id") or "")
                                actionable = [
                                    item for item in missing
                                    if (item["assetId"], item["sha256"], disk_id) not in skip_keys
                                ]
                                has_pending_or_undo = _has_pending_or_undo_work(app, disk_id, index)
                                if actionable or has_pending_or_undo:
                                    sync_replicas(app, location_id=disk_id, _skip_failed_keys=skip_keys)
                    except ReplicaError as exc:
                        if exc.code != "volume_changed":
                            LOGGER.warning("archive_replica watcher skipped code=%s", exc.code)
                    except Exception:
                        LOGGER.exception("archive_replica watcher tick failed")

                # Remember post-work signature so our own writes do not cause an extra idle pass.
                # When a batch was busy, leave last_sig unset so we re-check it on the next tick.
                if had_busy:
                    last_sig = None
                else:
                    last_sig = _tick_signature(app, loc_info)
                last_state_sig = _stat_sig(_state_file_path(app))

            # Wait in small slices so stopping, deleting temp state_dir, or updating state.json wakes cleanly.
            interval = _watcher_poll_interval(app)
            deadline = time.monotonic() + interval
            while not stop_event.is_set() and time.monotonic() < deadline and state_dir.exists():
                slice_s = min(_POLL_SLEEP_SLICE_SECONDS, max(0.01, deadline - time.monotonic()))
                if stop_event.wait(slice_s):
                    break
                if _stat_sig(_state_file_path(app)) != last_state_sig:
                    break
    finally:
        try:
            _release_flock(lock_fd)
        finally:
            current = threading.current_thread()
            with _WATCHERS_LOCK:
                entry = _WATCHERS.get(state_dir)
                if entry is not None and entry[0] is stop_event and entry[1] is current:
                    _WATCHERS.pop(state_dir, None)


def _has_pending_or_undo_work(app: StudioApplication, location_id: str, index: Mapping[str, JsonValue]) -> bool:
    for asset in index.get("assets") or ():
        if not isinstance(asset, Mapping):
            continue
        latest = _latest_version(asset)
        for loc in latest.get("locations") or ():
            if isinstance(loc, Mapping) and loc.get("locationId") == location_id and loc.get("pendingPath"):
                return True
    try:
        undos_dir = archive_batch._store_root(app) / "undos"
        if undos_dir.exists():
            undo_files = [p for p in undos_dir.iterdir() if p.suffix == ".json" and not p.is_symlink()]
            if undo_files:
                ledger = _read_ledger(app, location_id)
                processed = ledger.get("processedUndos") or {}
                for path in undo_files:
                    try:
                        mtime_ns = path.stat().st_mtime_ns
                    except OSError:
                        continue
                    if processed.get(path.name) != mtime_ns:
                        return True
    except (archive_batch.ArchiveBatchError, ReplicaError, OSError):
        pass
    return False


def footage_boot(app: StudioApplication) -> None:
    """Start at most one background replica/archive-resume watcher per state_dir."""
    try:
        state_dir = _state_dir(app)
        _ensure_replica_dir(app)
        lock_fd = _try_acquire_flock(_watcher_lock_path(app))
        if lock_fd is None:
            return
        stop_event = threading.Event()
        try:
            thread = threading.Thread(
                target=_watcher_loop,
                args=(app, lock_fd, state_dir, stop_event),
                name=f"archive-replica-{state_dir.name}",
                daemon=True,
            )
            with _WATCHERS_LOCK:
                _WATCHERS[state_dir] = (stop_event, thread)
            thread.start()
        except Exception:
            with _WATCHERS_LOCK:
                entry = _WATCHERS.get(state_dir)
                if entry is not None and entry[0] is stop_event:
                    _WATCHERS.pop(state_dir, None)
            _release_flock(lock_fd)
            raise
    except Exception:
        LOGGER.exception("archive_replica footage_boot failed")


def stop_watcher(app: StudioApplication) -> None:
    """Signal the background replica watcher for app's state_dir to stop and wait up to 2s."""
    state_dir = _state_dir(app)
    with _WATCHERS_LOCK:
        entry = _WATCHERS.get(state_dir)
    if entry is None:
        return
    stop_event, thread = entry
    stop_event.set()
    if thread is not threading.current_thread():
        thread.join(timeout=2.0)
    if not thread.is_alive():
        with _WATCHERS_LOCK:
            cur = _WATCHERS.get(state_dir)
            if cur is not None and cur[0] is stop_event and cur[1] is thread:
                _WATCHERS.pop(state_dir, None)


def _handle_replica(ctx: RequestContext, op: str, value: JsonRecord) -> tuple[int, JsonRecord]:
    try:
        if op == "footage.replica.show":
            return 200, {"ok": True, "data": replica_status(ctx.app)}
        if op == "footage.replica.stop":
            return 200, {"ok": True, "data": stop_replicas(ctx.app)}
        if op == "footage.replica.start":
            retry_failed = bool(value.get("retryFailed", False))
            status = start_replicas(ctx.app, retry_failed=retry_failed)
            disk = status.get("disk")
            if disk is not None and disk.get("volumeChanged"):
                return 409, {
                    "ok": False,
                    "error": {"code": "volume_changed", "message": f"插着的那块盘不是「{disk.get('label') or '外接盘'}」，没有写入。"},
                }
            if status.get("state") == "no_space":
                return 507, {
                    "ok": False,
                    "error": {"code": "no_space", "message": "外接盘空间不够了，先腾出地方再存。"},
                }
            return 200, {"ok": True, "data": status}
        return 404, {"ok": False, "error": {"code": "route_not_found", "message": "接口不存在。"}}
    except ReplicaError as exc:
        return exc.status, {"ok": False, "error": {"code": exc.code, "message": exc.message}}
    except Exception:
        LOGGER.exception("archive_replica handler failed op=%s", op)
        return 503, {"ok": False, "error": {"code": "replica_unreadable", "message": "第二份的状态读不到。"}}


def footage_bindings():
    """Register footage.replica.show, footage.replica.stop, and footage.replica.start."""
    failure = {"type": "object", "required": ["ok", "error"], "properties": {"ok": {"const": False}}}
    status_ok = {
        "type": "object",
        "required": ["ok", "data"],
        "properties": {
            "ok": {"const": True},
            "data": {
                "type": "object",
                "required": [
                    "state", "disk", "done", "total", "bytesDone", "bytesTotal",
                    "currentTitle", "failed", "shortBytes", "checkedAt",
                ],
            },
        },
    }
    common_props = {"key": {"type": "string"}, "revision": {"type": ["integer", "string"]}}

    yield {
        "op": "footage.replica.show",
        "authorization": "agent",
        "readOnly": True,
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {"type": "object", "additionalProperties": False, "properties": common_props},
        "responses": {"200": status_ok, "409": failure, "503": failure, "507": failure},
    }, _handle_replica

    yield {
        "op": "footage.replica.stop",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {"type": "object", "additionalProperties": False, "properties": common_props},
        "responses": {"200": status_ok, "409": failure, "503": failure, "507": failure},
    }, _handle_replica

    yield {
        "op": "footage.replica.start",
        "authorization": "agent",
        "cost": False,
        "stoppable": True,
        "resumable": True,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                **common_props,
                "retryFailed": {"type": "boolean"},
            },
        },
        "responses": {"200": status_ok, "409": failure, "503": failure, "507": failure},
    }, _handle_replica


__all__ = [
    "ReplicaError",
    "missing_replicas",
    "sync_replicas",
    "replica_status",
    "stop_replicas",
    "start_replicas",
    "pick_archive_target",
    "footage_boot",
    "stop_watcher",
    "footage_bindings",
]

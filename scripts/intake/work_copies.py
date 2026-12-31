#!/usr/bin/env python3
"""Safely clear verified project copies and restore them to their exact original paths.

Key guarantees:
1. ``plan_clear`` is strictly metadata-only (exists, size, volume ``st_dev``, disk online);
   it never reads file contents or computes SHA-256 hashes.
2. ``clear_copies`` re-verifies full SHA-256 of each copy AND its archive copy right
   before unlinking that file, writes ``ai-analysis/cleared-copies.json`` atomically
   BEFORE unlinking any file, and tracks every row by ``(assetId, relPath)`` so
   duplicate copies of the same asset in one project are never dropped.
3. ``clear_copies`` and ``restore_copies`` report progress via ``current_execution()``
   and honor ``should_stop()`` (including mid-copy for large files, cleaning up any
   partial temp file within 1s).
4. ``footage.restore`` runs as a background Desk job (returning ``{"jobId"}``),
   pre-checking offline disks with 409 ``source_offline`` before starting the job.
5. ``footage_boot(app)`` returns within 1s and spawns at most one daemon thread
   guarded by a non-blocking file lock (safe across dual module imports).
6. Treats unreadable manifests, indices, or configs as 503 errors rather than
   absent data (fail-closed, BE-11).
"""
from __future__ import annotations
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue
    from studio.routes import RequestContext
    from studio.server import StudioApplication


import sys as _sys
from pathlib import Path as _Path

_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT_DIR not in _sys.path:
    _sys.path.insert(0, _SCRIPTS_ROOT_DIR)

import errno
import fcntl
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import tempfile
import threading
import uuid
from collections.abc import Callable, Mapping, Sequence
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

from atomic_write import write_json_atomic
from intake import asset_library_index, project_usage, take_assets
from media import file_sha256, now_iso, path_inside, stable_json_hash
from studio.settings import archive_location_config

CLEARED_COPIES_RELPATH = "ai-analysis/cleared-copies.json"
CLEARED_COPIES_SCHEMA = 1
REMIND_AFTER_DAYS = 30
JOURNAL_SUBDIR = Path("work-copies") / "journals"
_LOCK_SUBPATH = Path("work-copies") / ".lock"
_BOOT_LOCK_SUBPATH = Path("work-copies") / ".boot.lock"
_VALID_STATES = frozenset({"planned", "cleared", "restored"})
_ACTIVE_JOURNAL_STATES = frozenset({"clearing", "restoring", "waiting_disk"})
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_PROJECT_FILE_EXTS = frozenset({
    ".json", ".kdenlive", ".otio", ".xml", ".fcpxml", ".mlt",
    ".concat", ".prproj", ".drp", ".draft", ".edl", ".csv",
    ".txt", ".yaml", ".yml",
})
_MAX_PROJECT_SCAN_BYTES = 10 * 1024 * 1024
_COPY_CHUNK_BYTES = 256 * 1024
_DISCONNECT_ERRNOS = frozenset({
    errno.EIO, errno.ENXIO, errno.ENODEV, errno.ESTALE, errno.ENOTCONN,
})
_HARDLINK_FALLBACK_ERRNOS = frozenset({
    errno.EXDEV, errno.ENOTSUP, getattr(errno, "EOPNOTSUPP", errno.ENOTSUP),
    errno.EPERM, errno.EINVAL,
})
_LOGGER = logging.getLogger(__name__)

REASON_TEXT = {
    "same_volume": "和归档在同一块盘上，清了也腾不出地方",
    "copy_changed": "这份改过，和归档的不一样",
    "archive_changed": "归档那份改过或坏了，不能清这份副本",
    "archive_changed_restore": "归档那份和当时的不一样，没有放回",
    "not_archived": "还没归档",
    "busy": "剪辑软件正开着这个工程",
    "copy_missing": "这份副本已经不在作品里了",
    "copy_unreadable": "这份副本现在读不到，没有清",
    "copy_locked": "这份正被别的程序占着，没有删",
    "target_exists": "原来的位置已经有别的文件了，没有覆盖",
    "not_cleared": "这份副本没有清过",
    "not_in_usage": "这份不在作品素材清单里，没有清",
}

StepHook = Callable[[str, str], None]
ProgressFn = Callable[..., None]
ShouldStopFn = Callable[[], bool]


class _RestoreStopped(Exception):
    """Internal control signal raised when stop is requested mid-copy/hash."""


class WorkCopiesError(RuntimeError):
    """Fail-closed domain error with HTTP status, stable code, and safe Chinese text."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.error_code = code
        self.message = message


def _offline_reason_text(labels: Sequence[str], *, for_restore: bool = False) -> str:
    unique = [lbl for lbl in dict.fromkeys(str(x).strip() for x in labels if str(x).strip())]
    joined = "、".join(unique) if unique else "外接盘"
    if for_restore:
        return f"归档盘「{joined}」没插上，插上再放回"
    return f"归档在「{joined}」，插上再清"


def _resolve_execution_hooks(
    report_progress: ProgressFn | None,
    should_stop: ShouldStopFn | None,
) -> tuple[ProgressFn | None, ShouldStopFn | None]:
    if report_progress is not None and should_stop is not None:
        return report_progress, should_stop
    try:
        from studio.desk.runtime import current_execution
        desk_exec = current_execution()
    except ImportError:
        desk_exec = None
    if isinstance(desk_exec, dict):
        if report_progress is None:
            report_progress = desk_exec.get("report_progress")
        if should_stop is None:
            should_stop = desk_exec.get("should_stop")
    return report_progress, should_stop


def _emit_progress(
    report_progress: ProgressFn | None,
    *,
    step: str,
    done: int,
    total: int,
    bytes_done: int,
    bytes_total: int,
) -> None:
    if report_progress is None:
        return
    try:
        report_progress(
            step=step,
            done=int(done),
            total=int(total),
            bytesDone=int(bytes_done),
            bytesTotal=int(bytes_total),
        )
    except Exception:
        _LOGGER.warning("上报进度失败", exc_info=True)


def _check_stop(should_stop: ShouldStopFn | None) -> bool:
    if should_stop is None:
        return False
    try:
        return bool(should_stop())
    except (OSError, RuntimeError, ValueError, TypeError, KeyError) as exc:
        _LOGGER.warning("检查停止信号失败: %s", type(exc).__name__)
        return False


def _state_dir(app: StudioApplication) -> Path:
    store = getattr(app, "store", None)
    state_dir = getattr(store, "state_dir", None)
    if state_dir is None:
        raise WorkCopiesError(503, "usage_unreadable", "制作台状态目录不可用，先没动")
    return Path(state_dir).expanduser().resolve()


def _index_path(app: StudioApplication) -> Path:
    explicit = getattr(app, "asset_index_path", None)
    if explicit is not None:
        return Path(explicit)
    return _state_dir(app) / "asset-library" / asset_library_index.INDEX_NAME


def _journal_dir(app: StudioApplication) -> Path:
    return _state_dir(app) / JOURNAL_SUBDIR


def _journal_path(app: StudioApplication, key: str) -> Path:
    digest = stable_json_hash(key)[:24]
    return _journal_dir(app) / f"op-{digest}.json"


def _save_json(path: Path, data: Mapping[str, JsonValue]) -> None:
    write_json_atomic(
        path,
        dict(data),
        random_temp=True,
        temp_prefix=f".{path.name}.",
        temp_suffix=".tmp",
        fsync=True,
        cleanup="error",
        ignore_cleanup_errors=True,
        allow_nan=False,
    )


@contextmanager
def _state_lock(app: StudioApplication):
    with asset_library_index._locked(_state_dir(app) / _LOCK_SUBPATH):
        yield


@contextmanager
def _project_lock(workspace: Path):
    with asset_library_index._locked(workspace / CLEARED_COPIES_RELPATH):
        yield


def _map_take_error(exc: take_assets.TakeAssetsError) -> WorkCopiesError:
    status = int(getattr(exc, "status", 503))
    code = str(getattr(exc, "code", "usage_unreadable"))
    if code == "project_not_found":
        return WorkCopiesError(404, "project_not_found", "找不到这件作品")
    if code == "workspace_offline":
        return WorkCopiesError(409, "workspace_offline", exc.message)
    if code == "permission_denied":
        return WorkCopiesError(403, "folder_denied", "没有读写这个作品目录的权限")
    return WorkCopiesError(status, code, exc.message)


def _get_project_and_workspace(app: StudioApplication, project_id: str) -> tuple[JsonRecord, Path]:
    if not isinstance(project_id, str) or not project_id.strip():
        raise WorkCopiesError(404, "project_not_found", "找不到这件作品")
    try:
        project = take_assets._get_project(app, project_id.strip())
        workspace = take_assets._resolve_workspace(app, project, create_if_missing=False)
        return project, workspace
    except take_assets.TakeAssetsError as exc:
        raise _map_take_error(exc) from exc


def _resolve_local_root(app: StudioApplication) -> Path:
    explicit = getattr(app, "media_root", None)
    if explicit is not None:
        return Path(explicit).expanduser().resolve()
    from runtime_paths import local_media_root
    return local_media_root().resolve()


def _load_index_strict(app: StudioApplication) -> JsonRecord:
    path = _index_path(app)
    try:
        return asset_library_index.load_index(path)
    except FileNotFoundError:
        return asset_library_index.empty_index()
    except PermissionError as exc:
        raise WorkCopiesError(503, "usage_unreadable", "素材索引不让读，先没动") from exc
    except (asset_library_index.AssetIndexError, OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
        raise WorkCopiesError(503, "usage_unreadable", "素材索引读不到，先没动") from exc


def _load_usage_strict(workspace: Path) -> tuple[bool, JsonRecord]:
    try:
        return project_usage.load_material_usage(workspace)
    except project_usage.UsageUnreadable as exc:
        raise WorkCopiesError(503, "usage_unreadable", "作品素材清单读不到，先没动") from exc


def _empty_cleared_doc() -> JsonRecord:
    return {"schema": CLEARED_COPIES_SCHEMA, "revision": 0, "items": []}


def _validate_cleared_doc(raw: object) -> JsonRecord:
    if not isinstance(raw, dict):
        raise WorkCopiesError(503, "copies_unreadable", "清理清单格式不对，先没动")
    if type(raw.get("schema")) is not int or raw["schema"] != CLEARED_COPIES_SCHEMA:
        raise WorkCopiesError(503, "copies_unreadable", "清理清单版本不对，先没动")
    revision = raw.get("revision", 0)
    if type(revision) is not int or revision < 0:
        raise WorkCopiesError(503, "copies_unreadable", "清理清单格式不对，先没动")
    items = raw.get("items")
    if not isinstance(items, list):
        raise WorkCopiesError(503, "copies_unreadable", "清理清单格式不对，先没动")
    validated_items: list[JsonRecord] = []
    for entry in items:
        if not isinstance(entry, dict):
            raise WorkCopiesError(503, "copies_unreadable", "清理清单格式不对，先没动")
        aid = entry.get("assetId")
        rel = entry.get("relPath")
        sha = entry.get("sha256")
        size = entry.get("size")
        mtime_ns = entry.get("mtimeNs")
        state = entry.get("state")
        if (
            not isinstance(aid, str) or not aid.strip()
            or not isinstance(rel, str) or not rel.strip()
            or not isinstance(sha, str) or not _SHA256_RE.fullmatch(sha)
            or type(size) is not int or size < 0
            or type(mtime_ns) is not int or mtime_ns < 0
            or state not in _VALID_STATES
        ):
            raise WorkCopiesError(503, "copies_unreadable", "清理清单内容有误，先没动")
        try:
            asset_library_index.validate_relative_path(rel, "relPath")
        except asset_library_index.AssetIndexError as exc:
            raise WorkCopiesError(503, "copies_unreadable", "清理清单内容有误，先没动") from exc
        validated_items.append(dict(entry))
    return {"schema": CLEARED_COPIES_SCHEMA, "revision": revision, "items": validated_items}


def _load_cleared_copies(workspace: Path) -> tuple[bool, JsonRecord]:
    path = workspace / CLEARED_COPIES_RELPATH
    try:
        st = path.lstat()
    except FileNotFoundError:
        return False, _empty_cleared_doc()
    except OSError as exc:
        raise WorkCopiesError(503, "copies_unreadable", "清理清单读不到，先没动") from exc
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise WorkCopiesError(503, "copies_unreadable", "清理清单文件异常，先没动")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False, _empty_cleared_doc()
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise WorkCopiesError(503, "copies_unreadable", "清理清单已损坏，先没动") from exc
    return True, _validate_cleared_doc(raw)


def _save_cleared_copies(workspace: Path, doc: Mapping[str, JsonValue]) -> None:
    _save_json(workspace / CLEARED_COPIES_RELPATH, doc)


def _current_revision(usage_doc: Mapping[str, JsonValue], cleared_doc: Mapping[str, JsonValue]) -> int:
    return int(usage_doc.get("revision") or 0) + int(cleared_doc.get("revision") or 0)


def _revision_matches(supplied: object, current: int) -> bool:
    if type(supplied) is int:
        return supplied == current
    if isinstance(supplied, str) and supplied.strip():
        return supplied.strip() == str(current)
    return False


def _load_location_info_map(app: StudioApplication) -> dict[str, JsonRecord]:
    has_store = getattr(app, "archive_location_store", None) is not None
    has_settings = getattr(app, "settings_dir", None) is not None
    if not has_store and not has_settings:
        return {}
    try:
        resolved = archive_location_config.resolve_locations(app)
    except archive_location_config.ArchiveLocationConfigError as exc:
        if exc.code == "config_not_found":
            return {}
        raise WorkCopiesError(503, "usage_unreadable", "归档盘配置读不到，先没动") from exc
    except OSError as exc:
        raise WorkCopiesError(503, "usage_unreadable", "归档盘配置读不到，先没动") from exc
    items = resolved.get("locations") or []
    return {
        str(item["id"]): dict(item)
        for item in items
        if isinstance(item, Mapping) and item.get("id")
    }


def _resolve_disk_root_and_status(
    app: StudioApplication,
    location_id: str,
    local_root: Path,
    loc_info_map: Mapping[str, Mapping[str, JsonValue]],
) -> tuple[Path | None, bool, str]:
    """Return ``(root_or_none, online_bool, display_label)``."""
    if not location_id or location_id == "local":
        root, state = take_assets._resolve_location_root(app, "local", local_root)
        return root, (state == "online" and root is not None), "这台电脑"

    info = loc_info_map.get(location_id)
    label = str((info or {}).get("label") or location_id)
    if info is not None and (info.get("volumeChanged") is True or info.get("online") is False):
        return None, False, label

    root, state = take_assets._resolve_location_root(app, location_id, local_root)
    if state == "online" and root is not None:
        return root, True, label

    if info is not None:
        try:
            cand = archive_location_config.resolve_archive_location_path(app, location_id)
        except OSError:
            cand = None
        if cand is not None and cand.is_dir():
            return cand, True, label
    return None, False, label


def _asset_title(asset: Mapping[str, JsonValue] | None, rel_path: str, asset_id: str) -> str:
    if isinstance(asset, Mapping):
        title = asset.get("title")
        if isinstance(title, str) and title.strip():
            return title.strip()
    if rel_path:
        return PurePosixPath(rel_path).name
    return asset_id


def _asset_version_number(asset: Mapping[str, JsonValue] | None) -> int:
    if not isinstance(asset, Mapping):
        return 1
    versions = asset.get("versions")
    if isinstance(versions, list) and versions and isinstance(versions[-1], Mapping):
        ver = versions[-1].get("version")
        if type(ver) is int and ver >= 1:
            return ver
        return len(versions)
    return 1


def _candidate_locations(asset: Mapping[str, JsonValue], index: Mapping[str, JsonValue]) -> list[JsonRecord]:
    versions = asset.get("versions") or []
    latest = versions[-1] if versions and isinstance(versions[-1], Mapping) else {}
    raw_locs = list(latest.get("locations") or asset.get("locations") or [])
    candidates = [dict(loc) for loc in raw_locs if isinstance(loc, Mapping) and loc.get("path")]
    if not candidates and asset.get("source_relative_path"):
        candidates.append({
            "path": asset["source_relative_path"],
            "locationId": "local",
            "kind": "original",
        })

    orig_id = asset.get("originalAssetId") or latest.get("originalAssetId")
    if isinstance(orig_id, str) and orig_id and asset.get("source_relative_path"):
        orig_entry = asset_library_index.get_asset(dict(index), orig_id)
        if isinstance(orig_entry, Mapping):
            part_rel = str(asset["source_relative_path"])
            orig_versions = orig_entry.get("versions") or []
            orig_latest = orig_versions[-1] if orig_versions and isinstance(orig_versions[-1], Mapping) else {}
            orig_locs = list(orig_latest.get("locations") or orig_entry.get("locations") or [])
            if not orig_locs and orig_entry.get("source_relative_path"):
                orig_locs = [{"path": orig_entry["source_relative_path"], "locationId": "local", "kind": "original"}]
            seen = {(str(c.get("locationId") or "local"), str(c.get("path"))) for c in candidates}
            for oloc in orig_locs:
                if not isinstance(oloc, Mapping) or not oloc.get("path"):
                    continue
                parent = PurePosixPath(str(oloc["path"])).parent
                if str(parent) in ("", "."):
                    continue
                joined = (parent / PurePosixPath(part_rel)).as_posix()
                loc_id_str = str(oloc.get("locationId") or "local")
                if (loc_id_str, joined) not in seen:
                    seen.add((loc_id_str, joined))
                    candidates.append({
                        "path": joined,
                        "locationId": loc_id_str,
                        "kind": str(oloc.get("kind") or "original"),
                    })
    return candidates


def _is_project_busy(app: StudioApplication, project_id: str, workspace: Path) -> bool:
    hook = getattr(app, "is_project_busy", None)
    if callable(hook):
        try:
            if hook(project_id, workspace):
                return True
        except Exception:
            _LOGGER.warning("工程占用探测失败，按占用处理")
            return True
    draft_dir = workspace / "draft-project"
    try:
        if not draft_dir.is_dir():
            return False
        for current, dirs, names in os.walk(draft_dir):
            dirs.sort()
            names.sort()
            for name in names:
                low = name.lower()
                if (
                    low.endswith((".lock", ".lck"))
                    or low.startswith(("~", ".~"))
                    or low in {"concat.lock", ".concat.lock"}
                ):
                    return True
    except OSError:
        return True
    return False


def _scan_project_files(workspace: Path) -> tuple[list[tuple[str, str]], bool]:
    """Return ``([(label, text), ...], had_unreadable_file)`` from ``draft-project/``."""
    draft_dir = workspace / "draft-project"
    try:
        if not draft_dir.is_dir():
            return [], False
    except OSError:
        return [], True

    readable: list[tuple[str, str]] = []
    had_unreadable = False
    for current, dirs, names in os.walk(draft_dir):
        dirs.sort()
        names.sort()
        for name in names:
            if name.startswith(".") or name.lower().endswith((".lock", ".lck", ".tmp")):
                continue
            full = Path(current) / name
            if full.suffix.lower() not in _PROJECT_FILE_EXTS:
                continue
            try:
                st = full.lstat()
            except OSError:
                had_unreadable = True
                continue
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                had_unreadable = True
                continue
            if st.st_size > _MAX_PROJECT_SCAN_BYTES:
                had_unreadable = True
                continue
            try:
                text = full.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                had_unreadable = True
                continue
            if full.suffix.lower() == ".json":
                try:
                    json.loads(text)
                except ValueError:
                    had_unreadable = True
                    continue
            readable.append((name, text))
    return readable, had_unreadable


def _used_by_for_relpath(rel_path: str, project_docs: Sequence[tuple[str, str]], had_unreadable: bool) -> list[str]:
    filename = PurePosixPath(rel_path).name
    labels: list[str] = []
    for doc_name, text in project_docs:
        if (rel_path and rel_path in text) or (filename and filename in text):
            if doc_name not in labels:
                labels.append(doc_name)
    labels.sort()
    if had_unreadable and "没读出来" not in labels:
        labels.append("没读出来")
    return labels


def _resolve_copy_path(workspace: Path, rel_path: str) -> Path | None:
    try:
        validated = asset_library_index.validate_relative_path(rel_path, "relPath")
    except asset_library_index.AssetIndexError:
        return None
    candidate = workspace / validated
    if candidate.is_symlink():
        return None
    try:
        resolved = candidate.resolve()
    except OSError:
        return None
    if not path_inside(resolved, workspace):
        return None
    return resolved


def _inspect_archive_for_copy(
    app: StudioApplication,
    asset: Mapping[str, JsonValue] | None,
    expected_sha: str,
    expected_size: int | None,
    copy_st: os.stat_result | None,
    local_root: Path,
    loc_info_map: Mapping[str, Mapping[str, JsonValue]],
    index: Mapping[str, JsonValue],
    *,
    verify_hashes: bool,
) -> tuple[bool, str | None, str | None, list[JsonRecord]]:
    """Verify archive copies (metadata-only when ``verify_hashes=False``) and volume separation."""
    if asset is None:
        return False, "not_archived", REASON_TEXT["not_archived"], []

    candidates = [
        loc for loc in _candidate_locations(asset, index)
        if str(loc.get("locationId") or "local") != "cloud"
    ]
    if not candidates:
        return False, "not_archived", REASON_TEXT["not_archived"], []

    archive_entries: dict[str, JsonRecord] = {}
    verified_diff_vol = False
    verified_same_vol = False
    changed = False
    offline_labels: list[str] = []

    for loc in candidates:
        loc_id = str(loc.get("locationId") or "local")
        root, online, label = _resolve_disk_root_and_status(app, loc_id, local_root, loc_info_map)
        display_label = str(loc.get("label") or label)
        if loc_id not in archive_entries:
            archive_entries[loc_id] = {"locationId": loc_id, "label": display_label, "online": online}
        elif online:
            archive_entries[loc_id]["online"] = True

        if not online or root is None:
            offline_labels.append(display_label)
            continue

        try:
            rel_posix = asset_library_index.validate_relative_path(loc.get("path"), "location")
        except asset_library_index.AssetIndexError:
            changed = True
            continue

        arch_path = root / rel_posix
        try:
            st = arch_path.lstat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            if exc.errno in _DISCONNECT_ERRNOS:
                offline_labels.append(display_label)
                archive_entries[loc_id]["online"] = False
            else:
                changed = True
            continue

        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            changed = True
            continue
        try:
            resolved = arch_path.resolve()
        except OSError:
            changed = True
            continue
        if not path_inside(resolved, root):
            changed = True
            continue
        if expected_size is not None and st.st_size != expected_size:
            changed = True
            continue
        if verify_hashes:
            try:
                actual_sha = file_sha256(resolved)
            except OSError as exc:
                if exc.errno in _DISCONNECT_ERRNOS:
                    offline_labels.append(display_label)
                    archive_entries[loc_id]["online"] = False
                else:
                    changed = True
                continue
            if actual_sha != expected_sha:
                changed = True
                continue

        if copy_st is not None and st.st_dev != copy_st.st_dev:
            verified_diff_vol = True
        else:
            verified_same_vol = True

    archive_list = list(archive_entries.values())
    if verified_diff_vol:
        return True, None, None, archive_list
    if offline_labels and not changed:
        return False, "archive_offline", _offline_reason_text(offline_labels), archive_list
    if changed:
        return False, "archive_changed", REASON_TEXT["archive_changed"], archive_list
    if verified_same_vol:
        return False, "same_volume", REASON_TEXT["same_volume"], archive_list
    if offline_labels:
        return False, "archive_offline", _offline_reason_text(offline_labels), archive_list
    return False, "not_archived", REASON_TEXT["not_archived"], archive_list


def _evaluate_usage_item(
    app: StudioApplication,
    usage_item: Mapping[str, JsonValue],
    workspace: Path,
    index: Mapping[str, JsonValue],
    local_root: Path,
    loc_info_map: Mapping[str, Mapping[str, JsonValue]],
    project_docs: Sequence[tuple[str, str]],
    had_unreadable_doc: bool,
    busy: bool,
    *,
    verify_hashes: bool,
) -> JsonRecord:
    aid = str(usage_item["assetId"])
    rel = str(usage_item["relPath"])
    expected_sha = str(usage_item["sha256"])
    expected_size = usage_item.get("size")
    asset = asset_library_index.get_asset(dict(index), aid)
    title = _asset_title(asset, rel, aid)
    used_by = _used_by_for_relpath(rel, project_docs, had_unreadable_doc)

    copy_path = _resolve_copy_path(workspace, rel)
    copy_st: os.stat_result | None = None
    actual_size = int(expected_size) if type(expected_size) is int else 0
    copy_mtime_ns = 0
    copy_status = "ok"

    if copy_path is None:
        copy_status = "copy_missing"
    else:
        try:
            copy_st = copy_path.lstat()
        except FileNotFoundError:
            copy_status = "copy_missing"
        except OSError:
            copy_status = "copy_unreadable"
        else:
            if stat.S_ISLNK(copy_st.st_mode) or not stat.S_ISREG(copy_st.st_mode):
                copy_status = "copy_unreadable"
            else:
                actual_size = int(copy_st.st_size)
                copy_mtime_ns = int(copy_st.st_mtime_ns)
                if expected_size is not None and actual_size != expected_size:
                    copy_status = "copy_changed"
                elif verify_hashes:
                    try:
                        actual_sha = file_sha256(copy_path)
                    except OSError:
                        copy_status = "copy_unreadable"
                    else:
                        if actual_sha != expected_sha:
                            copy_status = "copy_changed"

    arch_ok, arch_reason, arch_text, archive_list = _inspect_archive_for_copy(
        app,
        asset,
        expected_sha,
        expected_size if type(expected_size) is int else None,
        copy_st,
        local_root,
        loc_info_map,
        index,
        verify_hashes=verify_hashes,
    )

    if busy:
        can_clear, reason, reason_text = False, "busy", REASON_TEXT["busy"]
    elif copy_status == "copy_missing":
        can_clear, reason, reason_text = False, "copy_missing", REASON_TEXT["copy_missing"]
    elif copy_status == "copy_unreadable":
        can_clear, reason, reason_text = False, "copy_unreadable", REASON_TEXT["copy_unreadable"]
    elif copy_status == "copy_changed":
        can_clear, reason, reason_text = False, "copy_changed", REASON_TEXT["copy_changed"]
    else:
        can_clear, reason, reason_text = arch_ok, arch_reason, arch_text

    return {
        "assetId": aid,
        "title": title,
        "relPath": rel,
        "bytes": actual_size,
        "canClear": can_clear,
        "reason": reason,
        "reasonText": reason_text,
        "archive": archive_list,
        "usedBy": used_by,
        "_version": _asset_version_number(asset),
        "_sha256": expected_sha,
        "_size": actual_size,
        "_mtimeNs": copy_mtime_ns,
        "_copyPath": copy_path,
    }


def _need_disk_label(
    app: StudioApplication,
    entry: Mapping[str, JsonValue],
    index: Mapping[str, JsonValue],
    local_root: Path,
    loc_info_map: Mapping[str, Mapping[str, JsonValue]],
) -> str | None:
    asset = asset_library_index.get_asset(dict(index), str(entry["assetId"]))
    candidates: list[JsonRecord] = []
    if asset is not None:
        candidates = [
            loc for loc in _candidate_locations(asset, index)
            if str(loc.get("locationId") or "local") != "cloud"
        ]
    offline_labels: list[str] = []
    for loc in candidates:
        loc_id = str(loc.get("locationId") or "local")
        root, online, label = _resolve_disk_root_and_status(app, loc_id, local_root, loc_info_map)
        if online and root is not None:
            try:
                rel_posix = asset_library_index.validate_relative_path(loc.get("path"), "location")
            except asset_library_index.AssetIndexError:
                continue
            cand = root / rel_posix
            if cand.is_file() and not cand.is_symlink():
                return None
        else:
            offline_labels.append(str(loc.get("label") or label))
    if not offline_labels:
        for saved in entry.get("archive") or ():
            if isinstance(saved, Mapping) and saved.get("locationId") != "local":
                offline_labels.append(str(saved.get("label") or saved.get("locationId")))
    return offline_labels[0] if offline_labels else None


def _compute_remind(project: Mapping[str, JsonValue], frees_bytes: int, now_dt: datetime | None = None) -> JsonRecord | None:
    if frees_bytes <= 0:
        return None
    publishing = project.get("publishing")
    if not isinstance(publishing, Mapping):
        return None
    raw_pub = publishing.get("published_at") or publishing.get("publishedAt")
    if not isinstance(raw_pub, str) or not raw_pub.strip():
        return None
    try:
        pub_dt = datetime.fromisoformat(raw_pub.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if pub_dt.tzinfo is None or pub_dt.utcoffset() is None:
        pub_dt = pub_dt.replace(tzinfo=timezone.utc)
    current = now_dt or datetime.now(timezone.utc)
    if current.tzinfo is None or current.utcoffset() is None:
        current = current.replace(tzinfo=timezone.utc)
    days = (current.astimezone(timezone.utc) - pub_dt.astimezone(timezone.utc)).days
    if days >= REMIND_AFTER_DAYS:
        return {"publishedAt": raw_pub.strip(), "days": days}
    return None


def _public_plan_item(evaluated: Mapping[str, JsonValue]) -> JsonRecord:
    return {k: v for k, v in evaluated.items() if not k.startswith("_")}


def plan_clear(app: StudioApplication, project_id: str) -> JsonRecord:
    """Read-only metadata-only plan of copies eligible for clearing vs already cleared.

    Never reads media file contents or computes SHA-256 hashes.
    """
    project, workspace = _get_project_and_workspace(app, project_id)
    local_root = _resolve_local_root(app)
    loc_info_map = _load_location_info_map(app)
    index = _load_index_strict(app)
    _, usage_doc = _load_usage_strict(workspace)
    _, cleared_doc = _load_cleared_copies(workspace)
    project_docs, had_unreadable_doc = _scan_project_files(workspace)
    busy = _is_project_busy(app, str(project["id"]), workspace)

    cleared_by_key: dict[tuple[str, str], JsonRecord] = {
        (row["assetId"], row["relPath"]): row
        for row in cleared_doc["items"]
    }

    items_out: list[JsonRecord] = []
    cleared_out: list[JsonRecord] = []

    for usage_item in usage_doc["items"]:
        key = (str(usage_item["assetId"]), str(usage_item["relPath"]))
        existing = cleared_by_key.get(key)
        copy_path = _resolve_copy_path(workspace, key[1])
        already_gone = copy_path is None or not copy_path.exists()
        if existing is not None and (existing["state"] == "cleared" or (existing["state"] == "planned" and already_gone)):
            cleared_out.append({
                "assetId": existing["assetId"],
                "title": _asset_title(asset_library_index.get_asset(index, existing["assetId"]), existing["relPath"], existing["assetId"]),
                "relPath": existing["relPath"],
                "bytes": int(existing["size"]),
                "clearedAt": existing.get("clearedAt"),
                "needDisk": _need_disk_label(app, existing, index, local_root, loc_info_map),
            })
            continue
        evaluated = _evaluate_usage_item(
            app, usage_item, workspace, index, local_root, loc_info_map,
            project_docs, had_unreadable_doc, busy,
            verify_hashes=False,
        )
        items_out.append(_public_plan_item(evaluated))

    usage_keys = {(str(u["assetId"]), str(u["relPath"])) for u in usage_doc["items"]}
    for key, row in cleared_by_key.items():
        if key in usage_keys or row["state"] != "cleared":
            continue
        cleared_out.append({
            "assetId": row["assetId"],
            "title": _asset_title(asset_library_index.get_asset(index, row["assetId"]), row["relPath"], row["assetId"]),
            "relPath": row["relPath"],
            "bytes": int(row["size"]),
            "clearedAt": row.get("clearedAt"),
            "needDisk": _need_disk_label(app, row, index, local_root, loc_info_map),
        })

    frees_bytes = sum(int(i["bytes"]) for i in items_out if i["canClear"])
    blocked_count = sum(1 for i in items_out if not i["canClear"])
    return {
        "projectId": str(project["id"]),
        "title": str(project.get("title") or project.get("name") or project["id"]),
        "items": items_out,
        "freesBytes": frees_bytes,
        "blockedCount": blocked_count,
        "cleared": cleared_out,
        "remind": _compute_remind(project, frees_bytes),
        "revision": _current_revision(usage_doc, cleared_doc),
    }


def _validate_asset_ids(asset_ids: object, *, allow_none: bool = False) -> list[str] | None:
    if asset_ids is None and allow_none:
        return None
    if isinstance(asset_ids, (str, bytes)) or not isinstance(asset_ids, Sequence):
        raise WorkCopiesError(422, "invalid_request", "请选择要处理的素材")
    items = list(asset_ids)
    if not items or any(not isinstance(x, str) or not x.strip() for x in items):
        raise WorkCopiesError(422, "invalid_request", "请选择要处理的素材")
    deduped: list[str] = []
    seen: set[str] = set()
    for raw in items:
        clean = raw.strip()
        if clean not in seen:
            seen.add(clean)
            deduped.append(clean)
    return deduped


def _validate_key(key: object) -> str:
    if not isinstance(key, str) or not key.strip() or len(key) > 200:
        raise WorkCopiesError(422, "invalid_request", "缺少有效的操作凭证")
    return key.strip()


def _load_journal_optional(path: Path) -> JsonRecord | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise WorkCopiesError(503, "copies_unreadable", "操作进度记录读不到，先没动") from exc
    if not isinstance(raw, dict):
        raise WorkCopiesError(503, "copies_unreadable", "操作进度记录格式不对，先没动")
    return raw


def _journal_entries(journal: Mapping[str, JsonValue], cleared_items: Sequence[Mapping[str, JsonValue]], receipt_id: str | None = None) -> list[tuple[str, str]]:
    raw_entries = journal.get("entries")
    if isinstance(raw_entries, list) and raw_entries:
        result: list[tuple[str, str]] = []
        seen: set[tuple[str, str]] = set()
        for item in raw_entries:
            if isinstance(item, Mapping) and item.get("assetId") and item.get("relPath"):
                pair = (str(item["assetId"]), str(item["relPath"]))
                if pair not in seen:
                    seen.add(pair)
                    result.append(pair)
        return result
    # Backward compatibility for journals containing only assetIds.
    wanted = set(str(x) for x in (journal.get("assetIds") or ()))
    return [
        (str(row["assetId"]), str(row["relPath"]))
        for row in cleared_items
        if str(row["assetId"]) in wanted and (receipt_id is None or row.get("receiptId") == receipt_id)
    ]


def _run_clear_journal(
    app: StudioApplication,
    workspace: Path,
    project_id: str,
    jpath: Path,
    journal: JsonRecord,
    *,
    after_step: StepHook | None = None,
    report_progress: ProgressFn | None = None,
    should_stop: ShouldStopFn | None = None,
) -> JsonRecord:
    local_root = _resolve_local_root(app)
    loc_info_map = _load_location_info_map(app)
    index = _load_index_strict(app)
    _, usage_doc = _load_usage_strict(workspace)
    _, cleared_doc = _load_cleared_copies(workspace)
    project_docs, had_unreadable_doc = _scan_project_files(workspace)
    busy = _is_project_busy(app, project_id, workspace)

    usage_by_key: dict[tuple[str, str], JsonRecord] = {
        (str(u["assetId"]), str(u["relPath"])): u for u in usage_doc["items"]
    }
    cleared_list: list[JsonRecord] = cleared_doc["items"]
    cleared_by_key: dict[tuple[str, str], JsonRecord] = {
        (row["assetId"], row["relPath"]): row for row in cleared_list
    }
    receipt_id = str(journal["receiptId"])
    entries = _journal_entries(journal, cleared_list, receipt_id=receipt_id)
    cleared_out: list[JsonRecord] = list(journal.get("cleared") or [])
    skipped_out: list[JsonRecord] = list(journal.get("skipped") or [])
    done_keys = {(str(x["assetId"]), str(x["relPath"])) for x in cleared_out}
    skipped_keys = {(str(x["assetId"]), str(x.get("relPath") or "")) for x in skipped_out}
    freed_bytes = int(journal.get("freedBytes") or 0)

    total = len(entries)
    bytes_total = sum(
        int(cleared_by_key[k]["size"])
        for k in entries
        if k in cleared_by_key
    )
    processed_count = sum(1 for k in entries if k in done_keys or k in skipped_keys)
    bytes_processed = sum(
        int(cleared_by_key[k]["size"])
        for k in entries
        if k in cleared_by_key and (k in done_keys or k in skipped_keys)
    )
    stopped = False

    def _drop_planned_row(pair: tuple[str, str], row: JsonRecord) -> None:
        if row in cleared_list:
            cleared_list.remove(row)
        cleared_by_key.pop(pair, None)
        _save_cleared_copies(workspace, cleared_doc)

    for pair in entries:
        aid, rel = pair
        if pair in done_keys or pair in skipped_keys:
            continue
        row = cleared_by_key.get(pair)
        if row is None or row.get("receiptId") != receipt_id:
            continue
        if _check_stop(should_stop):
            stopped = True
            break

        row_size = int(row["size"])
        if row["state"] == "cleared":
            entry_out = {
                "assetId": aid,
                "title": _asset_title(asset_library_index.get_asset(index, aid), rel, aid),
                "relPath": rel,
                "bytes": row_size,
                "clearedAt": row.get("clearedAt"),
            }
            cleared_out.append(entry_out)
            done_keys.add(pair)
            freed_bytes += row_size
            processed_count += 1
            bytes_processed += row_size
            _emit_progress(
                report_progress,
                step=f"正在清第 {processed_count} 个，一共 {total} 个",
                done=processed_count, total=total,
                bytes_done=bytes_processed, bytes_total=bytes_total,
            )
            continue
        if row["state"] != "planned":
            continue

        copy_path = _resolve_copy_path(workspace, rel)
        if copy_path is None or not copy_path.exists():
            # Crash happened after unlink and before updating the manifest row.
            cleared_at = now_iso()
            row["state"] = "cleared"
            row["clearedAt"] = cleared_at
            _save_cleared_copies(workspace, cleared_doc)
            entry_out = {
                "assetId": aid,
                "title": _asset_title(asset_library_index.get_asset(index, aid), rel, aid),
                "relPath": rel,
                "bytes": row_size,
                "clearedAt": cleared_at,
            }
            cleared_out.append(entry_out)
            done_keys.add(pair)
            freed_bytes += row_size
            processed_count += 1
            bytes_processed += row_size
            journal["cleared"] = cleared_out
            journal["skipped"] = skipped_out
            journal["freedBytes"] = freed_bytes
            _save_json(jpath, journal)
            _emit_progress(
                report_progress,
                step=f"正在清第 {processed_count} 个，一共 {total} 个",
                done=processed_count, total=total,
                bytes_done=bytes_processed, bytes_total=bytes_total,
            )
            if after_step is not None:
                after_step("after_mark_cleared", aid)
            continue

        # Re-verify full SHA-256 of THIS copy and its archive copy right before unlinking.
        usage_item = usage_by_key.get(pair)
        if usage_item is None:
            _drop_planned_row(pair, row)
            skipped_out.append({"assetId": aid, "relPath": rel, "code": "not_in_usage", "message": REASON_TEXT["not_in_usage"]})
            skipped_keys.add(pair)
            processed_count += 1
            bytes_processed += row_size
            journal["skipped"] = skipped_out
            _save_json(jpath, journal)
            _emit_progress(
                report_progress,
                step=f"正在清第 {processed_count} 个，一共 {total} 个",
                done=processed_count, total=total,
                bytes_done=bytes_processed, bytes_total=bytes_total,
            )
            continue

        ev = _evaluate_usage_item(
            app, usage_item, workspace, index, local_root, loc_info_map,
            project_docs, had_unreadable_doc, busy,
            verify_hashes=True,
        )
        if not ev["canClear"]:
            _drop_planned_row(pair, row)
            skipped_out.append({
                "assetId": aid,
                "relPath": rel,
                "code": str(ev["reason"] or "blocked"),
                "message": str(ev["reasonText"] or "这份副本现在不能清"),
            })
            skipped_keys.add(pair)
            processed_count += 1
            bytes_processed += row_size
            journal["skipped"] = skipped_out
            _save_json(jpath, journal)
            _emit_progress(
                report_progress,
                step=f"正在清第 {processed_count} 个，一共 {total} 个",
                done=processed_count, total=total,
                bytes_done=bytes_processed, bytes_total=bytes_total,
            )
            continue

        try:
            copy_path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            _drop_planned_row(pair, row)
            skipped_out.append({
                "assetId": aid,
                "relPath": rel,
                "code": "copy_locked",
                "message": REASON_TEXT["copy_locked"],
            })
            skipped_keys.add(pair)
            processed_count += 1
            bytes_processed += row_size
            journal["skipped"] = skipped_out
            _save_json(jpath, journal)
            _emit_progress(
                report_progress,
                step=f"正在清第 {processed_count} 个，一共 {total} 个",
                done=processed_count, total=total,
                bytes_done=bytes_processed, bytes_total=bytes_total,
            )
            continue

        if after_step is not None:
            after_step("after_unlink", aid)

        cleared_at = now_iso()
        row["state"] = "cleared"
        row["clearedAt"] = cleared_at
        _save_cleared_copies(workspace, cleared_doc)

        entry_out = {
            "assetId": aid,
            "title": ev["title"],
            "relPath": rel,
            "bytes": row_size,
            "clearedAt": cleared_at,
        }
        cleared_out.append(entry_out)
        done_keys.add(pair)
        freed_bytes += row_size
        processed_count += 1
        bytes_processed += row_size
        journal["cleared"] = cleared_out
        journal["skipped"] = skipped_out
        journal["freedBytes"] = freed_bytes
        _save_json(jpath, journal)
        _emit_progress(
            report_progress,
            step=f"正在清第 {processed_count} 个，一共 {total} 个",
            done=processed_count, total=total,
            bytes_done=bytes_processed, bytes_total=bytes_total,
        )
        if after_step is not None:
            after_step("after_mark_cleared", aid)

    if stopped:
        # Remove remaining un-deleted planned rows so plan_clear keeps them ready next time.
        dirty = False
        for pair in entries:
            if pair in done_keys or pair in skipped_keys:
                continue
            row = cleared_by_key.get(pair)
            if row is not None and row.get("receiptId") == receipt_id and row.get("state") == "planned":
                copy_path = _resolve_copy_path(workspace, pair[1])
                if copy_path is not None and copy_path.exists():
                    if row in cleared_list:
                        cleared_list.remove(row)
                    cleared_by_key.pop(pair, None)
                    dirty = True
        if dirty:
            _save_cleared_copies(workspace, cleared_doc)

        result: JsonRecord = {
            "receiptId": receipt_id,
            "cleared": cleared_out,
            "skipped": skipped_out,
            "freedBytes": freed_bytes,
            "stopped": True,
        }
        journal["status"] = "stopped"
        journal["cleared"] = cleared_out
        journal["skipped"] = skipped_out
        journal["freedBytes"] = freed_bytes
        journal["result"] = result
        _save_json(jpath, journal)
        return result

    result = {
        "receiptId": receipt_id,
        "cleared": cleared_out,
        "skipped": skipped_out,
        "freedBytes": freed_bytes,
    }
    journal["status"] = "done"
    journal["cleared"] = cleared_out
    journal["skipped"] = skipped_out
    journal["freedBytes"] = freed_bytes
    journal["result"] = result
    _save_json(jpath, journal)
    return result


def clear_copies(
    app: StudioApplication,
    project_id: str,
    asset_ids: Sequence[str],
    *,
    revision: int | str,
    key: str,
    _after_step: StepHook | None = None,
    _report_progress: ProgressFn | None = None,
    _should_stop: ShouldStopFn | None = None,
) -> JsonRecord:
    """Re-verify selected project copies under lock, write manifest first, then unlink directly."""
    selected_ids = _validate_asset_ids(asset_ids)
    assert selected_ids is not None
    clean_key = _validate_key(key)
    report_progress, should_stop = _resolve_execution_hooks(_report_progress, _should_stop)
    project, workspace = _get_project_and_workspace(app, project_id)
    pid = str(project["id"])
    digest = stable_json_hash({"action": "clear", "projectId": pid, "assetIds": sorted(selected_ids)})

    with _state_lock(app), _project_lock(workspace):
        jpath = _journal_path(app, clean_key)
        existing = _load_journal_optional(jpath)
        if existing is not None:
            if existing.get("digest") != digest:
                raise WorkCopiesError(409, "key_conflict", "这次操作内容和上次不一样，请重新发起")
            if existing.get("status") == "done":
                return dict(existing["result"])
            # Resume stopped/clearing journal by restoring planned entries that are still in usage.
            if existing.get("status") == "stopped":
                _, usage_doc = _load_usage_strict(workspace)
                _, cleared_doc = _load_cleared_copies(workspace)
                usage_by_key = {(str(u["assetId"]), str(u["relPath"])): u for u in usage_doc["items"]}
                cleared_by_key = {(r["assetId"], r["relPath"]): r for r in cleared_doc["items"]}
                receipt_id = str(existing["receiptId"])
                done_keys = {(str(x["assetId"]), str(x["relPath"])) for x in existing.get("cleared") or ()}
                skipped_keys = {(str(x["assetId"]), str(x.get("relPath") or "")) for x in existing.get("skipped") or ()}
                changed_doc = False
                for pair in _journal_entries(existing, cleared_doc["items"], receipt_id=receipt_id):
                    if pair in done_keys or pair in skipped_keys or pair in cleared_by_key:
                        continue
                    usage_item = usage_by_key.get(pair)
                    if usage_item is None:
                        continue
                    copy_path = _resolve_copy_path(workspace, pair[1])
                    if copy_path is None or not copy_path.is_file():
                        continue
                    st = copy_path.lstat()
                    cleared_doc["items"].append({
                        "assetId": pair[0],
                        "version": 1,
                        "relPath": pair[1],
                        "sha256": str(usage_item["sha256"]),
                        "size": int(st.st_size),
                        "mtimeNs": int(st.st_mtime_ns),
                        "usedBy": [],
                        "archive": [],
                        "state": "planned",
                        "receiptId": receipt_id,
                        "clearedAt": None,
                        "restoredAt": None,
                    })
                    changed_doc = True
                if changed_doc:
                    cleared_doc["revision"] = int(cleared_doc.get("revision") or 0) + 1
                    _save_cleared_copies(workspace, cleared_doc)
                existing["status"] = "clearing"
                _save_json(jpath, existing)
            return _run_clear_journal(
                app, workspace, pid, jpath, existing,
                after_step=_after_step,
                report_progress=report_progress,
                should_stop=should_stop,
            )

        local_root = _resolve_local_root(app)
        loc_info_map = _load_location_info_map(app)
        index = _load_index_strict(app)
        _, usage_doc = _load_usage_strict(workspace)
        _, cleared_doc = _load_cleared_copies(workspace)
        current_rev = _current_revision(usage_doc, cleared_doc)
        if not _revision_matches(revision, current_rev):
            raise WorkCopiesError(409, "stale_revision", "这份列表已经变了，请刷新后再清")

        project_docs, had_unreadable_doc = _scan_project_files(workspace)
        busy = _is_project_busy(app, pid, workspace)

        # Group ALL usage entries by assetId so duplicate copies of one asset are all included.
        usage_by_id: dict[str, list[JsonRecord]] = {}
        for u in usage_doc["items"]:
            usage_by_id.setdefault(str(u["assetId"]), []).append(u)

        planned_rows: list[JsonRecord] = []
        skipped: list[JsonRecord] = []
        receipt_id = f"wc-{uuid.uuid4().hex[:16]}"
        cleared_by_key = {(r["assetId"], r["relPath"]): r for r in cleared_doc["items"]}

        for aid in selected_ids:
            matching_items = usage_by_id.get(aid) or []
            if not matching_items:
                skipped.append({"assetId": aid, "relPath": "", "code": "not_in_usage", "message": REASON_TEXT["not_in_usage"]})
                continue
            for usage_item in matching_items:
                ev = _evaluate_usage_item(
                    app, usage_item, workspace, index, local_root, loc_info_map,
                    project_docs, had_unreadable_doc, busy,
                    verify_hashes=False,
                )
                if not ev["canClear"]:
                    skipped.append({
                        "assetId": aid,
                        "relPath": ev["relPath"],
                        "code": str(ev["reason"] or "blocked"),
                        "message": str(ev["reasonText"] or "这份副本现在不能清"),
                    })
                    continue
                row = {
                    "assetId": aid,
                    "version": int(ev["_version"]),
                    "relPath": ev["relPath"],
                    "sha256": ev["_sha256"],
                    "size": int(ev["_size"]),
                    "mtimeNs": int(ev["_mtimeNs"]),
                    "usedBy": list(ev["usedBy"]),
                    "archive": [
                        {"locationId": a["locationId"], "label": a["label"]}
                        for a in ev["archive"]
                    ],
                    "state": "planned",
                    "receiptId": receipt_id,
                    "clearedAt": None,
                    "restoredAt": None,
                }
                planned_rows.append(row)
                key_pair = (aid, ev["relPath"])
                if key_pair in cleared_by_key:
                    idx = cleared_doc["items"].index(cleared_by_key[key_pair])
                    cleared_doc["items"][idx] = row
                    cleared_by_key[key_pair] = row
                else:
                    cleared_doc["items"].append(row)
                    cleared_by_key[key_pair] = row

        if not planned_rows:
            return {
                "receiptId": receipt_id,
                "cleared": [],
                "skipped": skipped,
                "freedBytes": 0,
            }

        # Write manifest BEFORE deleting a single file.
        cleared_doc["revision"] = int(cleared_doc.get("revision") or 0) + 1
        _save_cleared_copies(workspace, cleared_doc)

        journal = {
            "schema": 1,
            "action": "clear",
            "status": "clearing",
            "digest": digest,
            "projectId": pid,
            "receiptId": receipt_id,
            "assetIds": [r["assetId"] for r in planned_rows],
            "entries": [{"assetId": r["assetId"], "relPath": r["relPath"]} for r in planned_rows],
            "cleared": [],
            "skipped": skipped,
            "freedBytes": 0,
        }
        _save_json(jpath, journal)
        if _after_step is not None:
            _after_step("after_plan", planned_rows[0]["assetId"])

        return _run_clear_journal(
            app, workspace, pid, jpath, journal,
            after_step=_after_step,
            report_progress=report_progress,
            should_stop=should_stop,
        )


def _offline_disk_labels_for_asset(
    app: StudioApplication,
    asset: Mapping[str, JsonValue] | None,
    row: Mapping[str, JsonValue],
    index: Mapping[str, JsonValue],
    local_root: Path,
    loc_info_map: Mapping[str, Mapping[str, JsonValue]],
) -> tuple[list[str], int]:
    """Return ``(offline_labels, online_location_count)`` for non-cloud locations."""
    offline_labels: list[str] = []
    online_count = 0
    if asset is not None:
        for loc in _candidate_locations(asset, index):
            loc_id = str(loc.get("locationId") or "local")
            if loc_id == "cloud":
                continue
            root, online, label = _resolve_disk_root_and_status(app, loc_id, local_root, loc_info_map)
            if online and root is not None:
                online_count += 1
            else:
                lbl = str(loc.get("label") or label)
                if lbl not in offline_labels:
                    offline_labels.append(lbl)
    if not offline_labels and online_count == 0:
        for saved in row.get("archive") or ():
            if isinstance(saved, Mapping) and saved.get("locationId") != "local":
                lbl = str(saved.get("label") or saved.get("locationId"))
                if lbl not in offline_labels:
                    offline_labels.append(lbl)
    return offline_labels, online_count


def _classify_restore_source_error(
    app: StudioApplication,
    asset: Mapping[str, JsonValue] | None,
    row: Mapping[str, JsonValue],
    index: Mapping[str, JsonValue],
    local_root: Path,
    loc_info_map: Mapping[str, Mapping[str, JsonValue]],
    exc: take_assets.TakeAssetsError,
) -> tuple[str, str]:
    """Distinguish ``source_offline`` (disk missing) from ``archive_changed`` (disk online, file bad/gone)."""
    offline_labels, online_count = _offline_disk_labels_for_asset(
        app, asset, row, index, local_root, loc_info_map,
    )
    if online_count == 0 and offline_labels:
        return "source_offline", _offline_reason_text(offline_labels, for_restore=True)
    if offline_labels and "没插上" in str(exc.message):
        return "source_offline", _offline_reason_text(offline_labels, for_restore=True)
    return "archive_changed", REASON_TEXT["archive_changed_restore"]


def _asset_for_restore_lookup(asset: Mapping[str, JsonValue], expected_sha: str, expected_version: int | None) -> Mapping[str, JsonValue]:
    versions = asset.get("versions") or []
    if not versions:
        return asset
    latest = versions[-1]
    if str(latest.get("sha256") or "") == expected_sha:
        return asset
    for ver in reversed(versions):
        if not isinstance(ver, Mapping):
            continue
        if str(ver.get("sha256") or "") == expected_sha:
            if expected_version is None or ver.get("version") == expected_version or len(versions) > 1:
                cloned = deepcopy(dict(asset))
                cloned["versions"] = [deepcopy(dict(ver))]
                return cloned
    return asset


def _cleanup_restore_temps(dest: Path) -> None:
    parent = dest.parent
    if not parent.is_dir():
        return
    prefix = f".{dest.name}."
    for entry in list(parent.iterdir()):
        if entry.name.startswith(prefix) and entry.name.endswith(".restore.tmp"):
            try:
                entry.unlink(missing_ok=True)
            except OSError:
                pass


def _sha256_cancellable(path: Path, should_stop: ShouldStopFn | None) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            if _check_stop(should_stop):
                raise _RestoreStopped()
            chunk = handle.read(_COPY_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _copy_file_verified_no_overwrite(
    src: Path,
    dest: Path,
    expected_sha: str,
    expected_size: int,
    mtime_ns: int,
    *,
    aid: str,
    after_step: StepHook | None = None,
    should_stop: ShouldStopFn | None = None,
) -> str:
    """Copy ``src`` to ``dest`` atomically, verifying SHA-256 and restoring ``mtime_ns``.

    Honors ``should_stop`` between chunks and deletes any partial temp file immediately.
    Returns ``"restored"`` or ``"target_exists"``.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        free = int(shutil.disk_usage(dest.parent).free)
    except OSError as exc:
        raise WorkCopiesError(503, "copies_unreadable", "暂时无法检查作品盘剩余空间，先没放回") from exc
    if free < expected_size:
        raise WorkCopiesError(507, "no_space", "作品所在盘空间不够了，先没放回")

    if _check_stop(should_stop):
        raise _RestoreStopped()

    fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=f".{dest.name}.", suffix=".restore.tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as out_handle, src.open("rb") as in_handle:
            while True:
                if _check_stop(should_stop):
                    raise _RestoreStopped()
                chunk = in_handle.read(_COPY_CHUNK_BYTES)
                if not chunk:
                    break
                out_handle.write(chunk)
            out_handle.flush()
            os.fsync(out_handle.fileno())
        if after_step is not None:
            after_step("after_temp_write", aid)
        if tmp_path.stat().st_size != expected_size or _sha256_cancellable(tmp_path, should_stop) != expected_sha:
            raise WorkCopiesError(503, "copies_unreadable", "放回时核对指纹没通过，原来的文件没有动")
        if _check_stop(should_stop):
            raise _RestoreStopped()
        os.utime(tmp_path, ns=(mtime_ns, mtime_ns))

        try:
            os.link(tmp_path, dest)
        except FileExistsError:
            return "target_exists"
        except OSError as exc:
            if exc.errno not in _HARDLINK_FALLBACK_ERRNOS:
                raise
            if dest.exists() or dest.is_symlink():
                return "target_exists"
            os.replace(tmp_path, dest)
            tmp_path = None  # type: ignore[assignment]
        else:
            tmp_path.unlink(missing_ok=True)
            tmp_path = None  # type: ignore[assignment]
        return "restored"
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


def _run_restore_journal(
    app: StudioApplication,
    workspace: Path,
    jpath: Path,
    journal: JsonRecord,
    *,
    after_step: StepHook | None = None,
    raise_on_offline: bool = True,
    report_progress: ProgressFn | None = None,
    should_stop: ShouldStopFn | None = None,
) -> JsonRecord:
    local_root = _resolve_local_root(app)
    loc_info_map = _load_location_info_map(app)
    index = _load_index_strict(app)
    _, cleared_doc = _load_cleared_copies(workspace)
    cleared_list = cleared_doc["items"]
    cleared_by_key = {(row["assetId"], row["relPath"]): row for row in cleared_list}
    receipt_id = str(journal["receiptId"])
    entries = _journal_entries(journal, cleared_list)
    restored_out: list[JsonRecord] = list(journal.get("restored") or [])
    skipped_out: list[JsonRecord] = list(journal.get("skipped") or [])
    done_keys = {(str(x["assetId"]), str(x["relPath"])) for x in restored_out}
    skipped_keys = {(str(x["assetId"]), str(x.get("relPath") or "")) for x in skipped_out}
    offline_errors: list[str] = []

    total = len(entries)
    bytes_total = sum(int(cleared_by_key[k]["size"]) for k in entries if k in cleared_by_key)
    processed_count = sum(1 for k in entries if k in done_keys or k in skipped_keys)
    bytes_processed = sum(
        int(cleared_by_key[k]["size"])
        for k in entries
        if k in cleared_by_key and (k in done_keys or k in skipped_keys)
    )
    stopped = False

    for pair in entries:
        aid, rel = pair
        if pair in done_keys or pair in skipped_keys:
            continue
        row = cleared_by_key.get(pair)
        if row is None or row["state"] == "restored":
            continue
        if _check_stop(should_stop):
            stopped = True
            break

        row_size = int(row["size"])
        dest = _resolve_copy_path(workspace, rel)
        if dest is None:
            skipped_out.append({"assetId": aid, "relPath": rel, "code": "target_exists", "message": REASON_TEXT["target_exists"]})
            skipped_keys.add(pair)
            processed_count += 1
            bytes_processed += row_size
            _emit_progress(
                report_progress,
                step=f"正在放回第 {processed_count} 个，一共 {total} 个",
                done=processed_count, total=total,
                bytes_done=bytes_processed, bytes_total=bytes_total,
            )
            continue
        _cleanup_restore_temps(dest)

        # If destination already exists: identical size + SHA-256 counts as restored
        # (restoring mtimeNs); otherwise refuse to overwrite (target_exists).
        if dest.exists() or dest.is_symlink():
            is_match = False
            if (
                not dest.is_symlink()
                and dest.is_file()
                and dest.stat().st_size == row_size
            ):
                try:
                    is_match = _sha256_cancellable(dest, should_stop) == str(row["sha256"])
                except _RestoreStopped:
                    stopped = True
                    break
                except OSError:
                    is_match = False
            if not is_match:
                skipped_out.append({"assetId": aid, "relPath": rel, "code": "target_exists", "message": REASON_TEXT["target_exists"]})
                skipped_keys.add(pair)
                processed_count += 1
                bytes_processed += row_size
                journal["skipped"] = skipped_out
                _save_json(jpath, journal)
                _emit_progress(
                    report_progress,
                    step=f"正在放回第 {processed_count} 个，一共 {total} 个",
                    done=processed_count, total=total,
                    bytes_done=bytes_processed, bytes_total=bytes_total,
                )
                continue
            os.utime(dest, ns=(int(row["mtimeNs"]), int(row["mtimeNs"])))
            restored_at = now_iso()
            row["state"] = "restored"
            row["restoredAt"] = restored_at
            cleared_doc["revision"] = int(cleared_doc.get("revision") or 0) + 1
            _save_cleared_copies(workspace, cleared_doc)
            restored_out.append({
                "assetId": aid,
                "relPath": rel,
                "bytes": row_size,
                "sha256": row["sha256"],
                "restoredAt": restored_at,
            })
            done_keys.add(pair)
            processed_count += 1
            bytes_processed += row_size
            journal["restored"] = restored_out
            journal["skipped"] = skipped_out
            _save_json(jpath, journal)
            _emit_progress(
                report_progress,
                step=f"正在放回第 {processed_count} 个，一共 {total} 个",
                done=processed_count, total=total,
                bytes_done=bytes_processed, bytes_total=bytes_total,
            )
            if after_step is not None:
                after_step("after_mark_restored", aid)
            continue

        asset = asset_library_index.get_asset(index, aid)
        if asset is None:
            skipped_out.append({"assetId": aid, "relPath": rel, "code": "archive_changed", "message": REASON_TEXT["archive_changed_restore"]})
            skipped_keys.add(pair)
            processed_count += 1
            bytes_processed += row_size
            _emit_progress(
                report_progress,
                step=f"正在放回第 {processed_count} 个，一共 {total} 个",
                done=processed_count, total=total,
                bytes_done=bytes_processed, bytes_total=bytes_total,
            )
            continue
        lookup_asset = _asset_for_restore_lookup(asset, str(row["sha256"]), row.get("version"))
        try:
            src_path, _canon_rel, src_sha, src_size = take_assets._locate_verified_source(
                app, dict(lookup_asset), local_root, index=index,
            )
        except take_assets.TakeAssetsError as exc:
            err_code, err_msg = _classify_restore_source_error(
                app, asset, row, index, local_root, loc_info_map, exc,
            )
            if err_code == "source_offline":
                offline_errors.append(err_msg)
            skipped_out.append({"assetId": aid, "relPath": rel, "code": err_code, "message": err_msg})
            skipped_keys.add(pair)
            processed_count += 1
            bytes_processed += row_size
            _emit_progress(
                report_progress,
                step=f"正在放回第 {processed_count} 个，一共 {total} 个",
                done=processed_count, total=total,
                bytes_done=bytes_processed, bytes_total=bytes_total,
            )
            continue

        if src_sha != str(row["sha256"]) or src_size != row_size:
            skipped_out.append({"assetId": aid, "relPath": rel, "code": "archive_changed", "message": REASON_TEXT["archive_changed_restore"]})
            skipped_keys.add(pair)
            processed_count += 1
            bytes_processed += row_size
            _emit_progress(
                report_progress,
                step=f"正在放回第 {processed_count} 个，一共 {total} 个",
                done=processed_count, total=total,
                bytes_done=bytes_processed, bytes_total=bytes_total,
            )
            continue

        try:
            outcome = _copy_file_verified_no_overwrite(
                src_path, dest, str(row["sha256"]), row_size, int(row["mtimeNs"]),
                aid=aid, after_step=after_step, should_stop=should_stop,
            )
        except _RestoreStopped:
            _cleanup_restore_temps(dest)
            stopped = True
            break

        if outcome == "target_exists":
            skipped_out.append({"assetId": aid, "relPath": rel, "code": "target_exists", "message": REASON_TEXT["target_exists"]})
            skipped_keys.add(pair)
            processed_count += 1
            bytes_processed += row_size
            _emit_progress(
                report_progress,
                step=f"正在放回第 {processed_count} 个，一共 {total} 个",
                done=processed_count, total=total,
                bytes_done=bytes_processed, bytes_total=bytes_total,
            )
            continue
        if after_step is not None:
            after_step("after_replace", aid)

        restored_at = now_iso()
        row["state"] = "restored"
        row["restoredAt"] = restored_at
        cleared_doc["revision"] = int(cleared_doc.get("revision") or 0) + 1
        _save_cleared_copies(workspace, cleared_doc)

        restored_out.append({
            "assetId": aid,
            "relPath": rel,
            "bytes": row_size,
            "sha256": row["sha256"],
            "restoredAt": restored_at,
        })
        done_keys.add(pair)
        processed_count += 1
        bytes_processed += row_size
        journal["restored"] = restored_out
        journal["skipped"] = skipped_out
        _save_json(jpath, journal)
        _emit_progress(
            report_progress,
            step=f"正在放回第 {processed_count} 个，一共 {total} 个",
            done=processed_count, total=total,
            bytes_done=bytes_processed, bytes_total=bytes_total,
        )
        if after_step is not None:
            after_step("after_mark_restored", aid)

    if stopped:
        result: JsonRecord = {
            "receiptId": receipt_id,
            "restored": restored_out,
            "skipped": skipped_out,
            "stopped": True,
        }
        journal["status"] = "stopped"
        journal["restored"] = restored_out
        journal["skipped"] = skipped_out
        journal["result"] = result
        _save_json(jpath, journal)
        return result

    if not restored_out and offline_errors and raise_on_offline:
        jpath.unlink(missing_ok=True)
        raise WorkCopiesError(409, "source_offline", offline_errors[0])

    result = {
        "receiptId": receipt_id,
        "restored": restored_out,
        "skipped": skipped_out,
    }
    journal["status"] = "waiting_disk" if offline_errors else "done"
    journal["restored"] = restored_out
    journal["skipped"] = skipped_out
    journal["result"] = result
    _save_json(jpath, journal)
    return result


def restore_copies(
    app: StudioApplication,
    project_id: str,
    asset_ids: Sequence[str] | None = None,
    *,
    key: str,
    _after_step: StepHook | None = None,
    _report_progress: ProgressFn | None = None,
    _should_stop: ShouldStopFn | None = None,
) -> JsonRecord:
    """Restore cleared copies back to their exact original paths using current index locations."""
    selected_ids = _validate_asset_ids(asset_ids, allow_none=True)
    clean_key = _validate_key(key)
    report_progress, should_stop = _resolve_execution_hooks(_report_progress, _should_stop)
    project, workspace = _get_project_and_workspace(app, project_id)
    pid = str(project["id"])
    digest = stable_json_hash({"action": "restore", "projectId": pid, "assetIds": sorted(selected_ids) if selected_ids is not None else None})

    with _state_lock(app), _project_lock(workspace):
        jpath = _journal_path(app, clean_key)
        existing = _load_journal_optional(jpath)
        if existing is not None:
            if existing.get("digest") != digest:
                raise WorkCopiesError(409, "key_conflict", "这次操作内容和上次不一样，请重新发起")
            if existing.get("status") == "done":
                return dict(existing["result"])
            if existing.get("status") == "stopped":
                existing["status"] = "restoring"
                _save_json(jpath, existing)
            return _run_restore_journal(
                app, workspace, jpath, existing,
                after_step=_after_step,
                report_progress=report_progress,
                should_stop=should_stop,
            )

        _, cleared_doc = _load_cleared_copies(workspace)
        skipped: list[JsonRecord] = []
        target_rows: list[JsonRecord] = []
        if selected_ids is None:
            target_rows = [row for row in cleared_doc["items"] if row["state"] == "cleared"]
        else:
            cleared_by_id: dict[str, list[JsonRecord]] = {}
            for row in cleared_doc["items"]:
                if row["state"] == "cleared":
                    cleared_by_id.setdefault(row["assetId"], []).append(row)
            for aid in selected_ids:
                matches = cleared_by_id.get(aid) or []
                if not matches:
                    skipped.append({"assetId": aid, "relPath": "", "code": "not_cleared", "message": REASON_TEXT["not_cleared"]})
                else:
                    target_rows.extend(matches)

        receipt_id = f"wc-{uuid.uuid4().hex[:16]}"
        if not target_rows:
            return {"receiptId": receipt_id, "restored": [], "skipped": skipped}

        journal = {
            "schema": 1,
            "action": "restore",
            "status": "restoring",
            "digest": digest,
            "projectId": pid,
            "receiptId": receipt_id,
            "assetIds": [r["assetId"] for r in target_rows],
            "entries": [{"assetId": r["assetId"], "relPath": r["relPath"]} for r in target_rows],
            "restored": [],
            "skipped": skipped,
        }
        _save_json(jpath, journal)
        return _run_restore_journal(
            app, workspace, jpath, journal,
            after_step=_after_step,
            report_progress=report_progress,
            should_stop=should_stop,
        )


def _precheck_restore_online(app: StudioApplication, project_id: str, asset_ids: Sequence[str] | None) -> tuple[int, list[JsonRecord]]:
    """Fast metadata-only pre-check before starting the background restore job.

    Raises 409 ``source_offline`` when there are cleared targets and NONE of them
    have any online archive location. Returns ``(revision, target_rows)``.
    """
    selected_ids = _validate_asset_ids(asset_ids, allow_none=True)
    _, workspace = _get_project_and_workspace(app, project_id)
    local_root = _resolve_local_root(app)
    loc_info_map = _load_location_info_map(app)
    index = _load_index_strict(app)
    _, cleared_doc = _load_cleared_copies(workspace)
    revision = int(cleared_doc.get("revision") or 0)

    if selected_ids is None:
        target_rows = [row for row in cleared_doc["items"] if row["state"] == "cleared"]
    else:
        wanted = set(selected_ids)
        target_rows = [row for row in cleared_doc["items"] if row["state"] == "cleared" and row["assetId"] in wanted]

    if not target_rows:
        return revision, []

    any_online = False
    offline_labels: list[str] = []
    for row in target_rows:
        asset = asset_library_index.get_asset(index, row["assetId"])
        if asset is None:
            # Missing index entry is archive_changed, not offline disk.
            any_online = True
            break
        labels, online_count = _offline_disk_labels_for_asset(
            app, asset, row, index, local_root, loc_info_map,
        )
        if online_count > 0:
            any_online = True
            break
        for lbl in labels:
            if lbl not in offline_labels:
                offline_labels.append(lbl)

    if not any_online and offline_labels:
        raise WorkCopiesError(409, "source_offline", _offline_reason_text(offline_labels, for_restore=True))
    return revision, target_rows


def _has_active_journals(jdir: Path) -> bool:
    if not jdir.is_dir():
        return False
    for jpath in sorted(jdir.glob("op-*.json")):
        try:
            journal = _load_journal_optional(jpath)
        except WorkCopiesError:
            continue
        if journal and journal.get("status") in _ACTIVE_JOURNAL_STATES:
            return True
    return False


def _run_boot_recovery(app: StudioApplication, lock_fd: int) -> None:
    try:
        jdir = _journal_dir(app)
        if not jdir.is_dir():
            return
        with _state_lock(app):
            for jpath in sorted(jdir.glob("op-*.json")):
                try:
                    journal = _load_journal_optional(jpath)
                    if not journal:
                        continue
                    status = journal.get("status")
                    if status not in _ACTIVE_JOURNAL_STATES:
                        continue
                    pid = str(journal.get("projectId") or "")
                    if not pid:
                        continue
                    _, workspace = _get_project_and_workspace(app, pid)
                    with _project_lock(workspace):
                        if journal.get("action") == "clear" and status == "clearing":
                            _run_clear_journal(app, workspace, pid, jpath, journal)
                        elif journal.get("action") == "restore" and status in {"restoring", "waiting_disk"}:
                            _run_restore_journal(app, workspace, jpath, journal, raise_on_offline=False)
                except Exception as exc:
                    _LOGGER.warning("恢复作品副本操作失败 %s：%s", jpath.name, type(exc).__name__)
    except Exception as exc:
        _LOGGER.warning("作品副本开机恢复跳过：%s", type(exc).__name__)
    finally:
        try:
            os.close(lock_fd)
        except OSError:
            pass


def footage_boot(app: StudioApplication) -> None:
    """Return within 1s and start at most one background daemon thread guarded by a file lock."""
    try:
        jdir = _journal_dir(app)
        if not _has_active_journals(jdir):
            return
        lock_path = _state_dir(app) / _BOOT_LOCK_SUBPATH
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            return
        except OSError:
            os.close(fd)
            return
        thread = threading.Thread(
            target=_run_boot_recovery,
            args=(app, fd),
            name="work-copies-boot",
            daemon=True,
        )
        try:
            thread.start()
        except Exception:
            os.close(fd)
            raise
    except Exception as exc:
        _LOGGER.warning("作品副本开机恢复启动跳过：%s", type(exc).__name__)


def _evict_job_record_path(app: StudioApplication, key: str) -> Path:
    digest = stable_json_hash(key)[:24]
    return _journal_dir(app) / f"evict-job-{digest}.json"


def _precheck_evict_locked(
    app: StudioApplication,
    workspace: Path,
    project_id: str,
    selected_ids: Sequence[str],
    *,
    revision: int | str,
) -> tuple[int, int]:
    """Metadata-only pre-check before starting the background eviction job.

    Raises 409 ``stale_revision`` or 409 ``nothing_to_clear`` before any job is created.
    Returns ``(total_clearable_rows, bytes_total)``.
    """
    local_root = _resolve_local_root(app)
    loc_info_map = _load_location_info_map(app)
    index = _load_index_strict(app)
    _, usage_doc = _load_usage_strict(workspace)
    _, cleared_doc = _load_cleared_copies(workspace)
    current_rev = _current_revision(usage_doc, cleared_doc)
    if not _revision_matches(revision, current_rev):
        raise WorkCopiesError(409, "stale_revision", "这份列表已经变了，请刷新后再清")

    project_docs, had_unreadable_doc = _scan_project_files(workspace)
    busy = _is_project_busy(app, project_id, workspace)
    usage_by_id: dict[str, list[JsonRecord]] = {}
    for u in usage_doc["items"]:
        usage_by_id.setdefault(str(u["assetId"]), []).append(u)

    clearable_count = 0
    bytes_total = 0
    first_skip_msg = ""
    for aid in selected_ids:
        matching_items = usage_by_id.get(aid) or []
        if not matching_items:
            if not first_skip_msg:
                first_skip_msg = REASON_TEXT["not_in_usage"]
            continue
        for usage_item in matching_items:
            ev = _evaluate_usage_item(
                app, usage_item, workspace, index, local_root, loc_info_map,
                project_docs, had_unreadable_doc, busy,
                verify_hashes=False,
            )
            if not ev["canClear"]:
                if not first_skip_msg:
                    first_skip_msg = str(ev["reasonText"] or "这份副本现在不能清")
                continue
            clearable_count += 1
            bytes_total += int(ev["_size"])

    if clearable_count == 0:
        msg = f"没有能移走的副本（{first_skip_msg}）" if first_skip_msg else "没有能移走的副本"
        raise WorkCopiesError(409, "nothing_to_clear", msg)
    return clearable_count, bytes_total


def _launch_evict_job(
    app: StudioApplication,
    project_id: str,
    asset_ids: Sequence[str],
    *,
    revision: int | str,
    raw_key: object,
) -> str:
    from studio.desk import jobs

    selected_ids = _validate_asset_ids(asset_ids)
    assert selected_ids is not None
    clean_key = _validate_key(raw_key)
    project, workspace = _get_project_and_workspace(app, project_id)
    pid = str(project["id"])
    digest = stable_json_hash({"action": "clear", "projectId": pid, "assetIds": sorted(selected_ids)})

    with _state_lock(app), _project_lock(workspace):
        rec_path = _evict_job_record_path(app, clean_key)
        saved_job = _load_journal_optional(rec_path)
        if saved_job is not None:
            if saved_job.get("digest") != digest:
                raise WorkCopiesError(409, "key_conflict", "这次操作内容和上次不一样，请重新发起")
            if saved_job.get("jobId"):
                return str(saved_job["jobId"])

        jpath = _journal_path(app, clean_key)
        existing = _load_journal_optional(jpath)
        if existing is not None:
            if existing.get("digest") != digest:
                raise WorkCopiesError(409, "key_conflict", "这次操作内容和上次不一样，请重新发起")
            if existing.get("jobId"):
                return str(existing["jobId"])
            entries = existing.get("entries") or ()
            total = len(entries) or len(selected_ids)
            bytes_total = 0
        else:
            total, bytes_total = _precheck_evict_locked(
                app, workspace, pid, selected_ids, revision=revision,
            )

        execution_id = uuid.uuid4().hex
        job_id = "desk-" + execution_id
        args = dict(kind="desk", inputRevision=revision, key=execution_id, jobId=job_id)
        last_progress: JsonRecord = {
            "done": 0, "total": total, "bytesDone": 0, "bytesTotal": bytes_total,
        }
        initial_step = f"正在清第 1 个，一共 {total} 个" if total > 0 else "准备清理"
        jobs.start_job(
            app,
            **args,
            owner={"pid": os.getpid()},
            stepReceipt={
                "state": "running",
                "step": initial_step,
                "canStop": True,
                "progress": dict(last_progress),
            },
        )
        _save_json(rec_path, {
            "schema": 1,
            "action": "clear",
            "digest": digest,
            "projectId": pid,
            "jobId": job_id,
        })

    def report_progress(**progress: JsonValue) -> None:
        step = progress.pop("step", "正在移走")
        last_progress.clear()
        last_progress.update(progress)
        jobs.start_job(
            app,
            **args,
            stepReceipt={
                "state": "running",
                "step": step,
                "progress": dict(progress),
                "canStop": True,
            },
        )

    def run() -> None:
        try:
            data = clear_copies(
                app,
                pid,
                selected_ids,
                revision=revision,
                key=clean_key,
                _report_progress=report_progress,
                _should_stop=lambda: jobs.is_stopping(app, job_id),
            )
            if isinstance(data, dict) and data.get("stopped"):
                receipt = {"state": "stopped", "step": "已停下", "result": data}
            else:
                receipt = {"state": "done", "step": "已完成", "result": data}
            if last_progress:
                receipt["progress"] = dict(last_progress)
        except WorkCopiesError as exc:
            receipt = {
                "state": "failed",
                "step": exc.message,
                "result": {"code": exc.code, "message": exc.message},
            }
            if last_progress:
                receipt["progress"] = dict(last_progress)
        except Exception as exc:
            _LOGGER.warning("后台移走失败：%s", type(exc).__name__)
            receipt = {
                "state": "failed",
                "step": "移走没做完，已经移走的随时能放回来",
                "result": {"code": "copies_unreadable", "message": "移走没做完，已经移走的随时能放回来"},
            }
            if last_progress:
                receipt["progress"] = dict(last_progress)
        jobs.start_job(app, **args, stepReceipt=receipt)

    threading.Thread(target=run, name=job_id, daemon=True).start()
    return job_id


def _launch_restore_job(app: StudioApplication, project_id: str, asset_ids: Sequence[str] | None, raw_key: str) -> str:
    from studio.desk import jobs

    revision, target_rows = _precheck_restore_online(app, project_id, asset_ids)
    total = len(target_rows)
    bytes_total = sum(int(r["size"]) for r in target_rows)
    execution_id = uuid.uuid4().hex
    job_id = "desk-" + execution_id
    args = dict(kind="desk", inputRevision=revision, key=execution_id, jobId=job_id)
    last_progress: JsonRecord = {
        "done": 0, "total": total, "bytesDone": 0, "bytesTotal": bytes_total,
    }
    jobs.start_job(
        app,
        **args,
        owner={"pid": os.getpid()},
        stepReceipt={
            "state": "running",
            "step": "准备放回",
            "canStop": True,
            "progress": dict(last_progress),
        },
    )

    def report_progress(**progress: JsonValue) -> None:
        step = progress.pop("step", "正在放回")
        last_progress.clear()
        last_progress.update(progress)
        jobs.start_job(
            app,
            **args,
            stepReceipt={
                "state": "running",
                "step": step,
                "progress": dict(progress),
                "canStop": True,
            },
        )

    def run() -> None:
        try:
            data = restore_copies(
                app,
                project_id,
                asset_ids,
                key=raw_key,
                _report_progress=report_progress,
                _should_stop=lambda: jobs.is_stopping(app, job_id),
            )
            if isinstance(data, dict) and data.get("stopped"):
                receipt = {"state": "stopped", "step": "已停下", "result": data}
            else:
                receipt = {"state": "done", "step": "已完成", "result": data}
            if last_progress:
                receipt["progress"] = dict(last_progress)
        except WorkCopiesError as exc:
            receipt = {
                "state": "failed",
                "step": exc.message,
                "result": {"code": exc.code, "message": exc.message},
            }
            if last_progress:
                receipt["progress"] = dict(last_progress)
        except Exception as exc:
            _LOGGER.warning("后台放回失败：%s", type(exc).__name__)
            receipt = {
                "state": "failed",
                "step": "放回没有完成，原来的文件没有动",
                "result": {"code": "copies_unreadable", "message": "放回没有完成，原来的文件没有动"},
            }
            if last_progress:
                receipt["progress"] = dict(last_progress)
        jobs.start_job(app, **args, stepReceipt=receipt)

    threading.Thread(target=run, name=job_id, daemon=True).start()
    return job_id


def _handle_binding(ctx: RequestContext, op: str, value: JsonRecord) -> tuple[int, JsonRecord]:
    try:
        if op == "footage.copies.show":
            data = plan_clear(ctx.app, value["projectId"])
            return 200, {"ok": True, "data": data}
        if op == "footage.copies.evict":
            raw_key = value.get("key") or ctx.headers.get("Idempotency-Key")
            rp, ss = _resolve_execution_hooks(None, None)
            if rp is not None or ss is not None:
                data = clear_copies(
                    ctx.app,
                    value["projectId"],
                    value["assetIds"],
                    revision=value["revision"],
                    key=raw_key,
                )
                return 200, {"ok": True, "data": data}
            job_id = _launch_evict_job(
                ctx.app,
                value["projectId"],
                value["assetIds"],
                revision=value["revision"],
                raw_key=raw_key,
            )
            return 200, {"ok": True, "data": {"jobId": job_id}}
        if op == "footage.restore":
            raw_key = value.get("key") or ctx.headers.get("Idempotency-Key")
            if not raw_key:
                raw_key = stable_json_hash([
                    "restore", value["projectId"], sorted(value["assetIds"]) if value.get("assetIds") is not None else None,
                ])
            job_id = _launch_restore_job(ctx.app, value["projectId"], value.get("assetIds"), raw_key)
            return 200, {"ok": True, "data": {"jobId": job_id}}
        return 404, {"ok": False, "error": {"code": "route_not_found", "message": "接口不存在"}}
    except WorkCopiesError as exc:
        return exc.status, {"ok": False, "error": {"code": exc.code, "message": exc.message}}
    except PermissionError:
        return 403, {"ok": False, "error": {"code": "folder_denied", "message": "没有读写这个作品目录的权限"}}
    except OSError as exc:
        if exc.errno == errno.ENOSPC:
            return 507, {"ok": False, "error": {"code": "no_space", "message": "作品所在盘空间不够了"}}
        return 503, {"ok": False, "error": {"code": "copies_unreadable", "message": "这次操作暂时没完成，原来的文件没有动"}}


def footage_bindings():
    """Register footage.copies.show, footage.copies.evict (approval), and footage.restore."""
    text = {"type": "string", "minLength": 1, "maxLength": 256}
    revision = {"type": ["integer", "string"]}
    failure = {"type": "object", "required": ["ok", "error"], "properties": {"ok": {"const": False}}}

    def ok(*names: str) -> JsonRecord:
        return {
            "type": "object",
            "required": ["ok", "data"],
            "properties": {"ok": {"const": True}, "data": {"type": "object", "required": list(names)}},
        }

    yield {
        "op": "footage.copies.show",
        "authorization": "agent",
        "readOnly": True,
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId"],
            "properties": {"projectId": text, "key": text, "revision": revision},
        },
        "responses": {
            "200": ok("projectId", "title", "items", "freesBytes", "blockedCount", "cleared", "remind", "revision"),
            **{code: failure for code in ("400", "403", "404", "409", "422", "503")},
        },
    }, _handle_binding

    yield {
        "op": "footage.copies.evict",
        "authorization": "approval",
        "cost": False,
        "stoppable": True,
        "resumable": True,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId", "assetIds", "revision", "key"],
            "properties": {
                "projectId": text,
                "assetIds": {"type": "array", "minItems": 1, "uniqueItems": True, "items": text},
                "revision": revision,
                "key": {"type": "string", "minLength": 1, "maxLength": 200},
            },
        },
        "responses": {
            "200": {
                "anyOf": [
                    ok("jobId"),
                    ok("receiptId", "cleared", "skipped", "freedBytes"),
                ],
            },
            **{code: failure for code in ("400", "403", "404", "409", "422", "428", "503")},
        },
    }, _handle_binding

    yield {
        "op": "footage.restore",
        "authorization": "agent",
        "cost": False,
        "stoppable": True,
        "resumable": True,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId"],
            "properties": {
                "projectId": text,
                "assetIds": {"type": ["array", "null"], "minItems": 1, "uniqueItems": True, "items": text},
                "key": {"type": "string", "minLength": 1, "maxLength": 200},
                "revision": revision,
            },
        },
        "responses": {
            "200": ok("jobId"),
            **{code: failure for code in ("400", "403", "404", "409", "422", "503", "507")},
        },
    }, _handle_binding


__all__ = [
    "CLEARED_COPIES_RELPATH",
    "CLEARED_COPIES_SCHEMA",
    "REMIND_AFTER_DAYS",
    "WorkCopiesError",
    "clear_copies",
    "footage_bindings",
    "footage_boot",
    "plan_clear",
    "restore_copies",
]

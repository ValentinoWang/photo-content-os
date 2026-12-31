#!/usr/bin/env python3
"""Post-archive renaming, revert-to-original, Finder-move recognition, and undo (F07)."""
from __future__ import annotations

import errno
import fcntl
import json
import logging
import os
import re
import sys
import threading
import uuid
from collections import Counter, defaultdict
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Mapping, Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Literal
    from scripts.json_types import JsonRecord, JsonValue
    from studio.server import StudioApplication
    from studio.routes import RequestContext

_SCRIPTS_ROOT_DIR = str(Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_ROOT_DIR)

from atomic_write import write_json_atomic
from constants import LIVE_EXTS, RAW_ASSOCIATED_EXTS
from intake import archive_batch, asset_library_index
from media import file_sha256, stable_json_hash
from media_ops import rename_media_file as naming
from runtime_paths import local_media_root
from studio.settings.archive_location_config import (
    ArchiveLocationConfigError,
    _extract_store_and_app,
    _load_bindings,
    resolve_archive_location_path,
    resolve_locations,
)

_LOGGER = logging.getLogger(__name__)

JOURNAL_SCHEMA_VERSION = 1
PLAN_SCHEMA_VERSION = 1
_ZERO_SCAN_ID = "0" * 64
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_VALID_MODES = frozenset({"names", "original", "found"})
_ACTIVE_STATES = frozenset({"planned", "temp", "final", "indexed"})
_CAMERA_RAW_EXTS = frozenset({
    ".dng", ".arw", ".cr2", ".cr3", ".nef", ".raf", ".orf", ".rw2", ".pef", ".srw", ".raw",
})
_STILL_PAIR_EXTS = frozenset({".jpg", ".jpeg", ".heic", ".heif", ".xmp"})
_RAW_PAIR_EXTS = _CAMERA_RAW_EXTS | _STILL_PAIR_EXTS
_NO_HARDLINK_ERRNOS = frozenset({
    errno.EXDEV, errno.EOPNOTSUPP, errno.ENOTSUP, errno.EPERM, errno.EINVAL,
})
_DISCONNECT_ERRNOS = frozenset({
    errno.EIO, errno.ENXIO, errno.ENODEV, errno.ESTALE, errno.ENOTCONN,
})
_SIDECAR_NAMES = frozenset({
    archive_batch.ARCHIVE_MANIFEST_FILENAME,
    "batch_note.json",
    "batch_note.md",
    ".DS_Store",
})
_EDITED_SUFFIX_RE = re.compile(r"^(?P<base>.+?)(?P<suffix>_已修(?:\d{2,})?)$")
_ARCHIVE_STEM_DATE_BODY_RE = re.compile(
    r"^(?P<date>\d{8})_(?P<body>.+?)(?:_(?P<seq>G?\d+(?:-\d+)?))?$"
)
_ARCHIVE_DIR_DATE_PLACE_RE = re.compile(r"^(?P<date>\d{8})(?:_(?P<place>.+))?$")
_BOOT_LOCK_NAME = ".boot.lock"
_OP_LOCK_NAME = ".lock"
_CHUNK_SIZE = 1024 * 1024


class ArchiveRenameError(RuntimeError):
    """Structured domain error with HTTP status, stable code, and safe Chinese text."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _state_dir(app: StudioApplication) -> Path:
    store = getattr(app, "store", None)
    state_dir = getattr(store, "state_dir", None)
    if state_dir is None:
        raise ArchiveRenameError(503, "index_unreadable", "改名记录位置读不到，先没动任何文件。")
    return Path(state_dir) / "archive-renames"


def _plans_dir(app: StudioApplication) -> Path:
    return _state_dir(app) / "plans"


def _keys_dir(app: StudioApplication) -> Path:
    return _state_dir(app) / "keys"


def _plan_path(app: StudioApplication, plan_id: str) -> Path:
    if not isinstance(plan_id, str) or not _SAFE_ID_RE.fullmatch(plan_id):
        raise ArchiveRenameError(409, "stale_plan", "改名方案编号不对，请重新 preview。")
    return _plans_dir(app) / f"{plan_id}.json"


def _journal_path(app: StudioApplication, rename_id: str) -> Path:
    if not isinstance(rename_id, str) or not _SAFE_ID_RE.fullmatch(rename_id):
        raise ArchiveRenameError(404, "asset_not_found", "没找到这条改名记录。")
    return _state_dir(app) / f"{rename_id}.json"


def _key_map_path(app: StudioApplication, raw_key: str) -> Path:
    digest = stable_json_hash(["archive-rename-key", raw_key])[:24]
    return _keys_dir(app) / f"{digest}.json"


def _index_path(app: StudioApplication) -> Path:
    explicit = getattr(app, "asset_index_path", None)
    if explicit is not None:
        return Path(explicit)
    store = getattr(app, "store", None)
    state_dir = getattr(store, "state_dir", None)
    if state_dir is None:
        raise ArchiveRenameError(503, "index_unreadable", "素材索引位置读不到，先没动任何文件。")
    return Path(state_dir) / "asset-library" / asset_library_index.INDEX_NAME


def _local_root(app: StudioApplication) -> Path:
    explicit = getattr(app, "media_root", None)
    if explicit is not None:
        return Path(explicit).expanduser().resolve(strict=False)
    return local_media_root().expanduser().resolve(strict=False)


def _external_root_status(app: StudioApplication, location_id: str) -> tuple[Path | None, str]:
    """Return ``(path, status)`` where status is ``online`` | ``offline`` | ``unreadable``."""
    if not location_id or location_id == "local":
        return _local_root(app), "online"
    try:
        store, _resolved_app = _extract_store_and_app(app)
    except ArchiveLocationConfigError as exc:
        if exc.code == "invalid_work_dir":
            roots = getattr(app, "archive_roots", None)
            if isinstance(roots, Mapping) and location_id in roots:
                raw = roots[location_id]
                if raw is None:
                    return None, "offline"
                p = Path(raw).expanduser()
                try:
                    return (p.resolve(strict=True), "online") if p.is_dir() else (None, "offline")
                except OSError:
                    return None, "offline"
            return None, "offline"
        return None, "unreadable"
    except (OSError, ValueError, TypeError):
        return None, "unreadable"

    try:
        _load_bindings(store)
    except ArchiveLocationConfigError:
        return None, "unreadable"
    except (OSError, ValueError, TypeError):
        return None, "unreadable"

    try:
        store.load()
    except ArchiveLocationConfigError as exc:
        if exc.code != "config_not_found":
            return None, "unreadable"
    except (OSError, ValueError, TypeError):
        return None, "unreadable"

    try:
        resolved = resolve_archive_location_path(app, location_id)
    except ArchiveLocationConfigError:
        return None, "unreadable"
    except (OSError, ValueError, TypeError):
        return None, "unreadable"
    return (resolved, "online") if resolved is not None else (None, "offline")


def _external_root(app: StudioApplication, location_id: str) -> Path | None:
    path, status = _external_root_status(app, location_id)
    if status == "unreadable":
        raise ArchiveRenameError(503, "disk_unreadable", "外接盘登记读坏了，没法确认盘插没插。")
    return path


@contextmanager
def _op_lock(app: StudioApplication):
    lock_path = _state_dir(app) / _OP_LOCK_NAME
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass


def _read_json_file(path: Path, *, error_code: str = "index_unreadable", message: str = "记录损坏，读不到。") -> JsonRecord:
    if path.is_symlink():
        raise ArchiveRenameError(503, error_code, message)
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise ArchiveRenameError(503, error_code, message) from exc
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, ValueError) as exc:
        raise ArchiveRenameError(503, error_code, message) from exc
    if not isinstance(data, dict):
        raise ArchiveRenameError(503, error_code, message)
    return data


def _write_json_file(path: Path, payload: Mapping[str, JsonValue]) -> None:
    try:
        write_json_atomic(path, dict(payload), random_temp=True, fsync=True, cleanup="error", allow_nan=False)
    except OSError as exc:
        raise ArchiveRenameError(503, "index_unreadable", "改名记录没能保存，先没继续改。") from exc


def _load_index(
    app: StudioApplication,
    *,
    allow_missing: bool = False,
    missing_error: tuple[int, str, str] | None = None,
) -> JsonRecord:
    idx_path = _index_path(app)
    try:
        raw = asset_library_index._read(idx_path)
        return asset_library_index._upgrade(raw)
    except FileNotFoundError as exc:
        if not idx_path.is_symlink():
            if allow_missing:
                return asset_library_index.empty_index()
            if missing_error is not None:
                status, code, msg = missing_error
                raise ArchiveRenameError(status, code, msg) from exc
        raise ArchiveRenameError(503, "index_unreadable", "素材索引读不到，先没动任何文件。") from exc
    except (asset_library_index.AssetIndexError, OSError, ValueError, TypeError) as exc:
        raise ArchiveRenameError(503, "index_unreadable", "素材索引读不到，先没动任何文件。") from exc


def _safe_under_root(root: Path, rel_path: str) -> Path | None:
    try:
        safe_rel = asset_library_index.validate_relative_path(rel_path, "rename_path")
    except (asset_library_index.AssetIndexError, ValueError):
        return None
    cur = root
    for part in PurePosixPath(safe_rel).parts:
        cur = cur / part
        if cur.is_symlink():
            return None
    try:
        resolved_root = root.resolve(strict=False)
        resolved = cur.resolve(strict=False)
        if not resolved.is_relative_to(resolved_root):
            return None
        return resolved
    except (OSError, RuntimeError, ValueError):
        return None


def _validate_filename(name: object) -> str:
    if not isinstance(name, str):
        raise ArchiveRenameError(422, "invalid_name", "文件名格式不对。")
    cleaned = name.strip()
    if (
        not cleaned
        or cleaned in (".", "..")
        or "/" in cleaned
        or "\\" in cleaned
        or "\x00" in cleaned
        or cleaned.startswith(".")
        or len(cleaned) > 200
    ):
        raise ArchiveRenameError(422, "invalid_name", "文件名不能包含斜杠、空值或特殊字符。")
    return cleaned


def _latest_version(asset: Mapping[str, JsonValue]) -> Mapping[str, JsonValue]:
    versions = asset.get("versions")
    if isinstance(versions, list) and versions and isinstance(versions[-1], Mapping):
        return versions[-1]
    return {}


def _asset_id(asset: Mapping[str, JsonValue]) -> str:
    return str(asset.get("assetId") or asset.get("asset_id") or "")


def _asset_title(asset: Mapping[str, JsonValue]) -> str:
    raw = str(asset.get("title") or "").strip()
    if raw:
        return raw
    rel = str(asset.get("source_relative_path") or "")
    return Path(rel).stem if rel else _asset_id(asset)


def _frame_url(asset: Mapping[str, JsonValue]) -> str:
    aid = _asset_id(asset)
    version = int(asset.get("version") or _latest_version(asset).get("version") or 1)
    return f"/api/footage/frame/{_ZERO_SCAN_ID}/{aid}?v={version}&w=640"


def _local_rel_path(asset: Mapping[str, JsonValue]) -> str:
    rel = str(asset.get("source_relative_path") or "").strip()
    if rel:
        return rel
    latest = _latest_version(asset)
    for loc in latest.get("locations") or ():
        if isinstance(loc, Mapping) and str(loc.get("locationId") or "local") == "local" and loc.get("path"):
            return str(loc["path"]).strip()
    return ""


def _entry_primary_loc_id(entry: Mapping[str, JsonValue]) -> str:
    loc_id = str(entry.get("primaryLocId") or "").strip()
    return loc_id if loc_id else "local"


def _asset_primary_location(asset: Mapping[str, JsonValue], local_root: Path) -> str:
    """Return ``local`` unless the asset has no local copy and its original lives on an external disk."""
    latest = _latest_version(asset)
    locs = [loc for loc in (latest.get("locations") or ()) if isinstance(loc, Mapping) and loc.get("path")]
    if not locs:
        return "local"
    if any(str(loc.get("locationId") or "local") == "local" for loc in locs):
        return "local"
    rel = _local_rel_path(asset)
    if rel:
        local_abs = _safe_under_root(local_root, rel)
        if local_abs is not None and local_abs.is_file() and not local_abs.is_symlink():
            return "local"
    for loc in locs:
        if str(loc.get("kind") or "") == "original":
            loc_id = str(loc.get("locationId") or "").strip()
            if loc_id:
                return loc_id
    first_id = str(locs[0].get("locationId") or "").strip()
    return first_id if first_id else "local"


def _resolve_entry_root(
    app: StudioApplication,
    entry: Mapping[str, JsonValue],
    local_root: Path,
    ext_status_cache: JsonRecord | None = None,
) -> tuple[Path | None, str]:
    loc_id = _entry_primary_loc_id(entry)
    if loc_id == "local":
        return local_root, "online"
    if ext_status_cache is not None:
        if loc_id not in ext_status_cache:
            ext_status_cache[loc_id] = _external_root_status(app, loc_id)
        return ext_status_cache[loc_id]
    return _external_root_status(app, loc_id)


def _split_edited_suffix(stem: str) -> tuple[str, str]:
    match = _EDITED_SUFFIX_RE.fullmatch(stem)
    if match:
        return match.group("base"), match.group("suffix")
    return stem, ""


def _dir_casefold_map(directory: Path, cache: JsonRecord) -> JsonRecord:
    resolved = directory.resolve(strict=False)
    if resolved in cache:
        return cache[resolved]
    mapping: dict[str, list[str]] = defaultdict(list)
    if resolved.is_dir():
        try:
            for entry in os.listdir(resolved):
                mapping[entry.casefold()].append(entry)
        except OSError:
            pass
    cache[resolved] = mapping
    return mapping


def _invalidate_dir_cache(directory: Path, cache: JsonRecord) -> None:
    cache.pop(directory.resolve(strict=False), None)


def _exists_case_insensitive(
    target_path: Path,
    cache: JsonRecord | None = None,
) -> bool:
    if target_path.exists() or target_path.is_symlink():
        return True
    if cache is not None:
        entries = _dir_casefold_map(target_path.parent, cache)
        return target_path.name.casefold() in entries
    try:
        needle = target_path.name.casefold()
        return any(entry.casefold() == needle for entry in os.listdir(target_path.parent))
    except OSError:
        return False


def _are_distinct_entries(src: Path, dst: Path) -> bool:
    """True when src and dst are two separate directory entries (e.g. interrupted link->unlink)."""
    try:
        if src.parent.resolve(strict=False) != dst.parent.resolve(strict=False):
            return True
    except OSError:
        return True
    if src.name == dst.name:
        return False
    try:
        entries = os.listdir(src.parent)
    except OSError:
        return False
    return src.name in entries and dst.name in entries


def _rename_no_overwrite(
    src: Path,
    dst: Path,
    *,
    cache: JsonRecord | None = None,
) -> None:
    """Same-disk atomic rename that never overwrites (including case-only collisions).

    If a previous run crashed between ``os.link(src, dst)`` and ``os.unlink(src)`` so both
    names refer to the same inode as two distinct directory entries, finishes by unlinking ``src``.
    """
    if src == dst:
        return
    src_st = src.lstat()
    dst_parent_st = dst.parent.stat()
    if src_st.st_dev != dst_parent_st.st_dev:
        raise ArchiveRenameError(409, "target_exists", "不在同一块盘上，没法直接改名。")
    # Explicit case-insensitive guard for case-sensitive Linux filesystems.
    if _exists_case_insensitive(dst, cache):
        same_inode = False
        try:
            same_inode = os.path.samestat(src_st, dst.lstat())
        except OSError:
            same_inode = False
        if not same_inode:
            raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(dst))
        if _are_distinct_entries(src, dst):
            # Previous os.link completed before crash; only drop the old name.
            os.unlink(src)
            if cache is not None:
                _invalidate_dir_cache(src.parent, cache)
                _invalidate_dir_cache(dst.parent, cache)
            return
        # Same single directory entry on a case-insensitive filesystem (case-only rename).
        os.rename(src, dst)
        if cache is not None:
            _invalidate_dir_cache(src.parent, cache)
            _invalidate_dir_cache(dst.parent, cache)
        return
    try:
        os.link(src, dst)
    except FileExistsError:
        try:
            dst_st = dst.lstat()
        except OSError:
            raise
        if os.path.samestat(src_st, dst_st) and _are_distinct_entries(src, dst):
            os.unlink(src)
            if cache is not None:
                _invalidate_dir_cache(src.parent, cache)
                _invalidate_dir_cache(dst.parent, cache)
            return
        raise
    except OSError as exc:
        if exc.errno not in _NO_HARDLINK_ERRNOS:
            raise
        if _exists_case_insensitive(dst, cache):
            raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(dst)) from exc
        os.rename(src, dst)
    else:
        os.unlink(src)
    if cache is not None:
        _invalidate_dir_cache(src.parent, cache)
        _invalidate_dir_cache(dst.parent, cache)


def _temp_name_for(rename_id: str, idx: int, suffix: str) -> str:
    clean_suffix = suffix if re.fullmatch(r"\.[A-Za-z0-9]{1,12}", suffix) else ""
    return f".rns-{rename_id}-{idx:04d}{clean_suffix}"


def _is_raw_pair_sibling(a: Path, b: Path) -> bool:
    ext_a = a.suffix.lower()
    ext_b = b.suffix.lower()
    if ext_a not in _RAW_PAIR_EXTS or ext_b not in _RAW_PAIR_EXTS:
        return False
    return a.stem.casefold() == b.stem.casefold() and (
        ext_a in _CAMERA_RAW_EXTS or ext_b in _CAMERA_RAW_EXTS
    )


def _discover_group_assets(
    primary_asset: JsonRecord,
    *,
    local_root: Path,
    assets_by_id: JsonRecord,
    assets_by_dir_stem: JsonRecord,
    assets_by_dir_live: JsonRecord,
    children_by_orig: JsonRecord,
) -> list[JsonRecord]:
    """Collect all assets belonging to the same media group (Live, RAW+JPG, 360/LRV, edited)."""
    visited: dict[str, dict[str, Any]] = {}
    queue: list[dict[str, Any]] = [primary_asset]

    while queue:
        cur = queue.pop(0)
        aid = _asset_id(cur)
        if not aid or aid in visited:
            continue
        visited[aid] = cur
        rel = _local_rel_path(cur)
        if not rel:
            continue
        posix = PurePosixPath(rel)
        dir_rel = posix.parent.as_posix()
        cur_name = posix.name
        cur_stem = Path(cur_name).stem
        base_stem, _ = _split_edited_suffix(cur_stem)
        stem_cf = base_stem.casefold()
        latest = _latest_version(cur)

        # 1. Reuse media_group_for / live_group_for / raw_associated_group_for on disk.
        abs_path = _safe_under_root(local_root, rel)
        disk_group_names: set[str] = set()
        if abs_path is not None and abs_path.is_file():
            try:
                for p in naming.media_group_for(abs_path):
                    disk_group_names.add(p.name.casefold())
                for p in naming.live_group_for(abs_path):
                    disk_group_names.add(p.name.casefold())
                for p in naming.raw_associated_group_for(abs_path):
                    disk_group_names.add(p.name.casefold())
            except OSError:
                pass
            # Also check camera RAW + JPG/HEIC/XMP sibling pairs with the same stem.
            if abs_path.suffix.lower() in _RAW_PAIR_EXTS:
                try:
                    for sibling in abs_path.parent.iterdir():
                        if sibling.is_file() and _is_raw_pair_sibling(abs_path, sibling):
                            disk_group_names.add(sibling.name.casefold())
                except OSError:
                    pass

        # 2. Index siblings sharing directory + stem (covers Live / RAW+JPG / 360 even if one side is offline/missing).
        cur_ext = Path(cur_name).suffix.lower()
        for sib in assets_by_dir_stem.get((dir_rel, stem_cf), ()):
            sid = _asset_id(sib)
            if sid in visited:
                continue
            s_rel = _local_rel_path(sib)
            s_name = PurePosixPath(s_rel).name
            s_ext = Path(s_name).suffix.lower()
            s_base, s_edited = _split_edited_suffix(Path(s_name).stem)
            in_disk_group = s_name.casefold() in disk_group_names
            in_live_ext = cur_ext in LIVE_EXTS and s_ext in LIVE_EXTS
            in_raw360_ext = cur_ext in RAW_ASSOCIATED_EXTS and s_ext in RAW_ASSOCIATED_EXTS
            in_cam_raw = (
                cur_ext in _RAW_PAIR_EXTS
                and s_ext in _RAW_PAIR_EXTS
                and (cur_ext in _CAMERA_RAW_EXTS or s_ext in _CAMERA_RAW_EXTS)
            )
            if in_disk_group or (s_base.casefold() == stem_cf and (in_live_ext or in_raw360_ext or in_cam_raw)):
                queue.append(sib)
            elif s_edited and s_base.casefold() == stem_cf and latest.get("part") is None:
                # Edited sibling in the same folder with matching base stem.
                queue.append(sib)

        # 3. Same livePhotoId in the same directory.
        live_id = latest.get("livePhotoId")
        if isinstance(live_id, str) and live_id:
            for sib in assets_by_dir_live.get((dir_rel, live_id), ()):
                if _asset_id(sib) not in visited:
                    queue.append(sib)

        # 4. Edited versions linked via originalAssetId (exclude split-video parts).
        orig_id = latest.get("originalAssetId")
        if isinstance(orig_id, str) and orig_id and latest.get("part") is None:
            orig = assets_by_id.get(orig_id)
            if orig is not None:
                o_rel = _local_rel_path(orig)
                if o_rel and PurePosixPath(o_rel).parent.as_posix() == dir_rel and orig_id not in visited:
                    queue.append(orig)
        for child in children_by_orig.get(aid, ()):
            c_latest = _latest_version(child)
            if c_latest.get("part") is not None:
                continue
            c_rel = _local_rel_path(child)
            if c_rel and PurePosixPath(c_rel).parent.as_posix() == dir_rel and _asset_id(child) not in visited:
                queue.append(child)

    # Sort deterministically: non-edited before edited, then by filename.
    return sorted(
        visited.values(),
        key=lambda a: (
            1 if _split_edited_suffix(Path(_local_rel_path(a)).stem)[1] else 0,
            Path(_local_rel_path(a)).suffix.lower(),
            PurePosixPath(_local_rel_path(a)).name,
            _asset_id(a),
        ),
    )


def _extract_name_context(asset: Mapping[str, JsonValue], rel_path: str) -> tuple[str, ...]:
    posix = PurePosixPath(rel_path)
    stem, _ = _split_edited_suffix(Path(posix.name).stem)
    match = _ARCHIVE_STEM_DATE_BODY_RE.fullmatch(stem)
    dir_match = _ARCHIVE_DIR_DATE_PLACE_RE.fullmatch(posix.parent.name)
    date_part = (match or dir_match).group("date") if match or dir_match else ""
    if not date_part:
        captured = str(asset.get("capturedAt") or _latest_version(asset).get("capturedAt") or "").strip()
        digits = re.sub(r"[^0-9]", "", captured[:10])
        if len(digits) == 8:
            date_part = digits

    place = naming._part(str(asset.get("place") or ""))
    if "event" in asset:
        return tuple(filter(None, (date_part, place, naming._event_part(asset["event"]))))

    # Old index rows lack separate fields. Preserve a folder prefix corroborated by
    # the filename as a whole, without guessing where place ends and event begins.
    folder_context = dir_match.group("place") if dir_match else ""
    if match:
        body = match.group("body")
        if folder_context and body.startswith(f"{folder_context}_"):
            return date_part, folder_context
        if place and (body == place or body.startswith(f"{place}_")):
            return date_part, place
        if "_" in body:
            return date_part, naming._part(body.split("_", 1)[0])
    return tuple(filter(None, (date_part, naming._part(folder_context or "") or place)))


def _build_index_lookups(index: Mapping[str, JsonValue]) -> tuple[JsonRecord, JsonRecord, JsonRecord, JsonRecord, JsonRecord]:
    assets_by_id: dict[str, dict[str, Any]] = {}
    assets_by_dir_stem: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    assets_by_dir_live: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    children_by_orig: dict[str, list[dict[str, Any]]] = defaultdict(list)
    assets_by_dir: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for asset in index.get("assets") or ():
        if not isinstance(asset, dict):
            continue
        aid = _asset_id(asset)
        if not aid:
            continue
        assets_by_id[aid] = asset
        rel = _local_rel_path(asset)
        if not rel:
            continue
        posix = PurePosixPath(rel)
        dir_rel = posix.parent.as_posix()
        assets_by_dir[dir_rel].append(asset)
        base_stem, _ = _split_edited_suffix(Path(posix.name).stem)
        assets_by_dir_stem[(dir_rel, base_stem.casefold())].append(asset)
        latest = _latest_version(asset)
        live_id = latest.get("livePhotoId")
        if isinstance(live_id, str) and live_id:
            assets_by_dir_live[(dir_rel, live_id)].append(asset)
        orig_id = latest.get("originalAssetId")
        if isinstance(orig_id, str) and orig_id:
            children_by_orig[orig_id].append(asset)

    return assets_by_id, assets_by_dir_stem, assets_by_dir_live, children_by_orig, assets_by_dir


def _member_original_name(asset: Mapping[str, JsonValue], current_name: str) -> str | None:
    raw = asset.get("originalFilename")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    latest = _latest_version(asset)
    raw_latest = latest.get("originalFilename")
    if isinstance(raw_latest, str) and raw_latest.strip():
        return raw_latest.strip()
    return None


def _lookup_original_title(
    app: StudioApplication,
    asset_id: str,
    current_rel: str,
    target_rel: str,
    target_name: str,
) -> str | None:
    """Walk forward rename journals backwards to recover the title recorded before renaming."""
    try:
        rdir = _state_dir(app)
    except ArchiveRenameError:
        return None
    if not rdir.is_dir():
        return None
    by_to_rel: dict[str, tuple[str, str, str]] = {}
    by_from_rel: list[tuple[str, str]] = []
    for path in sorted(rdir.glob("rn-*.json")):
        if path.is_symlink():
            continue
        try:
            data = _read_json_file(path)
        except ArchiveRenameError as exc:
            _LOGGER.warning("跳过损坏的改名流水 %s：%s", path.name, exc.code)
            continue
        if data.get("direction") == "undo":
            continue
        stamp = str(data.get("createdAt") or data.get("updatedAt") or "")
        for entry in data.get("entries") or ():
            if not isinstance(entry, Mapping):
                continue
            if entry.get("execState") in ("skipped", "stopped"):
                continue
            if str(entry.get("assetId") or "") != asset_id:
                continue
            old_title = entry.get("oldTitle")
            if not isinstance(old_title, str) or not old_title.strip():
                continue
            clean_title = old_title.strip()
            e_from = str(entry.get("fromRel") or "")
            e_to = str(entry.get("toRel") or "")
            e_from_name = str(entry.get("fromName") or "")
            if e_to:
                prev = by_to_rel.get(e_to)
                if prev is None or stamp >= prev[0]:
                    by_to_rel[e_to] = (stamp, e_from, clean_title)
            if e_from == target_rel or (target_name and e_from_name == target_name):
                by_from_rel.append((stamp, clean_title))

    # Walk backwards from current_rel -> earlier fromRel until reaching target_rel or chain root.
    cur = current_rel
    visited: set[str] = set()
    found_title: str | None = None
    while cur and cur not in visited:
        visited.add(cur)
        step = by_to_rel.get(cur)
        if step is None:
            break
        _, prev_rel, old_title = step
        found_title = old_title
        if prev_rel == target_rel:
            return old_title
        cur = prev_rel
    if by_from_rel:
        by_from_rel.sort(key=lambda item: item[0])
        return by_from_rel[0][1]
    return found_title


def _location_summary(app: StudioApplication) -> JsonRecord | None:
    try:
        info = resolve_locations(app)
    except (ArchiveLocationConfigError, OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
        _LOGGER.warning("读取存放位置摘要失败：%s", type(exc).__name__)
        return None
    out: dict[str, dict[str, Any]] = {}
    for item in info.get("locations") or ():
        if isinstance(item, Mapping) and item.get("id"):
            out[str(item["id"])] = dict(item)
    return out


def plan_names(app: StudioApplication, items: Sequence[Mapping[str, JsonValue]], *, mode: str) -> JsonRecord:
    """Build a validated rename plan without modifying files or the index."""
    if mode not in _VALID_MODES:
        raise ArchiveRenameError(422, "invalid_name", "改名方式不对，请重新选择。")
    if not isinstance(items, Sequence) or isinstance(items, (str, bytes)) or not items:
        raise ArchiveRenameError(422, "invalid_name", "先选要改名的素材。")

    index = _load_index(app, missing_error=(404, "asset_not_found", "素材库里还没有入库的素材"))
    revision = int(index.get("revision") or 0)
    local_root = _local_root(app)
    assets_by_id, by_dir_stem, by_dir_live, by_orig, by_dir = _build_index_lookups(index)
    dir_cache: dict[Path, dict[str, list[str]]] = {}
    dir_counts: dict[str, Counter] = {}
    group_numbers: dict[str, dict[Any, Any]] = {}

    # Track already-grouped assetIds to avoid duplicating groups when caller passes both halves of a Live pair.
    requested_by_id: dict[str, Mapping[str, Any]] = {}
    ordered_req_ids: list[str] = []
    for raw_item in items:
        if not isinstance(raw_item, Mapping):
            raise ArchiveRenameError(422, "invalid_name", "改名列表格式不对。")
        aid = raw_item.get("assetId")
        if not isinstance(aid, str) or not aid.strip():
            raise ArchiveRenameError(422, "invalid_name", "缺少素材编号。")
        aid = aid.strip()
        if aid not in assets_by_id:
            raise ArchiveRenameError(404, "asset_not_found", "没找到要改名的素材。")
        if aid not in requested_by_id:
            requested_by_id[aid] = raw_item
            ordered_req_ids.append(aid)

    seen_assets: set[str] = set()
    planned_groups: list[dict[str, Any]] = []
    ext_status_cache: dict[str, tuple[Path | None, str]] = {}

    def _get_ext_root_status(loc_id: str) -> tuple[Path | None, str]:
        if loc_id not in ext_status_cache:
            ext_status_cache[loc_id] = _external_root_status(app, loc_id)
        return ext_status_cache[loc_id]

    for aid in ordered_req_ids:
        if aid in seen_assets:
            continue
        req = requested_by_id[aid]
        primary = assets_by_id[aid]
        primary_loc_id = _asset_primary_location(primary, local_root)
        primary_root, primary_status = (
            (local_root, "online") if primary_loc_id == "local" else _get_ext_root_status(primary_loc_id)
        )
        if primary_status == "unreadable":
            planned_groups.append({
                "key": aid,
                "members": [{"assetId": aid, "from": _local_rel_path(primary), "to": ""}],
                "conflict": {"code": "disk_unreadable", "message": "外接盘登记读坏了，没法确认盘插没插，这一组先不改。"},
                "_entries": [],
            })
            seen_assets.add(aid)
            continue
        if primary_root is None:
            planned_groups.append({
                "key": aid,
                "members": [{"assetId": aid, "from": _local_rel_path(primary), "to": ""}],
                "conflict": {"code": "ambiguous_source", "message": "外接盘没插上，插上再改名。"},
                "_entries": [],
            })
            seen_assets.add(aid)
            continue
        group_assets = _discover_group_assets(
            primary,
            local_root=primary_root,
            assets_by_id=assets_by_id,
            assets_by_dir_stem=by_dir_stem,
            assets_by_dir_live=by_dir_live,
            children_by_orig=by_orig,
        )
        # Check if user passed explicit per-member overrides inside the same group (e.g. swap or found).
        for member in group_assets:
            seen_assets.add(_asset_id(member))

        primary_rel = _local_rel_path(group_assets[0])
        if not primary_rel:
            planned_groups.append({
                "key": aid,
                "members": [{"assetId": aid, "from": "", "to": ""}],
                "conflict": {"code": "ambiguous_source", "message": "找不到这份素材的位置。"},
                "_entries": [],
            })
            continue
        dir_rel = PurePosixPath(primary_rel).parent.as_posix()
        dir_abs = _safe_under_root(primary_root, dir_rel)
        if dir_abs is None:
            planned_groups.append({
                "key": aid,
                "members": [{"assetId": _asset_id(m), "from": _local_rel_path(m), "to": ""} for m in group_assets],
                "conflict": {"code": "ambiguous_source", "message": "素材目录位置不安全，没法改名。"},
                "_entries": [],
            })
            continue

        group_conflict: dict[str, str] | None = None
        group_members_out: list[dict[str, Any]] = []
        group_entries: list[dict[str, Any]] = []
        dir_key = (primary_loc_id, dir_rel)

        if mode == "names":
            raw_what = req.get("what")
            if not isinstance(raw_what, str) or not raw_what.strip():
                raise ArchiveRenameError(422, "invalid_name", "先写清楚画面词再改名。")
            what_part = naming._part(raw_what)
            if not what_part:
                raise ArchiveRenameError(422, "invalid_name", "这个名字里没有能用的字。")
            context = _extract_name_context(group_assets[0], primary_rel)
            base = "_".join((*context, what_part))
            if dir_key not in dir_counts:
                existing_names = set()
                for entry in _dir_casefold_map(dir_abs, dir_cache).values():
                    existing_names.update(entry)
                for m in by_dir.get(dir_rel, ()):
                    existing_names.add(PurePosixPath(_local_rel_path(m)).name)
                dir_counts[dir_key] = naming._numbering(sorted(existing_names))
                group_numbers[dir_key] = {}
            new_base_stem = naming._allocate(dir_counts[dir_key], base, group_numbers=group_numbers[dir_key])

            for member in group_assets:
                mid = _asset_id(member)
                m_rel = _local_rel_path(member)
                m_name = PurePosixPath(m_rel).name
                _, edited_suffix = _split_edited_suffix(Path(m_name).stem)
                ext = Path(m_name).suffix
                to_name = f"{new_base_stem}{edited_suffix}{ext}"
                to_rel = (PurePosixPath(dir_rel) / to_name).as_posix() if dir_rel != "." else to_name
                group_members_out.append({"assetId": mid, "from": m_name, "to": to_name})
                plan_entry = _build_plan_entry(member, dir_rel, m_name, to_name, m_rel, to_rel, group_key=aid, primary_loc_id=primary_loc_id)
                if group_conflict is None:
                    restored_title = _lookup_original_title(app, mid, m_rel, to_rel, to_name)
                    if restored_title:
                        plan_entry["newTitle"] = restored_title
                group_entries.append(plan_entry)

        elif mode == "original":
            # Revert each member to its originalFilename; fall back to primary's original stem + member's suffix.
            primary_orig = _member_original_name(group_assets[0], PurePosixPath(primary_rel).name)
            for member in group_assets:
                mid = _asset_id(member)
                m_rel = _local_rel_path(member)
                m_name = PurePosixPath(m_rel).name
                _, edited_suffix = _split_edited_suffix(Path(m_name).stem)
                m_orig = _member_original_name(member, m_name)
                if m_orig:
                    to_name = _validate_filename(m_orig)
                elif primary_orig:
                    orig_stem = Path(primary_orig).stem
                    to_name = _validate_filename(f"{orig_stem}{edited_suffix}{Path(m_name).suffix}")
                else:
                    group_conflict = {"code": "invalid_name", "message": "这条素材没有记下拍下来时的原名。"}
                    to_name = m_name
                to_rel = (PurePosixPath(dir_rel) / to_name).as_posix() if dir_rel != "." else to_name
                group_members_out.append({"assetId": mid, "from": m_name, "to": to_name})
                plan_entry = _build_plan_entry(member, dir_rel, m_name, to_name, m_rel, to_rel, group_key=aid, primary_loc_id=primary_loc_id)
                if group_conflict is None:
                    restored_title = _lookup_original_title(app, mid, m_rel, to_rel, to_name)
                    if restored_title:
                        plan_entry["newTitle"] = restored_title
                group_entries.append(plan_entry)

        else:  # mode == "found"
            for member in group_assets:
                mid = _asset_id(member)
                m_req = requested_by_id.get(mid)
                m_rel = _local_rel_path(member)
                m_name = PurePosixPath(m_rel).name
                if m_req is not None and "to" in m_req:
                    to_name = _validate_filename(m_req["to"])
                elif req.get("to") and mid == aid:
                    to_name = _validate_filename(req["to"])
                else:
                    # Sibling in same group keeps its stem aligned with primary's recognized stem.
                    primary_to = _validate_filename(req.get("to"))
                    primary_to_stem, _ = _split_edited_suffix(Path(primary_to).stem)
                    _, edited_suffix = _split_edited_suffix(Path(m_name).stem)
                    to_name = f"{primary_to_stem}{edited_suffix}{Path(m_name).suffix}"
                to_rel = (PurePosixPath(dir_rel) / to_name).as_posix() if dir_rel != "." else to_name
                group_members_out.append({"assetId": mid, "from": m_name, "to": to_name})
                plan_entry = _build_plan_entry(member, dir_rel, m_name, to_name, m_rel, to_rel, group_key=aid, primary_loc_id=primary_loc_id)
                if group_conflict is None:
                    restored_title = _lookup_original_title(app, mid, m_rel, to_rel, to_name)
                    if restored_title:
                        plan_entry["newTitle"] = restored_title
                group_entries.append(plan_entry)

        planned_groups.append({
            "key": aid,
            "members": group_members_out,
            "conflict": group_conflict,
            "_entries": group_entries,
        })

    # Second pass: detect target collisions across disk, index, external disks, and other groups in this plan.
    # First compute which (dir_rel, fromName.casefold()) will be vacated by non-conflicting groups.
    vacated_by_dir: dict[str, set[str]] = defaultdict(set)
    claimed_by: dict[tuple[str, str], list[int]] = defaultdict(list)

    for g_idx, g in enumerate(planned_groups):
        if g["conflict"] is not None:
            continue
        for entry in g["_entries"]:
            claimed_by[(entry["dirRel"], entry["toName"].casefold())].append(g_idx)

    # Mark groups claiming the exact same target name.
    for key, g_indices in claimed_by.items():
        if len(set(g_indices)) > 1:
            for g_idx in g_indices:
                planned_groups[g_idx]["conflict"] = {
                    "code": "target_exists",
                    "message": "这批里有两份改成了同一个名字，先换一个。",
                }

    # Iteratively settle vacated names (so if a group conflicts, its old name is NOT vacated for others).
    changed = True
    while changed:
        changed = False
        vacated_by_dir.clear()
        for g in planned_groups:
            if g["conflict"] is not None:
                continue
            for entry in g["_entries"]:
                if entry["fromName"].casefold() != entry["toName"].casefold():
                    vacated_by_dir[(_entry_primary_loc_id(entry), entry["dirRel"])].add(entry["fromName"].casefold())

        for g in planned_groups:
            if g["conflict"] is not None:
                continue
            for entry in g["_entries"]:
                dir_rel = entry["dirRel"]
                entry_loc_id = _entry_primary_loc_id(entry)
                dir_key = (entry_loc_id, dir_rel)
                from_cf = entry["fromName"].casefold()
                to_cf = entry["toName"].casefold()
                if from_cf == to_cf:
                    continue
                entry_root, entry_status = _resolve_entry_root(app, entry, local_root, ext_status_cache)
                if entry_status == "unreadable":
                    g["conflict"] = {
                        "code": "disk_unreadable",
                        "message": "外接盘登记读坏了，没法确认盘插没插，这一组先不改。",
                    }
                    changed = True
                    break
                if entry_root is None:
                    g["conflict"] = {"code": "ambiguous_source", "message": "外接盘没插上，插上再改名。"}
                    changed = True
                    break
                dir_abs = _safe_under_root(entry_root, dir_rel)
                if dir_abs is None:
                    g["conflict"] = {"code": "ambiguous_source", "message": "素材目录位置读不到。"}
                    changed = True
                    break
                from_abs = dir_abs / entry["fromName"]
                to_abs = dir_abs / entry["toName"]

                if mode == "found" and not from_abs.exists():
                    # Finder-renamed file: target must exist on disk and match hash.
                    if not to_abs.is_file() or to_abs.is_symlink():
                        g["conflict"] = {"code": "ambiguous_source", "message": "磁盘上没找到要认回来的文件。"}
                        changed = True
                        break
                    try:
                        actual_size = to_abs.stat().st_size
                        if actual_size != int(entry["size"]):
                            g["conflict"] = {"code": "target_exists", "message": "新名字那份和原片大小不一样，没有认回。"}
                            changed = True
                            break
                        actual_sha = file_sha256(to_abs)
                    except OSError:
                        g["conflict"] = {"code": "ambiguous_source", "message": "新名字那份文件读不到。"}
                        changed = True
                        break
                    if actual_sha != entry["sha256"]:
                        g["conflict"] = {"code": "target_exists", "message": "新名字那份内容对不上，没有认回。"}
                        changed = True
                        break
                    continue

                # Standard rename (names / original / existing-source swap in found).
                if not from_abs.is_file() or from_abs.is_symlink():
                    g["conflict"] = {"code": "ambiguous_source", "message": "电脑上没找到原来的文件，先没改这一组。"}
                    changed = True
                    break

                # Check target against disk (case-insensitive) and index.
                disk_entries = _dir_casefold_map(dir_abs, dir_cache)
                if to_cf in disk_entries and to_cf not in vacated_by_dir.get(dir_key, ()):
                    g["conflict"] = {"code": "target_exists", "message": f"「{entry['toName']}」这个名字已经有了，这一组先不改。"}
                    changed = True
                    break

                # Check online external disks for target conflicts too.
                asset = assets_by_id[entry["assetId"]]
                latest = _latest_version(asset)
                ext_conflict = False
                for loc in latest.get("locations") or ():
                    if not isinstance(loc, Mapping):
                        continue
                    loc_id = str(loc.get("locationId") or "")
                    if not loc_id or loc_id == "local" or loc_id == entry_loc_id:
                        continue
                    ext_root, ext_status = _get_ext_root_status(loc_id)
                    if ext_status == "unreadable":
                        g["conflict"] = {
                            "code": "disk_unreadable",
                            "message": "外接盘登记读坏了，没法确认盘插没插，这一组先不改。",
                        }
                        ext_conflict = True
                        changed = True
                        break
                    if ext_root is None:
                        continue
                    ext_dir = _safe_under_root(ext_root, dir_rel)
                    if ext_dir is None or not ext_dir.is_dir():
                        continue
                    ext_entries = _dir_casefold_map(ext_dir, dir_cache)
                    if to_cf in ext_entries and to_cf not in vacated_by_dir.get(dir_rel, ()):
                        g["conflict"] = {
                            "code": "target_exists",
                            "message": f"「{entry['toName']}」这个名字已经有了，这一组先不改。",
                        }
                        ext_conflict = True
                        changed = True
                        break
                if ext_conflict:
                    break

    public_groups: list[dict[str, Any]] = []
    executable_entries: list[dict[str, Any]] = []
    for g in planned_groups:
        public_groups.append({
            "key": g["key"],
            "members": g["members"],
            "conflict": g["conflict"],
        })
        if g["conflict"] is None:
            executable_entries.extend(g["_entries"])

    plan_id = f"pl-{uuid.uuid4().hex[:16]}"
    plan_doc = {
        "schema": PLAN_SCHEMA_VERSION,
        "planId": plan_id,
        "revision": revision,
        "mode": mode,
        "createdAt": _now_iso(),
        "groups": public_groups,
        "entries": executable_entries,
        "count": len(executable_entries),
    }
    _write_json_file(_plan_path(app, plan_id), plan_doc)
    return {
        "planId": plan_id,
        "revision": revision,
        "groups": public_groups,
        "count": len(executable_entries),
    }


def _entry_group_key(entry: Mapping[str, JsonValue]) -> str:
    explicit = entry.get("groupKey")
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    ref_name = str(entry.get("fromName") or entry.get("toName") or entry.get("assetId") or "")
    stem_base, _ = _split_edited_suffix(Path(ref_name).stem)
    return f"{entry.get('dirRel', '')}:{stem_base.casefold()}"


def _group_entries(entries: list[JsonRecord]) -> list[tuple[str, list[JsonRecord]]]:
    order: list[str] = []
    grouped: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        key = _entry_group_key(entry)
        if key not in grouped:
            order.append(key)
            grouped[key] = []
        grouped[key].append(entry)
    return [(k, grouped[k]) for k in order]


def _build_plan_entry(
    asset: Mapping[str, JsonValue],
    dir_rel: str,
    from_name: str,
    to_name: str,
    from_rel: str,
    to_rel: str,
    *,
    group_key: str | None = None,
    primary_loc_id: str = "local",
) -> JsonRecord:
    latest = _latest_version(asset)
    aid = _asset_id(asset)
    entry: dict[str, Any] = {
        "assetId": aid,
        "groupKey": group_key or aid,
        "dirRel": dir_rel,
        "fromName": from_name,
        "toName": to_name,
        "fromRel": from_rel,
        "toRel": to_rel,
        "oldTitle": _asset_title(asset),
        "newTitle": Path(to_name).stem,
        "sha256": str(latest.get("sha256") or asset.get("sha256") or ""),
        "size": int(latest.get("size") or asset.get("source_size") or 0),
    }
    if primary_loc_id and primary_loc_id != "local":
        entry["primaryLocId"] = primary_loc_id
    return entry


def _update_manifest_file(
    directory: Path,
    replacements: list[tuple[str, str, str]],
) -> bool:
    """Update archive_manifest.json entries: list of (asset_id, old_name, new_name).

    Returns True when the manifest is absent or updated cleanly, False when it exists
    (or is a symlink) and could not be read, parsed, or updated.
    """
    manifest_path = directory / archive_batch.ARCHIVE_MANIFEST_FILENAME
    if manifest_path.is_symlink():
        return False
    if not manifest_path.exists():
        return True
    if not manifest_path.is_file():
        return False
    try:
        data = _read_json_file(manifest_path, error_code="index_unreadable", message="归档清单读不到。")
    except ArchiveRenameError:
        return False
    files = data.get("files")
    if not isinstance(files, list):
        return False
    by_asset = {aid: (old, new) for aid, old, new in replacements}
    by_old_name = {old.casefold(): new for _, old, new in replacements}
    dirty = False
    for row in files:
        if not isinstance(row, dict):
            continue
        cur_path = row.get("path")
        if not isinstance(cur_path, str):
            continue
        cur_posix = PurePosixPath(cur_path)
        cur_name = cur_posix.name
        aid = str(row.get("asset_id") or row.get("assetId") or "")
        new_name: str | None = None
        if aid in by_asset and cur_name.casefold() in (by_asset[aid][0].casefold(), by_asset[aid][1].casefold()):
            new_name = by_asset[aid][1]
        elif cur_name.casefold() in by_old_name:
            new_name = by_old_name[cur_name.casefold()]
        if new_name and new_name != cur_name:
            new_path = (cur_posix.parent / new_name).as_posix() if str(cur_posix.parent) not in ("", ".") else new_name
            row["path"] = new_path
            row["renamed"] = True
            dirty = True
    if dirty:
        try:
            write_json_atomic(manifest_path, data, random_temp=True, fsync=True, cleanup="error", allow_nan=False)
        except OSError:
            return False
    return True


def _apply_index_updates(
    app: StudioApplication,
    entries: list[JsonRecord],
    *,
    disk_results: JsonRecord,
    direction: str = "apply",
) -> None:
    """Atomically update title, source_relative_path, and locations[].path/pendingPath in index.

    Handles A<->B swaps cleanly inside one locked read-modify-write cycle without touching
    facts, segments, speech, usage, tags, or originalFilename.
    """
    idx_path = _index_path(app)
    entry_by_id = {e["assetId"]: e for e in entries}
    with asset_library_index._locked(idx_path):
        try:
            raw = asset_library_index._read(idx_path)
            index = asset_library_index._upgrade(raw)
        except FileNotFoundError as exc:
            raise ArchiveRenameError(503, "index_unreadable", "素材索引读不到，先没更新记录。") from exc
        except (asset_library_index.AssetIndexError, OSError, ValueError, TypeError) as exc:
            raise ArchiveRenameError(503, "index_unreadable", "素材索引读不到，先没更新记录。") from exc

        rows: list[dict[str, Any]] = []
        changed = False
        verified_at = _now_iso()
        for existing in index["assets"]:
            aid = _asset_id(existing)
            entry = entry_by_id.get(aid)
            if entry is None:
                rows.append(existing)
                continue
            target_rel = entry["toRel"]
            target_title = entry.get("newTitle") or Path(entry["toName"]).stem
            latest = existing["versions"][-1]
            ext_states = disk_results.get(aid) or {}
            updated_locations: list[dict[str, Any]] = []
            loc_changed = False
            for loc in latest.get("locations") or ():
                if not isinstance(loc, Mapping):
                    continue
                item = dict(loc)
                loc_id = str(item.get("locationId") or "local")
                if loc_id == "local":
                    if item.get("path") != target_rel or "pendingPath" in item:
                        item["path"] = target_rel
                        item.pop("pendingPath", None)
                        item["renamed"] = True
                        loc_changed = True
                else:
                    outcome = ext_states.get(loc_id)
                    if outcome == "done":
                        item["path"] = target_rel
                        item.pop("pendingPath", None)
                        item["renamed"] = True
                        item["verified"] = True
                        item["verifiedAt"] = verified_at
                        loc_changed = True
                    elif outcome == "pending":
                        item["pendingPath"] = target_rel
                        loc_changed = True
                    elif outcome == "cleared":
                        if "pendingPath" in item:
                            item.pop("pendingPath", None)
                            loc_changed = True
                updated_locations.append(item)

            if (
                existing.get("source_relative_path") == target_rel
                and existing.get("title") == target_title
                and not loc_changed
            ):
                rows.append(existing)
                continue

            new_latest = dict(latest)
            new_latest["locations"] = updated_locations
            new_versions = [*existing["versions"][:-1], new_latest]
            updated = dict(existing)
            updated["title"] = target_title
            updated["source_relative_path"] = target_rel
            updated["versions"] = new_versions
            rows.append(updated)
            changed = True

        if changed:
            new_index = asset_library_index._build_index(index, index["revision"] + 1, rows)
            asset_library_index.validate_index(new_index)
            asset_library_index._write(idx_path, new_index)


def _left_on_temp_message(from_name: str, temp_name: str) -> str:
    return f"「{from_name}」改不回去，那个名字被别的文件占了，它现在叫「{temp_name}」"


def _make_left_on_temp_record(
    entry: Mapping[str, JsonValue],
    *,
    scope: str,
    location_id: str,
    temp_name: str,
) -> JsonRecord:
    return {
        "assetId": str(entry["assetId"]),
        "scope": scope,
        "locationId": location_id,
        "dirRel": str(entry["dirRel"]),
        "fromRel": str(entry["fromRel"]),
        "toRel": str(entry["toRel"]),
        "fromName": str(entry["fromName"]),
        "toName": str(entry["toName"]),
        "tempName": temp_name,
    }


def _append_left_on_temp(records: list[JsonRecord], rec: JsonRecord) -> None:
    key = (rec["scope"], rec["locationId"], rec["fromRel"], rec["tempName"])
    for existing in records:
        if (
            existing.get("scope"),
            existing.get("locationId"),
            existing.get("fromRel"),
            existing.get("tempName"),
        ) == key:
            return
    records.append(rec)


def _is_safe_temp_name(name: JsonValue) -> bool:
    return (
        isinstance(name, str)
        and name.startswith(".rns-")
        and "/" not in name
        and "\\" not in name
        and name not in (".", "..")
    )


def _entry_root_online(root: Path | None) -> bool:
    if root is None:
        return False
    try:
        return root.is_dir()
    except OSError:
        return False


def _remove_left_on_temp(
    records: list[JsonRecord],
    *,
    scope: str,
    location_id: str,
    from_rel: str,
    temp_name: str,
) -> bool:
    before = len(records)
    records[:] = [
        rec
        for rec in records
        if not (
            rec.get("scope") == scope
            and rec.get("locationId") == location_id
            and rec.get("fromRel") == from_rel
            and rec.get("tempName") == temp_name
        )
    ]
    return len(records) != before


def _append_pending_manifest(
    pending: list[JsonRecord],
    location_id: str,
    dir_rel: str,
    replacements: list[tuple[str, str, str]],
) -> None:
    serialized = [[aid, old_n, new_n] for aid, old_n, new_n in replacements]
    for item in pending:
        if item.get("locationId") == location_id and item.get("dirRel") == dir_rel:
            existing = {tuple(x) for x in (item.get("replacements") or ()) if isinstance(x, list) and len(x) == 3}
            for row in serialized:
                t = tuple(row)
                if t not in existing:
                    item.setdefault("replacements", []).append(row)
                    existing.add(t)
            return
    pending.append({
        "locationId": location_id,
        "dirRel": dir_rel,
        "replacements": serialized,
    })


def _flush_pending_manifests(
    app: StudioApplication,
    pending: list[JsonRecord],
    local_root: Path,
    ext_status_cache: JsonRecord,
) -> tuple[list[JsonRecord], bool, bool]:
    """Retry pending archive_manifest.json updates.

    Returns ``(remaining, has_unreadable, any_offline)``.
    """
    remaining: list[dict[str, Any]] = []
    has_unreadable = False
    any_offline = False
    for raw_item in pending:
        if not isinstance(raw_item, Mapping):
            continue
        loc_id = str(raw_item.get("locationId") or "local")
        dir_rel = str(raw_item.get("dirRel") or "")
        raw_reps = raw_item.get("replacements") or []
        reps = [
            (str(r[0]), str(r[1]), str(r[2]))
            for r in raw_reps
            if isinstance(r, (list, tuple)) and len(r) == 3
        ]
        if not reps:
            continue
        if loc_id == "local":
            mroot: Path | None = local_root
        else:
            if loc_id not in ext_status_cache:
                ext_status_cache[loc_id] = _external_root_status(app, loc_id)
            mroot = ext_status_cache[loc_id][0]
        if not _entry_root_online(mroot):
            remaining.append({"locationId": loc_id, "dirRel": dir_rel, "replacements": [list(r) for r in reps]})
            has_unreadable = True
            any_offline = True
            continue
        assert mroot is not None
        dir_abs = _safe_under_root(mroot, dir_rel)
        if dir_abs is None or not dir_abs.is_dir():
            remaining.append({"locationId": loc_id, "dirRel": dir_rel, "replacements": [list(r) for r in reps]})
            has_unreadable = True
            any_offline = True
            continue
        if not _update_manifest_file(dir_abs, reps):
            remaining.append({"locationId": loc_id, "dirRel": dir_rel, "replacements": [list(r) for r in reps]})
            has_unreadable = True
    return remaining, has_unreadable, any_offline


def _rename_external_two_phase(
    app: StudioApplication,
    entries: list[JsonRecord],
    rename_id: str,
    location_id: str,
    ext_root: Path,
    dir_cache: JsonRecord,
) -> tuple[JsonRecord, bool, list[JsonRecord]]:
    """Rename entries on an online external disk using 2-phase temp->final.

    Same-disk rename does not copy bytes: verifies (size, mtime_ns) match before skipping
    full SHA-256 read; computes SHA-256 whenever size/mtime disagree or pre-stat is unavailable.
    Returns ``(outcomes_by_asset_id, manifest_unreadable, left_on_temp_records)``.
    """
    outcomes: dict[str, str] = {}
    pre_stats: dict[str, tuple[int, int]] = {}
    staged: list[tuple[dict[str, Any], Path, Path, Path]] = []
    manifest_unreadable = False
    left_on_temp: list[dict[str, str]] = []

    def _rollback_ext_staged(group: list[tuple[JsonRecord, Path, Path, Path]]) -> None:
        for e, old_p, tmp_p, _new_p in group:
            try:
                if tmp_p.is_file() and not tmp_p.is_symlink():
                    if (
                        old_p.is_file()
                        and not old_p.is_symlink()
                        and os.path.samestat(old_p.lstat(), tmp_p.lstat())
                        and _are_distinct_entries(old_p, tmp_p)
                    ):
                        os.unlink(tmp_p)
                        _invalidate_dir_cache(tmp_p.parent, dir_cache)
                    elif not os.path.lexists(old_p):
                        _rename_no_overwrite(tmp_p, old_p, cache=dir_cache)
                    else:
                        _append_left_on_temp(
                            left_on_temp,
                            _make_left_on_temp_record(
                                e, scope="external", location_id=location_id, temp_name=tmp_p.name,
                            ),
                        )
            except (OSError, ArchiveRenameError):
                try:
                    if tmp_p.is_file() and not tmp_p.is_symlink():
                        _append_left_on_temp(
                            left_on_temp,
                            _make_left_on_temp_record(
                                e, scope="external", location_id=location_id, temp_name=tmp_p.name,
                            ),
                        )
                except OSError:
                    pass
            outcomes[e["assetId"]] = "pending"

    # Phase 1: move existing old -> temp per group.
    idx_counter = 0
    for _gkey, g_entries in _group_entries(entries):
        g_staged: list[tuple[dict[str, Any], Path, Path, Path]] = []
        g_ok = True
        for entry in g_entries:
            idx = idx_counter
            idx_counter += 1
            old_path = _safe_under_root(ext_root, entry["fromRel"])
            new_path = _safe_under_root(ext_root, entry["toRel"])
            if old_path is None or new_path is None:
                g_ok = False
                break
            tmp_path = old_path.with_name(_temp_name_for(rename_id, idx, old_path.suffix))
            try:
                old_exists = old_path.is_file() and not old_path.is_symlink()
                tmp_exists = tmp_path.is_file() and not tmp_path.is_symlink()
                new_exists = new_path.is_file() and not new_path.is_symlink()
                if old_exists and tmp_exists:
                    if os.path.samestat(old_path.lstat(), tmp_path.lstat()) and _are_distinct_entries(old_path, tmp_path):
                        os.unlink(old_path)
                        _invalidate_dir_cache(old_path.parent, dir_cache)
                        st = tmp_path.lstat()
                        pre_stats[entry["assetId"]] = (st.st_size, st.st_mtime_ns)
                        g_staged.append((entry, old_path, tmp_path, new_path))
                    else:
                        g_ok = False
                        break
                elif old_exists:
                    st = old_path.lstat()
                    pre_stats[entry["assetId"]] = (st.st_size, st.st_mtime_ns)
                    _rename_no_overwrite(old_path, tmp_path, cache=dir_cache)
                    g_staged.append((entry, old_path, tmp_path, new_path))
                elif tmp_exists:
                    st = tmp_path.lstat()
                    pre_stats[entry["assetId"]] = (st.st_size, st.st_mtime_ns)
                    g_staged.append((entry, old_path, tmp_path, new_path))
                elif new_exists:
                    # Already renamed on this disk (e.g. resume after crash).
                    expected_size = int(entry.get("size") or 0)
                    new_st = new_path.lstat()
                    if expected_size > 0 and new_st.st_size != expected_size:
                        g_ok = False
                        break
                    outcomes[entry["assetId"]] = "done"
                else:
                    g_ok = False
                    break
            except (OSError, ArchiveRenameError):
                g_ok = False
                break
        if not g_ok:
            _rollback_ext_staged(g_staged)
            for entry in g_entries:
                outcomes[entry["assetId"]] = "pending"
        else:
            staged.extend(g_staged)

    # Phase 2: move temp -> final per group and verify (size, mtime_ns) before hashing.
    staged_by_group: dict[str, list[tuple[dict[str, Any], Path, Path, Path]]] = defaultdict(list)
    group_order: list[str] = []
    for item in staged:
        gk = _entry_group_key(item[0])
        if gk not in staged_by_group:
            group_order.append(gk)
        staged_by_group[gk].append(item)

    manifest_updates_by_dir: dict[Path, list[tuple[str, str, str]]] = defaultdict(list)
    for gk in group_order:
        g_items = staged_by_group[gk]
        moved_items: list[tuple[dict[str, Any], Path, Path, Path]] = []
        g_failed = False
        for entry, old_path, tmp_path, new_path in g_items:
            try:
                tmp_exists = tmp_path.is_file() and not tmp_path.is_symlink()
                new_exists = new_path.is_file() and not new_path.is_symlink()
                if tmp_exists and new_exists:
                    if os.path.samestat(tmp_path.lstat(), new_path.lstat()) and _are_distinct_entries(tmp_path, new_path):
                        os.unlink(tmp_path)
                        _invalidate_dir_cache(tmp_path.parent, dir_cache)
                    else:
                        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(new_path))
                elif tmp_exists:
                    _rename_no_overwrite(tmp_path, new_path, cache=dir_cache)
                    moved_items.append((entry, old_path, tmp_path, new_path))
                elif not new_exists:
                    raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), str(tmp_path))

                expected_size = int(entry.get("size") or 0)
                new_st = new_path.lstat()
                pre = pre_stats.get(entry["assetId"])
                stat_ok = (
                    pre is not None
                    and new_st.st_size == pre[0]
                    and new_st.st_mtime_ns == pre[1]
                    and (expected_size <= 0 or new_st.st_size == expected_size)
                )
                if not stat_ok:
                    actual_sha = file_sha256(new_path)
                    if entry["sha256"] and actual_sha != entry["sha256"]:
                        raise ArchiveRenameError(409, "target_exists", "外接盘文件校验没对上。")
            except (OSError, ArchiveRenameError):
                g_failed = True
                break

        if g_failed:
            for e, old_p, tmp_p, new_p in reversed(moved_items):
                try:
                    if new_p.is_file() and not new_p.is_symlink() and not os.path.lexists(old_p):
                        _rename_no_overwrite(new_p, old_p, cache=dir_cache)
                except (OSError, ArchiveRenameError):
                    pass
            _rollback_ext_staged(g_items)
            for e, _old_p, _tmp_p, _new_p in g_items:
                outcomes[e["assetId"]] = "pending"
            continue

        for entry, _old_p, _tmp_p, new_p in g_items:
            outcomes[entry["assetId"]] = "done"
            manifest_updates_by_dir[new_p.parent].append((entry["assetId"], entry["fromName"], entry["toName"]))

    for dir_path, reps in manifest_updates_by_dir.items():
        if not _update_manifest_file(dir_path, reps):
            manifest_unreadable = True
    return outcomes, manifest_unreadable, left_on_temp


def _continuation_rename_id(rename_id: str, seq: int = 0) -> str:
    prefix = "ru" if rename_id.startswith("ru-") else "rn"
    seed: list[Any] = (
        ["archive-rename-continuation", rename_id]
        if seq == 0
        else ["archive-rename-continuation", rename_id, seq]
    )
    digest = stable_json_hash(seed)[:16]
    return f"{prefix}-w-{digest}"


def _entry_ids_set(entries: Sequence[Mapping[str, JsonValue]]) -> set[str]:
    return {str(e["assetId"]) for e in entries if isinstance(e, Mapping) and e.get("assetId")}


def _collect_undone_ids(app: StudioApplication, journal: Mapping[str, JsonValue]) -> set[str]:
    """Collect asset IDs already undone for this journal or its parent/root chain."""
    undone_ids = {
        str(x) for x in (journal.get("undoneAssetIds") or ()) if isinstance(x, str) and x
    }
    target_ids = {str(journal.get("renameId") or "")}
    for key in ("parentRenameId", "rootRenameId"):
        val = journal.get(key)
        if isinstance(val, str) and val:
            target_ids.add(val)
    target_ids.discard("")
    for tid in list(target_ids):
        if tid == journal.get("renameId"):
            continue
        try:
            tpath = _journal_path(app, tid)
            if tpath.is_file():
                tdata = _read_json_file(tpath)
                for x in (tdata.get("undoneAssetIds") or ()):
                    if isinstance(x, str) and x:
                        undone_ids.add(x)
        except ArchiveRenameError:
            pass
    rdir = _state_dir(app)
    if rdir.is_dir() and target_ids:
        for path in sorted(rdir.glob("ru-*.json")):
            if path.is_symlink():
                continue
            try:
                udata = _read_json_file(path)
            except ArchiveRenameError:
                continue
            if (
                udata.get("direction") == "undo"
                and udata.get("phase") == "undone"
                and udata.get("revertsRenameId") in target_ids
            ):
                for e in (udata.get("entries") or ()):
                    if isinstance(e, Mapping) and e.get("execState") not in ("skipped", "stopped", "waiting") and e.get("assetId"):
                        undone_ids.add(str(e["assetId"]))
    return undone_ids


def _split_waiting_continuation(
    app: StudioApplication,
    journal: JsonRecord,
    waiting_entries: list[JsonRecord],
    left_on_temp: list[JsonRecord],
    pending_manifests: list[JsonRecord],
) -> str:
    """Persist waiting entries into an idempotent continuation journal and strip their pending items from parent.

    If an active (planned/temp) continuation already exists, merges any missing waiting entries,
    leftOnTemp records, and pendingManifests into it. If existing continuations are already
    finished (or past the rename phase), spawns a deterministic next continuation for uncovered entries.
    """
    rename_id = str(journal["renameId"])
    waiting_ids = _entry_ids_set(waiting_entries)

    cont_left = [dict(rec) for rec in left_on_temp if str(rec.get("assetId") or "") in waiting_ids]
    keep_left = [rec for rec in left_on_temp if str(rec.get("assetId") or "") not in waiting_ids]

    cont_manifests: list[dict[str, Any]] = []
    keep_manifests: list[dict[str, Any]] = []
    for raw_item in pending_manifests:
        if not isinstance(raw_item, Mapping):
            continue
        loc_id = str(raw_item.get("locationId") or "local")
        dir_rel = str(raw_item.get("dirRel") or "")
        moved_reps: list[list[str]] = []
        kept_reps: list[list[str]] = []
        for row in (raw_item.get("replacements") or ()):
            if not isinstance(row, (list, tuple)) or len(row) != 3:
                continue
            item_row = [str(row[0]), str(row[1]), str(row[2])]
            if item_row[0] in waiting_ids:
                moved_reps.append(item_row)
            else:
                kept_reps.append(item_row)
        if moved_reps:
            cont_manifests.append({"locationId": loc_id, "dirRel": dir_rel, "replacements": moved_reps})
        if kept_reps:
            keep_manifests.append({"locationId": loc_id, "dirRel": dir_rel, "replacements": kept_reps})

    all_cont_ids: list[str] = []
    covered_ids: set[str] = set()
    active_target: tuple[str, Path, dict[str, Any]] | None = None
    seq = 0
    while True:
        cid = _continuation_rename_id(rename_id, seq)
        cpath = _journal_path(app, cid)
        if not cpath.is_file():
            break
        all_cont_ids.append(cid)
        existing = _read_json_file(cpath)
        covered_ids |= _entry_ids_set(existing.get("entries") or ())
        if active_target is None and existing.get("phase") in ("planned", "temp"):
            active_target = (cid, cpath, existing)
        seq += 1

    missing_entries = [e for e in waiting_entries if str(e.get("assetId") or "") not in covered_ids]

    if active_target is not None:
        chosen_id, target_path, existing = active_target
        dirty = False
        existing_entries = list(existing.get("entries") or [])
        for entry in missing_entries:
            cloned = deepcopy(entry)
            cloned.pop("execState", None)
            existing_entries.append(cloned)
            dirty = True
        target_ids = _entry_ids_set(existing_entries)
        existing_left = list(existing.get("leftOnTemp") or [])
        left_before = deepcopy(existing_left)
        for rec in cont_left:
            if str(rec.get("assetId") or "") in target_ids:
                _append_left_on_temp(existing_left, dict(rec))
        if existing_left != left_before:
            dirty = True
        existing_manifests = list(existing.get("pendingManifests") or [])
        manifests_before = deepcopy(existing_manifests)
        for item in cont_manifests:
            reps = [
                (str(r[0]), str(r[1]), str(r[2]))
                for r in (item.get("replacements") or ())
                if isinstance(r, (list, tuple)) and len(r) == 3 and str(r[0]) in target_ids
            ]
            if reps:
                _append_pending_manifest(existing_manifests, str(item["locationId"]), str(item["dirRel"]), reps)
        if existing_manifests != manifests_before:
            dirty = True
        new_waiting_files = sum(
            1 for e in existing_entries
            if isinstance(e, Mapping) and e.get("execState") not in ("skipped", "stopped", "done")
        )
        if (
            dirty
            or int(existing.get("waitingFiles") or 0) != new_waiting_files
            or int(existing.get("waitingDisk") or 0) != 0
        ):
            existing["entries"] = existing_entries
            existing["leftOnTemp"] = existing_left
            existing["pendingManifests"] = existing_manifests
            existing["manifestUnreadable"] = bool(existing_manifests)
            existing["waitingFiles"] = new_waiting_files
            existing["waitingDisk"] = 0
            existing["updatedAt"] = _now_iso()
            _write_json_file(target_path, existing)
    elif missing_entries:
        chosen_id = _continuation_rename_id(rename_id, seq)
        target_path = _journal_path(app, chosen_id)
        missing_ids = _entry_ids_set(missing_entries)
        new_left = [dict(rec) for rec in cont_left if str(rec.get("assetId") or "") in missing_ids]
        new_manifests: list[dict[str, Any]] = []
        for item in cont_manifests:
            reps = [
                [str(r[0]), str(r[1]), str(r[2])]
                for r in (item.get("replacements") or ())
                if isinstance(r, (list, tuple)) and len(r) == 3 and str(r[0]) in missing_ids
            ]
            if reps:
                new_manifests.append({
                    "locationId": str(item["locationId"]),
                    "dirRel": str(item["dirRel"]),
                    "replacements": reps,
                })
        cont_entries: list[dict[str, Any]] = []
        for entry in missing_entries:
            cloned = deepcopy(entry)
            cloned.pop("execState", None)
            cont_entries.append(cloned)
        cont_journal: dict[str, Any] = {
            "schema": JOURNAL_SCHEMA_VERSION,
            "renameId": chosen_id,
            "parentRenameId": rename_id,
            "rootRenameId": str(journal.get("rootRenameId") or rename_id),
            "planId": journal.get("planId"),
            "mode": str(journal.get("mode") or "names"),
            "direction": str(journal.get("direction") or "apply"),
            "state": "planned",
            "phase": "planned",
            "createdAt": _now_iso(),
            "updatedAt": _now_iso(),
            "entries": cont_entries,
            "renamed": 0,
            "waitingFiles": len(cont_entries),
            "waitingDisk": 0,
            "skipped": [],
            "leftOnTemp": new_left,
            "pendingManifests": new_manifests,
            "manifestUnreadable": bool(new_manifests),
            "diskOffline": True,
        }
        if cont_journal["direction"] == "undo" and journal.get("revertsRenameId"):
            cont_journal["revertsRenameId"] = journal["revertsRenameId"]
            cont_journal["originalRecorded"] = False
        _write_json_file(target_path, cont_journal)
        all_cont_ids.append(chosen_id)
    else:
        chosen_id = all_cont_ids[-1]

    left_on_temp[:] = keep_left
    pending_manifests[:] = keep_manifests
    journal["continuationRenameId"] = chosen_id
    if len(all_cont_ids) > 1:
        journal["continuationRenameIds"] = all_cont_ids
    return chosen_id


def _record_undo_on_original(app: StudioApplication, undo_journal: JsonRecord) -> None:
    """Persist undoneAssetIds (and undone state when complete) back onto the reverted journal."""
    reverts_id = undo_journal.get("revertsRenameId")
    if not isinstance(reverts_id, str) or not reverts_id:
        return
    orig_path = _journal_path(app, reverts_id)
    if not orig_path.is_file():
        return
    orig = _read_json_file(orig_path)
    already_undone = set(orig.get("undoneAssetIds") or [])
    newly_undone = {
        str(e["assetId"])
        for e in (undo_journal.get("entries") or ())
        if isinstance(e, Mapping) and e.get("execState") not in ("skipped", "stopped", "waiting") and e.get("assetId")
    }
    combined = sorted(already_undone | newly_undone)
    active_orig_ids = {
        str(e["assetId"])
        for e in (orig.get("entries") or ())
        if isinstance(e, Mapping) and e.get("execState") not in ("skipped", "stopped") and e.get("assetId")
    }
    has_waiting = any(
        isinstance(e, Mapping) and e.get("execState") == "waiting" and str(e.get("assetId") or "") not in set(combined)
        for e in (orig.get("entries") or ())
    )
    should_mark_undone = (
        not has_waiting
        and bool(active_orig_ids)
        and set(combined) >= active_orig_ids
        and not orig.get("continuationRenameId")
    )
    if combined == list(orig.get("undoneAssetIds") or []) and (not should_mark_undone or orig.get("state") == "undone"):
        return
    orig["undoneAssetIds"] = combined
    if should_mark_undone:
        orig["state"] = "undone"
        orig["phase"] = "undone"
    orig["updatedAt"] = _now_iso()
    _write_json_file(orig_path, orig)


def _rollback_group_local(
    group_entries: list[JsonRecord],
    local_root: Path,
    dir_cache: JsonRecord,
    moved_this_run: set[str],
    entry_root_fn: Callable[[Mapping[str, JsonValue]], Path | None] | None = None,
    *,
    touched_ids: set[str] | None = None,
) -> list[JsonRecord]:
    """Restore a group's staged/moved primary files to their original names without deleting unique data."""
    left_on_temp: list[dict[str, str]] = []
    for entry in reversed(group_entries):
        entry_loc_id = _entry_primary_loc_id(entry)
        scope = "external" if entry_loc_id != "local" else "local"
        was_touched = (
            entry["fromName"] != entry["toName"]
            and (
                entry["assetId"] in moved_this_run
                or (touched_ids is not None and entry["assetId"] in touched_ids)
                or entry.get("execState") == "staged"
            )
        )
        root = entry_root_fn(entry) if entry_root_fn is not None else local_root
        if not _entry_root_online(root):
            if was_touched:
                left_on_temp.append(
                    _make_left_on_temp_record(entry, scope=scope, location_id=entry_loc_id, temp_name=entry["tempName"])
                )
            continue
        assert root is not None
        from_abs = _safe_under_root(root, entry["fromRel"])
        to_abs = _safe_under_root(root, entry["toRel"])
        if from_abs is None or to_abs is None:
            if was_touched:
                left_on_temp.append(
                    _make_left_on_temp_record(entry, scope=scope, location_id=entry_loc_id, temp_name=entry["tempName"])
                )
            continue
        tmp_abs = from_abs.with_name(entry["tempName"])
        try:
            tmp_exists = tmp_abs.is_file() and not tmp_abs.is_symlink()
            from_exists = from_abs.is_file() and not from_abs.is_symlink()
            to_exists = to_abs.is_file() and not to_abs.is_symlink()
            if tmp_exists and from_exists:
                if os.path.samestat(from_abs.lstat(), tmp_abs.lstat()) and _are_distinct_entries(from_abs, tmp_abs):
                    os.unlink(tmp_abs)
                    _invalidate_dir_cache(tmp_abs.parent, dir_cache)
                else:
                    left_on_temp.append(
                        _make_left_on_temp_record(entry, scope=scope, location_id=entry_loc_id, temp_name=tmp_abs.name)
                    )
            elif tmp_exists:
                if not os.path.lexists(from_abs):
                    _rename_no_overwrite(tmp_abs, from_abs, cache=dir_cache)
                else:
                    left_on_temp.append(
                        _make_left_on_temp_record(entry, scope=scope, location_id=entry_loc_id, temp_name=tmp_abs.name)
                    )
            elif entry["assetId"] in moved_this_run and to_exists and not os.path.lexists(from_abs):
                _rename_no_overwrite(to_abs, from_abs, cache=dir_cache)
            elif was_touched and not from_exists and not to_exists:
                # Disk may have disconnected mid-rollback; cannot confirm restoration.
                left_on_temp.append(
                    _make_left_on_temp_record(entry, scope=scope, location_id=entry_loc_id, temp_name=tmp_abs.name)
                )
        except (OSError, ArchiveRenameError) as exc:
            _LOGGER.warning("回退改名组失败：%s", type(exc).__name__)
            if was_touched or _entry_root_online(root):
                still_tmp = False
                try:
                    still_tmp = tmp_abs.is_file() and not tmp_abs.is_symlink()
                except OSError as stat_exc:
                    _LOGGER.warning("检查临时文件失败：%s", type(stat_exc).__name__)
                    still_tmp = was_touched
                if still_tmp or was_touched:
                    left_on_temp.append(
                        _make_left_on_temp_record(entry, scope=scope, location_id=entry_loc_id, temp_name=tmp_abs.name)
                    )
    left_on_temp.reverse()
    return left_on_temp


def _waiting_files_count(journal: Mapping[str, JsonValue]) -> int:
    waiting_files = int(journal.get("waitingFiles") or 0)
    if waiting_files == 0 and journal.get("diskOffline"):
        waiting_ids = {
            str(e.get("assetId") or "")
            for e in (journal.get("entries") or ())
            if isinstance(e, Mapping) and e.get("execState") == "waiting" and e.get("assetId")
        }
        if not waiting_ids:
            waiting_ids = {
                str(rec.get("assetId") or "")
                for rec in (journal.get("leftOnTemp") or ())
                if isinstance(rec, Mapping) and rec.get("assetId")
            }
        if not waiting_ids:
            for pm in (journal.get("pendingManifests") or ()):
                if isinstance(pm, Mapping):
                    for row in (pm.get("replacements") or ()):
                        if isinstance(row, (list, tuple)) and row and row[0]:
                            waiting_ids.add(str(row[0]))
        if not waiting_ids and journal.get("phase") in _ACTIVE_STATES:
            waiting_ids = {
                str(e.get("assetId") or "")
                for e in (journal.get("entries") or ())
                if isinstance(e, Mapping) and e.get("execState") not in ("skipped", "stopped") and e.get("assetId")
            }
        waiting_files = len(waiting_ids)
    return waiting_files


def _waiting_disk_count(journal: Mapping[str, JsonValue]) -> int:
    return int(journal.get("waitingDisk") or 0)


def _journal_output(journal: Mapping[str, JsonValue], direction: str) -> JsonRecord:
    waiting_files = _waiting_files_count(journal)
    waiting_disk = _waiting_disk_count(journal)
    if direction == "undo":
        out: dict[str, Any] = {
            "undone": int(journal.get("renamed") or 0),
            "skipped": list(journal.get("skipped") or []),
        }
        if waiting_files:
            out["waitingFiles"] = waiting_files
        if waiting_disk:
            out["waitingDisk"] = waiting_disk
    else:
        out = {
            "renameId": journal["renameId"],
            "renamed": int(journal.get("renamed") or 0),
            "waitingFiles": waiting_files,
            "waitingDisk": waiting_disk,
            "skipped": list(journal.get("skipped") or []),
        }
    if journal.get("continuationRenameId"):
        out["continuationRenameId"] = journal["continuationRenameId"]
    if journal.get("manifestUnreadable"):
        out["manifestUnreadable"] = True
    if journal.get("diskUnreadable"):
        out["diskUnreadable"] = True
    if journal.get("stopped"):
        out["stopped"] = True
    if journal.get("leftOnTemp"):
        out["leftOnTemp"] = list(journal.get("leftOnTemp") or [])
    if journal.get("diskOffline"):
        out["diskOffline"] = True
    return out


def _execute_journal(
    app: StudioApplication,
    journal: JsonRecord,
    *,
    _after_phase: Callable[[str], None] | None = None,
    _report_progress: Callable[..., None] | None = None,
    _should_stop: Callable[[], bool] | None = None,
) -> JsonRecord:
    """Advance a rename journal through planned -> temp -> final -> indexed -> done idempotently."""
    rename_id = journal["renameId"]
    jpath = _journal_path(app, rename_id)
    local_root = _local_root(app)
    ext_status_cache: dict[str, tuple[Path | None, str]] = {}

    def _entry_root(entry: Mapping[str, JsonValue]) -> Path | None:
        root, _status = _resolve_entry_root(app, entry, local_root, ext_status_cache)
        return root

    entries: list[dict[str, Any]] = journal["entries"]
    mode = journal.get("mode", "names")
    direction = journal.get("direction", "apply")
    dir_cache: dict[Path, dict[str, list[str]]] = {}
    groups = _group_entries(entries)
    total = len(entries)
    skipped: list[dict[str, str]] = list(journal.get("skipped") or [])
    left_on_temp: list[dict[str, str]] = list(journal.get("leftOnTemp") or [])
    pending_manifests: list[dict[str, Any]] = list(journal.get("pendingManifests") or [])
    stopped = bool(journal.get("stopped"))
    consecutive_failures = int(journal.get("consecutiveFailures") or 0)
    manifest_unreadable = bool(journal.get("manifestUnreadable"))
    disk_unreadable = bool(journal.get("diskUnreadable"))

    def report(done: int, step: str) -> None:
        if _report_progress is not None:
            _report_progress(done=done, total=total, step=step)

    def _skip_group(
        g_entries: list[JsonRecord],
        code: str,
        message: str,
        *,
        exec_state: Literal['skipped', 'stopped'] = "skipped",
        left_items: Sequence[JsonRecord] | None = None,
    ) -> None:
        left_by_id = {r["assetId"]: r for r in (left_items or ())}
        for e in g_entries:
            e["execState"] = exec_state
            rec = left_by_id.get(e["assetId"])
            if rec is not None:
                _append_left_on_temp(left_on_temp, rec)
                skipped.append({
                    "assetId": e["assetId"],
                    "fileName": e["fromName"],
                    "code": "left_on_temp",
                    "message": _left_on_temp_message(rec["fromName"], rec["tempName"]),
                })
            else:
                skipped.append({
                    "assetId": e["assetId"],
                    "fileName": e["fromName"],
                    "code": code,
                    "message": message,
                })

    def _cleanup_residual_temps(target_entries: list[JsonRecord]) -> bool:
        """Clean up residual .rns- temp files. Returns True if any entry's disk was offline."""
        saw_offline = False
        for entry in target_entries:
            entry_loc_id = _entry_primary_loc_id(entry)
            scope = "external" if entry_loc_id != "local" else "local"
            need_confirm = entry["fromName"] != entry["toName"] and entry.get("execState") not in ("skipped", "stopped")
            root = _entry_root(entry)
            if not _entry_root_online(root):
                if need_confirm:
                    _append_left_on_temp(
                        left_on_temp,
                        _make_left_on_temp_record(entry, scope=scope, location_id=entry_loc_id, temp_name=entry["tempName"]),
                    )
                    saw_offline = True
                continue
            assert root is not None
            dir_abs = _safe_under_root(root, entry["dirRel"])
            if dir_abs is None or not dir_abs.is_dir():
                if need_confirm:
                    _append_left_on_temp(
                        left_on_temp,
                        _make_left_on_temp_record(entry, scope=scope, location_id=entry_loc_id, temp_name=entry["tempName"]),
                    )
                    saw_offline = True
                continue
            tmp_abs = dir_abs / entry["tempName"]
            if not os.path.lexists(tmp_abs):
                if entry.get("execState") not in ("skipped", "stopped"):
                    _remove_left_on_temp(
                        left_on_temp,
                        scope=scope,
                        location_id=entry_loc_id,
                        from_rel=entry["fromRel"],
                        temp_name=entry["tempName"],
                    )
                continue
            if not (tmp_abs.is_file() and not tmp_abs.is_symlink()):
                _append_left_on_temp(
                    left_on_temp,
                    _make_left_on_temp_record(entry, scope=scope, location_id=entry_loc_id, temp_name=tmp_abs.name),
                )
                continue
            to_abs = dir_abs / entry["toName"]
            from_abs = dir_abs / entry["fromName"]
            cleaned = False
            try:
                tmp_st = tmp_abs.lstat()
                if (
                    to_abs.is_file()
                    and not to_abs.is_symlink()
                    and os.path.samestat(tmp_st, to_abs.lstat())
                    and _are_distinct_entries(tmp_abs, to_abs)
                ):
                    os.unlink(tmp_abs)
                    _invalidate_dir_cache(dir_abs, dir_cache)
                    cleaned = True
                elif (
                    from_abs.is_file()
                    and not from_abs.is_symlink()
                    and os.path.samestat(tmp_st, from_abs.lstat())
                    and _are_distinct_entries(tmp_abs, from_abs)
                ):
                    os.unlink(tmp_abs)
                    _invalidate_dir_cache(dir_abs, dir_cache)
                    cleaned = True
            except OSError as exc:
                _LOGGER.warning("清理临时文件失败：%s", type(exc).__name__)
            if cleaned:
                _remove_left_on_temp(
                    left_on_temp,
                    scope=scope,
                    location_id=entry_loc_id,
                    from_rel=entry["fromRel"],
                    temp_name=tmp_abs.name,
                )
            elif need_confirm:
                _append_left_on_temp(
                    left_on_temp,
                    _make_left_on_temp_record(entry, scope=scope, location_id=entry_loc_id, temp_name=tmp_abs.name),
                )
        return saw_offline

    # Phase: planned -> temp
    if journal.get("phase") == "planned":
        report(0, "正在准备改名")
        staged_this_run: set[str] = set()
        saw_waiting = False
        has_online_group = False
        for _gkey, g_entries in groups:
            if all(e.get("execState") in ("skipped", "stopped", "staged") for e in g_entries):
                if any(e.get("execState") == "staged" for e in g_entries):
                    has_online_group = True
                continue
            if all(e.get("execState") == "waiting" for e in g_entries):
                saw_waiting = True
                continue
            if not stopped and _should_stop is not None and _should_stop():
                stopped = True
            if stopped:
                _skip_group(g_entries, "stopped", "已按要求停下，这一组没动。", exec_state="stopped")
                continue

            g_error: tuple[str, str] | None = None
            g_offline = False
            for entry in g_entries:
                root = _entry_root(entry)
                if not _entry_root_online(root):
                    g_offline = True
                    break
                assert root is not None
                from_abs = _safe_under_root(root, entry["fromRel"])
                to_abs = _safe_under_root(root, entry["toRel"])
                if from_abs is None or to_abs is None:
                    g_error = ("ambiguous_source", "素材路径读不到，这一组先不改。")
                    break
                if entry["fromName"] == entry["toName"]:
                    continue
                tmp_abs = from_abs.with_name(entry["tempName"])
                try:
                    tmp_exists = tmp_abs.is_file() and not tmp_abs.is_symlink()
                    from_exists = from_abs.is_file() and not from_abs.is_symlink()
                    to_exists = to_abs.is_file() and not to_abs.is_symlink()
                    if tmp_exists and from_exists:
                        if os.path.samestat(from_abs.lstat(), tmp_abs.lstat()) and _are_distinct_entries(from_abs, tmp_abs):
                            os.unlink(from_abs)
                            _invalidate_dir_cache(from_abs.parent, dir_cache)
                            staged_this_run.add(entry["assetId"])
                        else:
                            raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(tmp_abs))
                    elif tmp_exists:
                        staged_this_run.add(entry["assetId"])
                        continue
                    elif from_exists:
                        _rename_no_overwrite(from_abs, tmp_abs, cache=dir_cache)
                        staged_this_run.add(entry["assetId"])
                    elif mode == "found" and direction == "apply" and to_exists:
                        continue
                    elif to_exists:
                        continue
                    else:
                        if not _entry_root_online(root):
                            g_offline = True
                            break
                        raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), str(from_abs))
                except FileExistsError:
                    g_error = ("target_exists", f"「{entry['toName']}」这个名字已经有了，这一组先不改。")
                    break
                except ArchiveRenameError as exc:
                    g_error = (exc.code, exc.message)
                    break
                except OSError as exc:
                    if not _entry_root_online(root):
                        g_offline = True
                        break
                    _LOGGER.warning("暂存改名失败：%s", type(exc).__name__)
                    g_error = ("ambiguous_source", "原来的文件读不到，这一组先不改。")
                    break

            if g_offline:
                left_items = _rollback_group_local(
                    g_entries, local_root, dir_cache, set(), _entry_root, touched_ids=staged_this_run,
                )
                for rec in left_items:
                    _append_left_on_temp(left_on_temp, rec)
                for e in g_entries:
                    e["execState"] = "waiting"
                saw_waiting = True
                continue
            if g_error is not None:
                left_items = _rollback_group_local(
                    g_entries, local_root, dir_cache, set(), _entry_root, touched_ids=staged_this_run,
                )
                _skip_group(g_entries, g_error[0], g_error[1], exec_state="skipped", left_items=left_items)
                consecutive_failures += 1
                if consecutive_failures >= 3:
                    stopped = True
            else:
                consecutive_failures = 0
                has_online_group = True
                for e in g_entries:
                    e["execState"] = "staged"

        journal["skipped"] = skipped
        journal["leftOnTemp"] = left_on_temp
        journal["stopped"] = stopped
        journal["consecutiveFailures"] = consecutive_failures
        journal["updatedAt"] = _now_iso()
        if saw_waiting and not has_online_group:
            for e in entries:
                if e.get("execState") == "waiting":
                    e.pop("execState", None)
            journal["diskOffline"] = True
            journal["waitingFiles"] = sum(1 for e in entries if e.get("execState") not in ("skipped", "stopped"))
            journal["waitingDisk"] = 0
            _write_json_file(jpath, journal)
            return _journal_output(journal, direction)
        journal["diskOffline"] = False
        journal["phase"] = "temp"
        journal["state"] = "temp"
        _write_json_file(jpath, journal)
        if _after_phase is not None:
            _after_phase("temp")

    # Phase: temp -> final
    if journal.get("phase") == "temp":
        report(total // 2 if total else 0, "正在改名")
        moved_this_run: set[str] = set()
        saw_waiting = False
        has_online_done = False
        done_count = 0
        # Do NOT reuse `stopped` from planned->temp here: groups already staged in temp must finish.
        halt_final = False
        for _gkey, g_entries in groups:
            if all(e.get("execState") in ("skipped", "stopped", "done", "waiting") for e in g_entries):
                if any(e.get("execState") == "done" for e in g_entries):
                    has_online_done = True
                if any(e.get("execState") == "waiting" for e in g_entries):
                    saw_waiting = True
                done_count += len(g_entries)
                continue
            if not stopped and not halt_final and _should_stop is not None and _should_stop():
                halt_final = True
                stopped = True
            if halt_final:
                left_items = _rollback_group_local(g_entries, local_root, dir_cache, set(), _entry_root)
                _skip_group(g_entries, "stopped", "已按要求停下，这一组没动。", exec_state="stopped", left_items=left_items)
                done_count += len(g_entries)
                continue

            # Pre-check destinations across the whole group so a foreign file stops the whole pair.
            g_error: tuple[str, str] | None = None
            g_offline = False
            for entry in g_entries:
                root = _entry_root(entry)
                if not _entry_root_online(root):
                    g_offline = True
                    break
                assert root is not None
                from_abs = _safe_under_root(root, entry["fromRel"])
                to_abs = _safe_under_root(root, entry["toRel"])
                if from_abs is None or to_abs is None:
                    g_error = ("ambiguous_source", "素材路径读不到，这一组先不改。")
                    break
                if entry["fromName"] == entry["toName"]:
                    continue
                tmp_abs = from_abs.with_name(entry["tempName"])
                try:
                    tmp_exists = tmp_abs.is_file() and not tmp_abs.is_symlink()
                    to_exists = to_abs.is_file() and not to_abs.is_symlink()
                    if tmp_exists and to_exists:
                        if os.path.samestat(tmp_abs.lstat(), to_abs.lstat()):
                            continue
                        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(to_abs))
                    if to_abs.is_symlink():
                        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(to_abs))
                    if tmp_exists and entry["fromName"].casefold() != entry["toName"].casefold():
                        if _exists_case_insensitive(to_abs, dir_cache):
                            same = False
                            try:
                                same = os.path.samestat(tmp_abs.lstat(), to_abs.lstat())
                            except OSError:
                                same = False
                            if not same:
                                raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(to_abs))
                except FileExistsError:
                    g_error = ("target_exists", f"「{entry['toName']}」这个名字已经有了，这一组先不改。")
                    break
                except OSError as exc:
                    if not _entry_root_online(root):
                        g_offline = True
                        break
                    _LOGGER.warning("目标位置检查失败：%s", type(exc).__name__)
                    g_error = ("ambiguous_source", "目标位置读不到，这一组先不改。")
                    break

            if g_error is None and not g_offline:
                for entry in g_entries:
                    root = _entry_root(entry)
                    if not _entry_root_online(root):
                        g_offline = True
                        break
                    assert root is not None
                    from_abs = _safe_under_root(root, entry["fromRel"])
                    to_abs = _safe_under_root(root, entry["toRel"])
                    if from_abs is None or to_abs is None:
                        g_error = ("ambiguous_source", "素材路径读不到，这一组先不改。")
                        break
                    if entry["fromName"] == entry["toName"]:
                        continue
                    tmp_abs = from_abs.with_name(entry["tempName"])
                    try:
                        tmp_exists = tmp_abs.is_file() and not tmp_abs.is_symlink()
                        to_exists = to_abs.is_file() and not to_abs.is_symlink()
                        from_exists = from_abs.is_file() and not from_abs.is_symlink()
                        if tmp_exists and to_exists:
                            if os.path.samestat(tmp_abs.lstat(), to_abs.lstat()) and _are_distinct_entries(tmp_abs, to_abs):
                                os.unlink(tmp_abs)
                                _invalidate_dir_cache(tmp_abs.parent, dir_cache)
                            else:
                                raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(to_abs))
                        elif tmp_exists:
                            _rename_no_overwrite(tmp_abs, to_abs, cache=dir_cache)
                            moved_this_run.add(entry["assetId"])
                        elif not to_exists and from_exists:
                            _rename_no_overwrite(from_abs, tmp_abs, cache=dir_cache)
                            _rename_no_overwrite(tmp_abs, to_abs, cache=dir_cache)
                            moved_this_run.add(entry["assetId"])
                        elif to_exists:
                            continue
                        elif mode == "found" and direction == "apply":
                            continue
                        else:
                            if not _entry_root_online(root):
                                g_offline = True
                                break
                            raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), str(tmp_abs))
                    except FileExistsError:
                        g_error = ("target_exists", f"「{entry['toName']}」这个名字已经有了，这一组先不改。")
                        break
                    except ArchiveRenameError as exc:
                        g_error = (exc.code, exc.message)
                        break
                    except OSError as exc:
                        if not _entry_root_online(root):
                            g_offline = True
                            break
                        _LOGGER.warning("改到新名失败：%s", type(exc).__name__)
                        g_error = ("ambiguous_source", "目标位置写入失败，这一组先不改。")
                        break

            if g_offline:
                left_items = _rollback_group_local(g_entries, local_root, dir_cache, moved_this_run, _entry_root)
                for rec in left_items:
                    _append_left_on_temp(left_on_temp, rec)
                for e in g_entries:
                    e["execState"] = "waiting"
                saw_waiting = True
                done_count += len(g_entries)
                continue
            if g_error is not None:
                left_items = _rollback_group_local(g_entries, local_root, dir_cache, moved_this_run, _entry_root)
                _skip_group(g_entries, g_error[0], g_error[1], exec_state="skipped", left_items=left_items)
                consecutive_failures += 1
                if consecutive_failures >= 3:
                    halt_final = True
                    stopped = True
            else:
                consecutive_failures = 0
                has_online_done = True
                for e in g_entries:
                    e["execState"] = "done"

            done_count += len(g_entries)
            if done_count % 25 == 0 or done_count == total:
                report(done_count, "正在改名")

        if saw_waiting and not has_online_done:
            for e in entries:
                if e.get("execState") == "waiting":
                    e["execState"] = "staged"
            journal["skipped"] = skipped
            journal["leftOnTemp"] = left_on_temp
            journal["stopped"] = stopped
            journal["consecutiveFailures"] = consecutive_failures
            journal["diskOffline"] = True
            journal["waitingFiles"] = sum(1 for e in entries if e.get("execState") not in ("skipped", "stopped"))
            journal["waitingDisk"] = 0
            journal["updatedAt"] = _now_iso()
            _write_json_file(jpath, journal)
            return _journal_output(journal, direction)

        _cleanup_residual_temps([e for e in entries if e.get("execState") != "waiting"])
        journal["skipped"] = skipped
        journal["leftOnTemp"] = left_on_temp
        journal["stopped"] = stopped
        journal["consecutiveFailures"] = consecutive_failures
        journal["diskOffline"] = False
        journal["phase"] = "final"
        journal["state"] = "final"
        journal["updatedAt"] = _now_iso()
        _write_json_file(jpath, journal)
        if _after_phase is not None:
            _after_phase("final")

    # Phase: final -> indexed (manifests + external disks + index)
    if journal.get("phase") == "final":
        undone_ids = _collect_undone_ids(app, journal) if direction == "apply" else set()
        waiting_entries = [e for e in entries if e.get("execState") == "waiting" and e.get("assetId") not in undone_ids]
        succeeded_entries = [
            e for e in entries
            if e.get("execState") not in ("skipped", "stopped", "waiting") and e.get("assetId") not in undone_ids
        ]
        # 1. Update primary archive_manifest.json per (location, directory).
        offline_manifest_keys: set[tuple[str, str]] = set()
        online_manifest_bad = False
        if pending_manifests:
            pending_manifests, p_bad, _p_offline = _flush_pending_manifests(app, pending_manifests, local_root, ext_status_cache)
            if p_bad:
                for pm in pending_manifests:
                    if isinstance(pm, Mapping):
                        mloc_id = str(pm.get("locationId") or "local")
                        dir_rel = str(pm.get("dirRel") or "")
                        mroot = local_root if mloc_id == "local" else ext_status_cache.get(mloc_id, _external_root_status(app, mloc_id))[0]
                        dir_abs = _safe_under_root(mroot, dir_rel) if _entry_root_online(mroot) else None
                        if dir_abs is None or not dir_abs.is_dir():
                            offline_manifest_keys.add((mloc_id, dir_rel))
                        else:
                            online_manifest_bad = True
        manifest_by_dir: dict[tuple[str, str], list[tuple[str, str, str]]] = defaultdict(list)
        for entry in succeeded_entries:
            manifest_by_dir[(_entry_primary_loc_id(entry), entry["dirRel"])].append((entry["assetId"], entry["fromName"], entry["toName"]))
        for (mloc_id, dir_rel), reps in manifest_by_dir.items():
            mroot = local_root if mloc_id == "local" else ext_status_cache.get(mloc_id, _external_root_status(app, mloc_id))[0]
            if not _entry_root_online(mroot):
                offline_manifest_keys.add((mloc_id, dir_rel))
                _append_pending_manifest(pending_manifests, mloc_id, dir_rel, reps)
                continue
            assert mroot is not None
            dir_abs = _safe_under_root(mroot, dir_rel)
            if dir_abs is None or not dir_abs.is_dir():
                offline_manifest_keys.add((mloc_id, dir_rel))
                _append_pending_manifest(pending_manifests, mloc_id, dir_rel, reps)
                continue
            if not _update_manifest_file(dir_abs, reps):
                online_manifest_bad = True
                _append_pending_manifest(pending_manifests, mloc_id, dir_rel, reps)

        if offline_manifest_keys:
            newly_waiting = [
                e for e in succeeded_entries
                if (_entry_primary_loc_id(e), e["dirRel"]) in offline_manifest_keys
            ]
            if newly_waiting:
                online_succeeded = [
                    e for e in succeeded_entries
                    if (_entry_primary_loc_id(e), e["dirRel"]) not in offline_manifest_keys
                ]
                if not online_succeeded and not waiting_entries:
                    journal["pendingManifests"] = pending_manifests
                    journal["manifestUnreadable"] = True
                    journal["diskOffline"] = True
                    journal["waitingFiles"] = len(newly_waiting)
                    journal["waitingDisk"] = 0
                    journal["leftOnTemp"] = left_on_temp
                    journal["updatedAt"] = _now_iso()
                    _write_json_file(jpath, journal)
                    return _journal_output(journal, direction)
                for e in newly_waiting:
                    e["execState"] = "waiting"
                waiting_entries.extend(newly_waiting)
                succeeded_entries = online_succeeded

        manifest_unreadable = online_manifest_bad

        # 2. Handle external disks (inline if online, pendingPath if offline, flag if unreadable).
        disk_results: dict[str, dict[str, str]] = defaultdict(dict)
        waiting_disk = 0
        ext_entries_by_loc: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for entry in succeeded_entries:
            entry_primary = _entry_primary_loc_id(entry)
            if entry_primary != "local":
                disk_results[entry["assetId"]][entry_primary] = "done"
            for dact in entry.get("diskActions") or ():
                loc_id = str(dact.get("locationId") or "")
                if not loc_id or loc_id == "local" or loc_id == entry_primary:
                    continue
                if dact.get("state") == "cleared":
                    disk_results[entry["assetId"]][loc_id] = "cleared"
                    continue
                if dact.get("state") == "done":
                    disk_results[entry["assetId"]][loc_id] = "done"
                    continue
                if dact.get("state") == "unreadable":
                    disk_results[entry["assetId"]][loc_id] = "unreadable"
                    disk_unreadable = True
                    continue
                ext_entries_by_loc[loc_id].append(entry)

        for loc_id, loc_entries in ext_entries_by_loc.items():
            ext_root, ext_status = _external_root_status(app, loc_id)
            if ext_status == "unreadable":
                disk_unreadable = True
                for entry in loc_entries:
                    disk_results[entry["assetId"]][loc_id] = "unreadable"
            elif ext_root is None:
                for entry in loc_entries:
                    disk_results[entry["assetId"]][loc_id] = "pending"
                    waiting_disk += 1
            else:
                outcomes, ext_manifest_bad, ext_left = _rename_external_two_phase(
                    app, loc_entries, rename_id, loc_id, ext_root, dir_cache,
                )
                if ext_manifest_bad:
                    manifest_unreadable = True
                for rec in ext_left:
                    _append_left_on_temp(left_on_temp, rec)
                    msg = _left_on_temp_message(rec["fromName"], rec["tempName"])
                    entry_skip = {"assetId": rec["assetId"], "fileName": rec["fromName"], "code": "left_on_temp", "message": msg}
                    if entry_skip not in skipped:
                        skipped.append(entry_skip)
                for aid, state in outcomes.items():
                    disk_results[aid][loc_id] = state
                    if state == "pending":
                        waiting_disk += 1

        # Save resolved diskActions onto journal before writing index.
        for entry in succeeded_entries:
            for dact in entry.get("diskActions") or ():
                loc_id = str(dact.get("locationId") or "")
                if loc_id in disk_results.get(entry["assetId"], {}):
                    dact["state"] = disk_results[entry["assetId"]][loc_id]

        # 3. Update index atomically (only succeeded, non-undone entries).
        if succeeded_entries:
            _apply_index_updates(app, succeeded_entries, disk_results=disk_results, direction=direction)

        # 4. Move waiting entries to an idempotent continuation journal BEFORE marking parent indexed.
        waiting_files = len(waiting_entries)
        if waiting_entries:
            _split_waiting_continuation(app, journal, waiting_entries, left_on_temp, pending_manifests)

        journal["waitingFiles"] = waiting_files
        journal["waitingDisk"] = waiting_disk
        journal["renamed"] = len(succeeded_entries)
        journal["pendingManifests"] = pending_manifests
        journal["manifestUnreadable"] = manifest_unreadable
        journal["diskUnreadable"] = disk_unreadable
        journal["diskOffline"] = False
        journal["skipped"] = skipped
        journal["leftOnTemp"] = left_on_temp
        journal["stopped"] = stopped
        journal["phase"] = "indexed"
        journal["state"] = "indexed"
        journal["updatedAt"] = _now_iso()
        _write_json_file(jpath, journal)
        if _after_phase is not None:
            _after_phase("indexed")

    # Phase: indexed -> done/undone (cleanup any residual temp files + record undo back onto original)
    if journal.get("phase") == "indexed":
        if pending_manifests:
            pending_manifests, p_bad, p_offline = _flush_pending_manifests(app, pending_manifests, local_root, ext_status_cache)
            journal["pendingManifests"] = pending_manifests
            journal["manifestUnreadable"] = bool(p_bad or pending_manifests)
            if p_offline:
                journal["diskOffline"] = True
                journal["leftOnTemp"] = left_on_temp
                journal["updatedAt"] = _now_iso()
                _write_json_file(jpath, journal)
                return _journal_output(journal, direction)
        saw_offline = _cleanup_residual_temps([e for e in entries if e.get("execState") != "waiting"])
        journal["leftOnTemp"] = left_on_temp
        if saw_offline:
            journal["diskOffline"] = True
            journal["updatedAt"] = _now_iso()
            _write_json_file(jpath, journal)
            return _journal_output(journal, direction)
        journal["diskOffline"] = False
        final_state = "undone" if direction == "undo" else "done"
        journal["phase"] = final_state
        journal["state"] = final_state
        if direction == "undo" and journal.get("revertsRenameId"):
            journal["originalRecorded"] = False
        journal["updatedAt"] = _now_iso()
        _write_json_file(jpath, journal)
        if direction == "undo" and journal.get("revertsRenameId"):
            if _after_phase is not None:
                _after_phase("undone")
            _record_undo_on_original(app, journal)
            journal["originalRecorded"] = True
            journal["updatedAt"] = _now_iso()
            _write_json_file(jpath, journal)
        w_count = _waiting_files_count(journal)
        report(total, f"外接盘拔掉了，还有 {w_count} 个没改完" if w_count > 0 else "已完成")
    elif direction == "undo" and journal.get("phase") == "undone" and journal.get("revertsRenameId") and not journal.get("originalRecorded"):
        _record_undo_on_original(app, journal)
        journal["originalRecorded"] = True
        journal["updatedAt"] = _now_iso()
        _write_json_file(jpath, journal)

    return _journal_output(journal, direction)


def _recover_left_on_temp(app: StudioApplication, journal: JsonRecord) -> None:
    """Retry restoring files left on .rns- temp names once their original names are free."""
    pending = journal.get("leftOnTemp")
    if not isinstance(pending, list) or not pending:
        return
    local_root = _local_root(app)
    dir_cache: dict[Path, dict[str, list[str]]] = {}
    remaining: list[dict[str, str]] = []
    for raw_rec in pending:
        if not isinstance(raw_rec, Mapping):
            continue
        rec = dict(raw_rec)
        temp_name = rec.get("tempName")
        from_rel = rec.get("fromRel")
        scope = str(rec.get("scope") or "local")
        loc_id = str(rec.get("locationId") or "local")
        if not _is_safe_temp_name(temp_name) or not isinstance(from_rel, str) or not from_rel:
            remaining.append(rec)
            continue
        if scope == "external" and loc_id != "local":
            root, _status = _external_root_status(app, loc_id)
            if not _entry_root_online(root):
                remaining.append(rec)
                continue
        else:
            root = local_root
        assert root is not None
        if not _entry_root_online(root):
            remaining.append(rec)
            continue
        from_abs = _safe_under_root(root, from_rel)
        if from_abs is None:
            remaining.append(rec)
            continue
        tmp_abs = from_abs.with_name(temp_name)
        try:
            if not os.path.lexists(tmp_abs):
                continue
            if tmp_abs.is_symlink() or not tmp_abs.is_file():
                remaining.append(rec)
                continue
            if (
                from_abs.is_file()
                and not from_abs.is_symlink()
                and os.path.samestat(tmp_abs.lstat(), from_abs.lstat())
                and _are_distinct_entries(tmp_abs, from_abs)
            ):
                os.unlink(tmp_abs)
                _invalidate_dir_cache(tmp_abs.parent, dir_cache)
                continue
            if not os.path.lexists(from_abs):
                _rename_no_overwrite(tmp_abs, from_abs, cache=dir_cache)
                continue
            remaining.append(rec)
        except (OSError, ArchiveRenameError):
            remaining.append(rec)
    if remaining != pending:
        journal["leftOnTemp"] = remaining
        journal["updatedAt"] = _now_iso()
        _write_json_file(_journal_path(app, journal["renameId"]), journal)


def _resume_journal(app: StudioApplication, rename_id: str) -> JsonRecord:
    jpath = _journal_path(app, rename_id)
    journal = _read_json_file(jpath)
    needs_orig_record = (
        journal.get("direction") == "undo"
        and journal.get("phase") == "undone"
        and bool(journal.get("revertsRenameId"))
        and not journal.get("originalRecorded")
    )
    if journal.get("phase") in _ACTIVE_STATES or needs_orig_record:
        return _execute_journal(app, journal)
    if journal.get("pendingManifests"):
        local_root = _local_root(app)
        ext_status_cache: dict[str, tuple[Path | None, str]] = {}
        remaining_m, has_bad, _any_offline = _flush_pending_manifests(
            app, list(journal.get("pendingManifests") or []), local_root, ext_status_cache,
        )
        if remaining_m != list(journal.get("pendingManifests") or []) or bool(journal.get("manifestUnreadable")) != bool(has_bad or remaining_m):
            journal["pendingManifests"] = remaining_m
            journal["manifestUnreadable"] = bool(has_bad or remaining_m)
            journal["updatedAt"] = _now_iso()
            _write_json_file(jpath, journal)
    if journal.get("leftOnTemp"):
        _recover_left_on_temp(app, journal)
    return _journal_output(journal, str(journal.get("direction") or "apply"))


def _prepare_disk_actions(index_assets: JsonRecord, entries: list[JsonRecord], *, direction: str) -> None:
    for entry in entries:
        asset = index_assets.get(entry["assetId"])
        if asset is None:
            entry["diskActions"] = []
            continue
        latest = _latest_version(asset)
        actions: list[dict[str, Any]] = []
        for loc in latest.get("locations") or ():
            if not isinstance(loc, Mapping):
                continue
            loc_id = str(loc.get("locationId") or "")
            if not loc_id or loc_id == "local" or loc_id == _entry_primary_loc_id(entry):
                continue
            if direction == "undo":
                pending = loc.get("pendingPath")
                if isinstance(pending, str) and pending == entry["fromRel"] and loc.get("path") == entry["toRel"]:
                    # Disk was never renamed yet; just clear pendingPath.
                    actions.append({"locationId": loc_id, "state": "cleared"})
                    continue
            actions.append({"locationId": loc_id, "state": "pending"})
        entry["diskActions"] = actions


def apply_names(
    app: StudioApplication,
    plan_id: str,
    *,
    key: str,
    _after_phase: Callable[[str], None] | None = None,
    _report_progress: Callable[..., None] | None = None,
    _should_stop: Callable[[], bool] | None = None,
) -> JsonRecord:
    """Execute a previously planned rename with 2-phase crash safety and idempotency."""
    if not isinstance(key, str) or not key.strip():
        raise ArchiveRenameError(422, "invalid_name", "缺少操作编号。")
    raw_key = key.strip()

    with _op_lock(app):
        # Idempotency check.
        kpath = _key_map_path(app, raw_key)
        if kpath.is_file():
            try:
                mapped = _read_json_file(kpath)
                existing_id = mapped.get("renameId")
                if isinstance(existing_id, str) and _journal_path(app, existing_id).is_file():
                    return _resume_journal(app, existing_id)
            except ArchiveRenameError:
                pass

        # Resume any unfinished journal with same planId.
        ppath = _plan_path(app, plan_id)
        if not ppath.is_file():
            raise ArchiveRenameError(409, "stale_plan", "没找到这份改名方案，请重新生成。")
        plan = _read_json_file(ppath, error_code="stale_plan", message="这份改名方案读不到，请重新生成。")

        index = _load_index(app, missing_error=(404, "asset_not_found", "素材库里还没有入库的素材"))
        assets_by_id = {_asset_id(a): a for a in index.get("assets") or () if isinstance(a, dict)}
        local_root = _local_root(app)
        mode = str(plan.get("mode") or "names")
        plan_entries = list(plan.get("entries") or [])
        if not plan_entries:
            rename_id = f"rn-{uuid.uuid4().hex[:16]}"
            return {"renameId": rename_id, "renamed": 0, "waitingFiles": 0, "waitingDisk": 0, "skipped": []}

        # Re-check per-group against current index (only this batch's files, not whole-index revision)
        # and current disk. Any single failure skips the entire group; vacated counts only surviving groups.
        dir_cache: dict[Path, dict[str, list[str]]] = {}
        groups = _group_entries(plan_entries)
        group_skip_reason: dict[str, tuple[str, str]] = {}

        # First validate per-group index identity (path, sha256, size).
        for gkey, g_entries in groups:
            for e in g_entries:
                asset = assets_by_id.get(e["assetId"])
                if asset is None:
                    group_skip_reason[gkey] = ("stale_plan", "这一组在方案做好后不在素材库里了，请重新看一眼再改。")
                    break
                cur_rel = _local_rel_path(asset)
                latest = _latest_version(asset)
                cur_sha = str(latest.get("sha256") or asset.get("sha256") or "")
                cur_size = int(latest.get("size") or asset.get("source_size") or 0)
                exp_sha = str(e.get("sha256") or "")
                exp_size = int(e.get("size") or 0)
                if cur_rel != e["fromRel"] or (exp_sha and cur_sha != exp_sha) or (exp_size > 0 and cur_size != exp_size):
                    group_skip_reason[gkey] = ("stale_plan", "这一组在方案做好后变过，请重新看一眼再改。")
                    break

        # Iteratively settle vacated names and disk checks so a skipped group never frees its old name.
        changed = True
        ext_status_cache: dict[str, tuple[Path | None, str]] = {}
        while changed:
            changed = False
            vacated: dict[tuple[str, str], set[str]] = defaultdict(set)
            for gkey, g_entries in groups:
                if gkey in group_skip_reason:
                    continue
                for e in g_entries:
                    if e["fromName"].casefold() != e["toName"].casefold():
                        vacated[(_entry_primary_loc_id(e), e["dirRel"])].add(e["fromName"].casefold())

            for gkey, g_entries in groups:
                if gkey in group_skip_reason:
                    continue
                for e in g_entries:
                    entry_root, entry_status = _resolve_entry_root(app, e, local_root, ext_status_cache)
                    if entry_status == "unreadable":
                        group_skip_reason[gkey] = ("disk_unreadable", "外接盘登记读坏了，没法确认盘插没插，这一组先不改。")
                        changed = True
                        break
                    if entry_root is None:
                        group_skip_reason[gkey] = ("ambiguous_source", "外接盘没插上，这一组先不改。")
                        changed = True
                        break
                    dir_abs = _safe_under_root(entry_root, e["dirRel"])
                    if dir_abs is None:
                        group_skip_reason[gkey] = ("ambiguous_source", "素材目录读不到，这一组先不改。")
                        changed = True
                        break
                    from_abs = dir_abs / e["fromName"]
                    to_abs = dir_abs / e["toName"]
                    from_cf = e["fromName"].casefold()
                    to_cf = e["toName"].casefold()
                    if mode == "found" and not from_abs.exists():
                        if not to_abs.is_file() or to_abs.is_symlink():
                            group_skip_reason[gkey] = ("ambiguous_source", "磁盘上没找到要认回来的文件，这一组先不改。")
                            changed = True
                            break
                    else:
                        if not from_abs.is_file() or from_abs.is_symlink():
                            group_skip_reason[gkey] = ("ambiguous_source", "原来的文件不见了，这一组先不改。")
                            changed = True
                            break
                        if from_cf != to_cf:
                            disk_entries = _dir_casefold_map(dir_abs, dir_cache)
                            if to_cf in disk_entries and to_cf not in vacated.get((_entry_primary_loc_id(e), e["dirRel"]), ()):
                                group_skip_reason[gkey] = ("target_exists", f"「{e['toName']}」这个名字已经有了，这一组先不改。")
                                changed = True
                                break

        skipped: list[dict[str, str]] = []
        valid_entries: list[dict[str, Any]] = []
        for gkey, g_entries in groups:
            if gkey in group_skip_reason:
                code, msg = group_skip_reason[gkey]
                for e in g_entries:
                    skipped.append({"assetId": e["assetId"], "code": code, "message": msg})
            else:
                for e in g_entries:
                    valid_entries.append(deepcopy(e))

        if not valid_entries:
            rename_id = f"rn-{uuid.uuid4().hex[:16]}"
            return {"renameId": rename_id, "renamed": 0, "waitingFiles": 0, "waitingDisk": 0, "skipped": skipped}

        rename_id = f"rn-{uuid.uuid4().hex[:16]}"
        for idx, e in enumerate(valid_entries):
            e["tempName"] = _temp_name_for(rename_id, idx, Path(e["fromName"]).suffix)
        _prepare_disk_actions(assets_by_id, valid_entries, direction="apply")

        journal = {
            "schema": JOURNAL_SCHEMA_VERSION,
            "renameId": rename_id,
            "planId": plan_id,
            "key": raw_key,
            "mode": mode,
            "direction": "apply",
            "state": "planned",
            "phase": "planned",
            "createdAt": _now_iso(),
            "updatedAt": _now_iso(),
            "entries": valid_entries,
            "renamed": 0,
            "waitingFiles": 0,
            "waitingDisk": 0,
            "skipped": skipped,
        }
        _write_json_file(_journal_path(app, rename_id), journal)
        _write_json_file(kpath, {"renameId": rename_id, "key": raw_key})
        return _execute_journal(
            app,
            journal,
            _after_phase=_after_phase,
            _report_progress=_report_progress,
            _should_stop=_should_stop,
        )


def undo_names(
    app: StudioApplication,
    rename_id: str,
    *,
    asset_ids: Sequence[str] | None = None,
    _after_phase: Callable[[str], None] | None = None,
    _report_progress: Callable[..., None] | None = None,
    _should_stop: Callable[[], bool] | None = None,
) -> JsonRecord:
    """Undo an entire rename batch or a subset of assets (expanding to full groups)."""
    with _op_lock(app):
        jpath = _journal_path(app, rename_id)
        if not jpath.is_file():
            raise ArchiveRenameError(404, "asset_not_found", "没找到这条改名记录。")

        # Finish recording or try resuming any pending undo journals targeting this renameId.
        undo_waiting_ids: set[str] = set()
        rdir = _state_dir(app)
        if rdir.is_dir():
            for path in sorted(rdir.glob("ru-*.json")):
                if path.is_symlink():
                    continue
                try:
                    udata = _read_json_file(path)
                except ArchiveRenameError:
                    continue
                if udata.get("revertsRenameId") == rename_id and udata.get("direction") == "undo":
                    if _journal_needs_recovery(udata):
                        _execute_journal(app, udata)
            for path in sorted(rdir.glob("ru-*.json")):
                if path.is_symlink():
                    continue
                try:
                    udata = _read_json_file(path)
                except ArchiveRenameError:
                    continue
                if udata.get("revertsRenameId") != rename_id or udata.get("direction") != "undo":
                    continue
                if udata.get("phase") == "undone" and not udata.get("originalRecorded"):
                    _record_undo_on_original(app, udata)
                    udata["originalRecorded"] = True
                    udata["updatedAt"] = _now_iso()
                    _write_json_file(path, udata)
                elif udata.get("phase") in _ACTIVE_STATES:
                    for e in (udata.get("entries") or ()):
                        if isinstance(e, Mapping) and e.get("execState") not in ("skipped", "stopped") and e.get("assetId"):
                            undo_waiting_ids.add(str(e["assetId"]))

        orig = _read_json_file(jpath)

        # Finish any interrupted forward rename first so disk/index agree.
        if _journal_needs_recovery(orig):
            _execute_journal(app, orig)
            orig = _read_json_file(jpath)

        if orig.get("state") == "undone":
            return {"undone": 0, "skipped": []}

        already_undone = set(orig.get("undoneAssetIds") or [])
        finished_entries: list[dict[str, Any]] = []
        waiting_entries: list[dict[str, Any]] = []

        if orig.get("phase") in _ACTIVE_STATES:
            for e in (orig.get("entries") or []):
                if e.get("execState") not in ("skipped", "stopped"):
                    waiting_entries.append(e)
        else:
            for e in (orig.get("entries") or []):
                if e.get("execState") in ("skipped", "stopped"):
                    continue
                if e.get("execState") == "waiting":
                    waiting_entries.append(e)
                else:
                    finished_entries.append(e)

        # Follow continuation chain (including multi-sequence continuations): try resuming each,
        # include finished ones, mark still-waiting ones.
        seen_chain: set[str] = {rename_id}
        cont_queue: list[str] = []

        def _enqueue_continuations(parent_id: str, doc: Mapping[str, JsonValue]) -> None:
            for raw_cid in (doc.get("continuationRenameId"), *(doc.get("continuationRenameIds") or ())):
                if isinstance(raw_cid, str) and raw_cid and raw_cid not in seen_chain and raw_cid not in cont_queue:
                    cont_queue.append(raw_cid)
            seq = 0
            while True:
                cand = _continuation_rename_id(parent_id, seq)
                if not _journal_path(app, cand).is_file():
                    break
                if cand not in seen_chain and cand not in cont_queue:
                    cont_queue.append(cand)
                seq += 1

        _enqueue_continuations(rename_id, orig)
        waiting_from_cont: set[str] = set()
        finished_from_cont: list[dict[str, Any]] = []
        while cont_queue:
            cont_id = cont_queue.pop(0)
            if cont_id in seen_chain:
                continue
            seen_chain.add(cont_id)
            try:
                cpath = _journal_path(app, cont_id)
                if not cpath.is_file():
                    continue
                cont = _read_json_file(cpath)
            except ArchiveRenameError:
                continue
            if _journal_needs_recovery(cont):
                _execute_journal(app, cont)
                cont = _read_json_file(cpath)
            if cont.get("phase") in _ACTIVE_STATES:
                for e in (cont.get("entries") or []):
                    if e.get("execState") not in ("skipped", "stopped"):
                        waiting_from_cont.add(str(e["assetId"]))
            else:
                for e in (cont.get("entries") or []):
                    if e.get("execState") in ("skipped", "stopped"):
                        continue
                    if e.get("execState") == "waiting":
                        waiting_from_cont.add(str(e["assetId"]))
                    else:
                        finished_from_cont.append(e)
                        waiting_from_cont.discard(str(e["assetId"]))
            _enqueue_continuations(cont_id, cont)

        # Promote any waiting entries that finished in the continuation chain; keep the rest waiting.
        still_waiting: list[dict[str, Any]] = []
        finished_by_id = {str(e["assetId"]): e for e in finished_entries}
        for e in finished_from_cont:
            finished_by_id[str(e["assetId"])] = e
        for e in waiting_entries:
            aid = str(e["assetId"])
            if aid in finished_by_id and aid not in waiting_from_cont:
                continue
            still_waiting.append(e)
        for aid in waiting_from_cont:
            finished_by_id.pop(aid, None)

        all_entries = list(finished_by_id.values())
        candidate_all = all_entries + still_waiting
        if asset_ids is not None:
            wanted = {str(a).strip() for a in asset_ids if isinstance(a, str) and a.strip()}
            touched_group_keys = {_entry_group_key(e) for e in candidate_all if e["assetId"] in wanted}
            touched_stems = {
                (e["dirRel"], _split_edited_suffix(Path(e["toName"]).stem)[0].casefold())
                for e in candidate_all
                if e["assetId"] in wanted
            }
            def _matches(e: Mapping[str, JsonValue]) -> bool:
                return (
                    e["assetId"] in wanted
                    or _entry_group_key(e) in touched_group_keys
                    or (e["dirRel"], _split_edited_suffix(Path(e["toName"]).stem)[0].casefold()) in touched_stems
                )
            selected = [
                e for e in all_entries
                if e["assetId"] not in already_undone and e["assetId"] not in undo_waiting_ids and _matches(e)
            ]
            selected_undo_waiting = [
                e for e in all_entries
                if e["assetId"] not in already_undone and e["assetId"] in undo_waiting_ids and _matches(e)
            ]
            selected_waiting = [e for e in still_waiting if e["assetId"] not in already_undone and _matches(e)]
        else:
            selected = [
                e for e in all_entries
                if e["assetId"] not in already_undone and e["assetId"] not in undo_waiting_ids
            ]
            selected_undo_waiting = [
                e for e in all_entries
                if e["assetId"] not in already_undone and e["assetId"] in undo_waiting_ids
            ]
            selected_waiting = [e for e in still_waiting if e["assetId"] not in already_undone]

        waiting_skips: list[dict[str, str]] = [
            {
                "assetId": e["assetId"],
                "fileName": e["fromName"],
                "code": "waiting_disk",
                "message": "外接盘没插上。插回来会先改完，那时再点一次撤回",
            }
            for e in selected_waiting
        ]
        for e in selected_undo_waiting:
            waiting_skips.append({
                "assetId": e["assetId"],
                "fileName": e["toName"],
                "code": "waiting_disk",
                "message": "外接盘没插上，还在等盘。插回来会自己接着撤回",
            })

        if not selected:
            out: dict[str, Any] = {"undone": 0, "skipped": waiting_skips}
            if selected_undo_waiting:
                out["waitingFiles"] = len(selected_undo_waiting)
            return out

        index = _load_index(app)
        assets_by_id = {_asset_id(a): a for a in index.get("assets") or () if isinstance(a, dict)}
        local_root = _local_root(app)
        dir_cache: dict[Path, dict[str, list[str]]] = {}

        # Group-level re-validation: one bad member skips the whole group; vacated counts only surviving groups.
        groups = _group_entries(selected)
        group_skip_reason: dict[str, tuple[str, str]] = {}
        changed = True
        ext_status_cache: dict[str, tuple[Path | None, str]] = {}
        while changed:
            changed = False
            vacated: dict[tuple[str, str], set[str]] = defaultdict(set)
            for gkey, g_entries in groups:
                if gkey in group_skip_reason:
                    continue
                for e in g_entries:
                    if e["fromName"].casefold() != e["toName"].casefold():
                        vacated[(_entry_primary_loc_id(e), e["dirRel"])].add(e["toName"].casefold())

            for gkey, g_entries in groups:
                if gkey in group_skip_reason:
                    continue
                for e in g_entries:
                    entry_root, entry_status = _resolve_entry_root(app, e, local_root, ext_status_cache)
                    if entry_status == "unreadable":
                        group_skip_reason[gkey] = ("disk_unreadable", "外接盘登记读坏了，没法确认盘插没插，这一组先不撤回。")
                        changed = True
                        break
                    if entry_root is None:
                        group_skip_reason[gkey] = ("ambiguous_source", "外接盘没插上，这一组先不撤回。")
                        changed = True
                        break
                    cur_abs = _safe_under_root(entry_root, e["toRel"])
                    orig_abs = _safe_under_root(entry_root, e["fromRel"])
                    if cur_abs is None or orig_abs is None:
                        group_skip_reason[gkey] = ("ambiguous_source", "素材路径读不到，这一组先不撤回。")
                        changed = True
                        break
                    if not cur_abs.is_file() or cur_abs.is_symlink():
                        group_skip_reason[gkey] = ("ambiguous_source", "要撤回的文件不在了，这一组先不撤回。")
                        changed = True
                        break
                    if e["fromName"].casefold() != e["toName"].casefold():
                        disk_entries = _dir_casefold_map(orig_abs.parent, dir_cache)
                        if e["fromName"].casefold() in disk_entries and e["fromName"].casefold() not in vacated.get((_entry_primary_loc_id(e), e["dirRel"]), ()):
                            group_skip_reason[gkey] = ("target_exists", f"「{e['fromName']}」这个名字已经有了，这一组先不撤回。")
                            changed = True
                            break

        undo_id = f"ru-{uuid.uuid4().hex[:16]}"
        undo_entries: list[dict[str, Any]] = []
        skipped: list[dict[str, str]] = list(waiting_skips)
        idx_counter = 0
        for gkey, g_entries in groups:
            if gkey in group_skip_reason:
                code, msg = group_skip_reason[gkey]
                for e in g_entries:
                    skipped.append({"assetId": e["assetId"], "fileName": e["toName"], "code": code, "message": msg})
                continue
            for e in g_entries:
                rev_entry = {
                    "assetId": e["assetId"],
                    "groupKey": _entry_group_key(e),
                    "dirRel": e["dirRel"],
                    "fromName": e["toName"],
                    "toName": e["fromName"],
                    "fromRel": e["toRel"],
                    "toRel": e["fromRel"],
                    "oldTitle": e.get("newTitle") or Path(e["toName"]).stem,
                    "newTitle": e.get("oldTitle") or Path(e["fromName"]).stem,
                    "sha256": e["sha256"],
                    "size": e["size"],
                    "tempName": _temp_name_for(undo_id, idx_counter, Path(e["toName"]).suffix),
                }
                primary_loc_id = _entry_primary_loc_id(e)
                if primary_loc_id != "local":
                    rev_entry["primaryLocId"] = primary_loc_id
                idx_counter += 1
                undo_entries.append(rev_entry)

        if not undo_entries:
            return {"undone": 0, "skipped": skipped}

        _prepare_disk_actions(assets_by_id, undo_entries, direction="undo")
        undo_journal = {
            "schema": JOURNAL_SCHEMA_VERSION,
            "renameId": undo_id,
            "revertsRenameId": rename_id,
            "mode": orig.get("mode", "names"),
            "direction": "undo",
            "state": "planned",
            "phase": "planned",
            "createdAt": _now_iso(),
            "updatedAt": _now_iso(),
            "entries": undo_entries,
            "renamed": 0,
            "waitingFiles": 0,
            "waitingDisk": 0,
            "skipped": skipped,
        }
        _write_json_file(_journal_path(app, undo_id), undo_journal)
        return _execute_journal(
            app,
            undo_journal,
            _after_phase=_after_phase,
            _report_progress=_report_progress,
            _should_stop=_should_stop,
        )


def find_moved(app: StudioApplication, *, folder: str | None = None) -> JsonRecord:
    """Recognize archived files renamed directly on disk (Finder) by size then SHA-256."""
    index = _load_index(app, allow_missing=True)
    local_root = _local_root(app)

    folder_filter: str | None = None
    if isinstance(folder, str) and folder.strip():
        try:
            folder_filter = asset_library_index.validate_relative_path(folder.strip().strip("/"), "folder")
        except (asset_library_index.AssetIndexError, ValueError) as exc:
            raise ArchiveRenameError(422, "invalid_name", "文件夹位置不对。") from exc

    # Track which filenames in each dir belong to existing indexed assets (not moved).
    claimed_by_dir: dict[str, set[str]] = defaultdict(set)
    missing_assets: list[dict[str, Any]] = []
    for asset in index.get("assets") or ():
        if not isinstance(asset, dict):
            continue
        rel = _local_rel_path(asset)
        if not rel:
            continue
        posix = PurePosixPath(rel)
        dir_rel = posix.parent.as_posix()
        if folder_filter is not None and dir_rel != folder_filter and not dir_rel.startswith(f"{folder_filter}/"):
            continue
        abs_path = _safe_under_root(local_root, rel)
        if abs_path is not None and abs_path.is_file() and not abs_path.is_symlink():
            claimed_by_dir[dir_rel].add(posix.name.casefold())
        else:
            missing_assets.append(asset)

    # Index unclaimed disk files by (dir_rel, size) -> list of Path.
    unclaimed_by_dir_size: dict[tuple[str, int], list[Path]] = {}
    sha_cache: dict[Path, str] = {}
    scanned_dirs: set[str] = set()

    def _scan_dir(dir_rel: str) -> None:
        if dir_rel in scanned_dirs:
            return
        scanned_dirs.add(dir_rel)
        dir_abs = _safe_under_root(local_root, dir_rel)
        if dir_abs is None or not dir_abs.is_dir():
            return
        claimed = claimed_by_dir.get(dir_rel, set())
        try:
            for item in dir_abs.iterdir():
                if item.name in _SIDECAR_NAMES or item.name.startswith("."):
                    continue
                if item.name.casefold() in claimed:
                    continue
                if item.is_symlink() or not item.is_file():
                    continue
                try:
                    size = item.stat().st_size
                except OSError:
                    continue
                unclaimed_by_dir_size.setdefault((dir_rel, size), []).append(item)
        except OSError:
            return

    def _get_sha(path: Path) -> str | None:
        if path not in sha_cache:
            try:
                sha_cache[path] = file_sha256(path)
            except OSError:
                return None
        return sha_cache[path]

    # Match each missing asset to candidate files in the same folder.
    matches_by_asset: dict[str, list[Path]] = {}
    candidate_owners: dict[Path, list[str]] = defaultdict(list)

    for asset in missing_assets:
        aid = _asset_id(asset)
        rel = _local_rel_path(asset)
        dir_rel = PurePosixPath(rel).parent.as_posix()
        _scan_dir(dir_rel)
        latest = _latest_version(asset)
        expected_size = int(latest.get("size") or asset.get("source_size") or 0)
        expected_sha = str(latest.get("sha256") or asset.get("sha256") or "")
        candidates = sorted(
            unclaimed_by_dir_size.get((dir_rel, expected_size), ()),
            key=lambda p: p.name,
        )
        matched: list[Path] = []
        for cand in candidates:
            actual_sha = _get_sha(cand)
            if actual_sha is not None and actual_sha == expected_sha:
                matched.append(cand)
                candidate_owners[cand].append(aid)
        matches_by_asset[aid] = matched

    found: list[dict[str, Any]] = []
    unsure: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []

    for asset in missing_assets:
        aid = _asset_id(asset)
        rel = _local_rel_path(asset)
        from_name = PurePosixPath(rel).name
        matched = matches_by_asset.get(aid) or []
        if len(matched) == 1 and len(candidate_owners[matched[0]]) == 1:
            found.append({
                "assetId": aid,
                "from": from_name,
                "to": matched[0].name,
            })
        elif matched:
            frame = _frame_url(asset)
            unsure.append({
                "assetId": aid,
                "title": _asset_title(asset),
                "candidates": [{"name": p.name, "frame": frame} for p in matched],
            })
        else:
            missing.append({
                "assetId": aid,
                "title": _asset_title(asset),
                "from": from_name,
            })

    return {"found": found, "unsure": unsure, "missing": missing}


def _journal_needs_recovery(data: JsonValue) -> bool:
    if not isinstance(data, dict) or not isinstance(data.get("renameId"), str):
        return False
    if data.get("phase") in _ACTIVE_STATES:
        return True
    if isinstance(data.get("leftOnTemp"), list) and len(data["leftOnTemp"]) > 0:
        return True
    if isinstance(data.get("pendingManifests"), list) and len(data["pendingManifests"]) > 0:
        return True
    return (
        data.get("direction") == "undo"
        and data.get("phase") == "undone"
        and bool(data.get("revertsRenameId"))
        and not data.get("originalRecorded")
    )


def resume_unfinished_journals(app: StudioApplication) -> bool:
    """Resume unfinished rename journals without blocking if the rename lock is held.

    Returns ``True`` when the lock was busy so the caller can retry on the next tick.
    """
    try:
        rdir = _state_dir(app)
    except ArchiveRenameError as exc:
        _LOGGER.warning("改名流水续做跳过：%s", exc.code)
        return False
    if not rdir.is_dir():
        return False
    try:
        paths = sorted(rdir.glob("*.json"))
    except OSError as exc:
        _LOGGER.warning("改名流水目录读取失败：%s", type(exc).__name__)
        return False
    had_busy = False
    for path in paths:
        if path.is_symlink():
            continue
        try:
            data = _read_json_file(path)
        except ArchiveRenameError as exc:
            _LOGGER.warning("改名流水读取失败：%s", exc.code)
            continue
        if not _journal_needs_recovery(data):
            continue
        lock_path = rdir / _OP_LOCK_NAME
        try:
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        except OSError as exc:
            _LOGGER.warning("改名流水锁打开失败：%s", type(exc).__name__)
            return True
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except (BlockingIOError, OSError):
                had_busy = True
                return had_busy
            try:
                _resume_journal(app, data["renameId"])
            except ArchiveRenameError as exc:
                _LOGGER.warning("改名流水续做失败：%s", exc.code)
            except (OSError, ValueError, TypeError) as exc:
                _LOGGER.warning("改名流水续做失败：%s", type(exc).__name__)
            finally:
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
        finally:
            try:
                os.close(fd)
            except OSError:
                pass
    return had_busy


def _run_boot_recovery(app: StudioApplication, lock_fd: int) -> None:
    try:
        rdir = _state_dir(app)
        if rdir.is_dir():
            for path in sorted(rdir.glob("*.json")):
                if path.is_symlink():
                    continue
                try:
                    data = _read_json_file(path)
                except ArchiveRenameError:
                    continue
                if _journal_needs_recovery(data):
                    try:
                        with _op_lock(app):
                            _resume_journal(app, data["renameId"])
                    except Exception as exc:
                        _LOGGER.warning("改名断点恢复跳过：%s", type(exc).__name__)
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(lock_fd)
        except OSError:
            pass


def footage_boot(app: StudioApplication) -> None:
    """Resume any unfinished archive rename journals on a single background thread."""
    try:
        rdir = _state_dir(app)
        if not rdir.is_dir():
            return
        has_active = False
        for path in rdir.glob("*.json"):
            if path.is_symlink():
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if _journal_needs_recovery(data):
                    has_active = True
                    break
            except (OSError, ValueError):
                continue
        if not has_active:
            return
        lock_path = rdir / _BOOT_LOCK_NAME
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, OSError):
            os.close(fd)
            return
        thread = threading.Thread(
            target=_run_boot_recovery,
            args=(app, fd),
            name="archive-rename-boot",
            daemon=True,
        )
        try:
            thread.start()
        except Exception:
            os.close(fd)
            raise
    except Exception as exc:
        _LOGGER.warning("改名开机恢复启动跳过：%s", type(exc).__name__)


def _launch_background_job(
    app: StudioApplication,
    *,
    input_revision: int,
    total: int,
    step_label: str,
    worker: Callable[[Callable[..., None]], JsonRecord],
    fallback_error_code: str = "index_unreadable",
    fallback_error_message: str = "操作没有完成，原来的文件没有丢",
) -> str:
    from studio.desk import jobs

    execution_id = uuid.uuid4().hex
    job_id = "desk-" + execution_id
    args = dict(kind="desk", inputRevision=input_revision, key=execution_id, jobId=job_id)
    last_progress: dict[str, Any] = {"done": 0, "total": total}
    jobs.start_job(
        app,
        **args,
        owner={"pid": os.getpid()},
        stepReceipt={
            "state": "running",
            "step": step_label,
            "canStop": False,
            "progress": dict(last_progress),
        },
    )

    def report_progress(**progress: JsonValue) -> None:
        step = progress.pop("step", step_label)
        last_progress.clear()
        last_progress.update(progress)
        jobs.start_job(
            app,
            **args,
            stepReceipt={
                "state": "running",
                "step": step,
                "progress": dict(progress),
                "canStop": False,
            },
        )

    def run() -> None:
        try:
            data = worker(report_progress)
            waiting = int(data.get("waitingFiles") or 0) if isinstance(data, Mapping) else 0
            step = f"外接盘拔掉了，还有 {waiting} 个没改完" if waiting > 0 else "已完成"
            receipt = {"state": "done", "step": step, "result": data}
            if last_progress:
                receipt["progress"] = dict(last_progress)
        except ArchiveRenameError as exc:
            receipt = {
                "state": "failed",
                "step": exc.message,
                "result": {"code": exc.code, "message": exc.message},
            }
            if last_progress:
                receipt["progress"] = dict(last_progress)
        except Exception as exc:
            _LOGGER.warning("后台改名任务失败：%s", type(exc).__name__)
            receipt = {
                "state": "failed",
                "step": fallback_error_message,
                "result": {"code": fallback_error_code, "message": fallback_error_message},
            }
            if last_progress:
                receipt["progress"] = dict(last_progress)
        jobs.start_job(app, **args, stepReceipt=receipt)

    threading.Thread(target=run, name=job_id, daemon=True).start()
    return job_id


def _launch_apply_job(app: StudioApplication, plan_id: str, raw_key: str) -> str:
    ppath = _plan_path(app, plan_id)
    if not ppath.is_file():
        raise ArchiveRenameError(409, "stale_plan", "没找到这份改名方案，请重新生成。")
    plan = _read_json_file(ppath, error_code="stale_plan", message="这份改名方案读不到，请重新生成。")
    # Only verify index is readable; per-group freshness is checked inside apply_names.
    _load_index(app, missing_error=(404, "asset_not_found", "素材库里还没有入库的素材"))
    total = int(plan.get("count") or len(plan.get("entries") or []))
    return _launch_background_job(
        app,
        input_revision=int(plan.get("revision") or 0),
        total=total,
        step_label="准备改名",
        worker=lambda report: apply_names(app, plan_id, key=raw_key, _report_progress=report),
        fallback_error_message="改名没有完成，原来的文件没有丢",
    )


def _launch_undo_job(app: StudioApplication, rename_id: str, asset_ids: Sequence[str] | None) -> str:
    jpath = _journal_path(app, rename_id)
    if not jpath.is_file():
        raise ArchiveRenameError(404, "asset_not_found", "没找到这条改名记录。")
    orig = _read_json_file(jpath)
    total = len(orig.get("entries") or [])
    return _launch_background_job(
        app,
        input_revision=0,
        total=total,
        step_label="准备撤回",
        worker=lambda report: undo_names(app, rename_id, asset_ids=asset_ids, _report_progress=report),
        fallback_error_message="撤回没有完成，原来的文件没有丢",
    )


def _launch_found_job(app: StudioApplication, *, folder: str | None) -> str:
    _load_index(app, allow_missing=True)
    return _launch_background_job(
        app,
        input_revision=0,
        total=1,
        step_label="正在找改过名的文件",
        worker=lambda _report: find_moved(app, folder=folder),
        fallback_error_message="没能读完文件夹里的文件",
    )


def _launch_plan_found_job(app: StudioApplication, items: Sequence[Mapping[str, JsonValue]]) -> str:
    index = _load_index(app, missing_error=(404, "asset_not_found", "素材库里还没有入库的素材"))
    return _launch_background_job(
        app,
        input_revision=int(index.get("revision") or 0),
        total=len(items),
        step_label="正在核对文件指纹",
        worker=lambda _report: plan_names(app, items, mode="found"),
        fallback_error_message="没能核对新名字的文件",
    )


def _handle_binding(ctx: RequestContext, op: str, value: JsonRecord) -> tuple[int, JsonRecord]:
    try:
        if op == "footage.rename.plan":
            if value["mode"] == "found":
                job_id = _launch_plan_found_job(ctx.app, value["items"])
                return 200, {"ok": True, "data": {"jobId": job_id}}
            data = plan_names(ctx.app, value["items"], mode=value["mode"])
            return 200, {"ok": True, "data": data}
        if op == "footage.rename.apply":
            raw_key = value.get("key") or ctx.headers.get("Idempotency-Key")
            if not raw_key:
                raw_key = stable_json_hash(["rename-apply", value["planId"]])
            job_id = _launch_apply_job(ctx.app, value["planId"], str(raw_key))
            return 200, {"ok": True, "data": {"jobId": job_id}}
        if op == "footage.rename.undo":
            job_id = _launch_undo_job(ctx.app, value["renameId"], asset_ids=value.get("assetIds"))
            return 200, {"ok": True, "data": {"jobId": job_id}}
        if op == "footage.rename.found":
            job_id = _launch_found_job(ctx.app, folder=value.get("folder"))
            return 200, {"ok": True, "data": {"jobId": job_id}}
        return 404, {"ok": False, "error": {"code": "asset_not_found", "message": "接口不存在。"}}
    except ArchiveRenameError as exc:
        return exc.status, {"ok": False, "error": {"code": exc.code, "message": exc.message}}
    except PermissionError:
        return 403, {"ok": False, "error": {"code": "index_unreadable", "message": "没有读写这个归档目录的权限。"}}
    except OSError:
        return 503, {"ok": False, "error": {"code": "index_unreadable", "message": "这次改名暂时没完成，先检查磁盘后再试。"}}


def footage_bindings():
    """Register footage.rename.plan / apply / undo / found."""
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
        "op": "footage.rename.plan",
        "authorization": "agent",
        "readOnly": True,
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["items", "mode"],
            "properties": {
                "mode": {"type": "string", "enum": ["names", "original", "found"]},
                "items": {
                    "type": "array",
                    "minItems": 1,
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["assetId"],
                        "properties": {
                            "assetId": text,
                            "what": {"type": "string", "maxLength": 200},
                            "to": {"type": "string", "maxLength": 240},
                        },
                    },
                },
                "key": text,
                "revision": revision,
            },
        },
        "responses": {
            "200": {"oneOf": [ok("planId", "revision", "groups", "count"), ok("jobId")]},
            **{code: failure for code in ("400", "403", "404", "409", "422", "503")},
        },
    }, _handle_binding

    yield {
        "op": "footage.rename.apply",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": True,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["planId"],
            "properties": {
                "planId": text,
                "key": {"type": "string", "minLength": 1, "maxLength": 200},
                "revision": revision,
            },
        },
        "responses": {
            "200": ok("jobId"),
            **{code: failure for code in ("400", "403", "404", "409", "422", "503")},
        },
    }, _handle_binding

    yield {
        "op": "footage.rename.undo",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": True,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["renameId"],
            "properties": {
                "renameId": text,
                "assetIds": {"type": ["array", "null"], "minItems": 1, "uniqueItems": True, "items": text},
                "key": text,
                "revision": revision,
            },
        },
        "responses": {
            "200": ok("jobId"),
            **{code: failure for code in ("400", "403", "404", "409", "422", "503")},
        },
    }, _handle_binding

    yield {
        "op": "footage.rename.found",
        "authorization": "agent",
        "readOnly": True,
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "folder": {"type": ["string", "null"], "maxLength": 512},
                "key": text,
                "revision": revision,
            },
        },
        "responses": {
            "200": ok("jobId"),
            **{code: failure for code in ("400", "403", "404", "409", "422", "503")},
        },
    }, _handle_binding


__all__ = [
    "ArchiveRenameError",
    "apply_names",
    "find_moved",
    "footage_bindings",
    "footage_boot",
    "plan_names",
    "undo_names",
]

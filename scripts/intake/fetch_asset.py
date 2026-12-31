#!/usr/bin/env python3
"""Read-only asset fetcher (footage.open): verified lookup and frame-exact lossless cutting."""

from __future__ import annotations
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord
    from studio.routes import RequestContext
    from studio.server import StudioApplication


import sys as _sys
from pathlib import Path as _Path

_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT_DIR not in _sys.path:
    _sys.path.insert(0, _SCRIPTS_ROOT_DIR)

import errno
import fcntl
import json
import logging
import os
import re
import secrets
import shutil
import stat
import time
from contextlib import contextmanager
from fractions import Fraction
from pathlib import Path, PurePosixPath
from typing import Any

from atomic_write import write_json_atomic
from constants import PROJECT_INBOX_DIR
from intake import asset_library_index, split_long_video, take_assets
from media import cached_file_sha256, path_inside, safe_slug
from runtime_paths import local_media_root

DEFAULT_CACHE_LIMIT_BYTES = 20 * 1024 * 1024 * 1024  # 20 GB
DEFAULT_ACTIVE_WINDOW_SECONDS = 600.0  # 10 minutes
LOGGER = logging.getLogger(__name__)
_CACHE_META_NAME = ".fetch-meta.json"
_CACHE_LOCK_NAME = ".fetch-cache.lock"
_CACHE_NAME_RE = re.compile(r"^([0-9a-f]{32})-(\d+)-(\d+)\.([A-Za-z0-9]{1,12})$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SAFE_ASSET_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
_VIDEO_EXTS = frozenset({".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm", ".lrf"})
_IMAGE_EXTS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".tif", ".tiff", ".gif"})
_MIN_CUT_SPACE_BYTES = 1024 * 1024


class FetchAssetError(RuntimeError):
    """Domain error carrying HTTP status, stable code, safe Chinese message, and optional data."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        *,
        data: JsonRecord | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.data = data


def _index_path(app: StudioApplication) -> Path:
    explicit = getattr(app, "asset_index_path", None)
    if explicit is not None:
        return Path(explicit)
    store = getattr(app, "store", None)
    state_dir = getattr(store, "state_dir", None)
    if state_dir is None:
        raise FetchAssetError(503, "asset_unreadable", "素材索引暂时读不到。")
    return Path(state_dir) / "asset-library" / asset_library_index.INDEX_NAME


def _resolve_local_root(app: StudioApplication) -> Path:
    explicit = getattr(app, "media_root", None)
    if explicit is not None:
        return Path(explicit).expanduser()
    return local_media_root().expanduser()


def _resolve_cache_dir(app: StudioApplication, cache_dir: Path | str | None = None) -> Path:
    if cache_dir is not None:
        target = Path(cache_dir).expanduser()
    else:
        configured = getattr(app, "fetch_cache_dir", None)
        if configured is not None:
            target = Path(configured).expanduser()
        else:
            target = Path.home() / ".photo-content-os" / "fetch-cache"
    if target.is_symlink():
        raise FetchAssetError(503, "asset_unreadable", "缓存目录不可用。")
    try:
        target.mkdir(parents=True, exist_ok=True)
        resolved = target.resolve(strict=True)
    except OSError as exc:
        if exc.errno == errno.ENOSPC:
            raise FetchAssetError(507, "no_space", "缓存所在盘空间不够了。") from exc
        raise FetchAssetError(503, "asset_unreadable", "缓存目录暂时不可用。") from exc
    if target.is_symlink() or not resolved.is_dir():
        raise FetchAssetError(503, "asset_unreadable", "缓存目录不可用。")
    return resolved


def _resolve_cache_limit(app: StudioApplication, limit_bytes: int | None = None) -> int:
    if limit_bytes is not None:
        return int(limit_bytes)
    configured = getattr(app, "fetch_cache_limit_bytes", None)
    if isinstance(configured, int) and not isinstance(configured, bool) and configured >= 0:
        return configured
    return DEFAULT_CACHE_LIMIT_BYTES


@contextmanager
def _cache_lock(cache_dir: Path):
    lock_path = cache_dir / _CACHE_LOCK_NAME
    if lock_path.is_symlink():
        raise FetchAssetError(503, "asset_unreadable", "缓存锁不可用。")
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _load_cache_meta(cache_dir: Path) -> dict[str, float]:
    meta_path = cache_dir / _CACHE_META_NAME
    try:
        st = meta_path.lstat()
    except FileNotFoundError:
        return {}
    except OSError:
        return {}
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return {}
    try:
        raw = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return {}
    entries = raw.get("entries") if isinstance(raw, dict) else None
    if not isinstance(entries, dict):
        return {}
    out: dict[str, float] = {}
    for name, ts in entries.items():
        if isinstance(name, str) and _CACHE_NAME_RE.fullmatch(name) and isinstance(ts, (int, float)) and not isinstance(ts, bool):
            out[name] = float(ts)
    return out


def _save_cache_meta(cache_dir: Path, entries: dict[str, float]) -> None:
    meta_path = cache_dir / _CACHE_META_NAME
    if meta_path.is_symlink():
        return
    clean = {k: float(v) for k, v in entries.items() if _CACHE_NAME_RE.fullmatch(k)}
    write_json_atomic(
        meta_path,
        {"version": 1, "entries": clean},
        sort_keys=True,
        random_temp=True,
        cleanup="always",
    )


def _evict_cache(
    cache_dir: Path,
    *,
    limit_bytes: int = DEFAULT_CACHE_LIMIT_BYTES,
    active_window_seconds: float = DEFAULT_ACTIVE_WINDOW_SECONDS,
    protect_names: set[str] | None = None,
    now: float | None = None,
) -> list[str]:
    """Evict least-recently-used cache segments matching _CACHE_NAME_RE.

    Never touches symlinks, non-matching filenames, subdirectories, or entries
    accessed within ``active_window_seconds`` or listed in ``protect_names``.
    """
    current_time = time.time() if now is None else float(now)
    protected = set(protect_names or ())
    removed: list[str] = []

    with _cache_lock(cache_dir):
        meta = _load_cache_meta(cache_dir)
        files: list[tuple[str, Path, int, float]] = []
        total_size = 0
        present_names: set[str] = set()

        try:
            with os.scandir(cache_dir) as it:
                for entry in it:
                    name = entry.name
                    if not _CACHE_NAME_RE.fullmatch(name):
                        continue
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                        continue
                    present_names.add(name)
                    last_used = max(float(meta.get(name, 0.0)), float(st.st_mtime))
                    total_size += int(st.st_size)
                    files.append((name, cache_dir / name, int(st.st_size), last_used))
        except OSError:
            return removed

        meta = {k: v for k, v in meta.items() if k in present_names}

        if total_size > limit_bytes:
            evictable = [
                item for item in files
                if item[0] not in protected and (current_time - item[3]) >= active_window_seconds
            ]
            evictable.sort(key=lambda item: (item[3], item[0]))
            for name, path, size, _last_used in evictable:
                if total_size <= limit_bytes:
                    break
                try:
                    st = path.lstat()
                except OSError:
                    continue
                if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                    continue
                try:
                    path.unlink()
                except OSError:
                    continue
                total_size -= size
                meta.pop(name, None)
                removed.append(name)

        _save_cache_meta(cache_dir, meta)

    return removed


def _touch_cache_entry(cache_dir: Path, name: str, *, now: float | None = None) -> None:
    if not _CACHE_NAME_RE.fullmatch(name):
        return
    current_time = time.time() if now is None else float(now)
    with _cache_lock(cache_dir):
        meta = _load_cache_meta(cache_dir)
        meta[name] = current_time
        _save_cache_meta(cache_dir, meta)
        target = cache_dir / name
        try:
            st = target.lstat()
            if not stat.S_ISLNK(st.st_mode) and stat.S_ISREG(st.st_mode):
                os.utime(target, (current_time, current_time))
        except OSError:
            pass


def _load_location_labels(app: StudioApplication) -> tuple[dict[str, JsonRecord], bool]:
    """Return ``(labels_by_id, unreadable)``; never log host paths."""
    has_store = getattr(app, "archive_location_store", None) is not None
    has_settings = getattr(app, "settings_dir", None) is not None
    if not has_store and not has_settings:
        return {}, False
    from studio.settings import archive_location_config
    try:
        resolved = archive_location_config.resolve_locations(app)
    except (archive_location_config.ArchiveLocationConfigError, OSError, ValueError, TypeError) as exc:
        LOGGER.warning(
            "fetch_asset 外接盘登记读不到（不是没有登记） reason=%s code=%s",
            type(exc).__name__,
            getattr(exc, "code", "-"),
        )
        return {}, True
    items = resolved.get("locations") if isinstance(resolved, dict) else None
    if not isinstance(items, list):
        return {}, False
    return {
        str(item["id"]): dict(item)
        for item in items
        if isinstance(item, dict) and item.get("id")
    }, False


def _verify_file(
    root: Path,
    rel_posix: str,
    *,
    expected_size: int | None,
    expected_sha: str | None,
) -> tuple[Path | None, str | None, int | None, bool]:
    """Return ``(resolved_path, sha256, size, disconnected)`` after safe symlink and hash checks."""
    cand = root
    st: os.stat_result | None = None
    for part in PurePosixPath(rel_posix).parts:
        if part in ("", ".", ".."):
            return None, None, None, False
        cand = cand / part
        try:
            st = cand.lstat()
        except FileNotFoundError:
            return None, None, None, False
        except OSError as exc:
            return None, None, None, take_assets._is_disconnect(exc)
        if stat.S_ISLNK(st.st_mode):
            return None, None, None, False
    if st is None or not stat.S_ISREG(st.st_mode):
        return None, None, None, False
    try:
        root_resolved = root.resolve(strict=True)
        resolved = cand.resolve(strict=True)
    except OSError as exc:
        return None, None, None, take_assets._is_disconnect(exc)
    if not path_inside(resolved, root_resolved):
        return None, None, None, False
    actual_size = int(st.st_size)
    if expected_size is not None and actual_size != expected_size:
        return None, None, None, False
    try:
        # Reuse scripts/media.py in-memory cache keyed by (resolved, size, mtime_ns, inode).
        actual_sha = cached_file_sha256(resolved)
    except OSError as exc:
        return None, None, None, take_assets._is_disconnect(exc)
    if expected_sha is not None and actual_sha != expected_sha:
        return None, None, None, False
    return resolved, actual_sha, actual_size, False


def _work_workspaces(app: StudioApplication, asset: JsonRecord, latest: JsonRecord) -> tuple[list[Path], bool]:
    """Return ``(workspace_paths, list_unreadable)``; never log host paths."""
    store = getattr(app, "store", None)
    if store is None or not callable(getattr(store, "list_projects", None)):
        return [], False
    from studio.project_store import ProjectStoreError
    try:
        projects = store.list_projects()
    except (ProjectStoreError, OSError, ValueError, TypeError) as exc:
        LOGGER.warning(
            "fetch_asset 作品清单读不到（不是没有作品） reason=%s code=%s",
            type(exc).__name__,
            getattr(exc, "code", "-"),
        )
        return [], True

    preferred_ids: set[str] = set()
    for key in (asset.get("source_project"), asset.get("source")):
        if isinstance(key, str) and key.strip():
            preferred_ids.add(key.strip())
    usage = latest.get("usage")
    if isinstance(usage, dict):
        for bucket in ("added", "used"):
            for ref in usage.get(bucket) or []:
                if isinstance(ref, dict) and isinstance(ref.get("projectId"), str) and ref["projectId"].strip():
                    preferred_ids.add(ref["projectId"].strip())

    preferred: list[Path] = []
    others: list[Path] = []
    for proj in projects:
        if not isinstance(proj, dict):
            continue
        ws_info = proj.get("local_workspace")
        if not isinstance(ws_info, dict) or not ws_info.get("connected"):
            continue
        pid = proj.get("id")
        if not isinstance(pid, str) or not pid:
            continue
        try:
            ws_path = store.local_workspace_path(pid)
        except (ProjectStoreError, OSError, ValueError, TypeError) as exc:
            LOGGER.warning(
                "fetch_asset 某件作品目录读不到，跳过该作品 reason=%s code=%s",
                type(exc).__name__,
                getattr(exc, "code", "-"),
            )
            continue
        if not isinstance(ws_path, Path) or take_assets._is_external_volume_missing(ws_path) or not ws_path.is_dir():
            continue
        if pid in preferred_ids or ws_path.name in preferred_ids:
            preferred.append(ws_path)
        else:
            others.append(ws_path)
    return [*preferred, *others], False


def _work_relative_candidates(asset_id: str, rel_paths: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()

    def add(rel: str) -> None:
        try:
            safe = asset_library_index.validate_relative_path(rel, "work_path")
        except asset_library_index.AssetIndexError:
            return
        if safe not in seen:
            seen.add(safe)
            out.append(safe)

    for rel in rel_paths:
        add(rel)
        parsed = PurePosixPath(rel)
        filename = parsed.name
        dir_name = parsed.parent.name if parsed.parent.name and parsed.parent.name != "." else "archive"
        if filename and filename not in {".", "..", "~"}:
            add(f"{PROJECT_INBOX_DIR}/{dir_name}/{filename}")
            stem = Path(filename).stem
            suffix = Path(filename).suffix
            add(f"{PROJECT_INBOX_DIR}/{dir_name}/{stem}_{safe_slug(asset_id, max_len=12)}{suffix}")
    return out


def _collect_locations(
    asset: JsonRecord,
    latest: JsonRecord,
    index: JsonRecord,
) -> tuple[list[JsonRecord], list[JsonRecord]]:
    """Split version locations into (originals, previews), skipping cloud entries."""
    raw_locs = list(latest.get("locations") or [])
    if not raw_locs and isinstance(asset.get("locations"), list):
        raw_locs = list(asset["locations"])

    originals: list[JsonRecord] = []
    previews: list[JsonRecord] = []
    for loc in raw_locs:
        if not isinstance(loc, dict) or not loc.get("path"):
            continue
        loc_id = str(loc.get("locationId") or "local").strip() or "local"
        if loc_id == "cloud":
            continue
        kind = str(loc.get("kind") or "original").strip().lower() or "original"
        entry = {**loc, "locationId": loc_id, "kind": kind}
        if kind == "original":
            originals.append(entry)
        else:
            previews.append(entry)

    if not originals and asset.get("source_relative_path"):
        originals.append({
            "path": asset["source_relative_path"],
            "locationId": "local",
            "kind": "original",
        })

    # Split parts register a filename relative to their original's directory.
    orig_id = asset.get("originalAssetId") or latest.get("originalAssetId")
    if isinstance(orig_id, str) and orig_id and asset.get("source_relative_path"):
        orig_entry = asset_library_index.get_asset(index, orig_id)
        if isinstance(orig_entry, dict):
            part_rel = str(asset["source_relative_path"])
            orig_latest = (orig_entry.get("versions") or [{}])[-1]
            orig_locs = list(orig_latest.get("locations") or [])
            if not orig_locs and orig_entry.get("source_relative_path"):
                orig_locs = [{"path": orig_entry["source_relative_path"], "locationId": "local", "kind": "original"}]
            seen_pairs = {(o["locationId"], str(o["path"])) for o in originals}
            for oloc in orig_locs:
                if not isinstance(oloc, dict) or not oloc.get("path"):
                    continue
                olid = str(oloc.get("locationId") or "local").strip() or "local"
                if olid == "cloud":
                    continue
                parent = PurePosixPath(str(oloc["path"])).parent
                if str(parent) in ("", "."):
                    continue
                joined = (parent / PurePosixPath(part_rel)).as_posix()
                if (olid, joined) not in seen_pairs:
                    seen_pairs.add((olid, joined))
                    originals.append({"path": joined, "locationId": olid, "kind": str(oloc.get("kind") or "original")})

    return originals, previews


def _infer_media_kind(asset: JsonRecord, path: Path | None = None) -> str:
    category = str(asset.get("category") or "").strip().lower()
    if category == "video":
        return "video"
    if category in ("photo", "image"):
        return "image"
    hints = [str(asset.get("source_relative_path") or "")]
    if path is not None:
        hints.append(str(path))
    for hint in hints:
        ext = Path(hint).suffix.lower()
        if ext in _VIDEO_EXTS:
            return "video"
        if ext in _IMAGE_EXTS:
            return "image"
    return "unknown"


def _find_preview(
    app: StudioApplication,
    previews: list[JsonRecord],
    local_root: Path,
    loc_info_map: dict[str, JsonRecord],
) -> tuple[Path, str, int] | None:
    # Prefer local previews first, then online external previews; prefer video over static image.
    def _sort_key(loc: JsonRecord) -> tuple[int, int]:
        is_local = 0 if loc["locationId"] == "local" else 1
        ext = Path(str(loc.get("path") or "")).suffix.lower()
        is_video = 0 if ext in _VIDEO_EXTS else 1
        return (is_local, is_video)

    for loc in sorted(previews, key=_sort_key):
        try:
            rel_posix = asset_library_index.validate_relative_path(loc.get("path"), "preview_location")
        except asset_library_index.AssetIndexError:
            continue
        loc_id = loc["locationId"]
        if loc_id == "local":
            root, state = take_assets._resolve_location_root(app, "local", local_root)
        else:
            info = loc_info_map.get(loc_id)
            if info is not None and (info.get("volumeChanged") is True or info.get("online") is False):
                continue
            root, state = take_assets._resolve_location_root(app, loc_id, local_root)
        if state != "online" or root is None:
            continue
        expected_sha = loc.get("sha256") if isinstance(loc.get("sha256"), str) and _SHA256_RE.fullmatch(loc["sha256"]) else None
        raw_size = loc.get("size")
        expected_size = raw_size if type(raw_size) is int and raw_size >= 0 else None
        found, actual_sha, actual_size, _ = _verify_file(
            root, rel_posix, expected_size=expected_size, expected_sha=expected_sha,
        )
        if found is not None and actual_sha is not None and actual_size is not None:
            return found, actual_sha, actual_size
    return None


def _locate_asset_source(
    app: StudioApplication,
    asset: JsonRecord,
    latest: JsonRecord,
    index: JsonRecord,
    *,
    want_preview: bool,
) -> tuple[Path, str, str, int, str | None]:
    """Return ``(path, source_from, sha256, size, disk_label)`` or raise FetchAssetError."""
    local_root = _resolve_local_root(app)
    loc_info_map, locations_unreadable = _load_location_labels(app)
    originals, previews = _collect_locations(asset, latest, index)
    expected_sha = str(latest.get("sha256") or "")
    expected_size = latest.get("size") if type(latest.get("size")) is int and latest["size"] >= 0 else None
    asset_id = str(asset.get("asset_id") or asset.get("assetId") or "")

    # Pre-identify offline external labels for clear error messages and preview diskLabel.
    offline_labels: list[str] = []
    for loc in originals:
        loc_id = loc["locationId"]
        if loc_id == "local":
            continue
        info = loc_info_map.get(loc_id)
        label = str((info or {}).get("label") or loc_id)
        if info is not None and (info.get("volumeChanged") is True or info.get("online") is False):
            if label not in offline_labels:
                offline_labels.append(label)
            continue
        root, state = take_assets._resolve_location_root(app, loc_id, local_root)
        if state != "online" or root is None:
            if label not in offline_labels:
                offline_labels.append(label)

    if want_preview:
        preview = _find_preview(app, previews, local_root, loc_info_map)
        if preview is not None:
            p_path, p_sha, p_size = preview
            return p_path, "preview", p_sha, p_size, (offline_labels[0] if offline_labels else None)

    saw_offline_disk = False
    saw_corrupt = False

    # 1. Computer archive (mac)
    for loc in originals:
        if loc["locationId"] != "local":
            continue
        try:
            rel_posix = asset_library_index.validate_relative_path(loc.get("path"), "location")
        except asset_library_index.AssetIndexError:
            saw_corrupt = True
            continue
        root, state = take_assets._resolve_location_root(app, "local", local_root)
        if state != "online" or root is None:
            continue
        found, actual_sha, actual_size, disconnected = _verify_file(
            root, rel_posix, expected_size=expected_size, expected_sha=expected_sha or None,
        )
        if disconnected:
            continue
        if found is not None and actual_sha is not None and actual_size is not None:
            return found, "mac", actual_sha, actual_size, None

    # 2. Copies inside connected works (work)
    rel_hints = [str(loc["path"]) for loc in originals if isinstance(loc.get("path"), str)]
    if isinstance(asset.get("source_relative_path"), str) and asset["source_relative_path"] not in rel_hints:
        rel_hints.append(asset["source_relative_path"])
    work_rels = _work_relative_candidates(asset_id, rel_hints)
    work_dirs, works_unreadable = _work_workspaces(app, asset, latest)
    for ws_root in work_dirs:
        for rel_posix in work_rels:
            found, actual_sha, actual_size, _ = _verify_file(
                ws_root, rel_posix, expected_size=expected_size, expected_sha=expected_sha or None,
            )
            if found is not None and actual_sha is not None and actual_size is not None:
                return found, "work", actual_sha, actual_size, None

    # 3. Online registered external disks (disk)
    for loc in originals:
        loc_id = loc["locationId"]
        if loc_id == "local":
            continue
        info = loc_info_map.get(loc_id)
        label = str((info or {}).get("label") or loc_id)
        if info is not None and (info.get("volumeChanged") is True or info.get("online") is False):
            saw_offline_disk = True
            continue
        root, state = take_assets._resolve_location_root(app, loc_id, local_root)
        if state != "online" or root is None:
            saw_offline_disk = True
            if label not in offline_labels:
                offline_labels.append(label)
            continue
        try:
            rel_posix = asset_library_index.validate_relative_path(loc.get("path"), "location")
        except asset_library_index.AssetIndexError:
            saw_corrupt = True
            continue
        found, actual_sha, actual_size, disconnected = _verify_file(
            root, rel_posix, expected_size=expected_size, expected_sha=expected_sha or None,
        )
        if disconnected:
            saw_offline_disk = True
            if label not in offline_labels:
                offline_labels.append(label)
            continue
        if found is not None and actual_sha is not None and actual_size is not None:
            return found, "disk", actual_sha, actual_size, label

    # Offline / missing fallback: look up preview so caller can report preview path on 409.
    preview = _find_preview(app, previews, local_root, loc_info_map)
    preview_data: JsonRecord | None = None
    if preview is not None:
        p_path, p_sha, p_size = preview
        preview_data = {
            "assetId": asset_id,
            "version": int(latest.get("version") or 1),
            "title": str(asset.get("title") or p_path.name),
            "path": str(p_path),
            "from": "preview",
            "diskLabel": offline_labels[0] if offline_labels else None,
            "startMs": None,
            "endMs": None,
            "startFrame": None,
            "endFrame": None,
            "sha256": p_sha,
            "bytes": p_size,
            "cached": False,
        }

    if locations_unreadable:
        raise FetchAssetError(503, "asset_unreadable", "外接盘登记读不到，没法确认在哪块盘上")
    if saw_offline_disk or offline_labels:
        label = offline_labels[0] if offline_labels else "外接盘"
        raise FetchAssetError(
            409,
            "drive_offline",
            f"在「{label}」上，插上再取",
            data=preview_data,
        )
    if works_unreadable:
        raise FetchAssetError(503, "asset_unreadable", "作品清单读不到，没法确认作品里有没有")
    if saw_corrupt:
        raise FetchAssetError(503, "asset_unreadable", "素材文件和索引里的信息对不上，暂时取不到。")
    raise FetchAssetError(404, "asset_not_found", "没找到这份素材。")


def _validate_range_args(from_ms: int | None, to_ms: int | None) -> tuple[int, int] | None:
    if from_ms is None and to_ms is None:
        return None
    if from_ms is None or to_ms is None:
        raise FetchAssetError(422, "invalid_range", "请同时提供开始和结束时间。")
    if isinstance(from_ms, bool) or not isinstance(from_ms, int) or from_ms < 0:
        raise FetchAssetError(422, "invalid_range", "开始时间无效。")
    if isinstance(to_ms, bool) or not isinstance(to_ms, int) or to_ms <= from_ms:
        raise FetchAssetError(422, "invalid_range", "结束时间必须大于开始时间。")
    return from_ms, to_ms


def _check_free_space(cache_dir: Path, needed_bytes: int) -> None:
    if needed_bytes <= 0:
        return
    try:
        usage = shutil.disk_usage(cache_dir)
    except OSError:
        return
    if usage.free < needed_bytes:
        raise FetchAssetError(507, "no_space", "缓存所在盘空间不够了。")


def _cut_and_cache(
    source_path: Path,
    source_sha: str,
    source_size: int,
    *,
    from_ms: int,
    to_ms: int,
    cache_dir: Path,
    limit_bytes: int,
    active_window_seconds: float,
) -> tuple[Path, int, int, int, int, str, int, bool]:
    """Return ``(path, startMs, endMs, startFrame, endFrame, sha256, bytes, cached)``."""
    try:
        probe = split_long_video._probe_media(source_path)
    except split_long_video.SplitLongVideoError as exc:
        if exc.code == "cut_mismatch":
            raise FetchAssetError(422, "invalid_range", "这条素材无法按时间段切取。") from exc
        raise FetchAssetError(503, "asset_unreadable", "无法读取视频时间信息。") from exc

    start_target = Fraction(from_ms, 1000)
    end_target = Fraction(to_ms, 1000)
    if start_target >= probe.total_duration or end_target > probe.total_duration + Fraction(1, 1000):
        raise FetchAssetError(422, "invalid_range", "时间范围超出了视频时长。")
    if end_target > probe.total_duration:
        end_target = probe.total_duration

    sf = split_long_video._frame_index_for_pts(probe.frames, start_target)
    ef = split_long_video._frame_index_for_pts(probe.frames, end_target)
    if ef <= sf:
        ef = min(len(probe.frames), sf + 1)
    if sf >= len(probe.frames) or ef <= sf:
        raise FetchAssetError(422, "invalid_range", "时间范围里没有可用画面帧。")

    start_pts = probe.frames[sf].pts
    end_pts = probe.frames[ef - 1].end_pts
    duration = end_pts - start_pts
    start_ms = split_long_video._floor_ms(start_pts)
    end_ms = split_long_video._floor_ms(end_pts)

    raw_ext = source_path.suffix.lstrip(".").lower()
    ext = raw_ext if re.fullmatch(r"[a-z0-9]{1,12}", raw_ext) else "mp4"
    cache_name = f"{source_sha[:32]}-{start_ms}-{end_ms}.{ext}"
    if not _CACHE_NAME_RE.fullmatch(cache_name):
        raise FetchAssetError(503, "asset_unreadable", "无法生成缓存文件名。")
    cache_path = cache_dir / cache_name

    if cache_path.is_symlink():
        raise FetchAssetError(503, "asset_unreadable", "缓存路径异常。")

    if cache_path.is_file():
        try:
            st = cache_path.lstat()
            if not stat.S_ISLNK(st.st_mode) and stat.S_ISREG(st.st_mode) and st.st_size > 0:
                seg_sha = cached_file_sha256(cache_path)
                _touch_cache_entry(cache_dir, cache_name)
                return cache_path, start_ms, end_ms, sf, ef, seg_sha, int(st.st_size), True
        except OSError:
            pass

    ratio = float(duration / probe.total_duration) if probe.total_duration > 0 else 1.0
    estimated = max(_MIN_CUT_SPACE_BYTES, int(source_size * min(1.0, max(0.05, ratio)) * 2))
    _check_free_space(cache_dir, estimated)

    tmp_path = cache_dir / f".cut-{secrets.token_hex(8)}.{ext}"
    try:
        captured_at = (
            split_long_video._format_iso_datetime(probe.creation_time)
            if probe.creation_time is not None
            else None
        )
        split_long_video._cut_with_ffmpeg(
            source_path, tmp_path, probe, start_pts, duration, captured_at,
        )
        if not tmp_path.is_file() or tmp_path.stat().st_size <= 0:
            raise FetchAssetError(503, "asset_unreadable", "切出的片段为空，请稍后再试。")
        seg_size = int(tmp_path.stat().st_size)
        os.replace(tmp_path, cache_path)
        seg_sha = cached_file_sha256(cache_path)
        _touch_cache_entry(cache_dir, cache_name)
        _evict_cache(
            cache_dir,
            limit_bytes=limit_bytes,
            active_window_seconds=active_window_seconds,
            protect_names={cache_name},
        )
        return cache_path, start_ms, end_ms, sf, ef, seg_sha, seg_size, False
    except FetchAssetError:
        raise
    except split_long_video.SplitLongVideoError as exc:
        raise FetchAssetError(422, "invalid_range", exc.message) from exc
    except OSError as exc:
        if exc.errno == errno.ENOSPC:
            raise FetchAssetError(507, "no_space", "缓存所在盘空间不够了。") from exc
        raise FetchAssetError(503, "asset_unreadable", "切取片段失败，原片没有动。") from exc
    finally:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass


def fetch_asset(
    app: StudioApplication,
    asset_id: str,
    *,
    version: int | None = None,
    from_ms: int | None = None,
    to_ms: int | None = None,
    preview: bool = False,
    cache_dir: Path | str | None = None,
    cache_limit_bytes: int | None = None,
    active_window_seconds: float = DEFAULT_ACTIVE_WINDOW_SECONDS,
) -> JsonRecord:
    """Resolve an asset by ID and optionally cut a frame-aligned lossless video segment."""
    if not isinstance(asset_id, str) or not _SAFE_ASSET_ID_RE.fullmatch(asset_id):
        raise FetchAssetError(404, "asset_not_found", "没找到这份素材。")
    time_range = _validate_range_args(from_ms, to_ms)

    idx_path = _index_path(app)
    try:
        index = asset_library_index.load_index(idx_path)
    except (asset_library_index.AssetIndexError, OSError, ValueError, TypeError) as exc:
        raise FetchAssetError(503, "asset_unreadable", "素材索引暂时读不到。") from exc

    asset = asset_library_index.get_asset(index, asset_id)
    if not isinstance(asset, dict):
        raise FetchAssetError(404, "asset_not_found", "没找到这份素材。")

    versions = asset.get("versions") if isinstance(asset.get("versions"), list) else []
    selected: JsonRecord | None = None
    if version is not None:
        if isinstance(version, bool) or not isinstance(version, int) or version < 1:
            raise FetchAssetError(404, "asset_not_found", "没找到这个版本的素材。")
        selected = next((v for v in reversed(versions) if isinstance(v, dict) and v.get("version") == version), None)
        if selected is None:
            raise FetchAssetError(404, "asset_not_found", "没找到这个版本的素材。")
    elif versions and isinstance(versions[-1], dict):
        selected = versions[-1]
    if selected is None:
        raise FetchAssetError(404, "asset_not_found", "没找到这份素材。")

    ver_num = int(selected.get("version") or 1)
    title = str(asset.get("title") or Path(str(asset.get("source_relative_path") or asset_id)).name)

    source_path, source_from, source_sha, source_size, disk_label = _locate_asset_source(
        app, asset, selected, index, want_preview=bool(preview),
    )

    if time_range is None:
        return {
            "assetId": str(asset.get("asset_id") or asset_id),
            "version": ver_num,
            "title": title,
            "path": str(source_path),
            "from": source_from,
            "diskLabel": disk_label,
            "startMs": None,
            "endMs": None,
            "startFrame": None,
            "endFrame": None,
            "sha256": source_sha,
            "bytes": source_size,
            "cached": False,
        }

    media_kind = _infer_media_kind(asset, source_path)
    if media_kind != "video":
        raise FetchAssetError(422, "invalid_range", "照片不能按时间段取片段。")

    resolved_cache = _resolve_cache_dir(app, cache_dir)
    limit = _resolve_cache_limit(app, cache_limit_bytes)
    seg_path, start_ms, end_ms, start_frame, end_frame, seg_sha, seg_bytes, cached = _cut_and_cache(
        source_path,
        source_sha,
        source_size,
        from_ms=time_range[0],
        to_ms=time_range[1],
        cache_dir=resolved_cache,
        limit_bytes=limit,
        active_window_seconds=active_window_seconds,
    )
    return {
        "assetId": str(asset.get("asset_id") or asset_id),
        "version": ver_num,
        "title": title,
        "path": str(seg_path),
        "from": source_from,
        "diskLabel": disk_label,
        "startMs": start_ms,
        "endMs": end_ms,
        "startFrame": start_frame,
        "endFrame": end_frame,
        "sha256": seg_sha,
        "bytes": seg_bytes,
        "cached": cached,
    }


def _handle_open(ctx: RequestContext, op: str, value: JsonRecord) -> tuple[int, JsonRecord]:
    if op != "footage.open":
        return 404, {"ok": False, "error": {"code": "route_not_found", "message": "接口不存在"}}
    try:
        data = fetch_asset(
            ctx.app,
            value["assetId"],
            version=value.get("version"),
            from_ms=value.get("fromMs"),
            to_ms=value.get("toMs"),
            preview=bool(value.get("preview", False)),
        )
        return 200, {"ok": True, "data": data}
    except FetchAssetError as exc:
        body: JsonRecord = {"ok": False, "error": {"code": exc.code, "message": exc.message}}
        if exc.data is not None:
            body["data"] = exc.data
        return exc.status, body
    except PermissionError:
        return 503, {"ok": False, "error": {"code": "asset_unreadable", "message": "没有读取这份素材的权限。"}}
    except OSError as exc:
        if exc.errno == errno.ENOSPC:
            return 507, {"ok": False, "error": {"code": "no_space", "message": "缓存所在盘空间不够了。"}}
        return 503, {"ok": False, "error": {"code": "asset_unreadable", "message": "这份素材暂时取不到。"}}


def footage_bindings():
    """Register read-only footage.open operation."""
    failure = {"type": "object", "required": ["ok", "error"], "properties": {"ok": {"const": False}}}
    ok_200 = {
        "type": "object",
        "required": ["ok", "data"],
        "properties": {
            "ok": {"const": True},
            "data": {
                "type": "object",
                "required": [
                    "assetId", "version", "title", "path", "from", "diskLabel",
                    "startMs", "endMs", "startFrame", "endFrame", "sha256", "bytes", "cached",
                ],
            },
        },
    }
    yield {
        "op": "footage.open",
        "readOnly": True,
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["assetId", "key"],
            "properties": {
                "assetId": {"type": "string", "minLength": 1, "maxLength": 256},
                "version": {"type": "integer", "minimum": 1},
                "fromMs": {"type": "integer", "minimum": 0},
                "toMs": {"type": "integer", "minimum": 1},
                "preview": {"type": "boolean"},
                "key": {"type": "string", "minLength": 1, "maxLength": 200},
            },
        },
        "responses": {
            "200": ok_200,
            **{code: failure for code in ("400", "404", "409", "422", "503", "507")},
        },
    }, _handle_open

#!/usr/bin/env python3
"""Copy/clone archived footage into a work's unclassified folder and undo safely."""

from __future__ import annotations

from typing import Protocol
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Mapping
    from scripts.json_types import JsonRecord, JsonValue
    from studio.routes import RequestContext
    from studio.server import StudioApplication


class DiskUsage(Protocol):
    total: int
    used: int
    free: int


class WorkspaceStore(Protocol):
    def _load(self) -> JsonValue: ...
    def _find(self, data: JsonValue, project_id: str) -> Mapping[str, JsonValue]: ...


import sys as _sys
from pathlib import Path as _Path

_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT_DIR not in _sys.path:
    _sys.path.insert(0, _SCRIPTS_ROOT_DIR)

import errno
import json
import logging
import os
import re
import shutil
import stat
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path, PurePosixPath
from typing import Any, Callable

from atomic_write import write_json_atomic
from constants import PROJECT_INBOX_DIR
from intake import asset_library_index, clone_copy, project_bootstrap, project_usage
from media import file_sha256, now_iso, path_inside, safe_slug, stable_json_hash
from runtime_paths import local_media_root

_LOGGER = logging.getLogger(__name__)
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_UNCONNECTED_CODES = frozenset({"workspace_not_connected"})
_MISSING_WORKSPACE_CODES = frozenset({"workspace_not_found"})
_DISCONNECT_ERRNOS = frozenset({
    errno.EIO,
    errno.ENXIO,
    errno.ENODEV,
    errno.ESTALE,
    errno.ENOTCONN,
})
_EDL_DOC = "06_edit_decision_list.json"
_SHOTS_DOC = "ai-analysis/shots/shots.json"
_DECISIONS_DOC = "ai-analysis/shots/decisions.json"


class TakeAssetsError(RuntimeError):
    """Domain error with HTTP status, stable code, and safe Chinese text."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _state_root(app: StudioApplication) -> Path:
    store = getattr(app, "store", None)
    state_dir = getattr(store, "state_dir", None)
    if state_dir is None:
        raise TakeAssetsError(503, "state_unavailable", "暂时无法读取放入记录目录。")
    return Path(state_dir) / "take-assets"


def _index_path(app: StudioApplication) -> Path:
    explicit = getattr(app, "asset_index_path", None)
    if explicit is not None:
        return Path(explicit)
    store = getattr(app, "store", None)
    state_dir = getattr(store, "state_dir", None)
    if state_dir is None:
        raise TakeAssetsError(503, "index_unavailable", "暂时无法读取素材索引位置。")
    return Path(state_dir) / "asset-library" / asset_library_index.INDEX_NAME


def _journal_path(app: StudioApplication, key: str) -> Path:
    key_hash = stable_json_hash(key)[:24]
    return _state_root(app) / "journals" / f"take-{key_hash}.json"


def _receipt_path(app: StudioApplication, receipt_id: str) -> Path:
    if not isinstance(receipt_id, str) or not _SAFE_ID_RE.fullmatch(receipt_id):
        raise TakeAssetsError(422, "invalid_request", "放入记录编号无效。")
    return _state_root(app) / "receipts" / f"{receipt_id}.json"


def _undo_path(app: StudioApplication, receipt_id: str) -> Path:
    if not isinstance(receipt_id, str) or not _SAFE_ID_RE.fullmatch(receipt_id):
        raise TakeAssetsError(422, "invalid_request", "放入记录编号无效。")
    return _state_root(app) / "undos" / f"{receipt_id}.json"


def _created_work_path(app: StudioApplication, project_id: str) -> Path:
    if not isinstance(project_id, str) or not _SAFE_ID_RE.fullmatch(project_id):
        raise TakeAssetsError(422, "invalid_request", "作品编号无效。")
    return _state_root(app) / "created-works" / f"{project_id}.json"


def _receipt_digest(data: JsonRecord) -> str:
    return stable_json_hash({k: v for k, v in data.items() if k != "digest"})


def _resolve_media_root(app: StudioApplication) -> Path:
    explicit = getattr(app, "media_root", None)
    root = Path(explicit).expanduser() if explicit is not None else local_media_root()
    if _is_external_volume_missing(root):
        raise TakeAssetsError(409, "workspace_offline", "作品素材盘没插上，先插回再放。")
    try:
        root.mkdir(parents=True, exist_ok=True)
        return root.resolve(strict=True)
    except PermissionError as exc:
        raise TakeAssetsError(403, "permission_denied", "没有读写素材目录的权限。") from exc
    except OSError as exc:
        raise TakeAssetsError(409, "workspace_offline", "作品素材盘现在读不到，先检查后再放。") from exc


def _is_external_volume_missing(path: Path) -> bool:
    parts = path.parts
    if len(parts) < 3 or parts[0] != "/" or parts[1] != "Volumes":
        return False
    vol_root = Path(parts[0], parts[1], parts[2])
    try:
        return not vol_root.is_dir()
    except OSError:
        return True


def _is_disconnect(exc: OSError) -> bool:
    return exc.errno in _DISCONNECT_ERRNOS


def _save_json(path: Path, data: JsonRecord, *, mode: int | None = None) -> None:
    write_json_atomic(path, data, random_temp=True, fsync=True, cleanup="error", allow_nan=False, mode=mode)


def _read_json_strict(path: Path, *, error_code: str, error_message: str) -> JsonRecord:
    try:
        st = path.lstat()
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise TakeAssetsError(503, error_code, error_message) from exc
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise TakeAssetsError(503, error_code, error_message)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise TakeAssetsError(503, error_code, error_message) from exc
    if not isinstance(data, dict):
        raise TakeAssetsError(503, error_code, error_message)
    return data


def _load_receipt(app: StudioApplication, receipt_id: str) -> JsonRecord:
    path = _receipt_path(app, receipt_id)
    try:
        data = _read_json_strict(path, error_code="receipt_unreadable", error_message="这次放入记录读不到，先没动。")
    except FileNotFoundError as exc:
        raise TakeAssetsError(404, "receipt_not_found", "找不到这次放入记录。") from exc
    if data.get("digest") != _receipt_digest(data):
        raise TakeAssetsError(503, "receipt_unreadable", "这次放入记录校验没通过，先没动。")
    return data


def _save_immutable_receipt(path: Path, receipt: JsonRecord) -> None:
    if path.exists():
        existing = _read_json_strict(path, error_code="receipt_unreadable", error_message="这次放入记录读不到，先没动。")
        if existing.get("digest") != receipt.get("digest"):
            raise TakeAssetsError(409, "key_conflict", "这份放入记录已经存在且内容不同。")
        return
    _save_json(path, receipt, mode=0o444)


def _normalize_ranges(raw_ranges: JsonValue) -> list[dict[str, int]]:
    if raw_ranges is None:
        return []
    if not isinstance(raw_ranges, list):
        raise TakeAssetsError(422, "invalid_request", "片段时间范围格式不对。")
    seen: set[tuple[int, int]] = set()
    cleaned: list[dict[str, int]] = []
    for entry in raw_ranges:
        if not isinstance(entry, dict):
            raise TakeAssetsError(422, "invalid_request", "片段时间范围格式不对。")
        start_ms = entry.get("startMs")
        end_ms = entry.get("endMs")
        if type(start_ms) is not int or type(end_ms) is not int or start_ms < 0 or end_ms <= start_ms:
            raise TakeAssetsError(422, "invalid_request", "片段起止时间不对。")
        pair = (start_ms, end_ms)
        if pair not in seen:
            seen.add(pair)
            cleaned.append({"startMs": start_ms, "endMs": end_ms})
    cleaned.sort(key=lambda r: (r["startMs"], r["endMs"]))
    return cleaned


def _merge_ranges(existing: list[dict[str, int]], incoming: list[dict[str, int]]) -> tuple[list[dict[str, int]], list[dict[str, int]]]:
    """Return ``(merged_sorted_ranges, newly_added_ranges)``."""
    existing_keys = {(r["startMs"], r["endMs"]) for r in existing}
    merged = [{"startMs": r["startMs"], "endMs": r["endMs"]} for r in existing]
    added: list[dict[str, int]] = []
    for r in incoming:
        pair = (r["startMs"], r["endMs"])
        if pair not in existing_keys:
            existing_keys.add(pair)
            item = {"startMs": r["startMs"], "endMs": r["endMs"]}
            merged.append(item)
            added.append(item)
    merged.sort(key=lambda r: (r["startMs"], r["endMs"]))
    added.sort(key=lambda r: (r["startMs"], r["endMs"]))
    return merged, added


def _normalize_items(raw_items: JsonValue) -> list[JsonRecord]:
    if not isinstance(raw_items, list) or not raw_items:
        raise TakeAssetsError(422, "invalid_request", "请先选择要放进作品的素材。")
    order: list[str] = []
    grouped: dict[str, list[dict[str, int]]] = {}
    for entry in raw_items:
        if not isinstance(entry, dict):
            raise TakeAssetsError(422, "invalid_request", "素材参数格式不对。")
        asset_id = entry.get("assetId")
        if not isinstance(asset_id, str) or not asset_id.strip():
            raise TakeAssetsError(422, "invalid_request", "素材编号不能为空。")
        aid = asset_id.strip()
        ranges = _normalize_ranges(entry.get("ranges"))
        if aid not in grouped:
            order.append(aid)
            grouped[aid] = ranges
        else:
            grouped[aid], _ = _merge_ranges(grouped[aid], ranges)
    return [{"assetId": aid, "ranges": grouped[aid]} for aid in order]


def _validate_key(key: JsonValue) -> str:
    if not isinstance(key, str) or not key.strip() or len(key) > 200:
        raise TakeAssetsError(422, "invalid_request", "缺少有效的操作编号。")
    return key.strip()


def _validate_title(title: JsonValue) -> str:
    if not isinstance(title, str) or not title.strip():
        raise TakeAssetsError(422, "invalid_request", "请先给作品起个名字。")
    clean = title.strip()
    if len(clean) > 120:
        raise TakeAssetsError(422, "invalid_request", "作品名字不能超过 120 个字。")
    return clean


def _snapshot_workspace_state(workspace: Path) -> dict[str, JsonRecord]:
    """Record the exact regular files and placeholder hashes present right after creation."""
    files: dict[str, JsonRecord] = {}
    root = workspace.resolve()
    for current, dirs, names in os.walk(root):
        dirs.sort()
        names.sort()
        for name in names:
            full = Path(current) / name
            if full.is_symlink() or not full.is_file():
                continue
            rel = full.relative_to(root).as_posix()
            st = full.stat()
            files[rel] = {"size": st.st_size, "sha256": file_sha256(full)}
    return files


def _build_project_dir(media_root: Path, title: str, project_id: str) -> Path:
    projects_root = project_bootstrap.project_workspace_root(media_root)
    candidate = project_bootstrap.generated_project_path(
        Path(title),
        {"event": title},
        {"topic": title},
        media_root,
    )
    if not candidate.exists():
        return candidate
    suffix = project_id.rsplit("-", 1)[-1]
    disambiguated = candidate.with_name(f"{candidate.name}-{safe_slug(suffix, max_len=16)}")
    if not disambiguated.exists():
        return disambiguated
    for seq in range(2, 1000):
        numbered = candidate.with_name(f"{candidate.name}-{seq:02d}")
        if not numbered.exists():
            return numbered
    if not path_inside(candidate, projects_root):
        raise TakeAssetsError(409, "workspace_offline", "作品素材目录位置异常，先没建。")
    raise TakeAssetsError(409, "workspace_offline", "没有腾出可用的新作品目录。")


def _create_workspace_for_project(app: StudioApplication, project_id: str, title: str, revision: int | None) -> Path:
    media_root = _resolve_media_root(app)
    projects_root = project_bootstrap.project_workspace_root(media_root)
    project_dir = _build_project_dir(media_root, title, project_id)
    if not path_inside(project_dir, projects_root):
        raise TakeAssetsError(409, "workspace_offline", "作品素材目录位置异常，先没建。")
    try:
        project_dir.mkdir(parents=True, exist_ok=True)
        ensure_structure = project_bootstrap.ensure_structure_function()
        ensure_structure(project_dir)
        manifest = project_dir / "project-manifest.json"
        if not manifest.exists():
            _save_json(manifest, {"title": title, "directory": project_dir.name})
        connect_kwargs: JsonRecord = {}
        if revision is not None:
            connect_kwargs["expected_revision"] = revision
        app.store.connect_workspace(project_id, str(project_dir), **connect_kwargs)
    except TakeAssetsError:
        raise
    except PermissionError as exc:
        raise TakeAssetsError(403, "permission_denied", "没有新建作品目录的权限。") from exc
    except OSError as exc:
        raise TakeAssetsError(409, "workspace_offline", "作品素材目录没建好，先检查素材盘。") from exc
    return project_dir.resolve()


def _raw_workspace_path(store: WorkspaceStore | None, project_id: str) -> Path | None:
    loader = getattr(store, "_load", None)
    finder = getattr(store, "_find", None)
    if callable(loader) and callable(finder):
        try:
            raw_proj = finder(loader(), project_id)
            raw_val = str((raw_proj.get("local_workspace") or {}).get("local_path") or "")
            if raw_val:
                return Path(raw_val).expanduser()
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as exc:
            _LOGGER.warning(
                "take_assets raw workspace unreadable: project=%s error=%s",
                project_id,
                type(exc).__name__,
            )
            return None
    return None


def _workspace_offline_error(store: WorkspaceStore | None, project_id: str) -> TakeAssetsError:
    raw = _raw_workspace_path(store, project_id)
    if raw is not None and _is_external_volume_missing(raw):
        return TakeAssetsError(409, "workspace_offline", "作品所在的盘没插上，先插回再操作。")
    return TakeAssetsError(409, "workspace_offline", "作品素材目录现在找不到，先检查后再操作。")


def _get_project(app: StudioApplication, project_id: str) -> JsonRecord:
    store = getattr(app, "store", None)
    if store is None:
        raise TakeAssetsError(503, "state_unavailable", "暂时无法读取作品列表。")
    if hasattr(store, "get_project"):
        try:
            proj = store.get_project(project_id)
            if isinstance(proj, dict):
                return proj
        except Exception as exc:
            code = getattr(exc, "code", None)
            if code in {"project_not_found", "not_found"} or isinstance(exc, (KeyError, FileNotFoundError)):
                raise TakeAssetsError(404, "project_not_found", "找不到这件作品。") from exc
            raise TakeAssetsError(503, "state_unavailable", "暂时无法读取这件作品。") from exc
    if hasattr(store, "list_projects"):
        try:
            projects = store.list_projects()
        except Exception as exc:
            raise TakeAssetsError(503, "state_unavailable", "暂时无法读取作品列表。") from exc
        for proj in projects:
            if isinstance(proj, dict) and proj.get("id") == project_id:
                return proj
    raise TakeAssetsError(404, "project_not_found", "找不到这件作品。")


def _resolve_workspace(app: StudioApplication, project: JsonRecord, *, create_if_missing: bool) -> Path:
    store = app.store
    project_id = str(project["id"])
    title = str(project.get("title") or project.get("name") or "未命名作品")
    workspace: Path | None = None
    has_pointer = False
    if hasattr(store, "local_workspace_path"):
        try:
            found = store.local_workspace_path(project_id)
            if found is not None and str(found) != "":
                has_pointer = True
                workspace = Path(found).expanduser()
        except FileNotFoundError:
            has_pointer = False
            workspace = None
        except Exception as exc:
            code = getattr(exc, "code", None)
            if code in _UNCONNECTED_CODES:
                has_pointer = False
                workspace = None
            elif code in _MISSING_WORKSPACE_CODES:
                raise _workspace_offline_error(store, project_id) from exc
            else:
                raise TakeAssetsError(503, "state_unavailable", "暂时无法读取作品素材目录。") from exc

    if not has_pointer:
        if not create_if_missing:
            raise TakeAssetsError(409, "workspace_offline", "这件作品还没连上素材目录，先没动。")
        return _create_workspace_for_project(app, project_id, title, project.get("revision"))

    assert workspace is not None
    if _is_external_volume_missing(workspace):
        raise TakeAssetsError(409, "workspace_offline", "作品所在的盘没插上，先插回再操作。")
    try:
        st = workspace.lstat()
    except FileNotFoundError as exc:
        raise _workspace_offline_error(store, project_id) from exc
    except OSError as exc:
        raise TakeAssetsError(409, "workspace_offline", "作品素材目录暂时读不到，先检查后再操作。") from exc
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise TakeAssetsError(409, "workspace_offline", "作品素材目录不可用，先检查后再操作。")
    return workspace.resolve(strict=True)


def _resolve_location_root(app: StudioApplication, location_id: str | None, local_root: Path) -> tuple[Path | None, str]:
    """Return ``(root_path_or_none, status)`` where status is ``online`` or ``unplugged``."""
    if not location_id or location_id == "local":
        if _is_external_volume_missing(local_root) or not local_root.is_dir():
            return None, "unplugged"
        return local_root, "online"

    resolver = getattr(app, "resolve_archive_location", None)
    if callable(resolver):
        resolved = resolver(location_id)
        if resolved is None:
            return None, "unplugged"
        cand = Path(resolved).expanduser()
        if _is_external_volume_missing(cand):
            return None, "unplugged"
        try:
            if not cand.is_dir():
                return None, "unplugged"
            return cand.resolve(strict=True), "online"
        except OSError:
            return None, "unplugged"

    roots = getattr(app, "archive_roots", None)
    if isinstance(roots, dict) and location_id in roots:
        cand = Path(roots[location_id]).expanduser()
        if _is_external_volume_missing(cand):
            return None, "unplugged"
        try:
            if not cand.is_dir():
                return None, "unplugged"
            return cand.resolve(strict=True), "online"
        except OSError:
            return None, "unplugged"

    return None, "unplugged"


def _locate_verified_source(
    app: StudioApplication,
    asset: JsonRecord,
    local_root: Path,
    *,
    index: JsonRecord | None = None,
) -> tuple[Path, str, str, int]:
    """Find a readable, hash-verified archived or local copy of ``asset``.

    Returns ``(absolute_source_path, canonical_rel_path, sha256, size)``.
    """
    latest = asset["versions"][-1]
    expected_sha = str(latest["sha256"])
    expected_size = int(latest["size"])
    locations = list(latest.get("locations") or [])

    # Prefer archived original first, then local/other verified backups.
    def _sort_key(loc: JsonRecord) -> tuple[int, int]:
        kind = str(loc.get("kind") or "")
        loc_id = str(loc.get("locationId") or "")
        is_original = 0 if kind == "original" else 1
        is_external = 0 if loc_id and loc_id != "local" else 1
        return (is_original, is_external)

    candidates = [loc for loc in sorted(locations, key=_sort_key) if isinstance(loc, dict) and loc.get("path")]
    if not candidates and asset.get("source_relative_path"):
        candidates.append({"path": asset["source_relative_path"], "locationId": "local", "kind": "original"})

    # Split parts register a filename relative to their original's directory; add that joined fallback.
    orig_id = asset.get("originalAssetId") or latest.get("originalAssetId")
    if isinstance(orig_id, str) and orig_id and isinstance(index, dict) and asset.get("source_relative_path"):
        orig_entry = asset_library_index.get_asset(index, orig_id)
        if isinstance(orig_entry, dict):
            part_rel_str = str(asset["source_relative_path"])
            orig_latest = (orig_entry.get("versions") or [{}])[-1]
            orig_locs = list(orig_latest.get("locations") or [])
            if not orig_locs and orig_entry.get("source_relative_path"):
                orig_locs = [{"path": orig_entry["source_relative_path"], "locationId": "local", "kind": "original"}]
            seen_pairs = {(str(c.get("locationId") or "local"), str(c.get("path"))) for c in candidates}
            for oloc in sorted(orig_locs, key=_sort_key):
                if not isinstance(oloc, dict) or not oloc.get("path"):
                    continue
                parent = PurePosixPath(str(oloc["path"])).parent
                if str(parent) in ("", "."):
                    continue
                joined = (parent / PurePosixPath(part_rel_str)).as_posix()
                loc_id_str = str(oloc.get("locationId") or "local")
                if (loc_id_str, joined) not in seen_pairs:
                    seen_pairs.add((loc_id_str, joined))
                    candidates.append({
                        "path": joined,
                        "locationId": loc_id_str,
                        "kind": str(oloc.get("kind") or "original"),
                    })

    saw_unplugged = False
    saw_missing = False
    saw_corrupt = False

    for loc in candidates:
        raw_rel = loc.get("path")
        try:
            rel_posix = asset_library_index.validate_relative_path(raw_rel, "location")
        except asset_library_index.AssetIndexError:
            saw_corrupt = True
            continue
        loc_id = loc.get("locationId")
        root, state = _resolve_location_root(app, str(loc_id) if loc_id else "local", local_root)
        if state != "online" or root is None:
            saw_unplugged = True
            continue
        cand = root / rel_posix
        try:
            st = cand.lstat()
        except FileNotFoundError:
            saw_missing = True
            continue
        except OSError as exc:
            if _is_disconnect(exc):
                saw_unplugged = True
            else:
                saw_missing = True
            continue
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            saw_corrupt = True
            continue
        resolved = cand.resolve()
        if not path_inside(resolved, root):
            saw_corrupt = True
            continue
        if st.st_size != expected_size:
            saw_corrupt = True
            continue
        try:
            actual_sha = file_sha256(resolved)
        except OSError as exc:
            if _is_disconnect(exc):
                saw_unplugged = True
            else:
                saw_corrupt = True
            continue
        if actual_sha != expected_sha:
            saw_corrupt = True
            continue
        canonical_rel = str(rel_posix if (asset.get("originalAssetId") or latest.get("originalAssetId")) else (asset.get("source_relative_path") or rel_posix))
        return resolved, canonical_rel, expected_sha, expected_size

    if saw_unplugged and saw_missing:
        raise TakeAssetsError(409, "source_offline", "素材所在的归档盘没插上，电脑上的备份也不在了，先插回再放。")
    if saw_unplugged:
        raise TakeAssetsError(409, "source_offline", "素材所在的盘没插上，先插回再放进作品。")
    if saw_corrupt and not saw_missing:
        raise TakeAssetsError(409, "source_offline", "素材文件和索引里的指纹对不上，先没放进作品。")
    raise TakeAssetsError(409, "source_offline", "找不到归档的素材文件了，可能被移动或删掉了。")


def _target_rel_path(canonical_rel: str, asset_id: str, workspace: Path, expected_sha: str, occupied: set[str]) -> tuple[str, bool]:
    """Compute ``unclassified/<归档目录名>/<归档文件名>`` and whether an identical file already existed."""
    parsed = PurePosixPath(canonical_rel)
    filename = parsed.name
    dir_name = parsed.parent.name if parsed.parent.name and parsed.parent.name != "." else "archive"
    if not filename or filename in {".", "..", "~"} or "/" in filename or "\\" in filename or "\x00" in filename:
        raise TakeAssetsError(422, "invalid_request", "归档文件名无效。")
    if dir_name in {".", "..", "~"} or "/" in dir_name or "\\" in dir_name or "\x00" in dir_name:
        dir_name = "archive"
    rel = f"{PROJECT_INBOX_DIR}/{dir_name}/{filename}"
    if rel.casefold() in occupied:
        stem = Path(filename).stem
        suffix = Path(filename).suffix
        rel = f"{PROJECT_INBOX_DIR}/{dir_name}/{stem}_{safe_slug(asset_id, max_len=12)}{suffix}"
    dest = workspace / rel
    if dest.exists() or dest.is_symlink():
        if not dest.is_symlink() and dest.is_file():
            try:
                if file_sha256(dest) == expected_sha:
                    return rel, True
            except OSError:
                pass
        stem = Path(filename).stem
        suffix = Path(filename).suffix
        rel = f"{PROJECT_INBOX_DIR}/{dir_name}/{stem}_{safe_slug(asset_id, max_len=12)}{suffix}"
    return rel, False


def _load_index_strict(app: StudioApplication) -> tuple[Path, JsonRecord]:
    idx_path = _index_path(app)
    try:
        return idx_path, asset_library_index.load_index(idx_path)
    except (asset_library_index.AssetIndexError, OSError, ValueError, TypeError) as exc:
        raise TakeAssetsError(503, "usage_unreadable", "素材索引读不到，先没动。") from exc


def _verify_copied_file(source: Path, dest: Path, expected_sha: str, expected_size: int) -> None:
    try:
        st = dest.lstat()
        src_st = source.stat()
    except OSError as exc:
        raise TakeAssetsError(503, "verify_failed", "放进作品后读不到文件，先停在这里。") from exc
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise TakeAssetsError(503, "verify_failed", "放进作品的文件异常，先停在这里。")
    if st.st_nlink != 1 or (st.st_dev, st.st_ino) == (src_st.st_dev, src_st.st_ino):
        raise TakeAssetsError(503, "verify_failed", "不能用链接放进作品，先停在这里。")
    if st.st_size != expected_size:
        raise TakeAssetsError(503, "verify_failed", "放进作品后核对大小没通过，先停在这里。")
    try:
        actual = file_sha256(dest)
    except OSError as exc:
        raise TakeAssetsError(503, "verify_failed", "放进作品后核对指纹失败，先停在这里。") from exc
    if actual != expected_sha:
        raise TakeAssetsError(503, "verify_failed", "放进作品后核对指纹没通过，先停在这里。")


def _check_space(dest_dir: Path, needed_bytes: int, disk_usage_fn: Callable[[Path], DiskUsage] | None) -> None:
    if needed_bytes <= 0:
        return
    probe = dest_dir
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    usage_fn = disk_usage_fn or shutil.disk_usage
    try:
        free = int(usage_fn(probe).free)
    except OSError as exc:
        if _is_disconnect(exc):
            raise TakeAssetsError(409, "workspace_offline", "作品所在的盘断开了，插回后再试。") from exc
        raise TakeAssetsError(503, "state_unavailable", "暂时无法检查作品所在盘的剩余空间。") from exc
    if free < needed_bytes:
        raise TakeAssetsError(507, "no_space", "作品所在盘空间不够了，先停在这里。")


def _is_valid_adopted_copy(source: Path, dest: Path, expected_sha: str, expected_size: int) -> bool:
    try:
        st = dest.lstat()
        src_st = source.stat()
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return False
    if st.st_nlink != 1 or (st.st_dev, st.st_ino) == (src_st.st_dev, src_st.st_ino):
        return False
    if st.st_size != expected_size:
        return False
    try:
        return file_sha256(dest) == expected_sha
    except OSError:
        return False


def _remove_empty_parents(start: Path, stop_at: Path) -> None:
    stop = stop_at.resolve()
    current = start.resolve()
    while current != stop and current.is_relative_to(stop):
        try:
            current.rmdir()
        except OSError:
            break
        current = current.parent


@contextmanager
def _state_lock(app: StudioApplication):
    lock_target = _state_root(app) / ".lock"
    with asset_library_index._locked(lock_target):
        yield


def new_work(app: StudioApplication, title: str) -> dict[str, str]:
    """Create a new work with its initialized local workspace folder."""
    clean_title = _validate_title(title)
    store = getattr(app, "store", None)
    if store is None or not hasattr(store, "create_project"):
        raise TakeAssetsError(503, "state_unavailable", "暂时无法新建作品。")
    media_root = _resolve_media_root(app)
    created = store.create_project(title=clean_title)
    project_id = str(created["id"])
    project_dir = _create_workspace_for_project(app, project_id, clean_title, created.get("revision"))
    refreshed = _get_project(app, project_id)
    marker = {
        "schema_version": 1,
        "project_id": project_id,
        "title": clean_title,
        "workspace_path": str(project_dir),
        "media_root": str(media_root),
        "initial_revision": refreshed.get("revision"),
        "initial_files": _snapshot_workspace_state(project_dir),
        "created_at": now_iso(),
    }
    _save_json(_created_work_path(app, project_id), marker)
    return {"id": project_id, "title": clean_title}


def _check_new_work_untouched(app: StudioApplication, project_id: str, workspace: Path, baseline: JsonRecord | None) -> bool:
    if not isinstance(baseline, dict):
        return False
    try:
        project = _get_project(app, project_id)
    except TakeAssetsError:
        return False
    if baseline.get("initial_revision") is not None and project.get("revision") != baseline.get("initial_revision"):
        return False
    if project.get("assets") or project.get("references") or project.get("inbox_confirmations"):
        return False
    if (project.get("delivery") or {}).get("state") not in (None, "not_started"):
        return False
    if (project.get("publishing") or {}).get("state") not in (None, "not_published"):
        return False
    initial_files = baseline.get("initial_files")
    if not isinstance(initial_files, dict):
        return False
    current_files = _snapshot_workspace_state(workspace)
    return current_files == initial_files


def _update_index_added(
    app: StudioApplication,
    *,
    project_id: str,
    title: str,
    receipt_id: str,
    added_at: str,
    entries: list[JsonRecord],
) -> int:
    idx_path = _index_path(app)
    with asset_library_index._locked(idx_path):
        try:
            raw = asset_library_index._read(idx_path)
            index = asset_library_index._upgrade(raw)
        except FileNotFoundError as exc:
            raise TakeAssetsError(503, "usage_unreadable", "素材索引读不到，先没动。") from exc
        except (asset_library_index.AssetIndexError, OSError, ValueError, TypeError) as exc:
            raise TakeAssetsError(503, "usage_unreadable", "素材索引读不到，先没动。") from exc

        working = deepcopy(index)
        for entry in entries:
            asset_id = entry["asset_id"]
            existing = asset_library_index.get_asset(working, asset_id)
            if existing is None:
                raise TakeAssetsError(404, "asset_not_found", "没找到这份素材。")
            latest = existing["versions"][-1]
            added_list = list((latest.get("usage") or {}).get("added") or [])
            if any(
                isinstance(ref, dict) and ref.get("receiptId") == receipt_id and ref.get("projectId") == project_id
                for ref in added_list
            ):
                continue
            added_list.append({
                "projectId": project_id,
                "projectTitle": title,
                "title": title,
                "at": added_at,
                "receiptId": receipt_id,
            })
            payload = {
                **existing,
                "usage": {**latest["usage"], "added": added_list},
            }
            working, _ = asset_library_index.upsert_asset(working, payload)
        if working != index:
            asset_library_index._write(idx_path, working)
        return int(working["revision"])


def _remove_index_added(app: StudioApplication, *, project_id: str, receipt_id: str) -> None:
    idx_path = _index_path(app)
    with asset_library_index._locked(idx_path):
        try:
            raw = asset_library_index._read(idx_path)
            index = asset_library_index._upgrade(raw)
        except FileNotFoundError:
            return
        except (asset_library_index.AssetIndexError, OSError, ValueError, TypeError) as exc:
            raise TakeAssetsError(503, "usage_unreadable", "素材索引读不到，先没动。") from exc

        working = deepcopy(index)
        changed_any = False
        for asset in list(working.get("assets") or []):
            latest = asset["versions"][-1]
            added_list = list((latest.get("usage") or {}).get("added") or [])
            filtered = [
                ref for ref in added_list
                if not (isinstance(ref, dict) and ref.get("receiptId") == receipt_id and ref.get("projectId") == project_id)
            ]
            if len(filtered) != len(added_list):
                payload = {
                    **asset,
                    "usage": {**latest["usage"], "added": filtered},
                }
                working, changed = asset_library_index.upsert_asset(working, payload)
                changed_any = changed_any or changed
        if changed_any and working != index:
            asset_library_index._write(idx_path, working)


def _check_work_items_in_use(
    app: StudioApplication,
    workspace: Path,
    project_id: str,
    receipt_items: list[JsonRecord],
) -> None:
    """Block undo if any asset from this receipt is referenced by shots, EDL, or usage.used."""
    if not receipt_items:
        return
    by_rel: dict[str, JsonRecord] = {}
    by_id: dict[str, JsonRecord] = {}
    by_sha: dict[str, JsonRecord] = {}
    for item in receipt_items:
        rel = item["path"]
        aid = item["assetId"]
        sha = item["sha256"]
        by_rel[rel] = item
        by_id[aid] = item
        by_sha[sha] = item

    used_labels: list[str] = []

    def _mark(item: JsonRecord) -> None:
        name = Path(item["path"]).name
        if name not in used_labels:
            used_labels.append(name)

    # 1. Check 06_edit_decision_list.json
    edl_path = workspace / _EDL_DOC
    if edl_path.exists() or edl_path.is_symlink():
        if edl_path.is_symlink() or not edl_path.is_file():
            raise TakeAssetsError(503, "usage_unreadable", "作品剪辑清单读不到，先没动。")
        try:
            raw_edl = edl_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise TakeAssetsError(503, "usage_unreadable", "作品剪辑清单读不到，先没动。") from exc
        for rel, item in by_rel.items():
            if rel in raw_edl:
                _mark(item)
        for aid, item in by_id.items():
            if aid in raw_edl:
                _mark(item)
        for sha, item in by_sha.items():
            if sha in raw_edl:
                _mark(item)

    # 2. Check ai-analysis/shots/shots.json (and decisions.json if present)
    shots_path = workspace / _SHOTS_DOC
    if shots_path.exists() or shots_path.is_symlink():
        shots_doc = _read_json_strict(shots_path, error_code="usage_unreadable", error_message="作品挑镜头记录读不到，先没动。")
        shots = shots_doc.get("shots")
        if not isinstance(shots, list):
            raise TakeAssetsError(503, "usage_unreadable", "作品挑镜头记录读不到，先没动。")
        decisions_shots: JsonRecord = {}
        decisions_path = workspace / _DECISIONS_DOC
        if decisions_path.exists() or decisions_path.is_symlink():
            dec_doc = _read_json_strict(decisions_path, error_code="usage_unreadable", error_message="作品镜头决定读不到，先没动。")
            if not isinstance(dec_doc.get("shots"), dict):
                raise TakeAssetsError(503, "usage_unreadable", "作品镜头决定读不到，先没动。")
            decisions_shots = dec_doc["shots"]
        for row in shots:
            if not isinstance(row, dict):
                continue
            sid = row.get("id")
            dec = decisions_shots.get(sid) if isinstance(sid, str) else None
            effective_status = dec.get("status") if isinstance(dec, dict) else row.get("status")
            if effective_status == "rejected":
                continue
            src_rel = str(row.get("source_relative_path") or row.get("path") or "")
            if src_rel in by_rel:
                _mark(by_rel[src_rel])
                continue
            for key in ("assetId", "asset_id", "media_id"):
                val = row.get(key)
                if isinstance(val, str) and val in by_id:
                    _mark(by_id[val])
                    break
            else:
                sha = row.get("sha256")
                if isinstance(sha, str) and sha in by_sha:
                    _mark(by_sha[sha])

    # 3. Check asset index usage.used
    _, index = _load_index_strict(app)
    for item in receipt_items:
        asset = asset_library_index.get_asset(index, item["assetId"])
        if asset is None:
            continue
        used_refs = (asset["versions"][-1].get("usage") or {}).get("used") or []
        for ref in used_refs:
            if isinstance(ref, dict):
                if ref.get("projectId") == project_id or ref.get("project_id") == project_id:
                    _mark(item)
                    break
            elif str(ref) == project_id:
                _mark(item)
                break

    if used_labels:
        raise TakeAssetsError(409, "in_use", f"这些素材已经在作品里用上了（{'、'.join(used_labels)}），先没动。")


def _execute_take(
    app: StudioApplication,
    journal: JsonRecord,
    journal_file: Path,
    *,
    _after_copy_hook: Callable[[str, Path], None] | None = None,
    _disk_usage: Callable[[Path], DiskUsage] | None = None,
) -> JsonRecord:
    project_id = journal["project_id"]
    title = journal["title"]
    receipt_id = journal["receipt_id"]
    workspace = Path(journal["workspace_path"])
    if _is_external_volume_missing(workspace) or not workspace.is_dir():
        raise TakeAssetsError(409, "workspace_offline", "作品素材目录现在找不到，先插回后再接着放。")

    completed: dict[str, JsonRecord] = dict(journal.get("completed") or {})
    skipped: list[JsonRecord] = list(journal.get("skipped") or [])
    skipped_ids = {s["assetId"] for s in skipped}
    planned_items: list[JsonRecord] = list(journal.get("planned_items") or [])

    for entry in planned_items:
        aid = entry["asset_id"]
        if entry["action"] == "skip":
            if aid not in skipped_ids:
                skipped.append({"assetId": aid, "why": entry["why"]})
                skipped_ids.add(aid)
                journal["skipped"] = skipped
                _save_json(journal_file, journal)
            continue

        dest = workspace / entry["rel_path"]
        if aid in completed:
            # Already completed before interruption; verify file is still intact and do not duplicate.
            if not dest.exists():
                raise TakeAssetsError(409, "workspace_offline", "先前放好的素材文件不见了，先检查后再继续。")
            continue

        src = Path(entry["source_path"])
        if not src.exists() or _is_external_volume_missing(src):
            raise TakeAssetsError(409, "source_offline", "素材所在的盘没插上或文件不在了，先插回再接着放。")

        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
        except PermissionError as exc:
            raise TakeAssetsError(403, "permission_denied", "没有写入作品目录的权限。") from exc
        except OSError as exc:
            if exc.errno == errno.ENOSPC:
                raise TakeAssetsError(507, "no_space", "作品所在盘空间不够了，先停在这里。") from exc
            if _is_disconnect(exc):
                raise TakeAssetsError(409, "workspace_offline", "作品所在的盘断开了，插回后再试。") from exc
            raise TakeAssetsError(503, "take_failed", "放进作品时没成功，归档的原片没有动。") from exc
        is_preexisting = bool(entry.get("preexisting"))
        if is_preexisting and not dest.is_symlink() and dest.is_file():
            try:
                same_preexisting = file_sha256(dest) == entry["sha256"]
            except OSError:
                same_preexisting = False
        else:
            same_preexisting = False
        if same_preexisting or _is_valid_adopted_copy(src, dest, entry["sha256"], entry["size"]):
            how = "copied"
        else:
            if dest.is_symlink():
                raise TakeAssetsError(409, "workspace_offline", "目标位置是个快捷方式，先没动。")
            try:
                how = clone_copy.clone_or_copy(
                    src,
                    dest,
                    before_copy_check=lambda needed, d=dest.parent: _check_space(d, needed, _disk_usage),
                )
            except TakeAssetsError:
                raise
            except PermissionError as exc:
                raise TakeAssetsError(403, "permission_denied", "没有写入作品目录的权限。") from exc
            except OSError as exc:
                if exc.errno == errno.ENOSPC:
                    raise TakeAssetsError(507, "no_space", "作品所在盘空间不够了，先停在这里。") from exc
                if _is_disconnect(exc):
                    raise TakeAssetsError(409, "workspace_offline", "作品所在的盘断开了，插回后再试。") from exc
                raise TakeAssetsError(503, "take_failed", "放进作品时没成功，归档的原片没有动。") from exc
            _verify_copied_file(src, dest, entry["sha256"], entry["size"])

        comp_entry: JsonRecord = {
            "assetId": aid,
            "path": entry["rel_path"],
            "bytes": entry["size"],
            "sha256": entry["sha256"],
            "how": how,
        }
        if is_preexisting:
            comp_entry["preexisting"] = True
        completed[aid] = comp_entry
        journal["completed"] = completed
        journal["updated_at"] = now_iso()
        _save_json(journal_file, journal)
        if _after_copy_hook is not None:
            _after_copy_hook(aid, dest)

    # Update ai-analysis/material-usage.json idempotently by receipt_id.
    added_at = journal["added_at"]
    existed_before, usage_doc = project_usage.load_material_usage(workspace)
    items_by_id: dict[str, JsonRecord] = {item["assetId"]: item for item in usage_doc["items"]}
    added_ranges_by_asset: dict[str, list[dict[str, int]]] = dict(journal.get("added_ranges_by_asset") or {})
    usage_changed = False

    for entry in planned_items:
        aid = entry["asset_id"]
        incoming_ranges = list(entry.get("ranges") or [])
        existing = items_by_id.get(aid)
        if existing is None:
            new_item = {
                "relPath": entry["rel_path"],
                "assetId": aid,
                "sha256": entry["sha256"],
                "size": entry["size"],
                "ranges": incoming_ranges,
                "receiptIds": [receipt_id],
                "addedAt": added_at,
            }
            usage_doc["items"].append(new_item)
            items_by_id[aid] = new_item
            added_ranges_by_asset[aid] = incoming_ranges
            usage_changed = True
        else:
            if receipt_id not in existing["receiptIds"]:
                merged, newly_added = _merge_ranges(existing["ranges"], incoming_ranges)
                existing["ranges"] = merged
                existing["receiptIds"].append(receipt_id)
                added_ranges_by_asset[aid] = newly_added
                usage_changed = True

    if usage_changed or not existed_before:
        # Persist newly added ranges to journal BEFORE mutating material-usage.json so crash-cancel can revert them.
        journal["added_ranges_by_asset"] = added_ranges_by_asset
        journal["updated_at"] = now_iso()
        _save_json(journal_file, journal)
        usage_doc["revision"] = int(usage_doc["revision"]) + 1
        usage_doc["updated_at"] = added_at
        try:
            _save_json(workspace / project_usage.MATERIAL_USAGE_RELPATH, usage_doc)
        except PermissionError as exc:
            raise TakeAssetsError(403, "permission_denied", "没有写入作品目录的权限。") from exc
        except OSError as exc:
            if exc.errno == errno.ENOSPC:
                raise TakeAssetsError(507, "no_space", "作品所在盘空间不够了，先停在这里。") from exc
            if _is_disconnect(exc):
                raise TakeAssetsError(409, "workspace_offline", "作品所在的盘断开了，插回后再试。") from exc
            raise TakeAssetsError(503, "take_failed", "写作品素材记录时没成功，归档的原片没有动。") from exc
    usage_revision = int(usage_doc["revision"])
    journal["usage_revision"] = usage_revision
    journal["usage_updated"] = True
    journal["added_ranges_by_asset"] = added_ranges_by_asset
    _save_json(journal_file, journal)

    # Update asset library index usage.added idempotently.
    index_revision = _update_index_added(
        app,
        project_id=project_id,
        title=title,
        receipt_id=receipt_id,
        added_at=added_at,
        entries=planned_items,
    )
    journal["index_revision"] = index_revision
    journal["index_updated"] = True

    copies = [completed[entry["asset_id"]] for entry in planned_items if entry["action"] == "copy" and entry["asset_id"] in completed]
    result = {
        "receiptId": receipt_id,
        "projectId": project_id,
        "title": title,
        "revision": usage_revision,
        "copies": copies,
        "skipped": skipped,
    }
    receipt = {
        "schema_version": 1,
        "receipt_id": receipt_id,
        "key": journal["key"],
        "ask_id": journal.get("ask_id"),
        "project_id": project_id,
        "title": title,
        "workspace_path": str(workspace),
        "usage_revision": usage_revision,
        "usage_existed_before": bool(journal.get("usage_existed_before")),
        "created_work": bool(journal.get("created_work")),
        "created_work_baseline": journal.get("created_work_baseline"),
        "copies": copies,
        "skipped": skipped,
        "items": [
            {"assetId": entry["asset_id"], "path": entry["rel_path"], "sha256": entry["sha256"]}
            for entry in planned_items
        ],
        "added_ranges_by_asset": added_ranges_by_asset,
        "added_at": added_at,
        "created_at": now_iso(),
    }
    receipt["digest"] = _receipt_digest(receipt)
    _save_immutable_receipt(_receipt_path(app, receipt_id), receipt)

    journal["state"] = "done"
    journal["result"] = result
    journal["updated_at"] = now_iso()
    _save_json(journal_file, journal)
    return deepcopy(result)


def _is_receipt_undone(app: StudioApplication, receipt_id: str | None) -> bool:
    if not isinstance(receipt_id, str) or not _SAFE_ID_RE.fullmatch(receipt_id):
        return False
    undo_file = _undo_path(app, receipt_id)
    if not (undo_file.exists() or undo_file.is_symlink()):
        return False
    undo_state = _read_json_strict(undo_file, error_code="receipt_unreadable", error_message="撤回记录读不到，先没动。")
    return undo_state.get("phase") == "undone"


def take_assets(
    app: StudioApplication,
    project_id: str,
    items: list[JsonRecord],
    *,
    key: str,
    ask_id: str | None = None,
    _after_copy_hook: Callable[[str, Path], None] | None = None,
    _disk_usage: Callable[[Path], DiskUsage] | None = None,
) -> JsonRecord:
    """Place archived/local assets into a work's unclassified directory idempotently."""
    clean_key = _validate_key(key)
    if not isinstance(project_id, str) or not project_id.strip():
        raise TakeAssetsError(422, "invalid_request", "请先选择要放进哪件作品。")
    clean_pid = project_id.strip()
    normalized_items = _normalize_items(items)
    request_digest = stable_json_hash({"project_id": clean_pid, "items": normalized_items})

    with _state_lock(app):
        attempt = 1
        journal_file = _journal_path(app, clean_key)
        if journal_file.exists() or journal_file.is_symlink():
            journal = _read_json_strict(journal_file, error_code="journal_unreadable", error_message="上次放入记录读不到，先没动。")
            j_state = journal.get("state")
            is_undone = j_state == "done" and _is_receipt_undone(app, journal.get("receipt_id"))
            is_cancelled = j_state == "cancelled"
            if is_undone or is_cancelled:
                # Previous receipt with this key was already undone or cancelled; start a fresh attempt.
                attempt = int(journal.get("attempt") or 1) + 1
            else:
                if journal.get("request_digest") != request_digest:
                    raise TakeAssetsError(409, "key_conflict", "这个操作编号已经用在别的内容上了。")
                if j_state == "done" and isinstance(journal.get("result"), dict):
                    return deepcopy(journal["result"])
                return _execute_take(
                    app,
                    journal,
                    journal_file,
                    _after_copy_hook=_after_copy_hook,
                    _disk_usage=_disk_usage,
                )

        project = _get_project(app, clean_pid)
        title = str(project.get("title") or project.get("name") or "未命名作品")
        workspace = _resolve_workspace(app, project, create_if_missing=True)
        local_root = _resolve_media_root(app)

        # Read material-usage.json strictly before touching any files or index.
        existed_before, usage_doc = project_usage.load_material_usage(workspace)
        existing_by_id = {item["assetId"]: item for item in usage_doc["items"]}
        occupied = {item["relPath"].casefold() for item in usage_doc["items"]}

        # Read asset index strictly and verify every source we need to copy.
        _, index = _load_index_strict(app)
        planned_items: list[JsonRecord] = []
        for req in normalized_items:
            req_id = req["assetId"]
            asset = asset_library_index.get_asset(index, req_id)
            if asset is None:
                raise TakeAssetsError(404, "asset_not_found", "没找到这份素材。")
            canonical_id = str(asset["asset_id"])
            latest = asset["versions"][-1]
            expected_sha = str(latest["sha256"])
            expected_size = int(latest["size"])

            existing_entry = existing_by_id.get(canonical_id)
            if existing_entry is not None and (workspace / existing_entry["relPath"]).is_file():
                planned_items.append({
                    "asset_id": canonical_id,
                    "action": "skip",
                    "why": "作品里已经有了",
                    "rel_path": existing_entry["relPath"],
                    "sha256": existing_entry["sha256"],
                    "size": int(existing_entry.get("size", expected_size)),
                    "ranges": req["ranges"],
                })
                continue

            src_path, canonical_rel, verified_sha, verified_size = _locate_verified_source(
                app, asset, local_root, index=index
            )
            if existing_entry is not None:
                rel_path = existing_entry["relPath"]
                preexisting = False
            else:
                rel_path, preexisting = _target_rel_path(canonical_rel, canonical_id, workspace, verified_sha, occupied)
            occupied.add(rel_path.casefold())
            planned_item: JsonRecord = {
                "asset_id": canonical_id,
                "action": "copy",
                "source_path": str(src_path),
                "rel_path": rel_path,
                "sha256": verified_sha,
                "size": verified_size,
                "ranges": req["ranges"],
            }
            if preexisting:
                planned_item["preexisting"] = True
            planned_items.append(planned_item)

        # Detect if this work was freshly created by new_work and untouched.
        created_work = False
        created_work_baseline: JsonRecord | None = None
        marker_path = _created_work_path(app, clean_pid)
        if marker_path.is_file() and not existed_before:
            try:
                marker = _read_json_strict(marker_path, error_code="state_unavailable", error_message="读取作品标记失败。")
            except TakeAssetsError:
                marker = None
            if marker and _check_new_work_untouched(app, clean_pid, workspace, marker):
                created_work = True
                created_work_baseline = marker

        if attempt <= 1:
            receipt_id = f"take-{stable_json_hash([clean_pid, clean_key, request_digest])[:20]}"
        else:
            receipt_id = f"take-{stable_json_hash([clean_pid, clean_key, request_digest, attempt])[:20]}"
        added_at = now_iso()
        journal = {
            "schema_version": 1,
            "state": "in_progress",
            "attempt": attempt,
            "receipt_id": receipt_id,
            "key": clean_key,
            "ask_id": ask_id,
            "project_id": clean_pid,
            "title": title,
            "workspace_path": str(workspace),
            "request_digest": request_digest,
            "usage_existed_before": existed_before,
            "created_work": created_work,
            "created_work_baseline": created_work_baseline,
            "planned_items": planned_items,
            "completed": {},
            "skipped": [],
            "usage_updated": False,
            "index_updated": False,
            "added_ranges_by_asset": {},
            "added_at": added_at,
            "updated_at": added_at,
        }
        # Persist journal BEFORE modifying any media file, manifest, or index.
        _save_json(journal_file, journal)

        return _execute_take(
            app,
            journal,
            journal_file,
            _after_copy_hook=_after_copy_hook,
            _disk_usage=_disk_usage,
        )


def _plan_and_delete_copies(
    workspace: Path,
    inbox_root: Path,
    copies: list[JsonRecord],
) -> tuple[list[JsonRecord], list[JsonRecord], set[str]]:
    removed: list[JsonRecord] = []
    kept: list[JsonRecord] = []
    kept_ids: set[str] = set()
    to_delete: list[tuple[JsonRecord, Path]] = []

    for copy_item in copies:
        rel = str(copy_item["path"])
        if copy_item.get("preexisting"):
            kept.append({"assetId": copy_item["assetId"], "path": rel, "why": "preexisting"})
            continue
        target = workspace / rel
        if target.is_symlink():
            kept.append({"assetId": copy_item["assetId"], "path": rel, "why": "modified"})
            kept_ids.add(copy_item["assetId"])
            continue
        if not target.exists():
            continue
        resolved = target.resolve()
        if not path_inside(resolved, inbox_root) or not target.is_file():
            kept.append({"assetId": copy_item["assetId"], "path": rel, "why": "modified"})
            kept_ids.add(copy_item["assetId"])
            continue
        try:
            st = target.stat()
            same = st.st_size == int(copy_item["bytes"]) and file_sha256(resolved) == copy_item["sha256"]
        except OSError as exc:
            raise TakeAssetsError(503, "usage_unreadable", "核对作品里的素材文件失败，先没动。") from exc
        if same:
            to_delete.append((copy_item, resolved))
        else:
            kept.append({"assetId": copy_item["assetId"], "path": rel, "why": "modified"})
            kept_ids.add(copy_item["assetId"])

    for copy_item, resolved in to_delete:
        try:
            resolved.unlink(missing_ok=True)
        except PermissionError as exc:
            raise TakeAssetsError(403, "permission_denied", "没有删除作品里素材文件的权限。") from exc
        except OSError as exc:
            raise TakeAssetsError(503, "undo_failed", "撤回素材文件没有完成，请检查后再试。") from exc
        _remove_empty_parents(resolved.parent, inbox_root)
        removed.append({"assetId": copy_item["assetId"], "path": copy_item["path"]})
    return removed, kept, kept_ids


def _remove_usage_entries(
    workspace: Path,
    receipt_id: str,
    usage_existed: bool,
    usage_doc: JsonRecord,
    *,
    added_ranges_map: dict[str, list[dict[str, int]]],
    kept_ids: set[str],
    usage_existed_before: bool,
) -> list[JsonRecord]:
    new_items: list[JsonRecord] = []
    usage_changed = False
    for item in usage_doc["items"]:
        aid = item["assetId"]
        if receipt_id not in item["receiptIds"]:
            new_items.append(item)
            continue
        usage_changed = True
        remaining_receipts = [rid for rid in item["receiptIds"] if rid != receipt_id]
        if not remaining_receipts and aid not in kept_ids:
            continue
        removed_keys = {(r["startMs"], r["endMs"]) for r in (added_ranges_map.get(aid) or [])}
        updated_item = deepcopy(item)
        updated_item["receiptIds"] = remaining_receipts
        if removed_keys and aid not in kept_ids:
            updated_item["ranges"] = [
                r for r in updated_item["ranges"] if (r["startMs"], r["endMs"]) not in removed_keys
            ]
        new_items.append(updated_item)

    usage_path = workspace / project_usage.MATERIAL_USAGE_RELPATH
    if usage_changed and usage_existed:
        if not new_items and not usage_existed_before:
            usage_path.unlink(missing_ok=True)
        else:
            usage_doc["items"] = new_items
            usage_doc["revision"] = int(usage_doc["revision"]) + 1
            usage_doc["updated_at"] = now_iso()
            _save_json(usage_path, usage_doc)
    return new_items


def _finish_created_work_cleanup(
    app: StudioApplication,
    project_id: str,
    baseline: JsonRecord | None = None,
) -> str | None:
    """Finish cleaning up a created work after a crash between delete_projects, rmtree, and dismiss."""
    marker_path = _created_work_path(app, project_id)
    marker: JsonRecord | None = None
    if marker_path.is_file():
        try:
            marker = _read_json_strict(marker_path, error_code="state_unavailable", error_message="读取作品标记失败。")
        except TakeAssetsError:
            marker = None
    if not isinstance(marker, dict) or not marker.get("deleting_created_work"):
        return None
    eff_baseline = marker if isinstance(marker.get("initial_files"), dict) else baseline
    if not isinstance(eff_baseline, dict):
        return None
    ws_raw = str(eff_baseline.get("workspace_path") or "")
    if not ws_raw:
        return None
    workspace = Path(ws_raw)
    if _is_external_volume_missing(workspace):
        raise TakeAssetsError(409, "workspace_offline", "作品所在的盘没插上，先插回再操作。")
    media_root = Path(str(eff_baseline.get("media_root") or _resolve_media_root(app))).resolve()
    projects_root = project_bootstrap.project_workspace_root(media_root)
    if workspace.exists() or workspace.is_symlink():
        if workspace.is_symlink() or not path_inside(workspace.resolve(), projects_root):
            return None
        initial_files = eff_baseline.get("initial_files")
        if not isinstance(initial_files, dict):
            return None
        current_files = _snapshot_workspace_state(workspace)
        if not all(initial_files.get(rel) == meta for rel, meta in current_files.items()):
            return None
        shutil.rmtree(workspace)
        _remove_empty_parents(workspace.parent, projects_root)
    store = getattr(app, "store", None)
    if store is not None and hasattr(store, "deleted_projects") and hasattr(store, "dismiss_deleted_project"):
        try:
            deleted_list = store.deleted_projects()
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as exc:
            _LOGGER.warning(
                "take_assets cleanup deleted list unreadable: project=%s error=%s",
                project_id,
                type(exc).__name__,
            )
            raise TakeAssetsError(503, "state_unavailable", "暂时无法读取已删除作品列表，稍后再试。") from exc
        for d in deleted_list:
            if isinstance(d, dict) and d.get("id") == project_id:
                store.dismiss_deleted_project(project_id, expected_revision=d.get("revision"))
                break
    marker_path.unlink(missing_ok=True)
    return project_id


def _maybe_remove_created_work(
    app: StudioApplication,
    project_id: str,
    workspace: Path,
    baseline: JsonRecord | None,
) -> str | None:
    if not _check_new_work_untouched(app, project_id, workspace, baseline):
        return None
    try:
        project = _get_project(app, project_id)
    except TakeAssetsError as exc:
        if exc.code == "project_not_found":
            return _finish_created_work_cleanup(app, project_id, baseline)
        return None
    media_root = Path(str((baseline or {}).get("media_root") or _resolve_media_root(app))).resolve()
    projects_root = project_bootstrap.project_workspace_root(media_root)
    if not path_inside(workspace, projects_root) or workspace.is_symlink():
        return None
    marker_path = _created_work_path(app, project_id)
    marker_to_save = dict(baseline) if isinstance(baseline, dict) else {}
    marker_to_save["deleting_created_work"] = True
    _save_json(marker_path, marker_to_save)

    store = app.store
    deleted_rev: JsonValue = None
    if hasattr(store, "delete_projects"):
        current_rev = project.get("revision")
        deleted = store.delete_projects(
            [project_id],
            expected_revisions={project_id: current_rev},
            move_folders=False,
        )
        if isinstance(deleted, dict) and deleted.get("failed"):
            marker_to_save["deleting_created_work"] = False
            _save_json(marker_path, marker_to_save)
            return None
        if isinstance(deleted, dict):
            deleted_rev = ((deleted.get("undo") or {}).get("expected_revisions") or {}).get(project_id)
    shutil.rmtree(workspace)
    _remove_empty_parents(workspace.parent, projects_root)
    if hasattr(store, "dismiss_deleted_project") and deleted_rev is not None:
        store.dismiss_deleted_project(project_id, expected_revision=deleted_rev)
    marker_path.unlink(missing_ok=True)
    return project_id


def _remove_created_work_if_untouched(app: StudioApplication, project_id: str) -> str | None:
    if not isinstance(project_id, str) or not _SAFE_ID_RE.fullmatch(project_id):
        return None
    with _state_lock(app):
        marker_path = _created_work_path(app, project_id)
        if not marker_path.is_file():
            return None
        try:
            baseline = _read_json_strict(marker_path, error_code="state_unavailable", error_message="读取作品标记失败。")
        except TakeAssetsError:
            return None
        try:
            project = _get_project(app, project_id)
            workspace = _resolve_workspace(app, project, create_if_missing=False)
        except TakeAssetsError as exc:
            if exc.code == "project_not_found":
                return _finish_created_work_cleanup(app, project_id, baseline)
            return None
        return _maybe_remove_created_work(app, project_id, workspace, baseline)


def _copies_to_cancel(workspace: Path, journal: JsonRecord) -> list[JsonRecord]:
    """Return completed copies plus any planned non-preexisting copy already on disk matching size & sha256."""
    inbox_root = (workspace / PROJECT_INBOX_DIR).resolve()
    result: list[JsonRecord] = []
    seen_ids: set[str] = set()
    for c in (journal.get("completed") or {}).values():
        if isinstance(c, dict) and c.get("assetId") and c.get("path") and c.get("sha256"):
            result.append(c)
            seen_ids.add(str(c["assetId"]))
    for entry in journal.get("planned_items") or []:
        if not isinstance(entry, dict) or entry.get("action") != "copy" or entry.get("preexisting"):
            continue
        aid = str(entry.get("asset_id") or "")
        rel = str(entry.get("rel_path") or "")
        expected_sha = str(entry.get("sha256") or "")
        expected_size = int(entry.get("size") or 0)
        if not aid or not rel or not expected_sha or aid in seen_ids:
            continue
        target = workspace / rel
        if target.is_symlink() or not target.is_file():
            continue
        try:
            resolved = target.resolve()
            if not path_inside(resolved, inbox_root):
                continue
            st = target.stat()
            if st.st_size == expected_size and file_sha256(resolved) == expected_sha:
                result.append({
                    "assetId": aid,
                    "path": rel,
                    "bytes": expected_size,
                    "sha256": expected_sha,
                })
                seen_ids.add(aid)
        except OSError:
            continue
    return result


def _check_take_undo_allowed(app: StudioApplication, *, receipt_id: str | None = None, key: str | None = None) -> None:
    """Read-only preflight check: raise 409 in_use before deleting any files across a multi-album undo."""
    if receipt_id:
        if not isinstance(receipt_id, str) or not _SAFE_ID_RE.fullmatch(receipt_id):
            raise TakeAssetsError(422, "invalid_request", "放入记录编号无效。")
        if _is_receipt_undone(app, receipt_id):
            return
        receipt = _load_receipt(app, receipt_id)
        project_id = str(receipt["project_id"])
        try:
            project = _get_project(app, project_id)
        except TakeAssetsError as exc:
            if exc.code == "project_not_found":
                return
            raise
        workspace = _resolve_workspace(app, project, create_if_missing=False)
        _check_work_items_in_use(app, workspace, project_id, list(receipt.get("items") or []))
        return
    if key:
        clean_key = _validate_key(key)
        journal_file = _journal_path(app, clean_key)
        if not (journal_file.exists() or journal_file.is_symlink()):
            return
        journal = _read_json_strict(journal_file, error_code="journal_unreadable", error_message="上次放入记录读不到，先没动。")
        if journal.get("state") == "cancelled":
            return
        if journal.get("state") == "done":
            _check_take_undo_allowed(app, receipt_id=journal.get("receipt_id"))
            return
        project_id = str(journal["project_id"])
        try:
            project = _get_project(app, project_id)
        except TakeAssetsError as exc:
            if exc.code == "project_not_found":
                return
            raise
        workspace = _resolve_workspace(app, project, create_if_missing=False)
        check_items = [
            {"assetId": c["assetId"], "path": c["path"], "sha256": c["sha256"]}
            for c in _copies_to_cancel(workspace, journal)
        ]
        _check_work_items_in_use(app, workspace, project_id, check_items)


def cancel_take(app: StudioApplication, key: str) -> JsonRecord:
    """Cancel an interrupted take by journal key, removing only fingerprint-verified copies."""
    clean_key = _validate_key(key)
    delegate_receipt_id: str | None = None
    with _state_lock(app):
        journal_file = _journal_path(app, clean_key)
        if not (journal_file.exists() or journal_file.is_symlink()):
            return {
                "key": clean_key,
                "cancelled": False,
                "alreadyCancelled": False,
                "removed": [],
                "kept": [],
                "removedWork": None,
            }
        journal = _read_json_strict(journal_file, error_code="journal_unreadable", error_message="上次放入记录读不到，先没动。")
        j_state = journal.get("state")
        if j_state == "cancelled":
            return {
                "key": clean_key,
                "cancelled": True,
                "alreadyCancelled": True,
                "removed": [],
                "kept": [],
                "removedWork": None,
            }
        if j_state == "done":
            delegate_receipt_id = str(journal.get("receipt_id") or "")
        else:
            project_id = str(journal["project_id"])
            receipt_id = str(journal["receipt_id"])
            try:
                project = _get_project(app, project_id)
            except TakeAssetsError as exc:
                if exc.code != "project_not_found":
                    raise
                removed_work = (
                    _finish_created_work_cleanup(app, project_id, journal.get("created_work_baseline"))
                    if journal.get("created_work")
                    else None
                )
                _remove_index_added(app, project_id=project_id, receipt_id=receipt_id)
                journal["state"] = "cancelled"
                journal["cancelled_at"] = now_iso()
                journal["cancel_result"] = {
                    "removed": [],
                    "kept": [],
                    "removedWork": removed_work,
                }
                journal["updated_at"] = now_iso()
                _save_json(journal_file, journal)
                return {
                    "key": clean_key,
                    "cancelled": True,
                    "alreadyCancelled": False,
                    "removed": [],
                    "kept": [],
                    "removedWork": removed_work,
                }
            workspace = _resolve_workspace(app, project, create_if_missing=False)
            inbox_root = (workspace / PROJECT_INBOX_DIR).resolve()

            usage_existed, usage_doc = project_usage.load_material_usage(workspace)
            candidate_copies = _copies_to_cancel(workspace, journal)
            _check_work_items_in_use(app, workspace, project_id, candidate_copies)

            removed, kept, kept_ids = _plan_and_delete_copies(workspace, inbox_root, candidate_copies)
            new_items = _remove_usage_entries(
                workspace,
                receipt_id,
                usage_existed,
                usage_doc,
                added_ranges_map=dict(journal.get("added_ranges_by_asset") or {}),
                kept_ids=kept_ids,
                usage_existed_before=bool(journal.get("usage_existed_before")),
            )
            _remove_index_added(app, project_id=project_id, receipt_id=receipt_id)

            removed_work = None
            if journal.get("created_work") and not kept and not new_items:
                removed_work = _maybe_remove_created_work(
                    app, project_id, workspace, journal.get("created_work_baseline")
                )

            journal["state"] = "cancelled"
            journal["cancelled_at"] = now_iso()
            journal["cancel_result"] = {
                "removed": removed,
                "kept": kept,
                "removedWork": removed_work,
            }
            journal["updated_at"] = now_iso()
            _save_json(journal_file, journal)
            return {
                "key": clean_key,
                "cancelled": True,
                "alreadyCancelled": False,
                "removed": removed,
                "kept": kept,
                "removedWork": removed_work,
            }

    undone = undo_take(app, delegate_receipt_id)
    return {
        "key": clean_key,
        "cancelled": True,
        "alreadyCancelled": bool(undone.get("alreadyUndone")),
        "removed": undone["removed"],
        "kept": undone["kept"],
        "removedWork": undone.get("removedWork"),
    }


def undo_take(app: StudioApplication, receipt_id: str) -> JsonRecord:
    """Safely withdraw files, manifest entries, and index records from one take receipt."""
    if not isinstance(receipt_id, str) or not _SAFE_ID_RE.fullmatch(receipt_id):
        raise TakeAssetsError(422, "invalid_request", "放入记录编号无效。")

    with _state_lock(app):
        undo_file = _undo_path(app, receipt_id)
        if undo_file.exists() or undo_file.is_symlink():
            undo_state = _read_json_strict(undo_file, error_code="receipt_unreadable", error_message="撤回记录读不到，先没动。")
            if undo_state.get("phase") == "undone":
                return {
                    "receiptId": receipt_id,
                    "projectId": undo_state.get("project_id", ""),
                    "alreadyUndone": True,
                    "removed": [],
                    "kept": [],
                    "removedWork": None,
                }

        receipt = _load_receipt(app, receipt_id)
        project_id = str(receipt["project_id"])
        try:
            project = _get_project(app, project_id)
        except TakeAssetsError as exc:
            if exc.code != "project_not_found":
                raise
            removed_work = (
                _finish_created_work_cleanup(app, project_id, receipt.get("created_work_baseline"))
                if receipt.get("created_work")
                else None
            )
            _remove_index_added(app, project_id=project_id, receipt_id=receipt_id)
            undo_state = {
                "schema_version": 1,
                "receipt_id": receipt_id,
                "project_id": project_id,
                "phase": "undone",
                "removed": [],
                "kept": [],
                "removed_work": removed_work,
                "undone_at": now_iso(),
            }
            _save_json(undo_file, undo_state)
            return {
                "receiptId": receipt_id,
                "projectId": project_id,
                "alreadyUndone": False,
                "removed": [],
                "kept": [],
                "removedWork": removed_work,
            }
        workspace = _resolve_workspace(app, project, create_if_missing=False)
        inbox_root = (workspace / PROJECT_INBOX_DIR).resolve()

        # Validate material-usage.json before touching anything.
        usage_existed, usage_doc = project_usage.load_material_usage(workspace)

        # Refuse if the work already picked any asset from this receipt into shots or EDL.
        _check_work_items_in_use(app, workspace, project_id, list(receipt.get("items") or []))

        removed, kept, kept_ids = _plan_and_delete_copies(
            workspace, inbox_root, list(receipt.get("copies") or [])
        )
        new_items = _remove_usage_entries(
            workspace,
            receipt_id,
            usage_existed,
            usage_doc,
            added_ranges_map=dict(receipt.get("added_ranges_by_asset") or {}),
            kept_ids=kept_ids,
            usage_existed_before=bool(receipt.get("usage_existed_before")),
        )

        # Withdraw this receipt's records from the asset library index usage.added.
        _remove_index_added(app, project_id=project_id, receipt_id=receipt_id)

        # If this receipt targeted a freshly created empty work and nothing was touched, clean it up.
        removed_work = None
        if receipt.get("created_work") and not kept and not new_items:
            removed_work = _maybe_remove_created_work(
                app, project_id, workspace, receipt.get("created_work_baseline")
            )

        undo_state = {
            "schema_version": 1,
            "receipt_id": receipt_id,
            "project_id": project_id,
            "phase": "undone",
            "removed": removed,
            "kept": kept,
            "removed_work": removed_work,
            "undone_at": now_iso(),
        }
        _save_json(undo_file, undo_state)
        return {
            "receiptId": receipt_id,
            "projectId": project_id,
            "alreadyUndone": False,
            "removed": removed,
            "kept": kept,
            "removedWork": removed_work,
        }


def _handle_take(ctx: RequestContext, op: str, value: JsonRecord) -> tuple[int, JsonRecord]:
    try:
        if op == "footage.take":
            data = take_assets(
                ctx.app,
                value["projectId"],
                value["items"],
                key=value["key"],
                ask_id=value.get("askId"),
            )
            return 200, {"ok": True, "data": data}
        if op == "footage.take.undo":
            data = undo_take(ctx.app, value["receiptId"])
            return 200, {"ok": True, "data": data}
        return 404, {"ok": False, "error": {"code": "route_not_found", "message": "接口不存在"}}
    except TakeAssetsError as exc:
        return exc.status, {"ok": False, "error": {"code": exc.code, "message": exc.message}}
    except project_usage.UsageUnreadable as exc:
        return exc.status, {"ok": False, "error": {"code": exc.code, "message": exc.message}}
    except PermissionError:
        return 403, {"ok": False, "error": {"code": "permission_denied", "message": "没有读写作品目录的权限。"}}
    except OSError as exc:
        if exc.errno == errno.ENOSPC:
            return 507, {"ok": False, "error": {"code": "no_space", "message": "作品所在盘空间不够了。"}}
        return 503, {"ok": False, "error": {"code": "take_failed", "message": "这次操作暂时没有完成，原来的素材没有动。"}}


def footage_bindings():
    """Register footage.take and footage.take.undo (free, no approval required)."""
    text = {"type": "string", "minLength": 1, "maxLength": 256}
    nullable_text = {"type": ["string", "null"]}
    integer = {"type": "integer", "minimum": 0}
    revision = {"type": ["integer", "string"]}
    failure = {"type": "object", "required": ["ok", "error"], "properties": {"ok": {"const": False}}}

    def ok(*names: str) -> JsonRecord:
        return {
            "type": "object",
            "required": ["ok", "data"],
            "properties": {"ok": {"const": True}, "data": {"type": "object", "required": list(names)}},
        }

    range_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["startMs", "endMs"],
        "properties": {"startMs": integer, "endMs": {"type": "integer", "minimum": 1}},
    }
    item_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["assetId"],
        "properties": {
            "assetId": text,
            "ranges": {"type": "array", "items": range_schema},
        },
    }

    yield {
        "op": "footage.take",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": True,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId", "items", "key"],
            "properties": {
                "projectId": text,
                "items": {"type": "array", "minItems": 1, "items": item_schema},
                "key": {"type": "string", "minLength": 1, "maxLength": 200},
                "askId": nullable_text,
                "revision": revision,
            },
        },
        "responses": {
            "200": ok("receiptId", "projectId", "title", "revision", "copies", "skipped"),
            **{code: failure for code in ("400", "403", "404", "409", "422", "503", "507")},
        },
    }, _handle_take

    yield {
        "op": "footage.take.undo",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["receiptId"],
            "properties": {
                "receiptId": text,
                "key": {"type": "string", "minLength": 1, "maxLength": 200},
                "revision": revision,
            },
        },
        "responses": {
            "200": ok("receiptId", "projectId", "alreadyUndone", "removed", "kept"),
            **{code: failure for code in ("400", "403", "404", "409", "422", "503")},
        },
    }, _handle_take


__all__ = [
    "TakeAssetsError",
    "cancel_take",
    "footage_bindings",
    "new_work",
    "take_assets",
    "undo_take",
]

"""Source health check, atomic relinking with backup/rollback, and reopen verification."""
from __future__ import annotations

from datetime import datetime, timezone
import errno
from fractions import Fraction
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import stat
import subprocess
import time
from typing import Any

from atomic_write import atomic_write_bytes, atomic_write_text, write_json_atomic
from creative.review_output_video import parse_volumedetect
from intake import project_usage
from media import file_sha256
from pipeline.shot_segments import _EXCLUDED_DIR_NAMES as _SHOT_EXCLUDED_DIRS, cached_sha256, scan_workspace_files

from ..interface import BackendError
from . import concat_adapter, kdenlive_adapter, kdenlive_readback
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Mapping, Sequence
    from scripts.json_types import JsonRecord, JsonValue

_CONCAT_EDITORS = frozenset({"concat"})
_KDENLIVE_EDITORS = frozenset({"kdenlive", "otio_kdenlive"})
_SKIP_DIRS = _SHOT_EXCLUDED_DIRS | frozenset({"concat-project", "cache", "__pycache__"})
_BACKUP_PREFIX = "before-relink-"
_MAX_BACKUPS = 3


class RelinkError(RuntimeError):
    """Structured error for source checks, relinking, and reopen verification."""

    def __init__(self, status: int, code: str, message: str, *, details: JsonRecord | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details or {}


def _normalize_editor(editor: str) -> str:
    value = str(editor or "").strip().lower()
    if value in _CONCAT_EDITORS:
        return "concat"
    if value in _KDENLIVE_EDITORS:
        return "kdenlive"
    raise RelinkError(503, "project_unreadable", "不认识的剪辑器类型，先没动")


def _is_external_volume_missing(path: Path) -> bool:
    parts = path.parts
    if len(parts) < 3 or parts[0] != "/" or parts[1] != "Volumes":
        return False
    vol_root = Path(parts[0], parts[1], parts[2])
    try:
        return not vol_root.is_dir()
    except OSError:
        return True


def _ensure_workspace_readable(workspace: Path) -> Path:
    ws = Path(workspace).expanduser()
    try:
        st = ws.stat()
    except FileNotFoundError as exc:
        if _is_external_volume_missing(ws):
            raise RelinkError(503, "project_unreadable", "作品所在外接盘没插，先没动") from exc
        raise RelinkError(503, "project_unreadable", "作品目录读不到，先没动") from exc
    except OSError as exc:
        raise RelinkError(503, "project_unreadable", "作品目录读不到，先没动") from exc
    if not stat.S_ISDIR(st.st_mode):
        raise RelinkError(503, "project_unreadable", "作品目录位置不对，先没动")
    try:
        os.listdir(ws)
    except OSError as exc:
        raise RelinkError(503, "project_unreadable", "作品目录读不到，先没动") from exc
    return ws.resolve()


def _load_usage_strict(workspace: Path) -> tuple[bool, JsonRecord]:
    try:
        return project_usage.load_material_usage(workspace)
    except project_usage.UsageUnreadable as exc:
        raise RelinkError(503, "project_unreadable", "作品素材清单读不到，先没动") from exc


def _stat_file(path: Path) -> tuple[str, os.stat_result | None]:
    """Return ('ok', stat_result) or ('missing', None); raise RelinkError if unreadable."""
    try:
        st = path.lstat()
    except FileNotFoundError:
        if _is_external_volume_missing(path):
            raise RelinkError(503, "project_unreadable", "素材所在外接盘没插，先没动")
        return "missing", None
    except OSError as exc:
        raise RelinkError(503, "project_unreadable", "素材文件读不到，先没动") from exc
    if stat.S_ISLNK(st.st_mode):
        # Follow symlink safely; broken symlink counts as missing.
        try:
            target_st = path.stat()
        except FileNotFoundError:
            return "missing", None
        except OSError as exc:
            raise RelinkError(503, "project_unreadable", "素材文件读不到，先没动") from exc
        if not stat.S_ISREG(target_st.st_mode):
            raise RelinkError(503, "project_unreadable", "素材位置不是正常文件，先没动")
        return "ok", target_st
    if not stat.S_ISREG(st.st_mode):
        raise RelinkError(503, "project_unreadable", "素材位置不是正常文件，先没动")
    return "ok", st


def _stat_and_hash(path: Path) -> tuple[str, str]:
    """Return (state, sha256) where state is 'ok', 'missing', or raise RelinkError if unreadable."""
    state, _ = _stat_file(path)
    if state != "ok":
        return state, ""
    try:
        return "ok", file_sha256(path)
    except FileNotFoundError:
        return "missing", ""
    except OSError as exc:
        raise RelinkError(503, "project_unreadable", "素材文件读不到，先没动") from exc


def _usage_lookup(workspace: Path, usage_doc: JsonRecord) -> tuple[JsonRecord, JsonRecord]:
    by_path: dict[Path, dict[str, Any]] = {}
    by_name: dict[str, list[dict[str, Any]]] = {}
    for item in usage_doc.get("items") or []:
        rel = item.get("relPath")
        if not isinstance(rel, str) or not rel:
            continue
        full = (workspace / rel).resolve()
        by_path[full] = item
        by_name.setdefault(Path(rel).name, []).append(item)
    return by_path, by_name


def _search_moved_sources(
    workspace: Path,
    need_search: list[tuple[JsonRecord, str | None, str, int | None]],
) -> JsonRecord:
    """Find moved files using shot_segments' size-grouped scan and cached SHA-256."""
    results: dict[tuple[str, int | None], list[Path]] = {}
    if not need_search:
        return results
    by_size, all_files = scan_workspace_files(
        workspace,
        exclude_dir_names=_SKIP_DIRS,
        exclude_dir_prefixes=(_BACKUP_PREFIX,),
        exclude_file_suffixes=(".tmp",),
    )
    for _, _, expected_sha, expected_size in need_search:
        key = (expected_sha, expected_size)
        if key in results:
            continue
        candidates = by_size.get(expected_size, ()) if expected_size is not None else all_files
        found: list[Path] = []
        seen: set[Path] = set()
        for _, cand_path, cand_st in candidates:
            actual_sha = cached_sha256(cand_path, cand_st)
            if actual_sha == expected_sha and cand_path not in seen:
                seen.add(cand_path)
                found.append(cand_path)
        results[key] = found
    return results


def _concat_manifest_hashes(project_dir: Path, receipt: JsonRecord) -> JsonRecord:
    hashes: dict[Path, str] = {}
    manifest_raw = receipt.get("manifest")
    candidates = [project_dir / "candidate.mp4.manifest.json"]
    if isinstance(manifest_raw, str) and manifest_raw:
        candidates.insert(0, Path(manifest_raw))
    for path in candidates:
        try:
            if not path.is_file():
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, json.JSONDecodeError):
            continue
        for item in data.get("inputs") or []:
            if isinstance(item, dict) and isinstance(item.get("path"), str) and isinstance(item.get("sha256"), str):
                hashes[Path(item["path"]).expanduser().resolve()] = item["sha256"]
        break
    return hashes


def _concat_receipt_sources(receipt: JsonRecord) -> tuple[JsonRecord, JsonRecord]:
    by_id: dict[str, dict[str, Any]] = {}
    by_path: dict[Path, dict[str, Any]] = {}
    raw = receipt.get("sources")
    if not isinstance(raw, list):
        return by_id, by_path
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        sha = entry.get("sha256")
        if not isinstance(sha, str) or not sha:
            continue
        size_val = entry.get("size") if type(entry.get("size")) is int and entry["size"] >= 0 else None
        info = {"sha256": sha, "size": size_val}
        mid = entry.get("mediaId")
        if isinstance(mid, str) and mid:
            by_id[mid] = info
        path_raw = entry.get("path")
        if isinstance(path_raw, str) and path_raw:
            try:
                by_path[Path(path_raw).expanduser().resolve()] = info
            except OSError:
                pass
    return by_id, by_path


def _has_complete_sources(raw: Mapping[str, JsonValue] | Sequence[JsonValue] | None) -> bool:
    if not isinstance(raw, list) or not raw:
        return False
    for entry in raw:
        if not isinstance(entry, dict):
            return False
        if not (isinstance(entry.get("mediaId"), str) and entry["mediaId"]):
            return False
        if not (isinstance(entry.get("path"), str) and entry["path"]):
            return False
        if not (isinstance(entry.get("sha256"), str) and entry["sha256"]):
            return False
        if type(entry.get("size")) is not int or entry["size"] < 0:
            return False
    return True


def _concat_companion_paths(outer_dir: Path, receipt: JsonRecord) -> list[Path]:
    candidates = [outer_dir / concat_adapter._RECEIPT]
    manifest_raw = receipt.get("manifest")
    if isinstance(manifest_raw, str) and manifest_raw:
        candidates.append(Path(manifest_raw))
    candidates.append(outer_dir / "candidate.mp4.manifest.json")
    seen: set[Path] = set()
    result: list[Path] = []
    for cand in candidates:
        try:
            resolved = cand.expanduser().resolve()
        except OSError:
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        if resolved.is_file() and not resolved.is_symlink():
            result.append(resolved)
    return result


def _snapshot_companions(paths: list[Path]) -> list[tuple[Path, bytes]]:
    snapshots: list[tuple[Path, bytes]] = []
    for path in paths:
        try:
            snapshots.append((path, path.read_bytes()))
        except OSError as exc:
            raise RelinkError(503, "project_unreadable", "工程记录文件读不到，先没动") from exc
    return snapshots


def _restore_and_verify_companions(snapshots: list[tuple[Path, bytes]]) -> None:
    try:
        for path, raw in snapshots:
            try:
                if path.is_file() and not path.is_symlink() and path.read_bytes() == raw:
                    continue
            except OSError:
                pass
            atomic_write_bytes(path, raw)
        for path, raw in snapshots:
            if not path.is_file() or path.is_symlink() or path.read_bytes() != raw:
                raise RelinkError(503, "project_unreadable", "恢复工程记录文件时校对不一致，先没动")
    except OSError as exc:
        raise RelinkError(503, "project_unreadable", "恢复工程记录文件时没通过，先没动") from exc


def _update_concat_companions(outer_dir: Path, receipt_path: Path, companion_paths: list[Path],
                              relink_plan: list[JsonRecord]) -> None:
    by_media = {str(item["media"]): str(Path(item["to"]).expanduser().resolve()) for item in relink_plan}
    by_from: dict[str, str] = {}
    for item in relink_plan:
        old_p = str(Path(item["from"]).expanduser().resolve())
        new_p = str(Path(item["to"]).expanduser().resolve())
        by_from[old_p] = new_p

    def _remap(value: str | None) -> str | None:
        if not isinstance(value, str) or not value:
            return None
        try:
            resolved = str(Path(value).expanduser().resolve())
        except OSError:
            return None
        return by_from.get(resolved)

    for path in companion_paths:
        doc = json.loads(path.read_text(encoding="utf-8"))
        changed = False
        if path == receipt_path:
            if isinstance(doc.get("sources"), list):
                for entry in doc["sources"]:
                    if not isinstance(entry, dict):
                        continue
                    mid = entry.get("mediaId")
                    new_path = by_media.get(str(mid)) if isinstance(mid, str) and mid else None
                    if new_path is None:
                        new_path = _remap(entry.get("path"))
                    if new_path is not None and entry.get("path") != new_path:
                        entry["path"] = new_path
                        changed = True
            new_source = _remap(doc.get("source"))
            if new_source is not None and doc.get("source") != new_source:
                doc["source"] = new_source
                changed = True
            readback = doc.get("readback")
            if isinstance(readback, dict) and isinstance(readback.get("pictures"), list):
                for pic in readback["pictures"]:
                    if not isinstance(pic, dict):
                        continue
                    new_pic = _remap(pic.get("source"))
                    if new_pic is not None and pic.get("source") != new_pic:
                        pic["source"] = new_pic
                        changed = True
            if isinstance(doc.get("time_map"), list):
                for span in doc["time_map"]:
                    if not isinstance(span, dict):
                        continue
                    new_span = _remap(span.get("source_file"))
                    if new_span is not None and span.get("source_file") != new_span:
                        span["source_file"] = new_span
                        changed = True
        else:
            if isinstance(doc.get("inputs"), list):
                for item in doc["inputs"]:
                    if not isinstance(item, dict):
                        continue
                    new_in = _remap(item.get("path"))
                    if new_in is not None and item.get("path") != new_in:
                        item["path"] = new_in
                        changed = True
            if isinstance(doc.get("time_map"), list):
                for span in doc["time_map"]:
                    if not isinstance(span, dict):
                        continue
                    new_span = _remap(span.get("source_file"))
                    if new_span is not None and span.get("source_file") != new_span:
                        span["source_file"] = new_span
                        changed = True
        if changed:
            write_json_atomic(path, doc, ensure_ascii=False, indent=2, fsync=True, cleanup="error")


def _read_concat_references(project_dir: Path, workspace: Path) -> tuple[Path, JsonRecord, list[JsonRecord]]:
    try:
        project, receipt = concat_adapter._owned_project(project_dir)
    except BackendError as exc:
        raise RelinkError(503, "project_unreadable", "工程文件读不到，先没动") from exc
    try:
        app = concat_adapter._app()
        concat_adapter._require_app(app)
        roots = [project.parent, workspace]
        with concat_adapter.ConcatMCP(app, roots, project.parent / concat_adapter._LOG) as mcp:
            state = concat_adapter._read_timeline(mcp, project, readonly=True)
            try:
                mcp.call("project_close", {"path": str(project), "save": False})
            except BackendError as close_exc:
                if "notOpen" not in str(close_exc):
                    raise
    except (OSError, BackendError, ValueError, KeyError, TypeError) as exc:
        raise RelinkError(503, "project_unreadable", "工程时间线读不到，先没动") from exc
    rec_by_id, rec_by_path = _concat_receipt_sources(receipt)
    manifest_hashes = _concat_manifest_hashes(project.parent, receipt)
    media_rows = state.get("media")
    if not isinstance(media_rows, list):
        raise RelinkError(503, "project_unreadable", "工程素材列表读不到，先没动")
    refs = []
    for row in media_rows:
        if not isinstance(row, dict) or not row.get("id") or not row.get("path"):
            continue
        mid = str(row["id"])
        path = Path(row["path"]).expanduser()
        resolved = (project / path).resolve() if not path.is_absolute() else path.resolve()
        rec_info = rec_by_id.get(mid) or rec_by_path.get(resolved)
        sha = (
            (rec_info["sha256"] if rec_info else None)
            or (row.get("sha256") if isinstance(row.get("sha256"), str) else None)
            or manifest_hashes.get(resolved)
        )
        size_val = rec_info["size"] if rec_info and rec_info["size"] is not None else None
        if size_val is None and type(row.get("size")) is int and row["size"] >= 0:
            size_val = row["size"]
        refs.append({
            "media": mid,
            "path": str(resolved),
            "sha256": sha,
            "size": size_val,
            "assetId": row.get("assetId"),
            "proxy": None,
        })
    return project, state, refs


def remember_sources(project_dir: Path, *, editor: str, workspace: Path) -> JsonRecord:
    """Backfill receipt ``sources`` fingerprints for an older Concat project if all media exist.

    Returns immediately (<1ms) when valid ``sources`` already exist in the receipt.
    Writes nothing if any referenced media is missing or mismatched.
    """
    kind = _normalize_editor(editor)
    if kind != "concat":
        return {"updated": False, "reason": "not_applicable", "count": 0}
    raw_dir = Path(project_dir).expanduser()
    outer_dir = raw_dir.parent if raw_dir.name == concat_adapter._PROJECT else raw_dir
    receipt_path = outer_dir / concat_adapter._RECEIPT
    try:
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        if _is_external_volume_missing(receipt_path):
            raise RelinkError(503, "project_unreadable", "作品所在外接盘没插，先没动") from exc
        raise RelinkError(503, "project_unreadable", "工程收据读不到，先没动") from exc
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise RelinkError(503, "project_unreadable", "工程收据读不到，先没动") from exc
    if not isinstance(receipt, dict) or receipt.get("editor_backend") != "concat":
        raise RelinkError(503, "project_unreadable", "工程收据格式不对，先没动")
    existing = receipt.get("sources")
    if _has_complete_sources(existing):
        return {"updated": False, "reason": "already_present", "count": len(existing)}

    ws = _ensure_workspace_readable(workspace)
    _, usage_doc = _load_usage_strict(ws)
    by_path, by_name = _usage_lookup(ws, usage_doc)
    _, _, refs = _read_concat_references(outer_dir, ws)
    if not refs:
        return {"updated": False, "reason": "no_sources", "count": 0}

    recorded: list[dict[str, Any]] = []
    for ref in refs:
        path = Path(ref["path"]).expanduser().resolve()
        state, st = _stat_file(path)
        if state != "ok" or st is None:
            return {"updated": False, "reason": "missing_media", "missing": str(path), "count": 0}
        _, expected_sha, expected_size = _expected_identity(ref, by_path, by_name)
        if expected_size is not None and st.st_size != expected_size:
            return {"updated": False, "reason": "size_mismatch", "path": str(path), "count": 0}
        digest = cached_sha256(path, st)
        if not digest:
            raise RelinkError(503, "project_unreadable", "素材文件读不到，先没动")
        if expected_sha and digest != expected_sha:
            return {"updated": False, "reason": "hash_mismatch", "path": str(path), "count": 0}
        recorded.append({
            "mediaId": str(ref["media"]),
            "path": str(path),
            "sha256": digest,
            "size": int(st.st_size),
        })

    receipt["sources"] = recorded
    write_json_atomic(receipt_path, receipt, ensure_ascii=False, indent=2, fsync=True, cleanup="error")
    return {"updated": True, "reason": "recorded", "count": len(recorded)}


def _read_kdenlive_references(project_dir: Path) -> tuple[Path, JsonRecord, list[JsonRecord]]:
    directory = Path(project_dir).expanduser().resolve()
    try:
        info = kdenlive_readback.read_project(directory, verify_inputs=False)
    except (OSError, BackendError, ValueError, KeyError, TypeError) as exc:
        raise RelinkError(503, "project_unreadable", "工程文件读不到，先没动") from exc
    refs = []
    seen = set()
    for item in info.get("sources") or []:
        path_str = item.get("path")
        if not path_str:
            continue
        resolved = str(Path(path_str).expanduser().resolve())
        if resolved in seen:
            continue
        seen.add(resolved)
        size_val = item.get("size") if type(item.get("size")) is int and item["size"] >= 0 else None
        refs.append({
            "media": item.get("media") or resolved,
            "path": resolved,
            "sha256": item.get("sha256"),
            "size": size_val,
            "assetId": None,
            "proxy": item.get("proxy"),
            "role": item.get("role"),
        })
    return directory, info, refs


def _expected_identity(
    ref: JsonRecord,
    by_path: JsonRecord,
    by_name: JsonRecord,
) -> tuple[str | None, str | None, int | None]:
    resolved = Path(ref["path"]).expanduser().resolve()
    sha = ref.get("sha256")
    asset_id = ref.get("assetId")
    size = ref.get("size") if type(ref.get("size")) is int and ref["size"] >= 0 else None
    item = by_path.get(resolved)
    if item is None and not sha:
        matches = by_name.get(resolved.name) or []
        if len(matches) == 1:
            item = matches[0]
    if item is not None:
        if not asset_id:
            asset_id = item.get("assetId")
        if not sha:
            sha = item.get("sha256")
        if size is None and type(item.get("size")) is int and item["size"] >= 0:
            size = item["size"]
    return asset_id, sha, size


def check_sources(project_dir: Path, *, editor: str, workspace: Path, deep: bool = False) -> JsonRecord:
    """Verify every media source referenced by the project.

    When ``deep=False`` (default), files present with matching recorded size are
    accepted without hashing; files without a recorded size fall back to cached
    SHA-256. When ``deep=True``, every present file is verified by full SHA-256.
    """
    kind = _normalize_editor(editor)
    ws = _ensure_workspace_readable(workspace)
    _, usage_doc = _load_usage_strict(ws)
    by_path, by_name = _usage_lookup(ws, usage_doc)

    if kind == "concat":
        _, _, refs = _read_concat_references(Path(project_dir), ws)
    else:
        _, _, refs = _read_kdenlive_references(Path(project_dir))

    missing: list[dict[str, Any]] = []
    moved: list[dict[str, Any]] = []
    ambiguous: list[dict[str, Any]] = []
    need_search: list[tuple[dict[str, Any], str | None, str, int | None]] = []

    for ref in refs:
        path = Path(ref["path"]).expanduser().resolve()
        asset_id, expected_sha, expected_size = _expected_identity(ref, by_path, by_name)
        state, st = _stat_file(path)
        if state == "ok" and st is not None:
            if deep:
                try:
                    actual_sha = file_sha256(path)
                except FileNotFoundError:
                    state = "missing"
                except OSError as exc:
                    raise RelinkError(503, "project_unreadable", "素材文件读不到，先没动") from exc
                else:
                    if expected_sha and actual_sha != expected_sha:
                        missing.append({
                            "media": ref["media"],
                            "from": str(path),
                            "path": str(path),
                            "assetId": asset_id,
                            "sha256": expected_sha,
                            "actualSha256": actual_sha,
                            "reason": "hash_mismatch",
                        })
                    continue
            elif expected_size is not None:
                if st.st_size != expected_size:
                    missing.append({
                        "media": ref["media"],
                        "from": str(path),
                        "path": str(path),
                        "assetId": asset_id,
                        "sha256": expected_sha,
                        "expectedSize": expected_size,
                        "actualSize": st.st_size,
                        "reason": "size_mismatch",
                    })
                continue
            else:
                actual_sha = cached_sha256(path, st)
                if actual_sha is None:
                    raise RelinkError(503, "project_unreadable", "素材文件读不到，先没动")
                if expected_sha and actual_sha != expected_sha:
                    missing.append({
                        "media": ref["media"],
                        "from": str(path),
                        "path": str(path),
                        "assetId": asset_id,
                        "sha256": expected_sha,
                        "actualSha256": actual_sha,
                        "reason": "hash_mismatch",
                    })
                continue
        # File is absent on disk.
        if not expected_sha:
            missing.append({
                "media": ref["media"],
                "from": str(path),
                "path": str(path),
                "assetId": asset_id,
                "sha256": None,
                "reason": "missing_without_fingerprint",
            })
            continue
        need_search.append((ref, asset_id, expected_sha, expected_size))

    if need_search:
        found_map = _search_moved_sources(ws, need_search)
        for ref, asset_id, expected_sha, expected_size in need_search:
            path = Path(ref["path"]).expanduser().resolve()
            candidates = found_map.get((expected_sha, expected_size), [])
            if len(candidates) == 1:
                moved.append({
                    "media": ref["media"],
                    "from": str(path),
                    "to": str(candidates[0]),
                    "assetId": asset_id,
                    "sha256": expected_sha,
                })
            elif len(candidates) >= 2:
                ambiguous.append({
                    "media": ref["media"],
                    "from": str(path),
                    "assetId": asset_id,
                    "sha256": expected_sha,
                    "candidates": [str(c) for c in candidates],
                })
            else:
                missing.append({
                    "media": ref["media"],
                    "from": str(path),
                    "path": str(path),
                    "assetId": asset_id,
                    "sha256": expected_sha,
                    "reason": "not_found",
                })

    ok = not missing and not moved and not ambiguous
    return {
        "ok": ok,
        "missing": missing,
        "moved": moved,
        "ambiguous": ambiguous,
    }


def _directory_size(target_dir: Path) -> int:
    total = 0
    for dirpath, dirnames, filenames in os.walk(target_dir, followlinks=False):
        dirnames[:] = [d for d in dirnames if not d.startswith(_BACKUP_PREFIX)]
        base = Path(dirpath)
        for name in filenames:
            if name == ".DS_Store" or name.endswith(".tmp"):
                continue
            cand = base / name
            try:
                st = cand.lstat()
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):
                total += st.st_size
    return total


def _backup_directory(target_dir: Path, parent: Path) -> Path:
    needed = _directory_size(target_dir)
    try:
        free = shutil.disk_usage(parent).free
    except OSError as exc:
        raise RelinkError(503, "project_unreadable", "备份位置剩余空间读不到，先没动") from exc
    if free < needed:
        raise RelinkError(507, "no_space", "放备份的地方不够，先没动")

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
    backup = parent / f"{_BACKUP_PREFIX}{stamp}"
    while backup.exists():
        time.sleep(0.001)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
        backup = parent / f"{_BACKUP_PREFIX}{stamp}"
    staging = parent / f".{backup.name}.tmp"
    if staging.exists():
        shutil.rmtree(staging)
    try:
        shutil.copytree(
            target_dir,
            staging,
            symlinks=True,
            ignore=shutil.ignore_patterns(f"{_BACKUP_PREFIX}*", ".DS_Store", "*.tmp"),
        )
        os.replace(staging, backup)
    except OSError as exc:
        shutil.rmtree(staging, ignore_errors=True)
        if exc.errno == errno.ENOSPC:
            raise RelinkError(507, "no_space", "放备份的地方不够，先没动") from exc
        raise RelinkError(503, "project_unreadable", "工程备份没做成，先没动") from exc
    return backup


def _prune_backups(parent: Path, *, keep: int = _MAX_BACKUPS, current: Path | None = None) -> None:
    try:
        dirs = [
            entry for entry in parent.iterdir()
            if entry.is_dir() and not entry.is_symlink() and entry.name.startswith(_BACKUP_PREFIX)
        ]
    except OSError:
        return
    dirs.sort(key=lambda p: p.name, reverse=True)
    kept: list[Path] = []
    if current is not None and current in dirs:
        kept.append(current)
    for entry in dirs:
        if len(kept) >= keep:
            break
        if entry not in kept:
            kept.append(entry)
    kept_set = set(kept)
    for entry in dirs:
        if entry not in kept_set:
            shutil.rmtree(entry, ignore_errors=True)


def _restore_from_backup(backup: Path, target_dir: Path) -> None:
    """Restore every backed-up regular file atomically back into target_dir."""
    for dirpath, _, filenames in os.walk(backup):
        rel_dir = Path(dirpath).relative_to(backup)
        for name in filenames:
            src = Path(dirpath) / name
            dst = target_dir / rel_dir / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            if src.is_symlink():
                target_link = os.readlink(src)
                if dst.is_symlink() and os.readlink(dst) == target_link:
                    continue
                tmp = dst.with_name(f".{dst.name}.restore.tmp")
                tmp.unlink(missing_ok=True)
                os.symlink(target_link, tmp)
                os.replace(tmp, dst)
            elif src.is_file():
                data = src.read_bytes()
                try:
                    if dst.is_file() and not dst.is_symlink() and dst.read_bytes() == data:
                        continue
                except OSError:
                    pass
                atomic_write_bytes(dst, data)


def _verify_matches_backup(backup: Path, target_dir: Path) -> bool:
    for dirpath, _, filenames in os.walk(backup):
        rel_dir = Path(dirpath).relative_to(backup)
        for name in filenames:
            src = Path(dirpath) / name
            dst = target_dir / rel_dir / name
            if src.is_symlink():
                if not dst.is_symlink() or os.readlink(dst) != os.readlink(src):
                    return False
            elif src.is_file():
                if not dst.is_file() or dst.is_symlink() or dst.read_bytes() != src.read_bytes():
                    return False
    return True


def _restore_and_verify(backup: Path, target_dir: Path) -> None:
    """Restore from backup once and verify every backed-up file matches byte-for-byte."""
    try:
        _restore_from_backup(backup, target_dir)
        ok = _verify_matches_backup(backup, target_dir)
    except OSError as exc:
        raise RelinkError(
            503,
            "project_unreadable",
            f"恢复原工程时没通过，备份保留在旁边：{backup.name}",
            details={"backup": str(backup)},
        ) from exc
    if not ok:
        raise RelinkError(
            503,
            "project_unreadable",
            f"恢复原工程时校对不一致，备份保留在旁边：{backup.name}",
            details={"backup": str(backup)},
        )


def _normalize_moves(moves: Mapping[str, JsonValue] | Sequence[JsonValue] | None, refs: list[JsonRecord], check: JsonRecord) -> list[JsonRecord]:
    by_media = {r["media"]: r for r in refs}
    by_path = {str(Path(r["path"]).resolve()): r for r in refs}
    normalized: list[dict[str, Any]] = []

    if moves is None:
        if check["ambiguous"]:
            raise RelinkError(409, "ambiguous_source", "找到了不止一份相同的素材，先没动")
        if check["missing"]:
            raise RelinkError(409, "missing_media", "还有素材找不到或内容对不上，先没动")
        for item in check["moved"]:
            normalized.append({
                "media": item["media"],
                "from": str(Path(item["from"]).resolve()),
                "to": str(Path(item["to"]).resolve()),
                "sha256": item.get("sha256"),
            })
        return normalized

    raw_items: list[dict[str, Any]] = []
    if isinstance(moves, dict):
        for key, value in moves.items():
            raw_items.append({"media": str(key), "from": str(key), "to": str(value)})
    elif isinstance(moves, (list, tuple)):
        for entry in moves:
            if not isinstance(entry, dict):
                raise RelinkError(409, "missing_media", "重指列表格式不对，先没动")
            to_val = entry.get("to") or entry.get("path")
            if not to_val:
                raise RelinkError(409, "missing_media", "缺少新素材位置，先没动")
            raw_items.append({
                "media": str(entry["media"]) if entry.get("media") is not None else "",
                "from": str(entry["from"]) if entry.get("from") is not None else "",
                "to": str(to_val),
            })
    else:
        raise RelinkError(409, "missing_media", "重指列表格式不对，先没动")

    for entry in raw_items:
        ref = by_media.get(entry["media"]) or by_path.get(entry["from"])
        if ref is None and entry["from"]:
            try:
                ref = by_path.get(str(Path(entry["from"]).expanduser().resolve()))
            except OSError:
                ref = None
        if ref is None and entry["media"]:
            try:
                ref = by_path.get(str(Path(entry["media"]).expanduser().resolve()))
            except OSError:
                ref = None
        if ref is None:
            raise RelinkError(409, "missing_media", "工程里没有对应的素材，先没动")
        target = Path(entry["to"]).expanduser().resolve()
        normalized.append({
            "media": ref["media"],
            "from": str(Path(ref["path"]).resolve()),
            "to": str(target),
            "sha256": ref.get("sha256"),
        })
    return normalized


def _apply_kdenlive_relink(project_dir: Path, relink_plan: list[JsonRecord]) -> None:
    import xml.etree.ElementTree as ET

    mapping = {str(Path(item["from"]).resolve()): str(Path(item["to"]).resolve()) for item in relink_plan}
    xml_path = project_dir / "timeline.kdenlive"
    raw_xml = xml_path.read_bytes()
    root = ET.fromstring(raw_xml)
    mlt_root = Path(root.get("root") or project_dir)

    def _resolve_prop(value: str) -> str:
        p = Path(value).expanduser()
        return str((mlt_root / p).resolve() if not p.is_absolute() else p.resolve())

    for prop in root.iter("property"):
        name = prop.get("name") or ""
        text = (prop.text or "").strip()
        if not text:
            continue
        if name in {"resource", "kdenlive:proxy", "proxy", "kdenlive:originalurl"}:
            resolved = _resolve_prop(text)
            if resolved in mapping:
                prop.text = mapping[resolved]
            elif name in {"kdenlive:proxy", "proxy"} and text in mapping:
                prop.text = mapping[text]

    atomic_write_text(xml_path, ET.tostring(root, encoding="unicode") + "\n", encoding="utf-8")

    plan_path = project_dir / "render-plan.json"
    if plan_path.is_file():
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
        changed = False
        for item in plan.get("inputs") or []:
            if not isinstance(item, dict) or not isinstance(item.get("path"), str):
                continue
            resolved = str(Path(item["path"]).expanduser().resolve())
            if resolved in mapping:
                item["path"] = mapping[resolved]
                changed = True
        if changed:
            write_json_atomic(plan_path, plan, ensure_ascii=False, indent=2, fsync=True, cleanup="error")


def relink(project_dir: Path, *, editor: str, workspace: Path, moves: Mapping[str, JsonValue] | Sequence[JsonValue] | None = None) -> JsonRecord:
    """Safely backup, relink moved sources, re-verify, and rollback on any failure."""
    kind = _normalize_editor(editor)
    ws = _ensure_workspace_readable(workspace)
    _, usage_doc = _load_usage_strict(ws)
    by_path, by_name = _usage_lookup(ws, usage_doc)

    # Check if the editor currently holds the project open before touching a single byte.
    is_open = concat_adapter.project_open(project_dir) if kind == "concat" else kdenlive_adapter.project_open(project_dir)
    if is_open is True:
        raise RelinkError(409, "editor_open", "工程正在剪辑器里开着，先关掉再重指")
    if is_open is None:
        raise RelinkError(503, "project_unreadable", "工程锁状态读不到，先没动")

    check_before = check_sources(project_dir, editor=kind, workspace=ws, deep=True)
    if kind == "concat":
        target_dir, _, refs = _read_concat_references(Path(project_dir), ws)
        backup_parent = target_dir.parent
    else:
        target_dir, _, refs = _read_kdenlive_references(Path(project_dir))
        backup_parent = target_dir.parent

    # Enrich refs with expected sha256 from material usage.
    for ref in refs:
        _, expected_sha, expected_size = _expected_identity(ref, by_path, by_name)
        if expected_sha:
            ref["sha256"] = expected_sha
        if expected_size is not None:
            ref["size"] = expected_size

    relink_plan = _normalize_moves(moves, refs, check_before)
    if not relink_plan:
        if check_before["ambiguous"]:
            raise RelinkError(409, "ambiguous_source", "找到了不止一份相同的素材，先没动")
        if check_before["missing"]:
            raise RelinkError(409, "missing_media", "还有素材找不到或内容对不上，先没动")
        return {"relinked": [], "backup": None}

    # Validate every target exists and matches expected fingerprint before mutating anything.
    for item in relink_plan:
        target = Path(item["to"])
        state, actual_sha = _stat_and_hash(target)
        if state != "ok":
            raise RelinkError(409, "missing_media", "新素材位置找不到文件，先没动")
        if item.get("sha256") and actual_sha != item["sha256"]:
            raise RelinkError(409, "missing_media", "新素材内容和原片对不上，先没动")

    companion_paths: list[Path] = []
    companion_snapshots: list[tuple[Path, bytes]] = []
    receipt_path: Path | None = None
    if kind == "concat":
        try:
            _, concat_receipt = concat_adapter._owned_project(target_dir)
        except BackendError as exc:
            raise RelinkError(503, "project_unreadable", "工程收据读不到，先没动") from exc
        receipt_path = (backup_parent / concat_adapter._RECEIPT).resolve()
        companion_paths = _concat_companion_paths(backup_parent, concat_receipt)
        companion_snapshots = _snapshot_companions(companion_paths)

    backup = _backup_directory(target_dir, backup_parent)
    try:
        if kind == "concat":
            app = concat_adapter._app()
            concat_adapter._require_app(app)
            roots = [target_dir.parent, ws, *(Path(item["to"]).parent for item in relink_plan)]
            with concat_adapter.ConcatMCP(app, roots, target_dir.parent / concat_adapter._LOG) as mcp:
                mcp.call("project_open", {"path": str(target_dir)})
                try:
                    mcp.call("edit_apply", {
                        "path": str(target_dir),
                        "command": {
                            "op": "batch",
                            "commands": [
                                {"op": "updateMediaPath", "mediaId": item["media"], "newPath": item["to"]}
                                for item in relink_plan
                            ],
                        },
                    })
                    mcp.call("project_save", {"path": str(target_dir)})
                finally:
                    try:
                        mcp.call("project_close", {"path": str(target_dir), "save": False})
                    except BackendError:
                        pass
            assert receipt_path is not None
            _update_concat_companions(backup_parent, receipt_path, companion_paths, relink_plan)
        else:
            _apply_kdenlive_relink(target_dir, relink_plan)

        check_after = check_sources(project_dir, editor=kind, workspace=ws, deep=True)
        if not check_after.get("ok"):
            if check_after.get("ambiguous"):
                raise RelinkError(409, "ambiguous_source", "重指后仍有重名冲突，已恢复原工程")
            raise RelinkError(409, "missing_media", "重指后仍有素材对不上，已恢复原工程")
    except Exception as exc:
        _restore_and_verify(backup, target_dir)
        if companion_snapshots:
            _restore_and_verify_companions(companion_snapshots)
        if isinstance(exc, RelinkError):
            raise
        raise RelinkError(503, "project_unreadable", "重指没完成，已恢复原工程") from exc

    _prune_backups(backup_parent, keep=_MAX_BACKUPS, current=backup)
    return {
        "relinked": [
            {"media": item["media"], "from": item["from"], "to": item["to"]}
            for item in relink_plan
        ],
        "backup": str(backup),
    }


def _decode_frame_rgb(video: Path, frame_index: int, *, size: tuple[int, int] = (320, 240)) -> bytes:
    w, h = size
    res = subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-i", str(video),
        "-vf", f"select=eq(n\\,{frame_index}),scale={w}:{h}",
        "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
    ], capture_output=True, timeout=30, check=False)
    if res.returncode != 0 or len(res.stdout) != w * h * 3:
        raise ValueError(f"frame_decode_failed:{frame_index}")
    return res.stdout


def _frames_match(a: bytes, b: bytes, *, width: int = 320, height: int = 240) -> tuple[bool, float]:
    """Compare two raw RGB24 frames; catches even a 1-frame shift on numbered frames."""
    if len(a) != len(b) or not a:
        return False, 255.0
    if a == b:
        return True, 0.0
    total_pixels = width * height
    # Check global mean absolute difference AND high-delta pixel count (catches small crisp digit changes).
    sum_diff = 0
    changed_pixels = 0
    for i in range(0, len(a), 3):
        dr = abs(a[i] - b[i])
        dg = abs(a[i + 1] - b[i + 1])
        db = abs(a[i + 2] - b[i + 2])
        px = dr + dg + db
        sum_diff += px
        if dr > 28 or dg > 28 or db > 28:
            changed_pixels += 1
    mad = sum_diff / (total_pixels * 3)
    changed_ratio = changed_pixels / total_pixels
    return (mad <= 4.0 and changed_ratio <= 0.002), round(mad, 4)


def _measure_audio_loudness(video: Path, start: float, duration: float) -> JsonRecord:
    res = subprocess.run([
        "ffmpeg", "-nostdin", "-v", "info",
        "-ss", f"{max(0.0, start):.6f}", "-t", f"{max(0.001, duration):.6f}",
        "-i", str(video), "-vn", "-af", "volumedetect", "-f", "null", "-",
    ], capture_output=True, text=True, timeout=30, check=False)
    if res.returncode != 0:
        return {"mean_volume_db": None, "max_volume_db": None}
    return parse_volumedetect(res.stderr)


def _has_audio_stream(video: Path) -> bool:
    res = subprocess.run([
        "ffprobe", "-v", "error", "-select_streams", "a",
        "-show_entries", "stream=index", "-of", "json", str(video),
    ], capture_output=True, text=True, timeout=20, check=False)
    if res.returncode != 0:
        return False
    try:
        return bool(json.loads(res.stdout).get("streams"))
    except (ValueError, json.JSONDecodeError):
        return False


def _actual_clips_for_proof(project_dir: Path, editor: str, workspace: Path) -> tuple[float, list[JsonRecord]]:
    if editor == "concat":
        _, state, _ = _read_concat_references(project_dir, workspace)
        fps = float(state["project"]["fps"])
        media_map = {row["id"]: Path(row["path"]).expanduser().resolve() for row in state["media"]}
        clips = []
        for clip in sorted(state["timeline"]["clips"], key=lambda c: c["start"]):
            if clip.get("kind") != "video":
                continue
            path = media_map[clip["media"]]
            start = float(clip["sourceStart"])
            dur = float(clip["duration"]) * float(clip.get("speed", 1))
            clips.append({
                "id": str(clip.get("id")),
                "media": str(clip.get("media")),
                "path": str(path),
                "source_start": start,
                "source_end": start + dur,
                "output_start": float(clip["start"]),
                "output_end": float(clip["end"]),
            })
        return fps, clips
    info = kdenlive_readback.read_project(project_dir, verify_inputs=False)
    fps = float(info.get("fps") or 30.0)
    source = info.get("render_kwargs", {}).get("source")
    clips = []
    for idx, span in enumerate(info.get("time_map") or []):
        s_start = float(span["source_start"])
        s_end = float(span["source_end"])
        o_start = float(span["output_start"])
        o_end = o_start + (s_end - s_start)
        clips.append({
            "id": f"clip-{idx}",
            "media": str(source) if source else f"clip-{idx}",
            "path": str(source) if source else "",
            "source_start": s_start,
            "source_end": s_end,
            "output_start": o_start,
            "output_end": o_end,
        })
    return fps, clips


def prove_reopen(project_dir: Path, *, editor: str, workspace: Path, baseline: JsonRecord | None) -> JsonRecord:
    """Verify per-clip hash, in/out frames, head/mid/tail frames, and audio loudness."""
    if not isinstance(baseline, dict) or not baseline.get("clips"):
        return {"verified": False, "clips": [], "reason": "baseline_missing"}
    try:
        kind = _normalize_editor(editor)
        ws = _ensure_workspace_readable(workspace)
    except RelinkError as exc:
        return {"verified": False, "clips": [], "reason": exc.code}

    output_raw = baseline.get("output")
    if not output_raw:
        return {"verified": False, "clips": [], "reason": "export_not_run"}
    output = Path(output_raw).expanduser().resolve()
    if not output.is_file() or output.stat().st_size == 0:
        return {"verified": False, "clips": [], "reason": "export_not_run"}

    ref_output_raw = baseline.get("reference_output")
    ref_output = Path(ref_output_raw).expanduser().resolve() if ref_output_raw else None
    has_out_audio = _has_audio_stream(output)

    try:
        fps, actual_clips = _actual_clips_for_proof(Path(project_dir), kind, ws)
    except RelinkError as exc:
        return {"verified": False, "clips": [], "reason": exc.code}

    expected_clips = list(baseline["clips"])
    if baseline.get("fps"):
        fps = float(baseline["fps"])

    clip_results: list[dict[str, Any]] = []
    failure_reasons: list[str] = []

    if len(actual_clips) != len(expected_clips):
        return {
            "verified": False,
            "clips": [],
            "reason": f"clip_count_mismatch:{len(actual_clips)}!={len(expected_clips)}",
        }

    for idx, (exp, act) in enumerate(zip(expected_clips, actual_clips)):
        cid = str(exp.get("id") or act.get("id") or f"clip-{idx}")
        reasons: list[str] = []
        checks: dict[str, Any] = {}

        # 1. File fingerprint
        expected_sha = exp.get("sha256")
        try:
            state, actual_sha = _stat_and_hash(Path(act["path"]))
        except RelinkError:
            state, actual_sha = "unreadable", ""
        if state != "ok":
            reasons.append(f"source_{state}")
            checks["fingerprint"] = False
        elif not expected_sha or actual_sha != expected_sha:
            reasons.append("source_hash_mismatch")
            checks["fingerprint"] = False
        else:
            checks["fingerprint"] = True

        # 2. In/out points (strictly tighter than 0.5 frame to catch 1-frame errors)
        tol = 0.49 / max(fps, 1.0)
        in_ok = abs(act["source_start"] - float(exp["source_start"])) <= tol
        out_ok = abs(act["source_end"] - float(exp["source_end"])) <= tol
        if not in_ok or not out_ok:
            reasons.append("in_out_mismatch")
            checks["in_out"] = False
        else:
            checks["in_out"] = True

        # 3. Head / mid / tail frames
        o_start = float(exp.get("output_start", act["output_start"]))
        o_dur = float(exp["source_end"]) - float(exp["source_start"])
        start_f = max(0, round(o_start * fps))
        end_f = max(start_f, round((o_start + o_dur) * fps) - 1)
        mid_f = (start_f + end_f) // 2
        frame_positions = (("head", start_f), ("mid", mid_f), ("tail", end_f))
        frame_ok = True
        frame_details: dict[str, Any] = {}

        if ref_output is not None and ref_output.is_file():
            for label, fidx in frame_positions:
                try:
                    actual_rgb = _decode_frame_rgb(output, fidx)
                    expected_rgb = _decode_frame_rgb(ref_output, fidx)
                    matched, mad = _frames_match(actual_rgb, expected_rgb)
                    frame_details[label] = {"frame": fidx, "matched": matched, "mad": mad}
                    if not matched:
                        frame_ok = False
                except (OSError, ValueError, subprocess.SubprocessError):
                    frame_details[label] = {"frame": fidx, "matched": False, "error": "decode_failed"}
                    frame_ok = False
        elif isinstance(exp.get("frames"), dict):
            for label, fidx in frame_positions:
                exp_hash = exp["frames"].get(label)
                if not exp_hash:
                    frame_ok = False
                    frame_details[label] = {"frame": fidx, "matched": False, "error": "missing_baseline"}
                    continue
                try:
                    actual_rgb = _decode_frame_rgb(output, fidx)
                    got_hash = hashlib.sha256(actual_rgb).hexdigest()
                    matched = got_hash == exp_hash
                    frame_details[label] = {"frame": fidx, "matched": matched}
                    if not matched:
                        frame_ok = False
                except (OSError, ValueError, subprocess.SubprocessError):
                    frame_details[label] = {"frame": fidx, "matched": False, "error": "decode_failed"}
                    frame_ok = False
        else:
            frame_ok = False
            frame_details["error"] = "no_frame_baseline"

        checks["frames"] = frame_details
        if not frame_ok:
            reasons.append("frame_mismatch")

        # 4. Audio loudness
        exp_audio = exp.get("audio")
        if not has_out_audio:
            checks["audio"] = {"present": False}
            reasons.append("audio_missing")
        else:
            got_audio = _measure_audio_loudness(output, o_start, o_dur)
            mean_db = got_audio.get("mean_volume_db")
            max_db = got_audio.get("max_volume_db")
            if mean_db is None or max_db is None or max_db < -60.0:
                checks["audio"] = {"present": False, **got_audio}
                reasons.append("audio_silent")
            elif isinstance(exp_audio, dict) and exp_audio.get("mean_volume_db") is not None:
                exp_mean = float(exp_audio["mean_volume_db"])
                exp_max = exp_audio.get("max_volume_db")
                mean_diff = abs(mean_db - exp_mean)
                max_diff = abs(max_db - float(exp_max)) if exp_max is not None else 0.0
                if mean_diff > 2.0 or max_diff > 3.0:
                    checks["audio"] = {"present": True, **got_audio, "mean_diff_db": round(mean_diff, 3)}
                    reasons.append("audio_loudness_mismatch")
                else:
                    checks["audio"] = {"present": True, **got_audio, "mean_diff_db": round(mean_diff, 3)}
            else:
                checks["audio"] = {"present": True, **got_audio}

        clip_ok = not reasons
        if not clip_ok:
            failure_reasons.append(f"{cid}:{'+'.join(reasons)}")
        clip_results.append({
            "clip": cid,
            "ok": clip_ok,
            "checks": checks,
            "reasons": reasons,
        })

    all_ok = not failure_reasons
    return {
        "verified": all_ok,
        "clips": clip_results,
        "reason": None if all_ok else "; ".join(failure_reasons),
    }

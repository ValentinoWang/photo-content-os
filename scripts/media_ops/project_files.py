#!/usr/bin/env python3
"""Project group footage listing, starring, scene tagging, and Finder reveal."""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Literal
    from studio.project_store import ProjectStore
    from studio.media_review import MediaReview
    from scripts.json_types import JsonRecord, JsonValue
    from studio.server import StudioApplication
    from studio.routes import RequestContext

_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT_DIR not in _sys.path:
    _sys.path.insert(0, _SCRIPTS_ROOT_DIR)

import hashlib
import json
import os
import re
import stat
import subprocess
import sys
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from atomic_write import write_json_atomic
from intake import asset_library_index, project_usage
from media import MEDIA_EXTS, file_sha256, now_iso
from runtime_paths import local_media_root
from studio._project_paths import ProjectStoreError, piece_display_name, read_json
from studio.inbox_manifest import InboxManifestError, read_inbox_manifest

FILE_SCENES_RELPATH = "ai-analysis/file-scenes.json"
FILE_SCENES_SCHEMA = 1
PAGE_SIZE = 60
_ZERO_SCAN_ID = "0" * 64
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
_ROW_ID_RE = re.compile(r"^[au]-[A-Za-z0-9_-]{6,128}$")
_CURSOR_RE = re.compile(r"^\d+$")
_SKIP_DIRS = frozenset({"ai-analysis", "output", "draft-project", "work-copies", "__pycache__"})
_VIDEO_EXTS = frozenset({".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm", ".mts", ".m2ts", ".insv"})
_PHOTO_EXTS = frozenset({".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".dng", ".raw", ".cr2", ".arw", ".insp"})
_ALL_MEDIA_EXTS = MEDIA_EXTS | _VIDEO_EXTS | _PHOTO_EXTS
_RAW360_EXTS = frozenset({".insv", ".insp", ".360"})
_RAW_NAME_RE = re.compile(
    r"^(?:IMG|DSC|DJI|VID|MOV|PXL|GX|GH|GP|C|MVI|SAM|R|DSCF)[_-]?\d+",
    re.IGNORECASE,
)
_KNOWN_FIX_REASONS = (
    "太暗", "过暗", "发灰", "偏灰", "过曝", "噪点", "偏色", "模糊", "糊了",
    "发虚", "歪了", "逆光", "太黄", "太蓝", "太红", "低清", "卡顿", "有杂音", "抖",
)
_GENERIC_TAGS = frozenset({"待防抖", "待修", "已修", "原片", "全景", "全景原片"})
_STATE_KEYS = ("shaky", "toFix", "fixed", "raw360", "unnamed")
_SCENE_PREFIX_RE = re.compile(r"^\d{1,3}\s+")
_STATE_SEARCH_LABELS = {
    "fixed": "已修",
    "shaky": "待防抖",
    "toFix": "待修",
    "raw": "原片",
}


class ProjectFilesError(RuntimeError):
    """Domain error mapped directly to HTTP status, stable code, and safe Chinese text."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _digest(value: JsonValue) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    ).hexdigest()


def _index_path(app: StudioApplication) -> Path:
    explicit = getattr(app, "asset_index_path", None)
    if explicit is not None:
        return Path(explicit)
    store = getattr(app, "store", None)
    state_dir = getattr(store, "state_dir", None)
    if state_dir is None:
        raise ProjectFilesError(503, "files_unreadable", "素材索引位置读不到，归档里的原片没有动")
    return Path(state_dir) / "asset-library" / asset_library_index.INDEX_NAME


def _media_root(app: StudioApplication) -> Path:
    explicit = getattr(app, "media_root", None)
    root = Path(explicit).expanduser() if explicit is not None else local_media_root()
    try:
        return root.resolve(strict=False)
    except OSError as exc:
        raise ProjectFilesError(503, "files_unreadable", "素材目录读不到，归档里的原片没有动") from exc


def _load_index_strict(app: StudioApplication) -> JsonRecord:
    path = _index_path(app)
    try:
        raw = asset_library_index._read(path)
        return asset_library_index._upgrade(raw)
    except FileNotFoundError:
        return asset_library_index.empty_index()
    except (asset_library_index.AssetIndexError, OSError, ValueError, TypeError) as exc:
        raise ProjectFilesError(503, "files_unreadable", "素材索引没读到，归档里的原片没有动") from exc


def _validate_rel_posix(raw: JsonValue) -> str:
    if not isinstance(raw, str) or not raw or raw != raw.strip():
        raise ProjectFilesError(503, "files_unreadable", "场景记录格式不对，先没动")
    if "\\" in raw or "\x00" in raw or raw == "." or PurePosixPath(raw).is_absolute() or PureWindowsPath(raw).drive:
        raise ProjectFilesError(503, "files_unreadable", "场景记录格式不对，先没动")
    parsed = PurePosixPath(raw)
    if parsed.as_posix() != raw or any(part in {"", ".", "..", "~"} for part in parsed.parts):
        raise ProjectFilesError(503, "files_unreadable", "场景记录格式不对，先没动")
    return raw


def _read_file_scenes(workspace: Path) -> JsonRecord:
    path = workspace / FILE_SCENES_RELPATH
    try:
        st = path.lstat()
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise ProjectFilesError(503, "scenes_unreadable", "场景记录读不到") from exc
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise ProjectFilesError(503, "scenes_unreadable", "场景记录读不到")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise ProjectFilesError(503, "scenes_unreadable", "场景记录坏了") from exc
    if not isinstance(data, dict) or type(data.get("schema")) is not int or data["schema"] != FILE_SCENES_SCHEMA:
        raise ProjectFilesError(503, "scenes_unreadable", "场景记录格式不对")
    items = data.get("items")
    if not isinstance(items, dict):
        raise ProjectFilesError(503, "scenes_unreadable", "场景记录格式不对")
    result: dict[str, str] = {}
    for k, v in items.items():
        if not isinstance(v, str) or not v.strip():
            raise ProjectFilesError(503, "scenes_unreadable", "场景记录格式不对")
        result[_validate_rel_posix(k)] = v.strip()
    return result


def _write_file_scenes(workspace: Path, items: JsonRecord) -> None:
    path = workspace / FILE_SCENES_RELPATH
    payload = {"schema": FILE_SCENES_SCHEMA, "items": {k: items[k] for k in sorted(items)}}
    try:
        write_json_atomic(path, payload, random_temp=True, fsync=True, cleanup="error", allow_nan=False, mode=0o600)
    except OSError as exc:
        raise ProjectFilesError(503, "files_unreadable", "场景记录没写进去，原片没有动") from exc


def _project_title(project: JsonRecord, piece_info: JsonRecord | None = None) -> str:
    if isinstance(piece_info, dict) and isinstance(piece_info.get("title"), str) and piece_info["title"].strip():
        return piece_info["title"].strip()
    raw = str(project.get("title") or project.get("name") or project.get("id") or "未命名作品").strip()
    try:
        return str(piece_display_name(raw)["title"])
    except ProjectStoreError:
        return raw.replace("_", " · ")


def _project_stage(project: JsonRecord, piece_info: JsonRecord | None) -> str:
    publishing = project.get("publishing") if isinstance(project.get("publishing"), dict) else {}
    history = project.get("publishing_history") if isinstance(project.get("publishing_history"), list) else []
    if publishing.get("state") == "published" or bool(publishing.get("published_at")) or bool(history):
        return "已发布"
    if isinstance(piece_info, dict):
        if piece_info.get("versions", 0) > 0 or piece_info.get("selected", 0) > 0:
            return "正在剪"
        if piece_info.get("status") in ("running", "confirmed", "partial", "review"):
            return "正在剪"
    return "还没开始"


def _safe_group_info(store: ProjectStore, project: JsonRecord, media_review: MediaReview) -> tuple[str, str, Path | None, JsonRecord | None, str | None]:
    """Return (group_id, group_title, workspace_path, piece_info, read_error_code)."""
    pid = str(project.get("id") or "")
    connected = bool((project.get("local_workspace") or {}).get("connected"))
    if not connected:
        return "other", "其他作品", None, None, None
    ws: Path | None = None
    try:
        ws = store.local_workspace_path(pid)
    except (ProjectStoreError, OSError):
        return "other", "其他作品", None, None, "workspace_unreadable"

    piece_info: dict[str, Any] | None = None
    err_code: str | None = None
    try:
        if media_review is not None:
            piece_info = media_review.piece(project)
    except ProjectStoreError as exc:
        err_code = exc.code or "review_unreadable"
    except OSError:
        err_code = "review_unreadable"

    if isinstance(piece_info, dict):
        gid = str(piece_info.get("group_id") or "other")
        gtitle = str(piece_info.get("group_title") or _project_title(project, piece_info))
        return gid, gtitle, ws, piece_info, None

    # Fallback group resolution from parent manifest if piece() failed on one work's manifest.
    gid = "other"
    gtitle = "其他作品"
    if ws is not None:
        parent_manifest = None
        try:
            parent_manifest = read_json(ws.parent / "project-manifest.json", optional=True)
        except (ProjectStoreError, OSError):
            parent_manifest = None
        if isinstance(parent_manifest, dict) and isinstance(parent_manifest.get("title"), str) and parent_manifest["title"].strip():
            gid = _digest(str(ws.parent))[:20]
            gtitle = parent_manifest["title"].strip()
    return gid, gtitle, ws, None, err_code


def _resolve_group(app: StudioApplication, project_id: str) -> tuple[str, str, list[JsonRecord]]:
    store = getattr(app, "store", None)
    if store is None or not hasattr(store, "list_projects"):
        raise ProjectFilesError(503, "files_unreadable", "作品列表读不到")
    try:
        projects = store.list_projects()
    except (ProjectStoreError, OSError, ValueError, TypeError) as exc:
        raise ProjectFilesError(503, "files_unreadable", "作品列表读不到") from exc

    media_review = getattr(app, "media_review", None)
    entries: list[dict[str, Any]] = []
    target_entry: dict[str, Any] | None = None
    for proj in projects:
        if not isinstance(proj, dict) or not proj.get("id"):
            continue
        gid, gtitle, ws, piece_info, err_code = _safe_group_info(store, proj, media_review)
        entry = {
            "project": proj,
            "projectId": str(proj["id"]),
            "groupId": gid,
            "groupTitle": gtitle,
            "workspace": ws,
            "piece": piece_info,
            "title": _project_title(proj, piece_info),
            "stage": _project_stage(proj, piece_info),
            "errorCode": err_code,
        }
        entries.append(entry)
        if entry["projectId"] == project_id:
            target_entry = entry

    if target_entry is None:
        raise ProjectFilesError(404, "project_not_found", "没找到这组作品")

    target_ws = target_entry["workspace"]
    target_gid = target_entry["groupId"]
    group_entries: list[dict[str, Any]] = []
    for entry in entries:
        if target_gid != "other" and entry["groupId"] == target_gid:
            group_entries.append(entry)
        elif target_gid == "other" and entry["projectId"] == project_id:
            group_entries.append(entry)
        elif target_ws is not None and entry["workspace"] is not None and entry["workspace"].parent == target_ws.parent:
            group_entries.append(entry)

    # Deduplicate preserving order
    seen: set[str] = set()
    unique: list[dict[str, Any]] = []
    for entry in group_entries:
        if entry["projectId"] not in seen:
            seen.add(entry["projectId"])
            unique.append(entry)

    group_title = target_entry["groupTitle"]
    if group_title == "其他作品":
        group_title = target_entry["title"]
    return target_gid, group_title, unique


def _media_kind(rel_path: str, raw_kind: JsonValue = None, asset: JsonRecord | None = None) -> str:
    if raw_kind in ("video", "photo"):
        return str(raw_kind)
    if raw_kind == "image":
        return "photo"
    if isinstance(asset, dict):
        cat = str(asset.get("category") or "").lower()
        if cat == "video":
            return "video"
        if cat in ("photo", "image"):
            return "photo"
    suffix = PurePosixPath(rel_path).suffix.lower()
    if suffix in _VIDEO_EXTS:
        return "video"
    if suffix in _PHOTO_EXTS:
        return "photo"
    return "photo"


def _parse_title_and_no(file_name: str, explicit_title: str | None = None) -> tuple[str, str]:
    stem = PurePosixPath(file_name).stem
    parts = [p for p in stem.split("_") if p]
    while parts and parts[-1] == "已修":
        parts.pop()
    no = ""
    if parts and re.fullmatch(r"\d{1,4}", parts[-1]):
        no = parts.pop()
    elif parts and re.fullmatch(r"G\d+-\d+", parts[-1], re.IGNORECASE):
        no = parts.pop()

    if explicit_title and explicit_title.strip():
        clean = explicit_title.strip()
        if not no:
            m = re.search(r"(\d{2,4})$", clean)
            if m:
                no = m.group(1)
        return clean, no

    if len(parts) >= 3 and re.fullmatch(r"\d{8}", parts[0]):
        label = parts[-1]
        return (f"{label} {no}".strip() if no else label), no
    if len(parts) >= 2 and re.fullmatch(r"\d{8}", parts[0]):
        label = parts[-1]
        return (f"{label} {no}".strip() if no else label), no
    return stem, no


def _tag_values(asset: JsonRecord, latest: JsonRecord) -> list[str]:
    values: list[str] = []
    for item in latest.get("tags") or []:
        if isinstance(item, dict):
            v = item.get("value")
            if isinstance(v, str) and v.strip() and v.strip() not in values:
                values.append(v.strip())
    for item in asset.get("tags") or []:
        if isinstance(item, str) and item.strip() and item.strip() not in values:
            values.append(item.strip())
    return values


def _processing_note(latest: JsonRecord) -> str:
    proc = latest.get("processing")
    if not isinstance(proc, list) or not proc:
        return ""
    last = proc[-1]
    if isinstance(last, str):
        return last.strip()
    if isinstance(last, dict):
        for key in ("label", "note", "tool", "action", "name", "step"):
            val = last.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return ""


def _fix_note(state: Literal['fixed', 'shaky', 'toFix', 'raw'], tags: list[str], latest: JsonRecord, notes: str) -> str:
    if state == "shaky":
        return "抖"
    if state != "toFix":
        return ""
    proc = latest.get("processing")
    if isinstance(proc, list) and proc and isinstance(proc[-1], dict):
        for key in ("reason", "issue", "problem"):
            val = proc[-1].get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    for text in (*tags, str(latest.get("tierReason") or ""), notes):
        if not text:
            continue
        for kw in _KNOWN_FIX_REASONS:
            if kw != "抖" and kw in text:
                return kw
    for tag in tags:
        if tag not in _GENERIC_TAGS and len(tag) <= 8:
            # Prefer short defect-like tags only if explicitly marked
            if any(ch in tag for ch in ("暗", "灰", "曝", "糊", "噪", "色", "歪", "虚")):
                return tag
    return "要修"


def _row_state(
    *,
    asset_id: str | None,
    latest: JsonRecord | None,
    tags: list[str],
    file_name: str,
    title: str,
    has_fixed_child: bool,
) -> tuple[str, str]:
    orig_id = latest.get("originalAssetId") if isinstance(latest, dict) else None
    if has_fixed_child or (isinstance(orig_id, str) and orig_id) or "已修" in tags:
        note = _processing_note(latest) if isinstance(latest, dict) else ""
        return "fixed", note
    haystack = " ".join((*tags, file_name, title))
    if "待防抖" in haystack:
        note = _processing_note(latest) if isinstance(latest, dict) else ""
        return "shaky", note or "原片"
    if "待修" in haystack:
        note = _processing_note(latest) if isinstance(latest, dict) else ""
        return "toFix", note or ""
    note = _processing_note(latest) if isinstance(latest, dict) else ""
    return "raw", note or "原片"


def _is_raw360(file_name: str, tags: list[str], title: str) -> bool:
    if PurePosixPath(file_name).suffix.lower() in _RAW360_EXTS:
        return True
    haystack = " ".join((*tags, title))
    return "全景原片" in haystack or "全景" in haystack


def _is_unnamed(file_name: str, title: str, registered: bool) -> bool:
    stem = PurePosixPath(file_name).stem
    if _RAW_NAME_RE.match(stem) and (not title or _RAW_NAME_RE.match(title) or title == stem):
        return True
    if not registered and _RAW_NAME_RE.match(stem):
        return True
    return False


def _is_starred(latest: JsonRecord | None) -> bool:
    if not isinstance(latest, dict):
        return False
    usage = latest.get("usage")
    if not isinstance(usage, dict):
        return False
    favs = usage.get("favorites")
    if not isinstance(favs, list):
        return False
    return any(isinstance(f, dict) for f in favs)


def _used_works(latest: JsonRecord | None, work_lookup: JsonRecord) -> list[JsonRecord]:
    if not isinstance(latest, dict):
        return []
    usage = latest.get("usage")
    if not isinstance(usage, dict):
        return []
    used = usage.get("used")
    if not isinstance(used, list):
        return []
    result: list[dict[str, str]] = []
    seen: set[str] = set()
    for ref in used:
        if not isinstance(ref, dict):
            continue
        pid = ref.get("projectId")
        if not isinstance(pid, str) or not pid.strip() or pid.strip() in seen:
            continue
        clean_pid = pid.strip()
        seen.add(clean_pid)
        if clean_pid in work_lookup:
            entry = work_lookup[clean_pid]
            result.append({"projectId": clean_pid, "title": entry["title"], "stage": entry["stage"]})
        else:
            raw_title = ref.get("projectTitle") or ref.get("title") or clean_pid
            title = str(raw_title).strip() or clean_pid
            result.append({"projectId": clean_pid, "title": title, "stage": ""})
    return result


def _used_count(latest: JsonRecord | None) -> int:
    if not isinstance(latest, dict):
        return 0
    usage = latest.get("usage")
    if not isinstance(usage, dict):
        return 0
    used = usage.get("used")
    return len(used) if isinstance(used, list) else 0


def _frame_url(asset_id: str, version: int) -> str:
    return f"/api/footage/frame/{_ZERO_SCAN_ID}/{asset_id}?v={version}&w=640"


def _photo_preview_url(app: StudioApplication, project_id: str, manifest_item: JsonRecord | None) -> str | None:
    if not isinstance(manifest_item, dict):
        return None
    if manifest_item.get("media_type", manifest_item.get("type")) != "image":
        return None
    store = getattr(app, "store", None)
    state_dir = getattr(store, "state_dir", None)
    if state_dir is None:
        return None
    previews_dir = Path(state_dir) / "media-previews"
    item_id = _digest(manifest_item)[:24]
    preview = previews_dir / f"{project_id}-{item_id}.jpg"
    try:
        st = preview.lstat()
        if not stat.S_ISLNK(st.st_mode) and stat.S_ISREG(st.st_mode):
            return f"/api/review/pieces/{project_id}/media/photo/{item_id}"
    except OSError:
        return None
    return None


def _parse_captured_sort_key(value: str | None) -> tuple[int, str]:
    if not value:
        return (1, "")
    text = str(value).strip()
    if re.fullmatch(r"\d{8}", text):
        return (0, f"{text[:4]}-{text[4:6]}-{text[6:8]}T00:00:00")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return (0, f"{text}T00:00:00")
    return (0, text)


def _scene_from_relpath(rel_path: str) -> str:
    parts = PurePosixPath(rel_path).parts
    if len(parts) > 1 and parts[0]:
        return parts[0]
    return "未分场景"


def _pick_scene(rel_path: str, file_scenes: JsonRecord, asset: JsonRecord | None, latest: JsonRecord | None) -> str:
    if rel_path in file_scenes:
        return file_scenes[rel_path]
    if isinstance(latest, dict) and isinstance(latest.get("scene"), str) and latest["scene"].strip():
        return latest["scene"].strip()
    if isinstance(asset, dict) and isinstance(asset.get("scene"), str) and asset["scene"].strip():
        return asset["scene"].strip()
    return _scene_from_relpath(rel_path)


def _safe_walk_media(workspace: Path) -> list[str]:
    """Walk regular media files inside a work folder, skipping internal dirs and symlinks."""
    found: list[str] = []
    if not workspace.is_dir():
        return found
    for root_dir, dirs, files in os.walk(workspace, followlinks=False):
        rel_dir = Path(root_dir).relative_to(workspace)
        dirs[:] = sorted(
            d for d in dirs
            if not d.startswith(".") and not (len(rel_dir.parts) == 0 and d in _SKIP_DIRS)
            and not (Path(root_dir) / d).is_symlink()
        )
        for name in sorted(files):
            if name.startswith("."):
                continue
            p = Path(root_dir) / name
            try:
                st = p.lstat()
            except OSError:
                continue
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                continue
            if p.suffix.lower() not in _ALL_MEDIA_EXTS:
                continue
            found.append(p.relative_to(workspace).as_posix())
    return found


def _index_assets_maps(index: JsonRecord) -> tuple[JsonRecord, set[str]]:
    by_id: dict[str, dict[str, Any]] = {}
    has_fixed_child: set[str] = set()
    for asset in index.get("assets") or []:
        if not isinstance(asset, dict):
            continue
        aid = asset.get("assetId") or asset.get("asset_id")
        if not isinstance(aid, str) or not aid:
            continue
        by_id[aid] = asset
        for ver in asset.get("versions") or []:
            orig = ver.get("originalAssetId") if isinstance(ver, dict) else None
            if isinstance(orig, str) and orig:
                has_fixed_child.add(orig)
    return by_id, has_fixed_child


def _load_work_manifest(workspace: Path) -> tuple[JsonRecord, str | None]:
    try:
        manifest, _ = read_inbox_manifest(workspace)
    except InboxManifestError as exc:
        if exc.reason == "missing":
            return {}, None
        return {}, "manifest_unreadable"
    except (OSError, ValueError):
        return {}, "manifest_unreadable"
    by_rel: dict[str, dict[str, Any]] = {}
    if isinstance(manifest, dict) and isinstance(manifest.get("items"), list):
        for item in manifest["items"]:
            if isinstance(item, dict) and isinstance(item.get("relative_path"), str):
                by_rel[item["relative_path"]] = item
    return by_rel, None


def _compute_files_revision(index: JsonRecord, group_entries: list[JsonRecord], scene_maps: JsonRecord) -> str:
    tokens = {
        "indexRevision": index.get("revision", 0),
        "works": [
            {
                "id": e["projectId"],
                "err": e["errorCode"],
                "scenes": scene_maps.get(e["projectId"], {}),
            }
            for e in group_entries
        ],
    }
    return f"fl-{_digest(tokens)[:16]}"


def _build_group_rows(
    app: StudioApplication,
    group_entries: list[JsonRecord],
    index: JsonRecord,
    *,
    _preindexed: tuple[JsonRecord, set[str]] | None = None,
) -> tuple[list[JsonRecord], list[JsonRecord], JsonRecord, JsonRecord, str]:
    by_id, has_fixed_child = _preindexed if _preindexed is not None else _index_assets_maps(index)
    rows_by_key: dict[str, dict[str, Any]] = {}
    unreadable: list[dict[str, str]] = []
    scene_maps: dict[str, dict[str, str]] = {}
    row_locations: dict[str, dict[str, Any]] = {}

    work_lookup = {e["projectId"]: e for e in group_entries}

    for entry in group_entries:
        pid = entry["projectId"]
        title = entry["title"]
        stage = entry["stage"]
        ws = entry["workspace"]

        if entry["errorCode"] is not None:
            unreadable.append({"title": title, "code": entry["errorCode"]})
            continue
        if ws is None:
            continue

        try:
            _, usage = project_usage.load_material_usage(ws)
        except project_usage.UsageUnreadable as exc:
            unreadable.append({"title": title, "code": exc.code})
            continue
        except OSError:
            unreadable.append({"title": title, "code": "usage_unreadable"})
            continue

        try:
            file_scenes = _read_file_scenes(ws)
        except ProjectFilesError as exc:
            file_scenes = {}
            unreadable.append({"title": title, "code": exc.code})
        scene_maps[pid] = file_scenes

        manifest_items, manifest_err = _load_work_manifest(ws)
        if manifest_err:
            unreadable.append({"title": title, "code": manifest_err})

        registered_rels: set[str] = set()
        for item in usage.get("items") or []:
            rel = str(item.get("relPath") or "")
            aid = str(item.get("assetId") or "")
            if not rel or not aid:
                continue
            registered_rels.add(rel)
            asset = by_id.get(aid)
            latest = asset["versions"][-1] if isinstance(asset, dict) and asset.get("versions") else None
            version = int(asset.get("version") or (latest.get("version") if latest else 1)) if asset else 1
            file_name = PurePosixPath(rel).name
            explicit_title = asset.get("title") if isinstance(asset, dict) else None
            row_title, no = _parse_title_and_no(file_name, explicit_title)
            tags = _tag_values(asset, latest) if asset and latest else []
            notes = str(asset.get("notes") or "") if asset else ""
            state, state_note = _row_state(
                asset_id=aid,
                latest=latest,
                tags=tags,
                file_name=file_name,
                title=row_title,
                has_fixed_child=aid in has_fixed_child,
            )
            fix_note = _fix_note(state, tags, latest or {}, notes)
            kind = _media_kind(rel, None, asset)
            captured_at = (
                (latest.get("capturedAt") if isinstance(latest, dict) else None)
                or (asset.get("capturedAt") if isinstance(asset, dict) else None)
                or (manifest_items.get(rel, {}).get("created_at"))
            )
            duration_ms = (
                (latest.get("durationMs") if isinstance(latest, dict) else None)
                or (asset.get("durationMs") if isinstance(asset, dict) else None)
            )
            if duration_ms is None and rel in manifest_items:
                dur_sec = manifest_items[rel].get("duration_sec")
                if isinstance(dur_sec, (int, float)) and dur_sec > 0:
                    duration_ms = int(round(dur_sec * 1000))
            scene = _pick_scene(rel, file_scenes, asset, latest)
            key = f"a:{aid}"
            row_id = f"a-{aid}"

            if key in rows_by_key:
                existing_row = rows_by_key[key]
                if pid not in row_locations[row_id]["workIds"]:
                    row_locations[row_id]["workIds"].append(pid)
                row_locations[row_id]["rels"].append((pid, ws, rel))
                if existing_row["scene"] == "未分场景" and scene != "未分场景":
                    existing_row["scene"] = scene
                continue

            frame = _frame_url(aid, version) if asset is not None else _photo_preview_url(app, pid, manifest_items.get(rel))
            search_extra = " ".join(filter(None, (notes, _STATE_SEARCH_LABELS.get(state, ""))))
            if isinstance(latest, dict):
                for seg in latest.get("segments") or []:
                    if isinstance(seg, dict) and seg.get("visual"):
                        search_extra += " " + str(seg["visual"])
                for sp in latest.get("speech") or []:
                    if isinstance(sp, dict) and sp.get("text"):
                        search_extra += " " + str(sp["text"])

            use_in = _used_works(latest, work_lookup)
            rows_by_key[key] = {
                "rowId": row_id,
                "assetId": aid,
                "version": version,
                "title": row_title,
                "no": no,
                "fileName": file_name,
                "kind": kind,
                "frame": frame,
                "capturedAt": str(captured_at) if captured_at else None,
                "durationMs": int(duration_ms) if isinstance(duration_ms, (int, float)) else None,
                "state": state,
                "stateNote": state_note,
                "fixNote": fix_note,
                "starred": _is_starred(latest),
                "useIn": use_in,
                "usedCount": _used_count(latest),
                "scene": scene,
                "tags": tags,
                "work": pid,
                "registered": True,
                "_raw360": _is_raw360(file_name, tags, row_title),
                "_unnamed": _is_unnamed(file_name, row_title, True),
                "_search": search_extra,
            }
            row_locations[row_id] = {
                "assetId": aid,
                "registered": True,
                "workIds": [pid],
                "rels": [(pid, ws, rel)],
                "diskPath": ws / rel,
            }

        # Also inspect index usage.added for registered assets linked to this work even if missing from usage.items
        for aid, asset in by_id.items():
            key = f"a:{aid}"
            if key in rows_by_key:
                latest = asset["versions"][-1] if asset.get("versions") else {}
                added = (latest.get("usage") or {}).get("added") or []
                for ref in added:
                    if isinstance(ref, dict) and ref.get("projectId") == pid:
                        if pid not in row_locations[rows_by_key[key]["rowId"]]["workIds"]:
                            row_locations[rows_by_key[key]["rowId"]]["workIds"].append(pid)

        # Unregistered old files inside the work folder
        candidate_rels = set(manifest_items.keys())
        try:
            candidate_rels.update(_safe_walk_media(ws))
        except OSError:
            unreadable.append({"title": title, "code": "folder_unreadable"})

        for rel in sorted(candidate_rels):
            if rel in registered_rels:
                continue
            try:
                norm_rel = _validate_rel_posix(rel)
            except ProjectFilesError:
                continue
            disk_path = ws / norm_rel
            try:
                st = disk_path.lstat()
            except OSError:
                continue
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                continue
            file_name = PurePosixPath(norm_rel).name
            row_title, no = _parse_title_and_no(file_name)
            m_item = manifest_items.get(norm_rel)
            kind = _media_kind(norm_rel, m_item.get("media_type", m_item.get("type")) if m_item else None)
            dur_ms: int | None = None
            captured_at = None
            if isinstance(m_item, dict):
                captured_at = m_item.get("created_at")
                dur_sec = m_item.get("duration_sec")
                if isinstance(dur_sec, (int, float)) and dur_sec > 0:
                    dur_ms = int(round(dur_sec * 1000))
            state, state_note = _row_state(
                asset_id=None,
                latest=None,
                tags=[],
                file_name=file_name,
                title=row_title,
                has_fixed_child=False,
            )
            fix_note = _fix_note(state, [], {}, "")
            scene = _pick_scene(norm_rel, file_scenes, None, None)
            row_id = f"u-{_digest(f'{pid}:{norm_rel}')[:16]}"
            key = f"u:{pid}:{norm_rel}"
            frame = _photo_preview_url(app, pid, m_item)
            rows_by_key[key] = {
                "rowId": row_id,
                "assetId": None,
                "version": 0,
                "title": row_title,
                "no": no,
                "fileName": file_name,
                "kind": kind,
                "frame": frame,
                "capturedAt": str(captured_at) if captured_at else None,
                "durationMs": dur_ms,
                "state": state,
                "stateNote": state_note,
                "fixNote": fix_note,
                "starred": False,
                "useIn": [],
                "usedCount": 0,
                "scene": scene,
                "tags": [],
                "work": pid,
                "registered": False,
                "_raw360": _is_raw360(file_name, [], row_title),
                "_unnamed": _is_unnamed(file_name, row_title, False),
                "_search": _STATE_SEARCH_LABELS.get(state, ""),
            }
            row_locations[row_id] = {
                "assetId": None,
                "registered": False,
                "workIds": [pid],
                "rels": [(pid, ws, norm_rel)],
                "diskPath": disk_path,
            }

    # Preserve order for useIn matching group_entries
    work_order = {pid: idx for idx, pid in enumerate(work_lookup)}
    rows = list(rows_by_key.values())
    for r in rows:
        r["useIn"].sort(key=lambda u: work_order.get(u["projectId"], 9999))
    rows.sort(key=lambda r: (_parse_captured_sort_key(r["capturedAt"]), r["fileName"], r["rowId"]))
    revision = _compute_files_revision(index, group_entries, scene_maps)
    return rows, unreadable, row_locations, scene_maps, revision


def _public_row(row: JsonRecord) -> JsonRecord:
    return {k: v for k, v in row.items() if not k.startswith("_")}


def _filter_rows(
    rows: list[JsonRecord],
    row_locations: JsonRecord,
    *,
    scene: str | None = None,
    state: str | None = None,
    work: str | None = None,
    query: str | None = None,
) -> list[JsonRecord]:
    result = rows
    if scene:
        result = [r for r in result if r["scene"] == scene]
    if state:
        if state == "raw360":
            result = [r for r in result if r["_raw360"]]
        elif state == "unnamed":
            result = [r for r in result if r["_unnamed"]]
        else:
            result = [r for r in result if r["state"] == state]
    if work:
        if work == "unused":
            result = [r for r in result if not r["useIn"]]
        else:
            result = [r for r in result if work in row_locations[r["rowId"]]["workIds"]]
    if query and query.strip():
        terms = [t.lower() for t in query.strip().split() if t.strip()]
        filtered: list[dict[str, Any]] = []
        for r in result:
            hay = " ".join((
                r["title"],
                r["fileName"],
                r["capturedAt"] or "",
                r["stateNote"],
                r["fixNote"],
                r["scene"],
                " ".join(r["tags"]),
                " ".join(u["title"] for u in r["useIn"]),
                r["_search"],
            )).lower()
            if all(t in hay for t in terms):
                filtered.append(r)
        result = filtered
    return result


def _compute_span(rows: list[JsonRecord]) -> JsonRecord | None:
    times = [r["capturedAt"] for r in rows if r.get("capturedAt")]
    if not times:
        return None
    times_sorted = sorted(times, key=_parse_captured_sort_key)
    return {"from": times_sorted[0], "to": times_sorted[-1]}


def _display_scene_name(raw_name: str) -> str:
    cleaned = _SCENE_PREFIX_RE.sub("", raw_name.strip()).strip()
    return cleaned or raw_name.strip()


def _error_summary_item(project_id: str, code: str) -> JsonRecord:
    return {
        "projectId": project_id,
        "total": None,
        "videos": None,
        "photos": None,
        "scenes": [],
        "needs": None,
        "mosaic": [],
        "error": code,
    }


def _summarize_rows(rows: list[JsonRecord], unreadable: list[JsonRecord]) -> JsonRecord:
    err_code = unreadable[0]["code"] if unreadable else None
    if err_code is not None and not rows:
        return {"_error": err_code}

    videos = sum(1 for r in rows if r["kind"] == "video")
    photos = sum(1 for r in rows if r["kind"] == "photo")

    scene_counts: dict[str, int] = {}
    scene_frames: dict[str, list[str]] = {}
    fallback_frames: list[str] = []
    for r in rows:
        raw_scene = str(r.get("scene") or "").strip()
        if raw_scene and raw_scene != "未分场景":
            label = _display_scene_name(raw_scene)
            scene_counts[label] = scene_counts.get(label, 0) + 1
        frame = r.get("frame")
        if isinstance(frame, str) and frame:
            bucket = _display_scene_name(raw_scene) if raw_scene and raw_scene != "未分场景" else "未分场景"
            scene_frames.setdefault(bucket, []).append(frame)
            fallback_frames.append(frame)

    ordered_scenes = sorted(scene_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    top_scenes = [{"name": name, "count": count} for name, count in ordered_scenes[:2]]

    needs = (
        sum(1 for r in rows if r["state"] == "shaky")
        + sum(1 for r in rows if r["state"] == "toFix")
        + sum(1 for r in rows if r["_unnamed"])
    )

    mosaic: list[str] = []
    seen_frames: set[str] = set()
    scene_order = [name for name, _ in ordered_scenes]
    if "未分场景" in scene_frames:
        scene_order.append("未分场景")
    for name in scene_order:
        for frame in scene_frames.get(name, ()):
            if frame not in seen_frames:
                seen_frames.add(frame)
                mosaic.append(frame)
                break
        if len(mosaic) >= 4:
            break
    if len(mosaic) < 4:
        for frame in fallback_frames:
            if frame not in seen_frames:
                seen_frames.add(frame)
                mosaic.append(frame)
                if len(mosaic) >= 4:
                    break

    return {
        "total": len(rows),
        "videos": videos,
        "photos": photos,
        "scenes": top_scenes,
        "needs": needs,
        "mosaic": mosaic,
        "error": err_code,
    }


def summarize_project_files(app: StudioApplication, *, project_ids: list[str]) -> JsonRecord:
    """Read-only batch summary for 1..12 projects while reading the asset index once."""
    if not isinstance(project_ids, list) or not (1 <= len(project_ids) <= 12):
        raise ProjectFilesError(422, "invalid_project_ids", "一次只能查 1 到 12 个项目")
    clean_ids: list[str] = []
    for raw_pid in project_ids:
        if not isinstance(raw_pid, str) or not raw_pid.strip():
            raise ProjectFilesError(422, "invalid_project_ids", "项目编号不对")
        clean_ids.append(raw_pid.strip())

    store = getattr(app, "store", None)
    if store is None or not hasattr(store, "list_projects"):
        raise ProjectFilesError(503, "files_unreadable", "作品列表读不到")
    try:
        projects = store.list_projects()
    except (ProjectStoreError, OSError, ValueError, TypeError) as exc:
        raise ProjectFilesError(503, "files_unreadable", "作品列表读不到") from exc

    index = _load_index_strict(app)
    by_id, has_fixed_child = _index_assets_maps(index)

    entry_by_pid: dict[str, dict[str, Any]] = {}
    entries_by_parent: dict[Path, list[dict[str, Any]]] = {}
    for proj in projects:
        if not isinstance(proj, dict) or not proj.get("id"):
            continue
        pid = str(proj["id"])
        connected = bool((proj.get("local_workspace") or {}).get("connected"))
        ws: Path | None = None
        err_code: str | None = None
        if connected:
            try:
                ws = store.local_workspace_path(pid)
            except (ProjectStoreError, OSError):
                err_code = "workspace_unreadable"
        entry = {
            "project": proj,
            "projectId": pid,
            "groupId": _digest(str(ws.parent))[:20] if ws is not None else "other",
            "groupTitle": "",
            "workspace": ws,
            "piece": None,
            "title": _project_title(proj, None),
            "stage": _project_stage(proj, None),
            "errorCode": err_code,
        }
        entry_by_pid[pid] = entry
        if ws is not None:
            entries_by_parent.setdefault(ws.parent, []).append(entry)

    parent_has_manifest: dict[Path, bool] = {}
    group_cache: dict[tuple[str, ...], dict[str, Any]] = {}
    items: list[dict[str, Any]] = []
    for pid in clean_ids:
        target = entry_by_pid.get(pid)
        if target is None:
            items.append(_error_summary_item(pid, "project_not_found"))
            continue
        if target["errorCode"] is not None:
            items.append(_error_summary_item(pid, target["errorCode"]))
            continue
        ws = target["workspace"]
        if ws is None:
            items.append(
                {
                    "projectId": pid,
                    "total": 0,
                    "videos": 0,
                    "photos": 0,
                    "scenes": [],
                    "needs": 0,
                    "mosaic": [],
                    "error": None,
                }
            )
            continue
        parent = ws.parent
        has_manifest = parent_has_manifest.get(parent)
        if has_manifest is None:
            try:
                has_manifest = (parent / "project-manifest.json").is_file()
            except OSError:
                has_manifest = False
            parent_has_manifest[parent] = has_manifest
        group_entries = entries_by_parent.get(parent, [target]) if has_manifest else [target]
        cache_key = tuple(e["projectId"] for e in group_entries)
        cached = group_cache.get(cache_key)
        if cached is None:
            try:
                rows, unreadable, _locs, _scenes, _rev = _build_group_rows(
                    app, group_entries, index, _preindexed=(by_id, has_fixed_child)
                )
                cached = _summarize_rows(rows, unreadable)
            except ProjectFilesError as exc:
                cached = {"_error": exc.code}
            except PermissionError:
                cached = {"_error": "folder_denied"}
            except (OSError, ValueError, TypeError):
                cached = {"_error": "files_unreadable"}
            group_cache[cache_key] = cached
        if "_error" in cached:
            items.append(_error_summary_item(pid, cached["_error"]))
        else:
            items.append({"projectId": pid, **cached})
    return {"items": items}


def show_project_files(
    app: StudioApplication,
    *,
    project_id: str,
    scene: str | None = None,
    state: str | None = None,
    work: str | None = None,
    query: str | None = None,
    cursor: str | None = None,
) -> JsonRecord:
    _, group_title, group_entries = _resolve_group(app, project_id)
    index = _load_index_strict(app)
    rows, unreadable, row_locations, _, revision = _build_group_rows(app, group_entries, index)

    scene_counts: dict[str, int] = {}
    for r in rows:
        scene_counts[r["scene"]] = scene_counts.get(r["scene"], 0) + 1
    scenes = [{"name": name, "count": scene_counts[name]} for name in sorted(scene_counts)]

    states = {
        "shaky": sum(1 for r in rows if r["state"] == "shaky"),
        "toFix": sum(1 for r in rows if r["state"] == "toFix"),
        "fixed": sum(1 for r in rows if r["state"] == "fixed"),
        "raw360": sum(1 for r in rows if r["_raw360"]),
        "unnamed": sum(1 for r in rows if r["_unnamed"]),
    }

    works = []
    for entry in group_entries:
        pid = entry["projectId"]
        cnt = sum(1 for r in rows if pid in row_locations[r["rowId"]]["workIds"])
        works.append({"projectId": pid, "title": entry["title"], "count": cnt})

    unused_count = sum(1 for r in rows if not r["useIn"])

    filtered = _filter_rows(rows, row_locations, scene=scene, state=state, work=work, query=query)
    span = _compute_span(filtered)

    offset = 0
    if cursor is not None and cursor != "":
        if not _CURSOR_RE.fullmatch(cursor):
            raise ProjectFilesError(422, "invalid_cursor", "翻页位置不对，请刷新后再试")
        offset = int(cursor)

    page = filtered[offset:offset + PAGE_SIZE]
    next_cursor = str(offset + PAGE_SIZE) if offset + PAGE_SIZE < len(filtered) else None

    return {
        "projectId": project_id,
        "groupTitle": group_title,
        "workCount": len(group_entries),
        "total": len(rows),
        "shown": len(filtered),
        "span": span,
        "scenes": scenes,
        "states": states,
        "works": works,
        "unusedCount": unused_count,
        "rows": [_public_row(r) for r in page],
        "cursor": next_cursor,
        "revision": revision,
        "unreadable": unreadable,
    }


def _check_expected_revision(actual: str, expected: JsonValue) -> None:
    if isinstance(expected, str) and expected.startswith("fl-") and expected != actual:
        raise ProjectFilesError(409, "stale_revision", "素材列表刚变过，刷新后再试一次")


def mark_project_files(
    app: StudioApplication,
    *,
    project_id: str,
    row_ids: list[str],
    action: str,
    expected_revision: JsonValue = None,
) -> JsonRecord:
    if action not in ("star", "unstar"):
        raise ProjectFilesError(422, "invalid_action", "不支持这个操作")
    _, _, group_entries = _resolve_group(app, project_id)
    index = _load_index_strict(app)
    _, _, row_locations, scene_maps, revision = _build_group_rows(app, group_entries, index)
    _check_expected_revision(revision, expected_revision)

    asset_ids: list[str] = []
    for rid in row_ids:
        loc = row_locations.get(rid)
        if loc is None:
            raise ProjectFilesError(404, "row_not_found", "没找到这条素材，刷新后再试")
        if not loc["registered"] or not loc["assetId"]:
            raise ProjectFilesError(422, "not_registered", "没登记的旧素材不能收藏")
        if loc["assetId"] not in asset_ids:
            asset_ids.append(loc["assetId"])

    idx_path = _index_path(app)
    stamp = now_iso()
    with asset_library_index._locked(idx_path):
        try:
            raw = asset_library_index._read(idx_path)
            current = asset_library_index._upgrade(raw)
        except (FileNotFoundError, asset_library_index.AssetIndexError, OSError, ValueError, TypeError) as exc:
            raise ProjectFilesError(503, "files_unreadable", "素材索引没读到，归档里的原片没有动") from exc

        working = json.loads(json.dumps(current))
        for aid in asset_ids:
            existing = asset_library_index.get_asset(working, aid)
            if existing is None:
                raise ProjectFilesError(404, "row_not_found", "没找到这条素材，刷新后再试")
            latest = existing["versions"][-1]
            usage = dict(latest.get("usage") or {"favorites": [], "added": [], "used": []})
            favs = [f for f in (usage.get("favorites") or []) if isinstance(f, dict)]
            if action == "star":
                if not any(f.get("startMs") is None and f.get("endMs") is None for f in favs):
                    favs.append({"at": stamp, "startMs": None, "endMs": None})
            else:
                favs = [f for f in favs if not (f.get("startMs") is None and f.get("endMs") is None)]
            usage["favorites"] = favs
            payload = {**existing, "usage": usage}
            working, _ = asset_library_index.upsert_asset(working, payload)
        if working != current:
            asset_library_index._write(idx_path, working)
        new_revision = _compute_files_revision(working, group_entries, scene_maps)
        return {
            "action": action,
            "rowIds": list(row_ids),
            "updated": len(asset_ids),
            "revision": new_revision,
            "indexRevision": int(working["revision"]),
        }


def move_project_files_scene(
    app: StudioApplication,
    *,
    project_id: str,
    row_ids: list[str],
    scene: str,
    expected_revision: JsonValue = None,
) -> JsonRecord:
    clean_scene = str(scene or "").strip()
    if not clean_scene or len(clean_scene) > 64 or "/" in clean_scene or "\\" in clean_scene or "\x00" in clean_scene:
        raise ProjectFilesError(422, "invalid_scene", "场景名字不对，换一个试试")
    _, _, group_entries = _resolve_group(app, project_id)
    index = _load_index_strict(app)
    _, _, row_locations, scene_maps, revision = _build_group_rows(app, group_entries, index)
    _check_expected_revision(revision, expected_revision)

    per_work_updates: dict[str, tuple[Path, list[str]]] = {}
    for rid in row_ids:
        loc = row_locations.get(rid)
        if loc is None:
            raise ProjectFilesError(404, "row_not_found", "没找到这条素材，刷新后再试")
        for pid, ws, rel in loc["rels"]:
            entry = per_work_updates.setdefault(pid, (ws, []))
            if rel not in entry[1]:
                entry[1].append(rel)

    # Hold parent-dir locks in deterministic order across read-modify-write so rapid updates never drop each other.
    sorted_updates = sorted(
        per_work_updates.items(),
        key=lambda item: str((item[1][0] / FILE_SCENES_RELPATH).resolve()),
    )
    updated_scenes = dict(scene_maps)
    with ExitStack() as stack:
        for _, (ws, _) in sorted_updates:
            stack.enter_context(asset_library_index._locked(ws / FILE_SCENES_RELPATH))
        prepared: list[tuple[str, Path, dict[str, str]]] = []
        for pid, (ws, rels) in sorted_updates:
            current_scenes = _read_file_scenes(ws)
            for rel in rels:
                current_scenes[rel] = clean_scene
            prepared.append((pid, ws, current_scenes))
        for pid, ws, new_map in prepared:
            _write_file_scenes(ws, new_map)
            updated_scenes[pid] = new_map

    return {
        "scene": clean_scene,
        "rowIds": list(row_ids),
        "updated": len(row_ids),
        "revision": _compute_files_revision(index, group_entries, updated_scenes),
    }


def reveal_project_file(
    app: StudioApplication,
    *,
    project_id: str,
    row_id: str | None = None,
    row_ids: list[str] | None = None,
) -> JsonRecord:
    runner = getattr(app, "files_reveal_runner", None)
    if runner is None and sys.platform != "darwin":
        raise ProjectFilesError(503, "not_supported", "这台设备不支持在访达里打开")

    raw_ids = list(row_ids) if isinstance(row_ids, list) else ([row_id] if row_id else [])
    targets: list[str] = []
    for rid in raw_ids:
        if isinstance(rid, str) and rid and rid not in targets:
            targets.append(rid)
    if not targets:
        raise ProjectFilesError(422, "invalid_request", "先选要打开的文件")
    if len(targets) > 20:
        raise ProjectFilesError(422, "too_many_files", "一次最多 20 个")

    _, _, group_entries = _resolve_group(app, project_id)
    index = _load_index_strict(app)
    _, _, row_locations, _, _ = _build_group_rows(app, group_entries, index)

    media_root = _media_root(app)
    resolved_paths: list[Path] = []
    for rid in targets:
        loc = row_locations.get(rid)
        if loc is None:
            raise ProjectFilesError(404, "row_not_found", "没找到这条素材，刷新后再试")
        disk_path: Path = loc["diskPath"]
        try:
            st = disk_path.lstat()
            resolved = disk_path.resolve(strict=True)
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                raise ProjectFilesError(404, "row_not_found", "原文件不在这里了")
            if not resolved.is_relative_to(media_root):
                raise ProjectFilesError(403, "outside_allowed", "不能打开素材目录外面的文件")
        except FileNotFoundError as exc:
            raise ProjectFilesError(404, "row_not_found", "原文件不在这里了") from exc
        except OSError as exc:
            raise ProjectFilesError(503, "files_unreadable", "文件位置读不到") from exc
        resolved_paths.append(resolved)

    try:
        if callable(runner):
            runner(resolved_paths)
        else:
            subprocess.run(
                ["/usr/bin/open", "-R", *(str(p) for p in resolved_paths)],
                check=True,
                capture_output=True,
                text=True,
                timeout=15,
            )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ProjectFilesError(503, "files_unreadable", "没能打开访达") from exc

    return {
        "revealed": True,
        "rowId": targets[0],
        "rowIds": targets,
        "count": len(resolved_paths),
        "fileName": resolved_paths[0].name,
    }


def _handle_files(ctx: RequestContext, op: str, value: JsonRecord) -> tuple[int, JsonRecord]:
    try:
        if op == "footage.files.summary":
            data = summarize_project_files(ctx.app, project_ids=value["projectIds"])
            return 200, {"ok": True, "data": data}
        if op == "footage.files.show":
            data = show_project_files(
                ctx.app,
                project_id=value["projectId"],
                scene=value.get("scene"),
                state=value.get("state"),
                work=value.get("work"),
                query=value.get("query"),
                cursor=value.get("cursor"),
            )
            return 200, {"ok": True, "data": data}
        if op == "footage.files.mark":
            expected = value.get("expectedRevision", value.get("revision"))
            data = mark_project_files(
                ctx.app,
                project_id=value["projectId"],
                row_ids=value["rowIds"],
                action=value["action"],
                expected_revision=expected,
            )
            return 200, {"ok": True, "data": data}
        if op == "footage.files.scene":
            expected = value.get("expectedRevision", value.get("revision"))
            data = move_project_files_scene(
                ctx.app,
                project_id=value["projectId"],
                row_ids=value["rowIds"],
                scene=value["scene"],
                expected_revision=expected,
            )
            return 200, {"ok": True, "data": data}
        if op == "footage.files.reveal":
            data = reveal_project_file(
                ctx.app,
                project_id=value["projectId"],
                row_id=value.get("rowId"),
                row_ids=value.get("rowIds"),
            )
            return 200, {"ok": True, "data": data}
        return 404, {"ok": False, "error": {"code": "route_not_found", "message": "接口不存在"}}
    except ProjectFilesError as exc:
        return exc.status, {"ok": False, "error": {"code": exc.code, "message": exc.message}}
    except PermissionError:
        return 403, {"ok": False, "error": {"code": "folder_denied", "message": "这个文件夹不让读"}}
    except OSError:
        return 503, {"ok": False, "error": {"code": "files_unreadable", "message": "素材没读到，归档里的原片没有动"}}


def footage_bindings():
    """Register footage.files.{summary,show,mark,scene,reveal}."""
    id_text = {"type": "string", "minLength": 1, "maxLength": 128}
    opt_text = {"type": "string", "maxLength": 200}
    row_id = {"type": "string", "minLength": 1, "maxLength": 160}
    rev = {"type": ["integer", "string"]}
    key = {"type": "string", "minLength": 1, "maxLength": 200}
    failure = {"type": "object", "required": ["ok", "error"], "properties": {"ok": {"const": False}}}

    def ok(*names: str) -> JsonRecord:
        return {
            "type": "object",
            "required": ["ok", "data"],
            "properties": {"ok": {"const": True}, "data": {"type": "object", "required": list(names)}},
        }

    yield {
        "op": "footage.files.summary",
        "authorization": "agent",
        "readOnly": True,
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectIds"],
            "properties": {
                "projectIds": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 12,
                    "items": id_text,
                },
                "key": key,
                "revision": rev,
            },
        },
        "responses": {
            "200": ok("items"),
            **{code: failure for code in ("400", "403", "404", "422", "503")},
        },
    }, _handle_files

    yield {
        "op": "footage.files.show",
        "authorization": "agent",
        "readOnly": True,
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId"],
            "properties": {
                "projectId": id_text,
                "scene": opt_text,
                "state": {"type": "string", "enum": list(_STATE_KEYS)},
                "work": opt_text,
                "query": {"type": "string", "maxLength": 500},
                "cursor": {"type": "string", "maxLength": 32},
                "key": key,
                "revision": rev,
            },
        },
        "responses": {
            "200": ok(
                "projectId", "groupTitle", "workCount", "total", "shown",
                "span", "scenes", "states", "works", "unusedCount",
                "rows", "cursor", "revision", "unreadable",
            ),
            **{code: failure for code in ("400", "403", "404", "422", "503")},
        },
    }, _handle_files

    yield {
        "op": "footage.files.mark",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId", "rowIds", "action"],
            "properties": {
                "projectId": id_text,
                "rowIds": {"type": "array", "minItems": 1, "maxItems": 500, "items": row_id},
                "action": {"type": "string", "enum": ["star", "unstar"]},
                "expectedRevision": rev,
                "key": key,
                "revision": rev,
            },
        },
        "responses": {
            "200": ok("action", "rowIds", "updated", "revision"),
            **{code: failure for code in ("400", "403", "404", "409", "422", "428", "503")},
        },
    }, _handle_files

    yield {
        "op": "footage.files.scene",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId", "rowIds", "scene"],
            "properties": {
                "projectId": id_text,
                "rowIds": {"type": "array", "minItems": 1, "maxItems": 500, "items": row_id},
                "scene": {"type": "string", "minLength": 1, "maxLength": 64},
                "expectedRevision": rev,
                "key": key,
                "revision": rev,
            },
        },
        "responses": {
            "200": ok("scene", "rowIds", "updated", "revision"),
            **{code: failure for code in ("400", "403", "404", "409", "422", "428", "503")},
        },
    }, _handle_files

    yield {
        "op": "footage.files.reveal",
        "authorization": "browser",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId"],
            "properties": {
                "projectId": id_text,
                "rowId": row_id,
                "rowIds": {"type": "array", "minItems": 1, "maxItems": 500, "items": row_id},
                "key": key,
                "revision": rev,
            },
        },
        "responses": {
            "200": ok("revealed", "rowId", "fileName"),
            **{code: failure for code in ("400", "403", "404", "422", "503")},
        },
    }, _handle_files


__all__ = [
    "FILE_SCENES_RELPATH",
    "ProjectFilesError",
    "footage_bindings",
    "mark_project_files",
    "move_project_files_scene",
    "reveal_project_file",
    "show_project_files",
    "summarize_project_files",
]

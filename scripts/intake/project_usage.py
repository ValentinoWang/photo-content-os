#!/usr/bin/env python3
"""Read-only lookup of which works currently reference each archived asset."""

from __future__ import annotations
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord
    from studio.server import StudioApplication


import sys as _sys
from pathlib import Path as _Path

_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT_DIR not in _sys.path:
    _sys.path.insert(0, _SCRIPTS_ROOT_DIR)

import json
import os
import re
import stat
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from intake import asset_library_index

_PROJECT_DOCS = ("06_edit_decision_list.json", "project-manifest.json")
_UNCONNECTED_CODES = frozenset({"workspace_not_connected", "workspace_not_found"})
MATERIAL_USAGE_RELPATH = "ai-analysis/material-usage.json"
MATERIAL_USAGE_SCHEMA_VERSION = 1
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class UsageUnreadable(RuntimeError):
    """Raised when any source of work usage cannot be read safely."""

    def __init__(self, reason: str, message: str = "没读到作品用了哪些素材，先没动") -> None:
        super().__init__(message)
        self.status = 503
        self.code = "usage_unreadable"
        self.reason = reason
        self.message = message


def _add_ref(usage_map: dict[str, list[str]], asset_id: str, label: str) -> None:
    text = str(label or "").strip()
    if not asset_id or not text:
        return
    refs = usage_map.setdefault(asset_id, [])
    if text not in refs:
        refs.append(text)


def _project_label(project: JsonRecord) -> str:
    return str(project.get("title") or project.get("name") or project.get("id") or "未命名作品").strip()


def _index_path(app: StudioApplication) -> Path | None:
    explicit = getattr(app, "asset_index_path", None)
    if explicit is not None:
        return Path(explicit)
    store = getattr(app, "store", None)
    state_dir = getattr(store, "state_dir", None)
    if state_dir is None:
        return None
    return Path(state_dir) / "asset-library" / asset_library_index.INDEX_NAME


def _collect_index_tokens(index: JsonRecord) -> tuple[list[str], dict[str, set[str]]]:
    asset_ids: list[str] = []
    tokens: dict[str, set[str]] = {}

    def register(token: object, aid: str) -> None:
        if isinstance(token, str) and token:
            tokens.setdefault(token, set()).add(aid)

    for asset in index.get("assets") or []:
        aid = asset.get("asset_id")
        if not isinstance(aid, str) or not aid:
            continue
        asset_ids.append(aid)
        register(aid, aid)
        register(asset.get("sha256"), aid)
        register(asset.get("source_sha256"), aid)
        register(asset.get("source_relative_path"), aid)
        for version in asset.get("versions") or []:
            register(version.get("sha256"), aid)
            for loc in version.get("locations") or []:
                if isinstance(loc, dict):
                    register(loc.get("path"), aid)
    return asset_ids, tokens


def _collect_index_usage(index: JsonRecord, usage_map: dict[str, list[str]]) -> None:
    for asset in index.get("assets") or []:
        aid = asset.get("asset_id")
        if not isinstance(aid, str) or not aid:
            continue
        source_project = asset.get("source_project")
        if source_project:
            _add_ref(usage_map, aid, str(asset.get("projectName") or source_project))
        for version in asset.get("versions") or []:
            usage = version.get("usage") or {}
            for kind in ("used", "added"):
                for ref in usage.get(kind) or []:
                    if isinstance(ref, dict):
                        label = (
                            ref.get("projectTitle")
                            or ref.get("title")
                            or ref.get("projectName")
                            or ref.get("projectId")
                        )
                    else:
                        label = str(ref)
                    if label:
                        _add_ref(usage_map, aid, str(label))


def _load_index_strict(app: StudioApplication) -> JsonRecord:
    path = _index_path(app)
    if path is None:
        return asset_library_index.empty_index()
    try:
        return asset_library_index.load_index(path)
    except (asset_library_index.AssetIndexError, OSError, ValueError, TypeError) as exc:
        raise UsageUnreadable("素材索引读不到") from exc


def _validate_relative_posix(raw: object) -> str:
    if not isinstance(raw, str) or not raw or raw != raw.strip():
        raise UsageUnreadable("作品素材清单坏了，先没动")
    if "\\" in raw or "\x00" in raw or raw == "." or PurePosixPath(raw).is_absolute() or PureWindowsPath(raw).drive:
        raise UsageUnreadable("作品素材清单坏了，先没动")
    parsed = PurePosixPath(raw)
    if parsed.as_posix() != raw or any(part in {"", ".", "..", "~"} for part in parsed.parts):
        raise UsageUnreadable("作品素材清单坏了，先没动")
    return raw


def empty_material_usage() -> JsonRecord:
    return {
        "schema_version": MATERIAL_USAGE_SCHEMA_VERSION,
        "revision": 0,
        "updated_at": None,
        "items": [],
    }


def validate_material_usage(data: object) -> JsonRecord:
    if not isinstance(data, dict):
        raise UsageUnreadable("作品素材清单坏了，先没动")
    if type(data.get("schema_version")) is not int or data["schema_version"] != MATERIAL_USAGE_SCHEMA_VERSION:
        raise UsageUnreadable("作品素材清单版本不对，先没动")
    revision = data.get("revision")
    if type(revision) is not int or revision < 0:
        raise UsageUnreadable("作品素材清单坏了，先没动")
    updated_at = data.get("updated_at")
    if updated_at is not None and not isinstance(updated_at, str):
        raise UsageUnreadable("作品素材清单坏了，先没动")
    items = data.get("items")
    if not isinstance(items, list):
        raise UsageUnreadable("作品素材清单坏了，先没动")
    for item in items:
        if not isinstance(item, dict):
            raise UsageUnreadable("作品素材清单坏了，先没动")
        _validate_relative_posix(item.get("relPath"))
        aid = item.get("assetId")
        if not isinstance(aid, str) or not aid or aid != aid.strip():
            raise UsageUnreadable("作品素材清单坏了，先没动")
        sha = item.get("sha256")
        if not isinstance(sha, str) or not _SHA256_RE.fullmatch(sha):
            raise UsageUnreadable("作品素材清单坏了，先没动")
        if "size" in item and (type(item["size"]) is not int or item["size"] < 0):
            raise UsageUnreadable("作品素材清单坏了，先没动")
        ranges = item.get("ranges")
        if not isinstance(ranges, list):
            raise UsageUnreadable("作品素材清单坏了，先没动")
        for r in ranges:
            if not isinstance(r, dict):
                raise UsageUnreadable("作品素材清单坏了，先没动")
            start_ms, end_ms = r.get("startMs"), r.get("endMs")
            if type(start_ms) is not int or type(end_ms) is not int or start_ms < 0 or end_ms <= start_ms:
                raise UsageUnreadable("作品素材清单坏了，先没动")
        receipt_ids = item.get("receiptIds")
        if not isinstance(receipt_ids, list) or any(not isinstance(rid, str) or not rid for rid in receipt_ids):
            raise UsageUnreadable("作品素材清单坏了，先没动")
    return data


def load_material_usage(workspace: Path) -> tuple[bool, JsonRecord]:
    """Load ``ai-analysis/material-usage.json`` strictly. Never masks corruption."""
    usage_path = Path(workspace) / MATERIAL_USAGE_RELPATH
    try:
        st = usage_path.lstat()
    except FileNotFoundError:
        return False, empty_material_usage()
    except OSError as exc:
        raise UsageUnreadable("作品素材清单读不到，先没动") from exc
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise UsageUnreadable("作品素材清单文件异常，先没动")
    try:
        raw = json.loads(usage_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False, empty_material_usage()
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise UsageUnreadable("作品素材清单坏了，先没动") from exc
    return True, validate_material_usage(raw)


def _is_external_volume_missing(ws_path: Path) -> bool:
    parts = ws_path.parts
    if len(parts) < 3 or parts[0] != "/" or parts[1] != "Volumes":
        return False
    vol_root = Path(parts[0], parts[1], parts[2])
    try:
        return not vol_root.is_dir()
    except OSError:
        return True


def assets_in_use(app: StudioApplication) -> dict[str, list[str]]:
    """Return ``{asset_id: [work_label, ...]}`` across index, hook, and project docs.

    Raises ``UsageUnreadable`` (without exposing host paths) if the index,
    usage hook, project list, any connected workspace pointer, or any project
    document cannot be read. Unconnected workspaces and missing optional files
    are treated as normal and skipped.
    """
    usage_map: dict[str, list[str]] = {}
    index = _load_index_strict(app)
    all_asset_ids, token_map = _collect_index_tokens(index)
    _collect_index_usage(index, usage_map)

    checker = getattr(app, "check_assets_in_use", None)
    if callable(checker):
        try:
            hook_result = checker(sorted(all_asset_ids))
        except UsageUnreadable:
            raise
        except (OSError, ValueError, RuntimeError, TypeError) as exc:
            raise UsageUnreadable("作品占用记录读不到") from exc
        if isinstance(hook_result, dict):
            for aid, labels in hook_result.items():
                if isinstance(labels, str):
                    _add_ref(usage_map, str(aid), labels)
                elif isinstance(labels, (list, tuple, set)):
                    for lbl in labels:
                        _add_ref(usage_map, str(aid), str(lbl))
        elif isinstance(hook_result, (list, tuple, set)):
            for aid in hook_result:
                _add_ref(usage_map, str(aid), "作品工程")
        elif hook_result:
            for aid in all_asset_ids:
                _add_ref(usage_map, aid, "作品工程")

    store = getattr(app, "store", None)
    if store is None or not hasattr(store, "list_projects"):
        return usage_map

    try:
        projects = store.list_projects()
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
        raise UsageUnreadable("作品列表读不到") from exc
    if not isinstance(projects, list):
        raise UsageUnreadable("作品列表格式不对")

    has_ws_fn = hasattr(store, "local_workspace_path")
    read_docs: set[Path] = set()
    token_items = list(token_map.items())

    for project in projects:
        if not isinstance(project, dict):
            raise UsageUnreadable("作品列表内容异常")
        pid = project.get("id")
        if not pid or not has_ws_fn:
            continue
        label = _project_label(project)
        try:
            workspace = store.local_workspace_path(pid)
        except FileNotFoundError:
            continue
        except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
            if getattr(exc, "code", None) in _UNCONNECTED_CODES:
                continue
            raise UsageUnreadable("作品工作区位置读不到") from exc

        if workspace is None or str(workspace) == "":
            continue
        ws_path = Path(workspace)
        try:
            if not ws_path.is_dir():
                if _is_external_volume_missing(ws_path):
                    raise UsageUnreadable("作品所在外接盘没插，没读到作品用了哪些素材")
                continue
        except FileNotFoundError:
            if _is_external_volume_missing(ws_path):
                raise UsageUnreadable("作品所在外接盘没插，没读到作品用了哪些素材")
            continue
        except OSError as exc:
            raise UsageUnreadable("作品工作区读不到") from exc

        _, mat_usage = load_material_usage(ws_path)
        for item in mat_usage["items"]:
            aid = item["assetId"]
            _add_ref(usage_map, aid, label)
            for matched_id in token_map.get(item["sha256"], ()):
                _add_ref(usage_map, matched_id, label)

        for rel_doc in _PROJECT_DOCS:
            doc_path = ws_path / rel_doc
            try:
                doc_path.lstat()
            except FileNotFoundError:
                continue
            except OSError as exc:
                raise UsageUnreadable("作品文稿读不到") from exc
            if not os.path.isfile(doc_path):
                continue
            if doc_path in read_docs:
                continue
            read_docs.add(doc_path)
            try:
                raw = doc_path.read_text(encoding="utf-8")
            except FileNotFoundError:
                continue
            except (OSError, UnicodeDecodeError) as exc:
                raise UsageUnreadable("作品文稿读不到") from exc
            if not token_items:
                continue
            for token, matched_ids in token_items:
                if token in raw:
                    for aid in matched_ids:
                        _add_ref(usage_map, aid, label)

    return usage_map

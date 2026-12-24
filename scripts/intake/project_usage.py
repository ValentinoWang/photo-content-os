#!/usr/bin/env python3
"""Read-only lookup of which works currently reference each archived asset."""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT_DIR not in _sys.path:
    _sys.path.insert(0, _SCRIPTS_ROOT_DIR)

import os
from pathlib import Path
from typing import Any

from intake import asset_library_index

_PROJECT_DOCS = ("06_edit_decision_list.json", "project-manifest.json")
_UNCONNECTED_CODES = frozenset({"workspace_not_connected", "workspace_not_found"})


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


def _project_label(project: dict[str, Any]) -> str:
    return str(project.get("title") or project.get("name") or project.get("id") or "未命名作品").strip()


def _index_path(app: Any) -> Path | None:
    explicit = getattr(app, "asset_index_path", None)
    if explicit is not None:
        return Path(explicit)
    store = getattr(app, "store", None)
    state_dir = getattr(store, "state_dir", None)
    if state_dir is None:
        return None
    return Path(state_dir) / "asset-library" / asset_library_index.INDEX_NAME


def _collect_index_tokens(index: dict[str, Any]) -> tuple[list[str], dict[str, set[str]]]:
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


def _collect_index_usage(index: dict[str, Any], usage_map: dict[str, list[str]]) -> None:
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


def _load_index_strict(app: Any) -> dict[str, Any]:
    path = _index_path(app)
    if path is None:
        return asset_library_index.empty_index()
    try:
        return asset_library_index.load_index(path)
    except (asset_library_index.AssetIndexError, OSError, ValueError, TypeError) as exc:
        raise UsageUnreadable("素材索引读不到") from exc


def assets_in_use(app: Any) -> dict[str, list[str]]:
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
                continue
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise UsageUnreadable("作品工作区读不到") from exc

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

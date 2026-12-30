"""One Studio registrar for the footage line. All search commands are read-only."""
from __future__ import annotations

import base64
from importlib import import_module
from importlib.util import find_spec

from studio.constants import STATIC_ROOT
from studio.desk.registry import Registry

from intake import asset_library_index
from intake.text_search import InvalidFilter, _scope, _versions, _vocabulary, find_assets, find_segments


def _slots():
    modules = {
        "inbox": ("names", "archive", "target", "rename", "copies", "tiers", "long", "ask", "put", "cut"),
        "files": ("storage",),
        "library": ("tags", "topics", "segments", "said", "where"),
        "settings": ("speech",),
    }
    return [{"screen": screen, "name": name, "module": f"{screen}-{name}"}
            for screen, names in modules.items() for name in names
            if (STATIC_ROOT / "pages" / f"{screen}-{name}.js").is_file()]


OWNERS = (
    "studio.inbox_manifest", "intake.plan_inbox_batches", "intake.select_repeat_photo_groups",
    "media_ops.rename_media_file", "media_ops.validate_media_decisions", "intake.archive_batch",
    "intake.project_usage", "intake.archive_replica", "intake.archive_eviction",
    "media_ops.archive_rename", "media_ops.project_files", "media_ops.processing_history",
    "media_ops.local_mend",
    "intake.tag_categories", "intake.segment_actions", "intake.topic_matches",
    "intake.split_long_video", "intake.local_speech", "intake.fetch_asset", "intake.footage_tiers",
    "intake.inbox_desk", "intake.told_sentence", "intake.take_assets", "intake.trip_text",
    "intake.trip_text_send", "intake.trip_text_open", "intake.trip_text_jobs",
    "intake.trip_text_board",
)


def _extensions():
    """Owners expose footage_bindings() yielding (spec, handler) pairs.

    Only import installed owners at registration. Never expose arbitrary Python functions,
    especially unbound write actions. A broken installed owner must fail startup.
    """
    for name in OWNERS:
        module = find_spec(name)
        if module is None:
            continue
        provider = getattr(import_module(name), "footage_bindings", None)
        if provider is not None:
            yield from provider()


def _failure(status, code, message):
    return status, {"ok": False, "error": {"code": code, "message": message}}


def _thumbnail(root, row):
    """Only a registered local derivative, never a path supplied by the client."""
    refs = row.get("thumbnails") or [row.get("thumbRef")]
    ref = refs[0]
    if isinstance(ref, dict):
        ref = ref.get("path")
    if not ref:
        return {"state": "missing"}
    try:
        relative = asset_library_index.validate_relative_path(ref, "thumbnail")
        path = (root / relative).resolve(strict=True)
        if not path.is_relative_to(root) or not path.is_file() or path.suffix.lower() not in (".jpg", ".jpeg", ".png", ".webp"):
            return {"state": "unreadable"}
        with path.open("rb") as file:
            data = file.read(256 * 1024 + 1)
        if len(data) > 256 * 1024:
            return {"state": "unreadable"}
        if data.startswith(b"\xff\xd8\xff"):
            mime = "jpeg"
        elif data.startswith(b"\x89PNG\r\n\x1a\n"):
            mime = "png"
        elif data.startswith(b"RIFF") and data[8:12] == b"WEBP":
            mime = "webp"
        else:
            return {"state": "unreadable"}
        return {"state": "ready", "src": f"data:image/{mime};base64,{base64.b64encode(data).decode()}"}
    except FileNotFoundError:
        return {"state": "missing"}
    except (OSError, ValueError, RuntimeError):
        return {"state": "unreadable"}


def _read(ctx, op, value):
    try:
        path = ctx.app.asset_index_path
        index = asset_library_index.load_index(path)
        params = {k: v for k, v in value.items() if k not in ("key", "revision")}
        if op == "assets.thumbnail":
            rows = _versions(index, _scope(params["assetVersions"]))
            root = path.parent.resolve()
            data = {"images": [{"assetId": r["assetId"], "version": r["version"], **_thumbnail(root, r)}
                               for r in rows]}
        elif op == "assets.show":
            key = params["assetId"]
            scope = [{"assetId": key, "version": params["version"]}] if "version" in params else None
            result = find_assets(index, assetId=key, assetVersions=scope)
            if not result["hits"]:
                return _failure(404, "asset_missing", "没找到这份素材，请重新找一次")
            asset = result["hits"][0]
            segments = find_segments(index, assetVersions=[{"assetId": key, "version": asset["version"]}])
            data = {"asset": asset, "revision": result["revision"], "segments": segments["segments"]}
        elif op == "assets.segments":
            include_prompt = params.pop("includePrompt", False)
            data = find_segments(index, **params)
            if include_prompt:
                data["prompt"] = _vocabulary()["prompt"]
        else:
            filters = params.get("filters", {})
            if not isinstance(filters, dict):
                raise InvalidFilter
            params["filters"] = {**filters, **{k: params.pop(k) for k in ("unused", "starred") if k in params}}
            for flag, name in (("find", "query"), ("project", "projectId")):
                if flag in params:
                    if name in params:
                        raise InvalidFilter
                    params[name] = params.pop(flag)
            data = find_assets(index, **params)
        return 200, {"ok": True, "data": data}
    except InvalidFilter:
        return _failure(422, "invalid_filter", "请检查搜索条件，再试一次")
    except PermissionError:
        return _failure(403, "folder_denied", "素材库所在的文件夹不让读")
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
        if isinstance(exc.__cause__, PermissionError):
            return _failure(403, "folder_denied", "素材库所在的文件夹不让读")
        return _failure(503, "index_unreadable", "素材没读到，归档的原片没有动")


def _specs():
    text = {"type": "string"}
    number = {"type": "integer"}
    boolean = {"type": "boolean"}
    refs = {"type": "array", "items": {"type": "object"}}
    search = {"query": text, "projectId": text, "assetVersions": refs, "filters": {"type": "object"},
              "limit": number}
    commands = {
        "assets.list": ({**search, "find": text, "unused": boolean, "starred": boolean,
                         "project": text, "cursor": text}, [], "hits"),
        "assets.show": ({"assetId": {**text, "minLength": 1}, "version": number}, ["assetId"], "asset"),
        "assets.segments": ({**search, "picks": refs, "includePrompt": boolean}, [], "segments"),
        "assets.thumbnail": ({"assetVersions": refs}, ["assetVersions"], "images"),
    }
    for op, (fields, required, result) in commands.items():
        failure = {"type": "object", "required": ["ok", "error"], "properties": {"ok": {"const": False}}}
        success = {"type": "object", "required": ["ok", "data"], "properties": {
            "ok": {"const": True}, "data": {"type": "object", "required": [result]}}}
        yield {
            "op": op, "authorization": "browser" if op == "assets.thumbnail" else "agent",
            "cost": False, "stoppable": False, "resumable": False,
            "slots": _slots() if op == "assets.list" else [],
            "parameters": {"type": "object", "required": required, "additionalProperties": False,
                           "properties": {**fields, "key": text, "revision": {"type": ["integer", "string"]}}},
            "responses": {"200": success, **{s: failure for s in ("403", "404", "422", "503")}},
        }, _read


def register(registry: Registry, bindings=()):
    for spec, handler in (*_specs(), *_extensions(), *bindings):
        status, result = registry.register("footage", spec, handler)
        if status != 200:
            raise ValueError(result["error"]["code"])

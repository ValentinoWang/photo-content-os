"""One Studio registrar for the script, storyboard and edit-plan line."""
from __future__ import annotations


from importlib import import_module
from importlib.util import find_spec

from studio._project_paths import ProjectStoreError
from studio.desk.policy import requester
from studio.desk.registry import Registry
from studio.desk.sessions import DeskError
from studio.script_sheet import service
from studio.script_sheet.constants import EXTENSION_MODULES, PAGES, REF_KINDS
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord



def _extensions():
    """Owners expose script_bindings() yielding (spec, handler) pairs.

    Only import installed owners at registration. A broken installed owner must fail startup.
    """
    for name in EXTENSION_MODULES:
        parts = name.split(".")
        if any(find_spec(".".join(parts[:idx])) is None for idx in range(1, len(parts) + 1)):
            continue
        provider = getattr(import_module(name), "script_bindings", None)
        if provider is not None:
            yield from provider()


def _failure(status: int, code: str, message: str):
    return status, {"ok": False, "error": {"code": code, "message": message}}


def _actor(ctx) -> str:
    try:
        who = requester(ctx)
    except DeskError:
        return "user"
    return "user" if who == "local" else who


def _handle(ctx, op: str, value: JsonRecord):
    app = ctx.app
    project_id = value["projectId"]
    actor = _actor(ctx)
    try:
        if op == "script.show":
            data = service.read_sheet(app, project_id, value.get("page", "script"))
        elif op == "script.draft":
            data = service.save_draft(
                app, project_id,
                base_version=value["baseVersion"],
                changes=value.get("changes"),
                text=value.get("text"),
                actor=actor,
            )
        elif op == "script.lock":
            data = service.set_lock(
                app, project_id,
                base_version=value["baseVersion"],
                segment_id=value["segmentId"],
                locked=value["locked"],
                actor=actor,
            )
        elif op == "script.compare":
            data = service.compare_versions(
                app, project_id,
                from_version=value["fromVersion"],
                to_version=value["toVersion"],
            )
        elif op == "script.restore":
            data = service.restore_version(
                app, project_id,
                base_version=value["baseVersion"],
                target_version=value["targetVersion"],
                segment_id=value.get("segmentId"),
                actor=actor,
            )
        elif op == "script.ref":
            data = service.add_ref(
                app, project_id,
                base_version=value["baseVersion"],
                title=value["title"],
                url=value["url"],
                kind=value.get("kind", "link"),
                platform=value.get("platform", "未指定"),
                note=value.get("note", ""),
                actor=actor,
            )
        else:
            return _failure(404, "route_not_found", "接口不存在")
        return 200, {"ok": True, "data": data}
    except service.ScriptSheetError as exc:
        return _failure(exc.http_status, exc.code, exc.message)
    except ProjectStoreError as exc:
        mapped = service._from_store_error(exc)
        return _failure(mapped.http_status, mapped.code, mapped.message)


def _specs():
    text = {"type": "string"}
    nonempty = {"type": "string", "minLength": 1}
    version = {"type": "integer", "minimum": 1}
    common_props = {"key": text, "revision": {"type": ["integer", "string"]}}
    failure = {"type": "object", "required": ["ok", "error"], "properties": {"ok": {"const": False}}}
    success = {"type": "object", "required": ["ok", "data"],
               "properties": {"ok": {"const": True}, "data": {"type": "object"}}}
    responses = {
        "200": success,
        **{code: failure for code in ("400", "403", "404", "409", "422", "500", "503")},
    }

    change_item = {
        "oneOf": [
            {
                "type": "object",
                "additionalProperties": False,
                "required": ["after", "text"],
                "properties": {
                    "after": text,
                    "text": text,
                    "id": nonempty,
                    "was": {"type": ["string", "null"]},
                },
            },
            {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "text"],
                "properties": {
                    "id": nonempty,
                    "text": text,
                    "was": {"type": ["string", "null"]},
                },
            },
            {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "drop"],
                "properties": {
                    "id": nonempty,
                    "drop": {"const": True},
                    "was": {"type": ["string", "null"]},
                },
            },
        ],
    }

    definitions = (
        ("script.show", "agent", {"projectId": nonempty, "page": {"enum": list(PAGES)}}, ["projectId"]),
        (
            "script.draft", "agent",
            {
                "projectId": nonempty,
                "baseVersion": version,
                "changes": {"type": "array", "items": change_item},
                "text": text,
            },
            ["projectId", "baseVersion"],
        ),
        (
            "script.lock", "browser",
            {"projectId": nonempty, "baseVersion": version, "segmentId": nonempty, "locked": {"type": "boolean"}},
            ["projectId", "baseVersion", "segmentId", "locked"],
        ),
        (
            "script.compare", "browser",
            {"projectId": nonempty, "fromVersion": version, "toVersion": version},
            ["projectId", "fromVersion", "toVersion"],
        ),
        (
            "script.restore", "browser",
            {"projectId": nonempty, "baseVersion": version, "targetVersion": version, "segmentId": nonempty},
            ["projectId", "baseVersion", "targetVersion"],
        ),
        (
            "script.ref", "browser",
            {
                "projectId": nonempty,
                "baseVersion": version,
                "title": nonempty,
                "url": nonempty,
                "kind": {"enum": list(REF_KINDS)},
                "platform": text,
                "note": text,
            },
            ["projectId", "baseVersion", "title", "url"],
        ),
    )

    for op, authorization, fields, required in definitions:
        parameters = {
            "type": "object",
            "additionalProperties": False,
            "required": required,
            "properties": {**fields, **common_props},
        }
        if op == "script.draft":
            parameters["oneOf"] = [{"required": ["changes"]}, {"required": ["text"]}]
        yield {
            "op": op,
            "authorization": authorization,
            "cost": False,
            "stoppable": False,
            "resumable": False,
            "parameters": parameters,
            "responses": responses,
        }, _handle


def register(registry: Registry, bindings=()):
    for spec, handler in (*_specs(), *_extensions(), *bindings):
        status, result = registry.register("script", spec, handler)
        if status != 200:
            raise ValueError(result["error"]["code"])

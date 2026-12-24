"""Shell registrar for routes.register and the desk startup hook.

The base line owns jobs.stop, agent.* and decisions. Page owners supply
(registry spec, handler) pairs only when their implementation is available.
"""
from __future__ import annotations

from studio._project_paths import ProjectStoreError
from studio.constants import STATIC_ROOT
from studio.desk.jobs import JobError, show_job
from studio.desk.registry import Registry
from studio.desk.sessions import DeskError

_SLOTS = (
    ("home", "asks", "home-asks"),
    ("home", "selection", "home-asks"),
    ("settings", "device", "settings-device"),
    ("settings", "places", "settings-places"),
)


def _error(status, code):
    return status, {"ok": False, "error": {"code": code}}


def _context(ctx, op, value):
    """Resolve the browser on each request. Never accept an actor from input."""
    try:
        desk = ctx.approval_session()
        if desk is None:
            return _error(403, "denied")
        desk.browser(ctx.headers)
        data = {"browser": True}
        if "projectId" in value:
            project = ctx.app.store.get_project(value["projectId"])
            data["projectId"] = project["id"]
            data["revision"] = project["revision"]
        if "jobId" in value:
            data["job"] = show_job(ctx.app, value["jobId"])
        return 200, {"ok": True, "data": data}
    except DeskError as exc:
        return _error(exc.status, exc.code)
    except JobError as exc:
        return _error(exc.http_status, exc.code)
    except ProjectStoreError as exc:
        status = {"project_not_found": 404, "project_id_invalid": 422}.get(exc.code, 503)
        return _error(status, exc.code)
    except OSError:
        return _error(503, "context_unreadable")


def register(registry: Registry, bindings=()):
    slots = [{"screen": screen, "name": name, "module": module}
             for screen, name, module in _SLOTS
             if (STATIC_ROOT / "pages" / f"{module}.js").is_file()]
    identifier = {"type": "string", "minLength": 1}
    failure = {"type": "object", "required": ["ok", "error"], "properties": {"ok": {"const": False}}}
    spec = {
        "op": "shell.context", "authorization": "browser", "cost": False,
        "stoppable": False, "resumable": False, "slots": slots,
        "parameters": {"type": "object", "additionalProperties": False, "properties": {
            "projectId": identifier, "jobId": identifier, "key": identifier,
            "revision": {"type": ["integer", "string"]},
        }},
        "responses": {
            "200": {"type": "object", "required": ["ok", "data"],
                    "properties": {"ok": {"const": True}, "data": {"type": "object"}}},
            **{status: failure for status in ("403", "404", "409", "422", "500", "503")},
        },
    }
    for command, handler in [(spec, _context), *bindings]:
        status, result = registry.register("shell", command, handler)
        if status != 200:
            raise ValueError(result["error"]["code"])

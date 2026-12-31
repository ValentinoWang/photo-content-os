"""Edit-line Studio registrar (film add/list/show + delayed bindings for sibling edit units)."""
from __future__ import annotations
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord
    from studio.routes import RequestContext
    from studio.server import StudioApplication


from importlib import import_module
from importlib.util import find_spec
import logging
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import quote

from studio._project_paths import ProjectStoreError
from studio.constants import STATIC_ROOT
from studio.desk.registry import Registry
from studio.direct.handoff_contract import bound_identity
from studio.roughcut.constants import FILM_MEDIA_URL_PREFIX
from studio.roughcut.film_store import (
    FilmStoreError,
    film_media_map,
    list_films,
    receive_film,
    show_film,
)

logger = logging.getLogger(__name__)

_SLOTS = (
    ("film", "checks", "film-checks"),
    ("film", "bar", "film-submit"),
)

_EXTENSIONS = (
    "studio.roughcut.shots",
    "studio.roughcut.cut_plan",
    "studio.roughcut.export_ticket",
    "studio.roughcut.refine_session",
    "studio.roughcut.film_submit",
    "studio.roughcut.film_drive",
)


def _slots() -> list[dict[str, str]]:
    return [
        {"screen": screen, "name": name, "module": module}
        for screen, name, module in _SLOTS
        if (STATIC_ROOT / "pages" / f"{module}.js").is_file()
    ]


def _extensions():
    """Lazily bind sibling edit-line modules only when installed."""
    for name in _EXTENSIONS:
        if find_spec(name) is None:
            continue
        provider = getattr(import_module(name), "edit_bindings", None)
        if provider is not None:
            yield from provider()


def _failure(status: int, code: str, message: str):
    return status, {"ok": False, "error": {"code": code, "message": message}}


def _allowed_roots(app: StudioApplication, project_id: str) -> list[Path]:
    from runtime_paths import local_media_root

    roots: list[Path] = []
    try:
        roots.append(app.store.local_workspace_path(project_id).resolve())
    except ProjectStoreError:
        pass
    try:
        roots.append(local_media_root().resolve())
    except OSError:
        pass
    try:
        roots.append(Path(app.store.state_dir).resolve())
    except OSError:
        pass
    return roots


def _resolve_local_ref(app: StudioApplication, project_id: str, raw_ref: str, *, field_label: str) -> Path:
    if not isinstance(raw_ref, str) or not raw_ref.strip():
        raise FilmStoreError(422, "film_invalid", f"缺少{field_label}")
    candidate = Path(raw_ref).expanduser()
    roots = _allowed_roots(app, project_id)
    if not candidate.is_absolute():
        base = roots[0] if roots else Path(app.store.state_dir).resolve()
        candidate = base / candidate
    try:
        resolved = candidate.resolve(strict=True)
    except FileNotFoundError as exc:
        raise FilmStoreError(422, "film_invalid", f"没找到对应的{field_label}") from exc
    except PermissionError as exc:
        raise FilmStoreError(403, "folder_denied", f"{field_label}所在的文件夹不让读") from exc
    except OSError as exc:
        raise FilmStoreError(422, "film_invalid", f"{field_label}读不到，请重新选择") from exc
    if not any(resolved.is_relative_to(root) for root in roots):
        raise FilmStoreError(403, "outside_allowed", f"{field_label}不在允许读取的目录里")
    return resolved


def _project_meta(app: StudioApplication, project: JsonRecord) -> JsonRecord:
    workspace = project.get("local_workspace") or {}
    meta: dict[str, Any] = {
        "projectTitle": project.get("title") or "未命名作品",
        "workspaceLabel": workspace.get("label") or "项目",
        "sourceMode": project.get("sourceMode") or ("workspace" if workspace.get("connected") else "script"),
    }
    if meta["sourceMode"] == "workspace":
        try:
            piece = app.media_review.piece(project)
            meta["steps"] = {
                "videos": piece.get("videos"),
                "photos": piece.get("photos"),
                "cover": piece.get("cover"),
                "selectedCount": piece.get("selected_count"),
                "trackTitle": piece.get("track_title"),
            }
        except (ProjectStoreError, OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            logger.warning("edit.project_steps_unreadable error=%s", type(exc).__name__)
            meta["steps"] = {"state": "unreadable"}
    return meta


def _handle(ctx: RequestContext, op: str, value: JsonRecord):
    app = ctx.app
    try:
        project_id = value["projectId"]
        project = app.store.get_project(project_id)
        base_dir = Path(app.store.state_dir)
        if op == "film.list":
            from studio.roughcut.export_ticket import resume_exports
            export_report = resume_exports(app, project_id=project_id, synchronous=False, refresh_origin=False)
            data = list_films(base_dir, project_id=project_id)
            data.setdefault("finalVersionId", None)
            media_flags = film_media_map(base_dir, project_id=project_id)
            encoded_pid = quote(project_id, safe="")
            for row in data["versions"]:
                vid = row.get("versionId")
                has_video = bool(media_flags.get(vid, False))
                encoded_vid = quote(str(vid), safe="") if vid else ""
                row["mediaSrc"] = (
                    f"{FILM_MEDIA_URL_PREFIX}/{encoded_pid}/media/film/{encoded_vid}"
                    if has_video and encoded_vid else None
                )
                row["posterSrc"] = (
                    f"{FILM_MEDIA_URL_PREFIX}/{encoded_pid}/media/filmposter/{encoded_vid}"
                    if has_video and encoded_vid else None
                )
            try:
                from studio.roughcut.film_submit import deliver_state
                data["deliver"] = deliver_state(app, project_id)
            except Exception as exc:
                logger.warning("edit.deliver_state_unreadable error=%s", type(exc).__name__)
                data["deliver"] = {
                    "available": False,
                    "state": "failed",
                    "versionId": None,
                    "at": None,
                    "message": "交回状态没读到，稍后再看",
                }
            data["registering"] = int(export_report.get("registering", 0))
            if export_report.get("unreadable"):
                data["exportUnreadableCount"] = len(export_report["unreadable"])
            data.update(_project_meta(app, project))
            from studio.roughcut.desk_steps import desk_steps
            data["desk"] = desk_steps(app, project)
            return 200, {"ok": True, "data": data}
        if op == "film.show":
            data = show_film(base_dir, project_id=project_id, version_id=value["versionId"])
            return 200, {"ok": True, "data": data}
        raw_local_ref = value["localRef"]
        if raw_local_ref.startswith("version:") and value.get("recheck"):
            stored = show_film(base_dir, project_id=project_id, version_id=raw_local_ref.split(":", 1)[1], include_stored_path=True)
            local_path = Path(stored["storedPath"])
        else:
            local_path = _resolve_local_ref(app, project_id, raw_local_ref, field_label="成片文件")
        plan_path = (
            _resolve_local_ref(app, project_id, value["planRef"], field_label="方案文件")
            if value.get("planRef")
            else None
        )
        identity, binding_mode = bound_identity(app, project_id)
        if binding_mode == "binding_unreadable":
            logger.warning("edit.handoff_binding_unreadable")
        data = receive_film(
            base_dir,
            project_id=project_id,
            revision=value["revision"],
            source_kind=value["sourceKind"],
            export_id=value["exportId"],
            local_ref=local_path,
            sha256=value["sha256"],
            plan_ref=plan_path,
            identity=identity,
            binding_mode=binding_mode,
            recheck=bool(value.get("recheck", False)),
        )
        return 200, {"ok": True, "data": data}
    except FilmStoreError as exc:
        return _failure(exc.status, exc.code, exc.message)
    except ProjectStoreError as exc:
        status = {"project_not_found": 404, "project_id_invalid": 422}.get(exc.code, 503)
        return _failure(status, exc.code, "没找到这个作品，请回到项目列表重试")
    except PermissionError:
        return _failure(403, "folder_denied", "成片目录不让读，请检查文件夹权限")
    except (OSError, ValueError, KeyError, TypeError):
        return _failure(503, "films_unreadable", "成片没读到，文件还在作品里")


def _specs():
    text = {"type": "string", "minLength": 1}
    revision = {"type": ["integer", "string"]}
    failure = {"type": "object", "required": ["ok", "error"], "properties": {"ok": {"const": False}}}
    common_responses = {
        str(code): failure for code in (400, 403, 404, 409, 422, 500, 503)
    }

    yield {
        "op": "film.add",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId", "revision", "sourceKind", "exportId", "localRef", "sha256"],
            "properties": {
                "projectId": text,
                "revision": revision,
                "sourceKind": {"enum": ["manual", "direct", "native"]},
                "exportId": text,
                "localRef": text,
                "planRef": text,
                "sha256": text,
                "recheck": {"type": "boolean"},
                "key": text,
            },
        },
        "responses": {
            "200": {
                "type": "object",
                "required": ["ok", "data"],
                "properties": {
                    "ok": {"const": True},
                    "data": {
                        "type": "object",
                        "required": ["versionId", "state", "checks", "origin"],
                    },
                },
            },
            **common_responses,
        },
    }, _handle

    yield {
        "op": "film.list",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "slots": _slots(),
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId"],
            "properties": {
                "projectId": text,
                "key": text,
                "revision": revision,
            },
        },
        "responses": {
            "200": {
                "type": "object",
                "required": ["ok", "data"],
                "properties": {
                    "ok": {"const": True},
                    "data": {
                        "type": "object",
                        "required": ["projectId", "versions"],
                    },
                },
            },
            **common_responses,
        },
    }, _handle

    yield {
        "op": "film.show",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId", "versionId"],
            "properties": {
                "projectId": text,
                "versionId": text,
                "key": text,
                "revision": revision,
            },
        },
        "responses": {
            "200": {
                "type": "object",
                "required": ["ok", "data"],
                "properties": {
                    "ok": {"const": True},
                    "data": {
                        "type": "object",
                        "required": ["versionId", "state", "checks", "origin"],
                    },
                },
            },
            **common_responses,
        },
    }, _handle


def register(registry: Registry, bindings=()):
    for spec, handler in (*_specs(), *_extensions(), *bindings):
        status, result = registry.register("edit", spec, handler)
        if status != 200:
            raise ValueError(result["error"]["code"])

"""Music library listing and editor picker return validation for the desk shell."""
from __future__ import annotations

import re
from typing import Any

from music_library.errors import MusicError
from studio._project_paths import ProjectStoreError
from studio.desk.sessions import DeskError
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord
    from studio.routes import RequestContext
    from studio.server import StudioApplication
    from typing import NotRequired, TypedDict

    class MusicContext(TypedDict):
        returnTo: dict[str, str]
        projectTitle: str
        revision: int


    class MusicList(TypedDict):
        tracks: list[JsonRecord]
        taxonomy: JsonRecord
        registry_version: str | int | None
        settings: JsonRecord
        returnContext: NotRequired[MusicContext]


    class Selection(TypedDict):
        trackId: str | None
        returnTo: dict[str, str]
        cancelled: bool


ALLOWED_SOURCES = frozenset({"cut", "direct", "plan"})
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,160}$")
_RETURN_KEYS = frozenset({"screen", "projectId", "jobId", "draftKey"})


def _error(status: int, code: str, message: str) -> tuple[int, JsonRecord]:
    return status, {"ok": False, "error": {"code": code, "message": message}}


def _optional_id(value: str | None, *, field: str) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or not _SAFE_ID_RE.fullmatch(value):
        raise DeskError(422, "invalid_return_to", f"返回位置里的{field}格式不对，请从配乐卡点或脚本直出重新进来。")
    return value


def validate_return_to(return_to: dict[str, str] | None) -> dict[str, str]:
    """Accept only cut or direct return contexts with clean identifiers."""
    if not isinstance(return_to, dict):
        raise DeskError(422, "invalid_return_to", "返回位置不对，请从配乐卡点或脚本直出重新进来。")
    unknown = set(return_to.keys()) - _RETURN_KEYS
    if unknown:
        raise DeskError(422, "invalid_return_to", "返回位置包含不认识的内容，请重新进来选歌。")
    screen = return_to.get("screen")
    if screen not in ALLOWED_SOURCES:
        raise DeskError(422, "invalid_return_to", "只支持从配乐卡点、脚本直出或剪辑方案进来选歌。")
    project_id = _optional_id(return_to.get("projectId"), field="作品编号")
    if not project_id:
        raise DeskError(422, "invalid_return_to", "缺少要选歌的作品，请重新进来。")
    normalized: dict[str, str] = {"screen": screen, "projectId": project_id}
    job_id = _optional_id(return_to.get("jobId"), field="任务编号")
    if job_id:
        normalized["jobId"] = job_id
    draft_key = _optional_id(return_to.get("draftKey"), field="草稿编号")
    if draft_key:
        normalized["draftKey"] = draft_key
    return normalized


def _resolve_project_context(app: StudioApplication, return_to: dict[str, str], *, expected_revision: int | str | None = None) -> MusicContext:
    """Confirm the target project still exists and matches the caller's revision."""
    try:
        project = app.store.get_project(return_to["projectId"])
    except ProjectStoreError as exc:
        if exc.code in {"project_not_found", "project_id_invalid"}:
            raise DeskError(409, "context_changed", "这件作品已经变化或不存在，请回到刚才那处重新选歌。") from exc
        raise DeskError(503, "context_unreadable", "作品信息没读到，请稍后再试。") from exc
    except PermissionError as exc:
        raise DeskError(403, "folder_denied", "系统不让读取这件作品，请先在设置与诊断里检查。") from exc
    except OSError as exc:
        raise DeskError(503, "context_unreadable", "作品信息没读到，请稍后再试。") from exc

    live_revision = project.get("revision")
    if expected_revision is not None and str(expected_revision) != str(live_revision):
        raise DeskError(409, "context_changed", "这件作品刚在别处改过，请回到刚才那处重新选歌。")
    title = str(project.get("title") or "").strip() or "当前作品"
    return {"returnTo": return_to, "projectTitle": title, "revision": live_revision}


def _safe_settings(app: StudioApplication) -> JsonRecord:
    """Read music download settings without turning unreadable state into absent."""
    review_jobs = getattr(app, "review_jobs", None)
    if review_jobs is None:
        return {"egress": {"state": "unreadable"}, "account": {"state": "unreadable"}}
    try:
        settings = review_jobs.music_settings()
    except PermissionError:
        return {"egress": {"state": "denied"}, "account": {"state": "denied"}}
    except (MusicError, OSError, ValueError, TypeError):
        return {"egress": {"state": "unreadable"}, "account": {"state": "unreadable"}}
    cleaned: dict[str, Any] = {}
    for key in ("egress", "account"):
        raw = settings.get(key) if isinstance(settings, dict) else None
        state = raw.get("state") if isinstance(raw, dict) else None
        cleaned[key] = {"state": state if state in {"configured", "absent", "unreadable", "denied"} else "unknown"}
    return cleaned


def music_list(app: StudioApplication, *, return_to: dict[str, str] | None = None, expected_revision: int | str | None = None) -> MusicList:
    """Return the shared MediaReview.tracks payload plus settings and optional return context."""
    return_context = None
    if return_to is not None:
        normalized = validate_return_to(return_to)
        return_context = _resolve_project_context(app, normalized, expected_revision=expected_revision)
    try:
        payload = app.media_review.music_payload()
    except PermissionError as exc:
        raise DeskError(403, "folder_denied", "音乐库所在的文件夹不让读，请先在设置与诊断里检查。") from exc
    except MusicError as exc:
        # Preserve unreadable / corrupt state; never substitute an empty list.
        raise DeskError(503, "music_unreadable", "音乐没读到，收过的歌还在。") from exc
    except (OSError, ValueError, KeyError, TypeError) as exc:
        if isinstance(exc.__cause__, PermissionError):
            raise DeskError(403, "folder_denied", "音乐库所在的文件夹不让读，请先在设置与诊断里检查。") from exc
        raise DeskError(503, "music_unreadable", "音乐没读到，收过的歌还在。") from exc

    tracks = payload.get("tracks")
    if not isinstance(tracks, list):
        raise DeskError(503, "music_unreadable", "音乐没读到，收过的歌还在。")
    result: dict[str, Any] = {
        "tracks": tracks,
        "registry_version": payload.get("registry_version"),
        "taxonomy": payload.get("taxonomy") or {"sections": [], "tag_categories": [], "display": {}},
        "settings": _safe_settings(app),
    }
    if return_context is not None:
        result["returnContext"] = return_context
    return result


def choose_track(
    app: StudioApplication,
    *,
    return_to: dict[str, str] | None,
    track_id: str | None = None,
    cancelled: bool = False,
    expected_context: dict[str, str] | None = None,
    expected_revision: int | str | None = None,
) -> Selection:
    """Validate selection or cancellation before returning to cut or direct."""
    normalized = validate_return_to(return_to)
    if expected_context is not None:
        expected = validate_return_to(expected_context)
        if expected != normalized:
            raise DeskError(409, "context_changed", "作品或草稿已经换了，请回到刚才那处重新选歌。")
    _resolve_project_context(app, normalized, expected_revision=expected_revision)

    if cancelled:
        return {"trackId": None, "returnTo": normalized, "cancelled": True}

    if not isinstance(track_id, str) or not track_id.strip():
        raise DeskError(422, "invalid_parameters", "请先选一首歌再确认。")
    cleaned_id = track_id.strip()
    try:
        tracks = app.media_review.tracks()
    except PermissionError as exc:
        raise DeskError(403, "folder_denied", "音乐库所在的文件夹不让读，请先在设置与诊断里检查。") from exc
    except (MusicError, OSError, ValueError, KeyError, TypeError) as exc:
        if isinstance(exc.__cause__, PermissionError):
            raise DeskError(403, "folder_denied", "音乐库所在的文件夹不让读，请先在设置与诊断里检查。") from exc
        raise DeskError(503, "music_unreadable", "音乐没读到，收过的歌还在。") from exc

    if not any(isinstance(track, dict) and track.get("file_sha256") == cleaned_id for track in tracks):
        raise DeskError(404, "track_missing", "这首歌不在音乐库里了，请重新选一首。")
    return {"trackId": cleaned_id, "returnTo": normalized, "cancelled": False}


def _handle(ctx: RequestContext, op: str, value: JsonRecord) -> tuple[int, JsonRecord]:
    try:
        if op == "music.list":
            data = music_list(
                ctx.app,
                return_to=value.get("returnTo"),
                expected_revision=value.get("expectedRevision"),
            )
            return 200, {"ok": True, "data": data}
        if op == "music.choose":
            data = choose_track(
                ctx.app,
                return_to=value["returnTo"],
                track_id=value.get("trackId"),
                cancelled=bool(value.get("cancelled", False)),
                expected_context=value.get("expectedContext"),
                expected_revision=value.get("expectedRevision"),
            )
            return 200, {"ok": True, "data": data}
        return _error(404, "route_not_found", "接口不存在")
    except DeskError as exc:
        return _error(exc.status, exc.code, str(exc))


def bindings():
    text = {"type": "string", "minLength": 1}
    revision = {"type": ["integer", "string"]}
    return_to_schema = {
        "type": "object",
        "required": ["screen", "projectId"],
        "additionalProperties": False,
        "properties": {
            "screen": {"type": "string"},
            "projectId": text,
            "jobId": {"type": ["string", "null"]},
            "draftKey": {"type": ["string", "null"]},
        },
    }
    failure = {
        "type": "object",
        "required": ["ok", "error"],
        "properties": {"ok": {"const": False}},
    }
    success = {
        "type": "object",
        "required": ["ok", "data"],
        "properties": {"ok": {"const": True}, "data": {"type": "object"}},
    }
    list_spec = {
        "op": "music.list",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "returnTo": return_to_schema,
                "expectedRevision": revision,
                "projectId": text,
                "key": text,
                "revision": revision,
            },
        },
        "responses": {
            "200": success,
            **{code: failure for code in ("400", "403", "409", "422", "500", "503")},
        },
    }
    choose_spec = {
        "op": "music.choose",
        "authorization": "browser",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "required": ["returnTo"],
            "additionalProperties": False,
            "properties": {
                "returnTo": return_to_schema,
                "expectedContext": return_to_schema,
                "expectedRevision": revision,
                "trackId": {"type": ["string", "null"]},
                "cancelled": {"type": "boolean"},
                "key": text,
                "revision": revision,
            },
        },
        "responses": {
            "200": success,
            **{code: failure for code in ("400", "403", "404", "409", "422", "500", "503")},
        },
    }
    return ((list_spec, _handle), (choose_spec, _handle))


def register(registry):
    for spec, handler in bindings():
        status, result = registry.register("music", spec, handler)
        if status != 200:
            raise ValueError(result["error"]["code"])

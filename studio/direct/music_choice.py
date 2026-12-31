"""Direct-video unsaved form drafts and music switching extension bindings."""
from __future__ import annotations
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue
    from studio.routes import RequestContext
    from studio.server import StudioApplication


from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import sys
from typing import Any

from direct_video.generate import DirectVideoError
from scripts.atomic_write import write_json_atomic
from studio._project_paths import ProjectStoreError
from studio.desk import approvals
from studio.desk.runtime import current_execution, current_quote_digest
from studio.desk.sessions import DeskError, _locked

MAX_FORM_BYTES = 1024 * 1024
_SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}")
_ERROR_MAP: dict[str, tuple[int, str]] = {
    "job_not_found": (404, "找不到这个直出任务。"),
    "track_missing": (404, "曲库里找不到这首歌。"),
    "context_changed": (409, "任务已经被别处改过，请重新读取。"),
    "job_busy": (409, "任务正在忙，请等它停下来再换歌。"),
    "not_promo": (422, "只有宣传片能换配乐。"),
    "track_too_short": (422, "这首歌剩下的小节不够长。"),
    "beat_map_unavailable": (503, "这首歌的节拍图暂时读不到。"),
    "rewrite_approval_required": (428, "有镜头放不下新歌的小节，需要先确认重写。"),
    "process_interrupted": (409, "上次换歌没退干净，请先检查任务文件。"),
    "shot_unreadable": (503, "镜头代码读不到，请先核对任务文件。"),
    "render_failed": (500, "重渲镜头时出错，原来的歌和成片已保留。"),
    "generation_failed": (500, "换歌时出错，原来的歌和成片已保留。"),
    "script_invalid": (400, "请检查填写的参数。"),
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _failure(status: int, code: str, message: str, **extra: JsonValue):
    return status, {"ok": False, "error": {"code": code, "message": message}, **extra}


def _draft_path(app: StudioApplication, project_id: str) -> Path:
    if not isinstance(project_id, str) or not _SAFE_ID.fullmatch(project_id):
        raise DeskError(404, "project_not_found", "找不到这个作品。")
    try:
        app.store.get_project(project_id)
    except ProjectStoreError as exc:
        status = 404 if getattr(exc, "code", "") == "project_not_found" else getattr(exc, "http_status", 404)
        raise DeskError(status, getattr(exc, "code", "project_not_found"), "找不到这个作品。") from exc
    folder = Path(app.store.state_dir) / "direct-drafts"
    path = folder / f"{project_id}.json"
    if not path.resolve().is_relative_to(folder.resolve()):
        raise DeskError(404, "project_not_found", "找不到这个作品。")
    return path


def _read_draft(path: Path) -> JsonRecord | None:
    if path.is_symlink():
        raise DeskError(503, "form_unreadable", "草稿文件读不到，请先核对后再试。")
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError) as exc:
        raise DeskError(503, "form_unreadable", "草稿文件读不到，请先核对后再试。") from exc
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise DeskError(503, "form_unreadable", "草稿文件已损坏，请先核对后再试。") from exc
    if (
        not isinstance(data, dict)
        or type(data.get("version")) is not int
        or data["version"] < 1
        or not isinstance(data.get("savedAt"), str)
        or not data["savedAt"]
        or not isinstance(data.get("form"), dict)
    ):
        raise DeskError(503, "form_unreadable", "草稿文件格式不对，请先核对后再试。")
    return {"form": data["form"], "savedAt": data["savedAt"], "version": data["version"]}


def _fsync_dir(directory: Path) -> None:
    if sys.platform == "win32":
        return
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _is_int(value: JsonValue) -> bool:
    return type(value) is int


def _is_optional_str(value: JsonValue) -> bool:
    return value is None or isinstance(value, str)


def _validate_form(form: JsonValue) -> None:
    if not isinstance(form, dict):
        raise DeskError(400, "invalid_parameters", "稿子格式不对。")
    try:
        encoded = json.dumps(form, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (ValueError, TypeError) as exc:
        raise DeskError(400, "invalid_parameters", "稿子包含无法保存的值。") from exc
    if len(encoded) > MAX_FORM_BYTES:
        raise DeskError(413, "form_too_large", "稿子太大了，超过 1 MB 上限。")

    if "kind" in form and form["kind"] not in (None, "talk", "promo"):
        raise DeskError(400, "invalid_parameters", "作品类型无效。")
    if "shots" in form and form["shots"] is not None:
        if not isinstance(form["shots"], list) or any(not isinstance(s, (dict, str)) for s in form["shots"]):
            raise DeskError(400, "invalid_parameters", "分镜列表格式不对。")
    for key in ("product", "style", "trackId"):
        if key in form and not _is_optional_str(form[key]):
            raise DeskError(400, "invalid_parameters", "请检查填写的内容。")
    if "recipe" in form and form["recipe"] is not None and not isinstance(form["recipe"], (str, dict)):
        raise DeskError(400, "invalid_parameters", "配方格式不对。")
    if "bars" in form and form["bars"] is not None and not (_is_int(form["bars"]) or isinstance(form["bars"], str)):
        raise DeskError(400, "invalid_parameters", "小节格式不对。")
    if "startBar" in form and form["startBar"] is not None and (not _is_int(form["startBar"]) or form["startBar"] < 1):
        raise DeskError(400, "invalid_parameters", "起始小节无效。")
    if "focus" in form and form["focus"] is not None:
        focus = form["focus"]
        if not isinstance(focus, dict):
            raise DeskError(400, "invalid_parameters", "光标位置格式不对。")
        for key in ("screen", "shotId", "field"):
            if key in focus and not _is_optional_str(focus[key]):
                raise DeskError(400, "invalid_parameters", "光标位置格式不对。")
    if "voice" in form and form["voice"] is not None:
        voice = form["voice"]
        if not isinstance(voice, dict):
            raise DeskError(400, "invalid_parameters", "配音信息格式不对。")
        if "name" in voice and not _is_optional_str(voice["name"]):
            raise DeskError(400, "invalid_parameters", "配音信息格式不对。")
        if "seconds" in voice and voice["seconds"] is not None:
            sec = voice["seconds"]
            if isinstance(sec, bool) or not isinstance(sec, (int, float)) or not math.isfinite(sec) or sec < 0:
                raise DeskError(400, "invalid_parameters", "配音时长格式不对。")


def _direct_error_to_desk(exc: DirectVideoError) -> DeskError:
    status, message = _ERROR_MAP.get(exc.code, (400, "操作没有完成。"))
    if exc.code == "rewrite_approval_required":
        message = exc.details.get("message") or message
    return DeskError(status, exc.code, message)


def _handle_form_show(ctx: RequestContext, op: str, value: JsonRecord):
    try:
        path = _draft_path(ctx.app, value["projectId"])
        with _locked(path.parent):
            record = _read_draft(path)
        if record is None:
            return 200, {"ok": True, "data": {"form": None, "savedAt": None, "version": 0}}
        return 200, {"ok": True, "data": record}
    except DeskError as exc:
        return _failure(exc.status, exc.code, str(exc))


def _handle_form_save(ctx: RequestContext, op: str, value: JsonRecord):
    try:
        path = _draft_path(ctx.app, value["projectId"])
        form = value["form"]
        base_version = value["baseVersion"]
        _validate_form(form)
        with _locked(path.parent):
            existing = _read_draft(path)
            current_version = existing["version"] if existing else 0
            if base_version != current_version:
                current = existing or {"form": None, "savedAt": None, "version": 0}
                return _failure(
                    409,
                    "form_changed",
                    "稿子已经被别处改过，请先看现在这一份。",
                    current=current,
                )
            new_version = current_version + 1
            saved_at = _now()
            payload = {"version": new_version, "savedAt": saved_at, "form": form}
            write_json_atomic(
                path,
                payload,
                allow_nan=False,
                mode=None if sys.platform == "win32" else 0o600,
                fsync=True,
                random_temp=True,
                cleanup="always",
            )
            _fsync_dir(path.parent)
        return 200, {"ok": True, "data": {"version": new_version, "savedAt": saved_at}}
    except DeskError as exc:
        return _failure(exc.status, exc.code, str(exc))


def _quote_music(app: StudioApplication, value: JsonRecord) -> JsonRecord | None:
    project_id = value["projectId"]
    job_id = value["jobId"]
    track_id = value["trackId"]
    start_bar = value.get("startBar")
    expected_updated_at = value["expectedUpdatedAt"]
    try:
        app.store.get_project(project_id)
    except ProjectStoreError as exc:
        raise DeskError(404, "project_not_found", "找不到这个作品。") from exc
    try:
        plan = app.direct_video.generator.plan_track_change(
            project_id,
            job_id,
            track_id,
            start_bar,
            expected_updated_at,
            expected_digest=current_quote_digest(),
        )
    except DirectVideoError as exc:
        raise _direct_error_to_desk(exc) from exc
    if not plan["rewrite"]:
        return None
    return {
        "calls": len(plan["rewrite"]),
        "cap": None,
        "via": "Claude",
        "billing": "quota",
        "targets": [project_id],
        "digest": plan["digest"],
        "revision": plan["digest"],
    }


def _handle_music(ctx: RequestContext, op: str, value: JsonRecord):
    project_id = value["projectId"]
    job_id = value["jobId"]
    track_id = value["trackId"]
    start_bar = value.get("startBar")
    expected_updated_at = value["expectedUpdatedAt"]
    execution = current_execution()
    allow_rewrite = execution is not None
    expected_digest = None
    if execution and execution.get("ask_id"):
        try:
            record = approvals.read_ask(ctx.app.store.state_dir, execution["ask_id"])
            expected_digest = json.loads(record["quote"]).get("digest")
        except (DeskError, ValueError, TypeError, KeyError):
            return _failure(409, "context_changed", "确认记录已变化，请重新发起。")
    should_stop = execution.get("should_stop") if execution else None
    on_progress = execution.get("report_progress") if execution else None
    try:
        ctx.app.store.get_project(project_id)
        job, mode = ctx.app.direct_video.generator.change_track(
            project_id,
            job_id,
            track_id,
            start_bar,
            expected_updated_at,
            allow_rewrite=allow_rewrite,
            should_stop=should_stop,
            on_progress=on_progress,
            expected_digest=expected_digest,
        )
        if mode == "stopped":
            return 200, {
                "ok": True,
                "data": {"stopped": True, "job": ctx.app.direct_video.project_job(job)},
            }
        return 200, {
            "ok": True,
            "data": {"job": ctx.app.direct_video.project_job(job), "mode": mode},
        }
    except ProjectStoreError as exc:
        return _failure(404, "project_not_found", "找不到这个作品。")
    except DirectVideoError as exc:
        err = _direct_error_to_desk(exc)
        return _failure(err.status, err.code, str(err))


_handle_music.quote = _quote_music  # type: ignore[attr-defined]


def script_bindings():
    """Auto-discovered by `studio.routes.script.register`."""
    text = {"type": "string"}
    nonempty = {"type": "string", "minLength": 1}
    common_props = {"key": text, "revision": {"type": ["integer", "string"]}}
    failure = {"type": "object", "required": ["ok", "error"], "properties": {"ok": {"const": False}}}
    success = {
        "type": "object",
        "required": ["ok", "data"],
        "properties": {"ok": {"const": True}, "data": {"type": "object"}},
    }
    responses = {
        "200": success,
        **{code: failure for code in ("400", "403", "404", "409", "413", "422", "428", "500", "503")},
    }

    yield {
        "op": "direct.form.show",
        "authorization": "browser",
        "cost": False,
        "readOnly": True,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId"],
            "properties": {"projectId": nonempty, **common_props},
        },
        "responses": responses,
    }, _handle_form_show

    yield {
        "op": "direct.form.save",
        "authorization": "browser",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId", "form", "baseVersion"],
            "properties": {
                "projectId": nonempty,
                "form": {"type": "object"},
                "baseVersion": {"type": "integer", "minimum": 0},
                **common_props,
            },
        },
        "responses": responses,
    }, _handle_form_save

    yield {
        "op": "direct.music",
        "authorization": "browser",
        "cost": True,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId", "jobId", "trackId", "expectedUpdatedAt"],
            "properties": {
                "projectId": nonempty,
                "jobId": nonempty,
                "trackId": nonempty,
                "startBar": {"type": "integer", "minimum": 1},
                "expectedUpdatedAt": nonempty,
                **common_props,
            },
        },
        "responses": responses,
    }, _handle_music

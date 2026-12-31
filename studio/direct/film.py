"""Direct-video show, draft, open and film.save bindings (S06a)."""
from __future__ import annotations
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord
    from studio.server import StudioApplication


import json
import re
from pathlib import Path
from typing import Any

from direct_video.generate import DirectVideoError
from scripts.media import cached_file_sha256, file_sha256, stable_json_hash
from studio.desk.sessions import DeskError
from studio.direct.handoff_contract import read_handoff
from studio.project_store import ProjectStoreError
from studio.roughcut.film_store import FilmStoreError, list_films, receive_film
from studio.script_sheet.service import ScriptSheetError

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_STATIC_ROOT = Path(__file__).resolve().parents[1] / "static"
_DEFAULT_STYLE = "清晰克制"
_SLOTS = (("direct", "bar", "direct-film"),)
_BUSY_JOB_STATUSES = frozenset({"designing", "writing", "rendering", "composing"})

_DIRECT_404_CODES = frozenset({
    "job_not_found", "shot_not_found", "artifact_not_found", "version_not_found",
    "sample_not_found", "proposal_not_found", "style_base_not_found",
    "draft_not_found", "recipe_not_found", "recipe_clip_missing",
})
_DIRECT_409_CODES = frozenset({
    "job_busy", "shots_not_ready", "design_not_ready", "output_not_ready",
    "proposal_not_ready", "draft_not_ready", "draft_busy", "handoff_changed",
    "output_changed",
})
_DIRECT_422_CODES = frozenset({
    "storyboard_missing", "instruction_invalid", "script_invalid",
    "style_required", "style_invalid", "narration_invalid",
})


class _DirectActionError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _slots() -> list[dict[str, str]]:
    return [
        {"screen": screen, "name": name, "module": module}
        for screen, name, module in _SLOTS
        if (_STATIC_ROOT / "pages" / f"{module}.js").is_file()
    ]


def _failure(status: int, code: str, message: str):
    return status, {"ok": False, "error": {"code": code, "message": message}}


def _map_direct_error(exc: DirectVideoError) -> _DirectActionError:
    code = exc.code
    if code in _DIRECT_404_CODES:
        status = 404
    elif code in _DIRECT_409_CODES:
        status = 409
    elif code in _DIRECT_422_CODES:
        status = 422
    else:
        status = 400
    messages = {
        "job_not_found": "没找到这个直出任务。",
        "shot_not_found": "没找到这一镜。",
        "job_busy": "这个任务正在忙，请等它停下来再试。",
        "shots_not_ready": "还有镜头没做好，现在不能合成。",
        "design_not_ready": "风格还没定好，现在不能改这一镜。",
        "output_not_ready": "成片还没合成好。",
        "instruction_invalid": "请填写修改说明（最多 200 字）。",
        "storyboard_missing": "作品里还没有分镜。",
    }
    return _DirectActionError(status, code, messages.get(code, "直出操作暂时无法完成。"))


def _map_store_error(exc: ProjectStoreError) -> _DirectActionError:
    code = exc.code
    status = 404 if code == "project_not_found" else (422 if code == "project_id_invalid" else 503)
    message = "没找到这个作品。" if code == "project_not_found" else str(exc)
    return _DirectActionError(status, code, message)


def _map_film_error(exc: FilmStoreError) -> _DirectActionError:
    code = "film_unreadable" if exc.code == "films_unreadable" else exc.code
    return _DirectActionError(exc.status, code, exc.message)


def _require_project(app: StudioApplication, project_id: str) -> JsonRecord:
    if not isinstance(project_id, str) or not _SAFE_ID_RE.fullmatch(project_id):
        raise _DirectActionError(404, "project_not_found", "没找到这个作品。")
    try:
        return app.store.get_project(project_id)
    except ProjectStoreError as exc:
        raise _map_store_error(exc) from exc


def _read_draft_form(app: StudioApplication, project_id: str) -> JsonRecord | None:
    """Read S05a's unsaved form file at <state_dir>/direct-drafts/<projectId>.json."""
    drafts_dir = Path(app.store.state_dir) / "direct-drafts"
    path = drafts_dir / f"{project_id}.json"
    try:
        if path.is_symlink():
            raise _DirectActionError(503, "form_unreadable", "草稿文件读不到。")
        if drafts_dir.exists() and not path.resolve().is_relative_to(drafts_dir.resolve()):
            raise _DirectActionError(503, "form_unreadable", "草稿文件读不到。")
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise _DirectActionError(503, "form_unreadable", "草稿文件读不到。") from exc
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise _DirectActionError(503, "form_unreadable", "草稿文件损坏了，没读到。") from exc
    if not isinstance(data, dict):
        raise _DirectActionError(503, "form_unreadable", "草稿文件损坏了，没读到。")
    if "form" in data and "version" in data:
        form = data["form"]
        if form is not None and not isinstance(form, dict):
            raise _DirectActionError(503, "form_unreadable", "草稿文件损坏了，没读到。")
        return form
    return data


def _film_state(app: StudioApplication, project_id: str, job: JsonRecord | None) -> JsonRecord:
    output_ready = bool(job and (job.get("output") or {}).get("status") == "ready")
    output_digest = None
    output_missing = False
    if output_ready and job is not None:
        try:
            output_path = app.direct_video.artifact(project_id, job["jobId"], "output.mp4")
            output_digest = cached_file_sha256(output_path)
        except (DirectVideoError, OSError):
            output_missing = True
    try:
        films = list_films(app.store.state_dir, project_id=project_id)
    except FilmStoreError as exc:
        raise _map_film_error(exc) from exc
    if output_missing:
        return {"saved": False, "versionId": None, "outputDigest": None, "missing": True}
    if output_digest is not None:
        match = next(
            (row for row in films.get("versions", []) if row.get("sha256") == output_digest),
            None,
        )
        if match is not None:
            return {
                "saved": True,
                "versionId": match["versionId"],
                "outputDigest": output_digest,
            }
    return {"saved": False, "versionId": None, "outputDigest": output_digest}


def _handoff_identity_for_job(app: StudioApplication, project: JsonRecord, job: JsonRecord) -> JsonRecord | None:
    handoff = job.get("handoff")
    if not isinstance(handoff, dict):
        return None
    job_id = handoff.get("jobId")
    if not isinstance(job_id, str) or not job_id.strip():
        return None
    ctx = read_handoff(app.store, project["id"])
    if ctx and isinstance(ctx.get("identity"), dict) and ctx["identity"].get("jobId") == job_id:
        return dict(ctx["identity"])
    return {
        "jobId": job_id,
        "photoProjectId": project["id"],
        "photoProjectRevision": project["revision"],
    }


def _load_storyboard_shots(app: StudioApplication, project_id: str) -> tuple[int, list[JsonRecord]]:
    try:
        from studio.script_tables import storyboard as board_mod
    except ImportError as exc:
        raise _DirectActionError(422, "storyboard_missing", "作品里还没有分镜。") from exc
    try:
        board = board_mod.read_shots(app, project_id)
    except ScriptSheetError as exc:
        raise _DirectActionError(exc.http_status, exc.code, exc.message) from exc
    except ProjectStoreError as exc:
        raise _map_store_error(exc) from exc
    raw_shots = board.get("shots") if isinstance(board, dict) else None
    if not isinstance(raw_shots, list) or not raw_shots:
        raise _DirectActionError(422, "storyboard_missing", "作品里还没有分镜。")
    shots: list[dict[str, Any]] = []
    for idx, row in enumerate(raw_shots, 1):
        if not isinstance(row, dict):
            continue
        no = row.get("no") if type(row.get("no")) is int and row.get("no") >= 1 else idx
        dialogue = (
            str(row.get("narration") or "").strip()
            or str(row.get("visual") or "").strip()
            or str(row.get("title") or "").strip()
        )
        if not dialogue:
            continue
        item: dict[str, Any] = {"shotId": f"{no:02d}", "dialogue": dialogue[:2000]}
        visual = str(row.get("visual") or "").strip()
        if visual:
            item["visual"] = visual[:2000]
        subtitle = str(row.get("screenText") or "").strip()
        if subtitle:
            item["subtitle"] = subtitle[:2000]
        audio = str(row.get("sound") or "").strip()
        if audio:
            item["audio"] = audio[:2000]
        shots.append(item)
    if not shots:
        raise _DirectActionError(422, "storyboard_missing", "作品里还没有分镜。")
    version = int(board.get("version") or 1) if isinstance(board, dict) else 1
    return version, shots


def _latest_job(app: StudioApplication, project_id: str) -> JsonRecord | None:
    try:
        return app.direct_video.get(project_id, "latest")
    except DirectVideoError as exc:
        raise _map_direct_error(exc) from exc


def _latest_raw_job(app: StudioApplication, project_id: str) -> JsonRecord | None:
    try:
        return app.direct_video.generator.latest(project_id)
    except DirectVideoError as exc:
        raise _map_direct_error(exc) from exc


def _ensure_shot_idle(app: StudioApplication, project_id: str, job_id: str, shot_id: str) -> JsonRecord:
    gen = app.direct_video.generator
    try:
        with gen.lock:
            job, _ = gen.idle_shot(project_id, job_id, shot_id)
    except DirectVideoError as exc:
        raise _map_direct_error(exc) from exc
    if job.get("status") in _BUSY_JOB_STATUSES:
        raise _DirectActionError(409, "job_busy", "这个任务正在忙，请等它停下来再试。")
    return job


def _ensure_job_idle(app: StudioApplication, project_id: str, job: JsonRecord) -> None:
    gen = app.direct_video.generator
    job_id = job["jobId"]
    try:
        with gen.lock:
            current = gen.read(project_id, job_id)
            for shot in current.get("shots") or []:
                gen.idle_shot(project_id, job_id, shot["shotId"])
            busy = (
                (project_id, job_id) in gen.active
                or (current.get("output") or {}).get("status") == "composing"
                or current.get("status") in _BUSY_JOB_STATUSES
            )
    except DirectVideoError as exc:
        raise _map_direct_error(exc) from exc
    if busy:
        raise _DirectActionError(409, "job_busy", "这个任务正在忙，请等它停下来再试。")


def _validate_instruction(instruction: str) -> str:
    if not isinstance(instruction, str) or not instruction.strip() or len(instruction) > 200:
        raise _DirectActionError(422, "instruction_invalid", "请填写修改说明（最多 200 字）。")
    return instruction.strip()


def _shot_file_sha(path: Path, *, allowed_root: Path, required: bool, code: str, message: str) -> str | None:
    if path.is_symlink():
        raise _DirectActionError(503, code, message)
    try:
        resolved = path.resolve()
        if not resolved.is_relative_to(allowed_root.resolve()):
            raise _DirectActionError(503, code, message)
        if not resolved.exists():
            if required:
                raise _DirectActionError(503, code, message)
            return None
        if not resolved.is_file():
            raise _DirectActionError(503, code, message)
        return cached_file_sha256(resolved)
    except OSError as exc:
        raise _DirectActionError(503, code, message) from exc


def _shot_rewrite_digest(app: StudioApplication, project_id: str, job: JsonRecord, shot_id: str, instruction: str) -> str:
    shots = job.get("shots") or []
    matched = next(((idx, row) for idx, row in enumerate(shots) if row.get("shotId") == shot_id), None)
    if matched is None:
        raise _DirectActionError(404, "shot_not_found", "没找到这一镜。")
    index, shot = matched
    gen = app.direct_video.generator
    root = gen.path(project_id, job["jobId"])
    design_sha = _shot_file_sha(
        root / "design.json",
        allowed_root=root,
        required=True,
        code="design_unreadable",
        message="全片设计没读到，请先核对任务文件。",
    )
    code_sha = _shot_file_sha(
        root / "shots" / f"{shot_id}.html",
        allowed_root=root,
        required=False,
        code="shot_unreadable",
        message="这一镜的代码没读到，请先核对任务文件。",
    )
    promo = job.get("kind") == "promo"
    recipe = shot.get("recipe")
    recipe_card_sha: str | None = None
    if promo and isinstance(recipe, dict) and isinstance(recipe.get("id"), str):
        from direct_video import recipe_library
        try:
            entry = recipe_library.get(recipe["id"])
        except KeyError as exc:
            raise _DirectActionError(404, "recipe_not_found", "没找到这个动画配方。") from exc
        recipe_card_sha = _shot_file_sha(
            recipe_library.ROOT / entry["path"],
            allowed_root=recipe_library.ROOT,
            required=True,
            code="recipe_unreadable",
            message="动画配方没读到，请先核对配方库。",
        )
    samples_sig: list[list[str | None]] = []
    library = getattr(gen, "library", None)
    if library is not None:
        try:
            with gen.lock:
                samples = library.closest(shot)
                for row in samples:
                    sid = row["sampleId"]
                    poster = library.poster(sid)
                    samples_sig.append([
                        sid,
                        _shot_file_sha(
                            poster,
                            allowed_root=library.root,
                            required=True,
                            code="shot_unreadable",
                            message="样图没读到，请先核对样例库。",
                        ),
                    ])
        except DirectVideoError as exc:
            raise _map_direct_error(exc) from exc
    return stable_json_hash([
        "direct.draft.shot",
        job["jobId"],
        shot_id,
        instruction,
        {
            "kind": job.get("kind"),
            "width": job.get("width"),
            "height": job.get("height"),
            "shotNumber": index + 1,
            "totalShots": len(shots),
            "visual": shot.get("visual"),
            "dialogue": shot.get("dialogue"),
            "subtitle": shot.get("subtitle"),
            "camera": shot.get("camera"),
            "text": shot.get("text"),
            "estimatedSeconds": shot.get("estimatedSeconds"),
            "measuredSeconds": shot.get("measuredSeconds"),
            "duration": shot.get("measuredSeconds") or shot.get("estimatedSeconds"),
            "timingSource": shot.get("timingSource"),
            "bars": shot.get("bars"),
            "barSeconds": shot.get("barSeconds"),
            "recipe": recipe,
            "recipeCardSha256": recipe_card_sha,
            "previousDialogue": shots[index - 1].get("dialogue") if index else None,
            "nextDialogue": shots[index + 1].get("dialogue") if index + 1 < len(shots) else None,
            "brief": (job.get("promo") or {}).get("brief") if promo else None,
            "styleSampleHash": stable_json_hash(job["_styleSample"]) if job.get("_styleSample") else None,
            "samples": samples_sig,
            "revisionRequest": shot.get("_revisionRequest"),
            "boxes": shot.get("boxes") if shot.get("_revisionRequest") else None,
            "codeSha256": code_sha,
            "designSha256": design_sha,
        },
    ])


def _quote_draft(app: StudioApplication, value: JsonRecord) -> JsonRecord | None:
    project_id = value["projectId"]
    try:
        _require_project(app, project_id)
        if value.get("compose"):
            if value.get("shot") is not None:
                raise _DirectActionError(400, "invalid_parameters", "合成时不能同时指定镜头。")
            job = _latest_raw_job(app, project_id)
            if job is None:
                raise _DirectActionError(404, "job_not_found", "没找到这个直出任务。")
            _ensure_job_idle(app, project_id, job)
            return None
        shot_id = value.get("shot")
        if shot_id:
            instruction = _validate_instruction(value.get("instruction"))
            job = _latest_raw_job(app, project_id)
            if job is None:
                raise _DirectActionError(404, "job_not_found", "没找到这个直出任务。")
            job = _ensure_shot_idle(app, project_id, job["jobId"], shot_id)
            digest = _shot_rewrite_digest(app, project_id, job, shot_id, instruction)
            return {
                "calls": 1,
                "cap": None,
                "via": "Claude",
                "billing": "quota",
                "targets": [project_id, shot_id],
                "digest": digest,
                "revision": digest,
            }
        latest = _latest_raw_job(app, project_id)
        if latest is not None:
            _ensure_job_idle(app, project_id, latest)
        board_version, shots = _load_storyboard_shots(app, project_id)
        count = len(shots)
        return {
            "calls": count,
            "cap": None,
            "via": "Claude",
            "billing": "quota",
            "targets": [project_id],
            "digest": stable_json_hash([project_id, board_version, shots]),
            "revision": board_version,
        }
    except _DirectActionError as exc:
        raise DeskError(exc.status, exc.code, exc.message) from exc


def _handle_show(ctx, op: str, value: JsonRecord):
    app = ctx.app
    project_id = value["projectId"]
    shot_id = value.get("shot")
    try:
        _require_project(app, project_id)
        job = _latest_job(app, project_id)
        if shot_id is not None:
            if job is None:
                raise _DirectActionError(404, "shot_not_found", "没找到这一镜。")
            matched = next((s for s in job.get("shots", []) if s.get("shotId") == shot_id), None)
            if matched is None:
                raise _DirectActionError(404, "shot_not_found", "没找到这一镜。")
            job = {**job, "shots": [matched]}
        form = _read_draft_form(app, project_id)
        film = _film_state(app, project_id, job)
        return 200, {"ok": True, "data": {"job": job, "form": form, "film": film}}
    except _DirectActionError as exc:
        return _failure(exc.status, exc.code, exc.message)


def _handle_draft(ctx, op: str, value: JsonRecord):
    app = ctx.app
    project_id = value["projectId"]
    try:
        _require_project(app, project_id)
        if value.get("compose"):
            if value.get("shot") is not None:
                return _failure(400, "invalid_parameters", "合成时不能同时指定镜头。")
            job = _latest_raw_job(app, project_id)
            if job is None:
                raise _DirectActionError(404, "job_not_found", "没找到这个直出任务。")
            _ensure_job_idle(app, project_id, job)
            try:
                updated = app.direct_video.command(project_id, job["jobId"], "compose", {})
            except DirectVideoError as exc:
                raise _map_direct_error(exc) from exc
            return 200, {"ok": True, "data": {"jobId": updated["jobId"]}}
        shot_id = value.get("shot")
        if shot_id is not None:
            instruction = _validate_instruction(value.get("instruction"))
            job = _latest_raw_job(app, project_id)
            if job is None:
                raise _DirectActionError(404, "job_not_found", "没找到这个直出任务。")
            _ensure_shot_idle(app, project_id, job["jobId"], shot_id)
            try:
                updated = app.direct_video.command(
                    project_id, job["jobId"], "rewrite", {"instruction": instruction}, sid=shot_id,
                )
            except DirectVideoError as exc:
                raise _map_direct_error(exc) from exc
            return 200, {"ok": True, "data": {"jobId": updated["jobId"]}}
        latest = _latest_raw_job(app, project_id)
        if latest is not None:
            _ensure_job_idle(app, project_id, latest)
        _, shots = _load_storyboard_shots(app, project_id)
        form = _read_draft_form(app, project_id)
        style = (
            form.get("style").strip()
            if isinstance(form, dict) and isinstance(form.get("style"), str) and form.get("style").strip()
            else _DEFAULT_STYLE
        )
        body = {"storyboard": {"shots": shots}, "style": style}
        try:
            created = app.direct_video.create(project_id, body)
        except DirectVideoError as exc:
            raise _map_direct_error(exc) from exc
        return 200, {"ok": True, "data": {"jobId": created["jobId"]}}
    except _DirectActionError as exc:
        return _failure(exc.status, exc.code, exc.message)


_handle_draft.quote = _quote_draft  # type: ignore[attr-defined]


def _handle_open(ctx, op: str, value: JsonRecord):
    project_id = value["projectId"]
    try:
        _require_project(ctx.app, project_id)
    except _DirectActionError as exc:
        return _failure(exc.status, exc.code, exc.message)
    return 200, {"ok": True, "data": {"screen": "direct", "projectId": project_id}}


def _handle_film_save(ctx, op: str, value: JsonRecord):
    app = ctx.app
    project_id = value["projectId"]
    job_id = value["jobId"]
    expected_digest = value["outputDigest"]
    if not isinstance(expected_digest, str) or not _SHA256_RE.fullmatch(expected_digest):
        return _failure(400, "invalid_parameters", "成片指纹格式不对。")
    expected = expected_digest.lower()
    try:
        project = _require_project(app, project_id)
        try:
            job = app.direct_video.generator.read(project_id, job_id)
        except DirectVideoError as exc:
            raise _map_direct_error(exc) from exc
        if (job.get("output") or {}).get("status") != "ready":
            raise _DirectActionError(409, "output_not_ready", "成片还没合成好。")
        try:
            output_path = app.direct_video.artifact(project_id, job_id, "output.mp4")
        except DirectVideoError as exc:
            raise _DirectActionError(409, "output_not_ready", "成片还没合成好。") from exc
        try:
            actual = file_sha256(output_path)
        except OSError as exc:
            raise _DirectActionError(503, "film_unreadable", "成片文件读不到。") from exc
        if actual != expected:
            raise _DirectActionError(409, "output_changed", "成片刚被重新合成过，请先刷新再存。")
        identity = _handoff_identity_for_job(app, project, job)
        export_id = f"direct-{job_id}-{actual[:12]}"
        try:
            record = receive_film(
                app.store.state_dir,
                project_id=project_id,
                revision=project["revision"],
                source_kind="direct",
                export_id=export_id,
                local_ref=output_path,
                sha256=actual,
                identity=identity,
            )
        except FilmStoreError as exc:
            raise _map_film_error(exc) from exc
        return 200, {
            "ok": True,
            "data": {"versionId": record["versionId"], "again": bool(record.get("deduped"))},
        }
    except _DirectActionError as exc:
        return _failure(exc.status, exc.code, exc.message)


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
        **{code: failure for code in ("400", "403", "404", "409", "422", "428", "500", "503")},
    }

    def _params(fields: JsonRecord, required: list[str]) -> JsonRecord:
        return {
            "type": "object",
            "additionalProperties": False,
            "required": required,
            "properties": {**fields, **common_props},
        }

    return (
        (
            {
                "op": "direct.show",
                "authorization": "agent",
                "cost": False,
                "stoppable": False,
                "resumable": False,
                "readOnly": True,
                "parameters": _params({"projectId": nonempty, "shot": nonempty}, ["projectId"]),
                "responses": responses,
            },
            _handle_show,
        ),
        (
            {
                "op": "direct.draft",
                "authorization": "agent",
                "cost": True,
                "stoppable": False,
                "resumable": False,
                "parameters": _params(
                    {
                        "projectId": nonempty,
                        "shot": nonempty,
                        "instruction": text,
                        "compose": {"type": "boolean"},
                    },
                    ["projectId"],
                ),
                "responses": responses,
            },
            _handle_draft,
        ),
        (
            {
                "op": "direct.open",
                "authorization": "agent",
                "cost": False,
                "stoppable": False,
                "resumable": False,
                "parameters": _params({"projectId": nonempty}, ["projectId"]),
                "responses": responses,
            },
            _handle_open,
        ),
        (
            {
                "op": "direct.film.save",
                "authorization": "browser",
                "cost": False,
                "stoppable": False,
                "resumable": False,
                "slots": _slots(),
                "parameters": _params(
                    {
                        "projectId": nonempty,
                        "jobId": nonempty,
                        "outputDigest": {"type": "string", "pattern": "^[0-9a-fA-F]{64}$"},
                    },
                    ["projectId", "jobId", "outputDigest"],
                ),
                "responses": responses,
            },
            _handle_film_save,
        ),
    )

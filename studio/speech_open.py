"""Open spoken-relay Concat projects for refine and manually receive films (S04)."""
from __future__ import annotations
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue
    from studio.routes import RequestContext
    from studio.server import StudioApplication


from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import subprocess
from typing import Any, Mapping

from edit_backends.editors import concat_adapter, relink_sources
from edit_backends.interface import BackendError
from edit_backends.registry import get_backend
from media import file_sha256
from media_ops.media_project_selection import RefineRun, SelectionError
from studio import speech
from studio.desk.sessions import DeskError
from studio.direct.handoff_contract import read_delivered_handoff, read_run_record, run_record_path
from studio.roughcut.film_store import FilmStoreError, receive_film

LOGGER = logging.getLogger(__name__)
STATIC_ROOT = Path(__file__).resolve().parent / "static"
_HASH_CHUNK_BYTES = 1024 * 1024


class _SpeechOpenError(Exception):
    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        *,
        details: JsonRecord | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details or {}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _ok(data: JsonRecord) -> tuple[int, JsonRecord]:
    return 200, {"ok": True, "data": data}


def _failure(
    status: int,
    code: str,
    message: str,
    *,
    details: JsonRecord | None = None,
) -> tuple[int, JsonRecord]:
    err: dict[str, Any] = {"code": code, "message": message}
    if details:
        err["details"] = details
    return status, {"ok": False, "error": err}


def _choose_file() -> Path | None:
    """Open the macOS native file picker for manual film selection."""
    script = """
    try
        return POSIX path of (choose file with prompt "选一个成片文件")
    on error number -128
        return ""
    end try
    """
    try:
        result = subprocess.run(
            ["/usr/bin/osascript", "-e", script],
            check=True,
            capture_output=True,
            text=True,
            timeout=120,
        )
    except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
        raise _SpeechOpenError(503, "editor_unavailable", "没能打开选文件窗口，请再试一次") from exc
    value = result.stdout.removesuffix("\n")
    return Path(value) if value else None


get_receiving = speech.get_receiving
_acquire_receiving = speech._acquire_receiving
_set_receiving = speech._set_receiving
_clear_receiving = speech._clear_receiving


def _run_owned_by_other_project(app: StudioApplication, project_id: str, run_id: str) -> bool:
    root = speech._speech_root(app)
    try:
        entries = list(root.iterdir())
    except FileNotFoundError:
        return False
    except OSError as exc:
        LOGGER.warning("speech_open.speech_root_read_failed error=%s", type(exc).__name__)
        return False
    for entry in entries:
        if not entry.is_dir() or entry.name == project_id:
            continue
        candidate = entry / f"{run_id}.json"
        if candidate.is_file():
            return True
    return False


def _load_owned_run(app: StudioApplication, project_id: str, run_id: str) -> JsonRecord:
    if not speech._is_valid_project_id(project_id):
        raise _SpeechOpenError(404, "project_not_found", "没找到这个作品")
    if not speech._is_valid_run_id(run_id):
        raise _SpeechOpenError(409, "identity_stale", "策划台又交了一次，请重新打开这一页")
    try:
        speech._validate_project(app, project_id)
    except speech.SpeechError as exc:
        raise _SpeechOpenError(exc.status, exc.code, exc.message) from exc
    try:
        ledger = speech._load_run(app, project_id, run_id)
    except speech.SpeechError as exc:
        if exc.status == 404 and _run_owned_by_other_project(app, project_id, run_id):
            raise _SpeechOpenError(409, "identity_stale", "策划台又交了一次，请重新打开这一页") from exc
        raise _SpeechOpenError(exc.status, exc.code, exc.message) from exc
    if ledger.get("projectId") != project_id:
        raise _SpeechOpenError(409, "identity_stale", "策划台又交了一次，请重新打开这一页")
    return ledger


def _resolve_desk_handoff(app: StudioApplication, project_id: str, ledger: Mapping[str, JsonValue]) -> JsonRecord | None:
    job_id = ledger.get("jobId")
    media_raw = ledger.get("mediaRoot")
    if not isinstance(job_id, str) or not job_id or not media_raw:
        return None
    sroot = speech._selection_root(app)
    media_root = Path(media_raw).resolve()
    rec_path = run_record_path(sroot, job_id)
    try:
        raw_rec_text = rec_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        LOGGER.warning("speech_open.run_record_read_failed error=%s", type(exc).__name__)
        raise _SpeechOpenError(503, "speech_unreadable", "交来的稿子没读到，策划台那边不受影响") from exc
    try:
        raw_rec = json.loads(raw_rec_text)
    except (ValueError, TypeError) as exc:
        LOGGER.warning("speech_open.run_record_json_failed error=%s", type(exc).__name__)
        raise _SpeechOpenError(503, "speech_unreadable", "交来的稿子没读到，策划台那边不受影响") from exc
    if not isinstance(raw_rec, dict):
        LOGGER.warning("speech_open.run_record_invalid_shape")
        raise _SpeechOpenError(503, "speech_unreadable", "交来的稿子没读到，策划台那边不受影响")
    try:
        record = read_run_record(sroot, job_id)
    except (OSError, ValueError, TypeError) as exc:
        LOGGER.warning("speech_open.run_record_parse_failed error=%s", type(exc).__name__)
        raise _SpeechOpenError(503, "speech_unreadable", "交来的稿子没读到，策划台那边不受影响") from exc
    if not isinstance(record, dict):
        if raw_rec.get("job_id") not in (None, job_id):
            return None
        LOGGER.warning("speech_open.run_record_schema_invalid")
        raise _SpeechOpenError(503, "speech_unreadable", "交来的稿子没读到，策划台那边不受影响")
    if record.get("project_id") != project_id:
        return None
    binding = ledger.get("binding") if isinstance(ledger.get("binding"), dict) else None
    if binding:
        if binding.get("bindingId") and record.get("binding_id") != binding.get("bindingId"):
            return None
        if (
            binding.get("bindingGeneration") is not None
            and record.get("binding_generation") != binding.get("bindingGeneration")
        ):
            return None
    workspace_ref = record.get("workspace_ref")
    if isinstance(workspace_ref, str) and workspace_ref:
        desc_path = (media_root / workspace_ref).resolve() / "video-inputs" / job_id / "video.json"
        try:
            raw_desc_text = desc_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except OSError as exc:
            LOGGER.warning("speech_open.handoff_desc_read_failed error=%s", type(exc).__name__)
            raise _SpeechOpenError(503, "speech_unreadable", "交来的稿子没读到，策划台那边不受影响") from exc
        try:
            raw_desc = json.loads(raw_desc_text)
        except (ValueError, TypeError) as exc:
            LOGGER.warning("speech_open.handoff_desc_json_failed error=%s", type(exc).__name__)
            raise _SpeechOpenError(503, "speech_unreadable", "交来的稿子没读到，策划台那边不受影响") from exc
        if not isinstance(raw_desc, dict):
            LOGGER.warning("speech_open.handoff_desc_invalid_shape")
            raise _SpeechOpenError(503, "speech_unreadable", "交来的稿子没读到，策划台那边不受影响")
    try:
        handoff = read_delivered_handoff(
            app.store,
            project_id,
            device_id=record.get("device_id"),
            job_id=job_id,
            root=sroot,
            media_root=media_root,
        )
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        LOGGER.warning("speech_open.handoff_read_failed error=%s", type(exc).__name__)
        raise _SpeechOpenError(503, "speech_unreadable", "交来的稿子没读到，策划台那边不受影响") from exc
    if handoff is None or handoff.get("run_record") != record:
        return None
    return handoff


def _search_workspace_for(ledger: Mapping[str, JsonValue]) -> Path:
    project_dir = Path(ledger["projectDir"]).resolve()
    workspace_raw = ledger.get("workspace")
    if workspace_raw:
        workspace = Path(workspace_raw).resolve()
        if workspace.is_dir() and (project_dir == workspace or workspace in project_dir.parents):
            return workspace
    return project_dir


def _concat_project_dir(ledger: Mapping[str, JsonValue], run: RefineRun | None) -> Path:
    if ledger.get("line") == "desk":
        if run is None:
            raise _SpeechOpenError(409, "identity_stale", "策划台又交了一次，请重新打开这一页")
        return run.directory / "editor" / "concat-project"
    version = int(ledger.get("version") or 0)
    return Path(ledger["projectDir"]).resolve() / "draft-project" / "speech" / ledger["runId"] / str(version) / "concat-project"


def _first_take_source_path(concat_dir: Path, ledger: Mapping[str, JsonValue]) -> Path:
    manifest = concat_dir / "concat.json"
    try:
        state = json.loads(manifest.read_text(encoding="utf-8"))
        media_rows = state.get("media") or []
        if media_rows and isinstance(media_rows[0], dict) and isinstance(media_rows[0].get("path"), str):
            raw = Path(media_rows[0]["path"]).expanduser()
            return (concat_dir / raw).resolve() if not raw.is_absolute() else raw.resolve()
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        LOGGER.warning("speech_open.concat_manifest_read_failed error=%s", type(exc).__name__)
    takes = ledger.get("takes") or []
    if takes and isinstance(takes[0], dict) and isinstance(takes[0].get("path"), str):
        return Path(takes[0]["path"]).expanduser().resolve()
    raise _SpeechOpenError(409, "missing_media", "有 1 段原片找不到，插上那块盘再打开")


def _compute_source_sha(concat_dir: Path, ledger: Mapping[str, JsonValue]) -> str:
    first_path = _first_take_source_path(concat_dir, ledger)
    try:
        actual = file_sha256(first_path)
    except FileNotFoundError as exc:
        raise _SpeechOpenError(409, "missing_media", "有 1 段原片找不到，插上那块盘再打开") from exc
    except OSError as exc:
        raise _SpeechOpenError(503, "editor_unavailable", "原片读不到，先没打开") from exc
    expected_raw = None
    takes = ledger.get("takes") or []
    if takes and isinstance(takes[0], dict) and isinstance(takes[0].get("sha256"), str):
        expected_raw = takes[0]["sha256"].removeprefix("sha256:").lower()
    if expected_raw and actual.lower() != expected_raw:
        raise _SpeechOpenError(409, "missing_media", "第 1 段原片换过了，请重新交稿")
    return "sha256:" + actual


def _public_moved_items(items: list[JsonRecord]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        out.append({
            "media": str(item.get("media") or ""),
            "fromName": Path(str(item.get("from") or "")).name,
            "toName": Path(str(item.get("to") or "")).name,
        })
    return out


def _mark_ledger_refining(app: StudioApplication, project_id: str, run_id: str) -> None:
    def _apply(fresh: JsonRecord) -> None:
        fresh["refining"] = True
        if fresh.get("state") in {"ready", "refining"}:
            fresh["state"] = "refining"

    try:
        speech._mutate_ledger(app, project_id, run_id, _apply)
    except speech.SpeechError as exc:
        LOGGER.warning("speech_open.ledger_mark_refining_failed code=%s", exc.code)


def _open_local(concat_dir: Path) -> JsonRecord:
    backend = get_backend("concat")
    try:
        opened = backend.open_for_refine(project_dir=concat_dir)
    except BackendError as exc:
        LOGGER.warning("speech_open.local_open_failed code=%s", str(exc).split(":", 1)[0])
        raise _SpeechOpenError(503, "editor_unavailable", "没找到 Concat，去设置里看看") from exc
    finally:
        backend.close()
    if not isinstance(opened, dict) or opened.get("opened") is not True:
        raise _SpeechOpenError(503, "editor_unavailable", "没找到 Concat，去设置里看看")
    return opened


def _open_desk_with_evidence(
    app: StudioApplication,
    project_id: str,
    ledger: Mapping[str, JsonValue],
    run: RefineRun,
    concat_dir: Path,
    source_sha: str,
) -> None:
    with run.locked():
        handoff_now = _resolve_desk_handoff(app, project_id, ledger)
        if handoff_now is None or RefineRun(handoff_now).directory != run.directory:
            raise _SpeechOpenError(409, "identity_stale", "策划台又交了一次，请重新打开这一页")
        try:
            state = run.read()
        except SelectionError as exc:
            raise _SpeechOpenError(409, "identity_stale", "策划台又交了一次，请重新打开这一页") from exc
        backend = get_backend("concat")
        if state is not None:
            try:
                opened = backend.open_for_refine(project_dir=concat_dir)
            except BackendError as exc:
                LOGGER.warning("speech_open.desk_focus_failed code=%s", str(exc).split(":", 1)[0])
                raise _SpeechOpenError(503, "editor_unavailable", "没找到 Concat，去设置里看看") from exc
            finally:
                backend.close()
            if not isinstance(opened, dict) or opened.get("opened") is not True:
                raise _SpeechOpenError(503, "editor_unavailable", "没找到 Concat，去设置里看看")
            return

        # Match openclaw_video_execution.py: lock -> _begin_open -> open_for_refine -> record_opened -> _clear_open_intent.
        run._begin_open()
        try:
            try:
                opened = backend.open_for_refine(project_dir=concat_dir)
            except BaseException:
                run._clear_open_intent()
                raise
        except BackendError as exc:
            LOGGER.warning("speech_open.desk_open_failed code=%s", str(exc).split(":", 1)[0])
            raise _SpeechOpenError(503, "editor_unavailable", "没找到 Concat，去设置里看看") from exc
        except (OSError, ValueError) as exc:
            LOGGER.warning("speech_open.desk_open_io_failed error=%s", type(exc).__name__)
            raise _SpeechOpenError(503, "editor_unavailable", "没找到 Concat，去设置里看看") from exc
        finally:
            backend.close()

        handoff_after = _resolve_desk_handoff(app, project_id, ledger)
        if handoff_after is None or RefineRun(handoff_after).directory != run.directory:
            run._clear_open_intent()
            raise _SpeechOpenError(409, "identity_stale", "策划台又交了一次，请重新打开这一页")
        try:
            run.record_opened(concat_dir, opened, source_sha)
        except (SelectionError, OSError, ValueError) as exc:
            run._clear_open_intent()
            raise _SpeechOpenError(503, "editor_unavailable", "没记上这次打开，请再试一次") from exc
        run._clear_open_intent()


def _handle_open(ctx: RequestContext, op: str, value: JsonRecord) -> tuple[int, JsonRecord]:
    app = ctx.app
    try:
        project_id = str(value["projectId"])
        run_id = str(value["runId"])
        want_relink = bool(value.get("relink"))
        ledger = _load_owned_run(app, project_id, run_id)

        version = int(ledger.get("version") or 0)
        if version < 1 or not isinstance(ledger.get("first"), dict):
            raise _SpeechOpenError(409, "first_not_ready", "第一版还没剪好")
        if ledger.get("state") in {"empty", "pick", "idle", "sound", "asking", "words", "building"}:
            raise _SpeechOpenError(409, "first_not_ready", "第一版还没剪好")

        is_desk = ledger.get("line") == "desk"
        run: RefineRun | None = None
        if is_desk:
            handoff = _resolve_desk_handoff(app, project_id, ledger)
            if handoff is None:
                raise _SpeechOpenError(409, "identity_stale", "策划台又交了一次，请重新打开这一页")
            try:
                run = RefineRun(handoff)
            except SelectionError as exc:
                raise _SpeechOpenError(409, "identity_stale", "策划台又交了一次，请重新打开这一页") from exc
            expected_dir = speech._run_dir_for(ledger)
            if expected_dir is None or run.directory != expected_dir.resolve():
                raise _SpeechOpenError(409, "identity_stale", "策划台又交了一次，请重新打开这一页")

        concat_dir = _concat_project_dir(ledger, run)
        if not (concat_dir / "concat.json").is_file():
            raise _SpeechOpenError(409, "first_not_ready", "第一版还没剪好")

        lock_state = concat_adapter.project_open(concat_dir)
        if lock_state is None:
            raise _SpeechOpenError(503, "editor_unavailable", "没看出这条是不是已经在 Concat 里开着，请再试一次")

        if lock_state is True:
            if is_desk and run is not None:
                source_sha = _compute_source_sha(concat_dir, ledger)
                _open_desk_with_evidence(app, project_id, ledger, run, concat_dir, source_sha)
            else:
                _open_local(concat_dir)
            _mark_ledger_refining(app, project_id, run_id)
            return _ok({"opened": True, "alreadyOpen": True, "window": "dual"})

        search_ws = _search_workspace_for(ledger)
        try:
            relink_sources.remember_sources(concat_dir, editor="concat", workspace=search_ws)
        except relink_sources.RelinkError as exc:
            LOGGER.warning("speech_open.remember_sources_failed code=%s", exc.code)

        try:
            check = relink_sources.check_sources(concat_dir, editor="concat", workspace=search_ws)
        except relink_sources.RelinkError as exc:
            if exc.code in {"missing_media", "ambiguous_source"}:
                raise _SpeechOpenError(409, exc.code, exc.message) from exc
            raise _SpeechOpenError(503, "editor_unavailable", "没法核对原片，请再试一次") from exc

        ambiguous = check.get("ambiguous") or []
        if ambiguous:
            raise _SpeechOpenError(
                409,
                "ambiguous_source",
                "找到两份一样的原片",
                details={"ambiguousCount": len(ambiguous)},
            )

        missing = check.get("missing") or []
        if missing:
            raise _SpeechOpenError(
                409,
                "missing_media",
                f"有 {len(missing)} 段原片找不到，插上那块盘再打开",
                details={"missingCount": len(missing)},
            )

        moved = check.get("moved") or []
        if moved:
            if not want_relink:
                raise _SpeechOpenError(
                    409,
                    "missing_media",
                    f"有 {len(moved)} 段原片换了地方，重新指过去再打开",
                    details={
                        "needsRelink": True,
                        "movedCount": len(moved),
                        "moved": _public_moved_items(moved),
                    },
                )
            try:
                relink_sources.relink(concat_dir, editor="concat", workspace=search_ws)
            except relink_sources.RelinkError as exc:
                status = 409 if exc.code in {"missing_media", "ambiguous_source", "editor_open"} else 503
                code = exc.code if exc.code in {"missing_media", "ambiguous_source"} else "editor_unavailable"
                raise _SpeechOpenError(status, code, exc.message) from exc

        if is_desk and run is not None:
            source_sha = _compute_source_sha(concat_dir, ledger)
            _open_desk_with_evidence(app, project_id, ledger, run, concat_dir, source_sha)
        else:
            _open_local(concat_dir)

        _mark_ledger_refining(app, project_id, run_id)
        return _ok({"opened": True, "alreadyOpen": False, "window": "dual"})
    except _SpeechOpenError as exc:
        return _failure(exc.status, exc.code, exc.message, details=exc.details or None)
    except DeskError as exc:
        return _failure(exc.status, exc.code, str(exc))


def _hash_file_with_progress(app: StudioApplication, project_id: str, run_id: str, path: Path, total_bytes: int) -> str:
    _set_receiving(app, project_id, run_id, stage="reading", percent=0)

    def _on_progress(done: int) -> None:
        percent = min(100, max(0, int((done / total_bytes) * 100))) if total_bytes > 0 else 100
        _set_receiving(app, project_id, run_id, stage="reading", percent=percent)

    digest = file_sha256(path, chunk_size=_HASH_CHUNK_BYTES, progress=_on_progress)
    if total_bytes <= 0:
        _set_receiving(app, project_id, run_id, stage="reading", percent=100)
    return digest


def _failed_check_reason(record: Mapping[str, JsonValue]) -> str:
    for item in record.get("checks") or []:
        if isinstance(item, Mapping) and item.get("status") == "fail":
            detail = str(item.get("detail") or item.get("title") or "").strip()
            if detail:
                return detail
    return "检查没通过"


def _handle_receive(ctx: RequestContext, op: str, value: JsonRecord) -> tuple[int, JsonRecord]:
    app = ctx.app
    project_id = str(value["projectId"])
    run_id = str(value["runId"])
    try:
        ledger = _load_owned_run(app, project_id, run_id)
        project = app.store.get_project(project_id)

        identity: dict[str, Any] | None = None
        if ledger.get("line") == "desk":
            handoff = _resolve_desk_handoff(app, project_id, ledger)
            if handoff is None:
                raise _SpeechOpenError(409, "identity_stale", "策划台又交了一次，请重新打开这一页")
            identity = dict(handoff["identity"])

        if not _acquire_receiving(app, project_id, run_id):
            raise _SpeechOpenError(409, "already_running", "上一个文件还在收")
        try:
            chosen = _choose_file()
            if chosen is None:
                return _ok({"cancelled": True})

            try:
                path = chosen.expanduser().resolve(strict=True)
            except FileNotFoundError as exc:
                raise _SpeechOpenError(404, "file_missing", "没找到这个文件") from exc
            except PermissionError as exc:
                raise _SpeechOpenError(403, "folder_denied", "成片文件不让读，请检查文件夹权限") from exc
            except OSError as exc:
                raise _SpeechOpenError(422, "candidate_failed", "这个文件没收下：文件读不到") from exc
            if not path.is_file():
                raise _SpeechOpenError(422, "candidate_failed", "这个文件没收下：请选择一个视频文件")

            try:
                total_bytes = path.stat().st_size
            except PermissionError as exc:
                raise _SpeechOpenError(403, "folder_denied", "成片文件不让读，请检查文件夹权限") from exc
            except OSError as exc:
                raise _SpeechOpenError(422, "candidate_failed", "这个文件没收下：文件读不到") from exc

            try:
                digest = _hash_file_with_progress(app, project_id, run_id, path, total_bytes)
            except FileNotFoundError as exc:
                raise _SpeechOpenError(404, "file_missing", "没找到这个文件") from exc
            except PermissionError as exc:
                raise _SpeechOpenError(403, "folder_denied", "成片文件不让读，请检查文件夹权限") from exc
            except OSError as exc:
                raise _SpeechOpenError(422, "candidate_failed", "这个文件没收下：文件读不到") from exc

            _set_receiving(app, project_id, run_id, stage="checking", percent=100)
            export_id = f"manual-{run_id}-{digest[:12]}"
            try:
                record = receive_film(
                    app.store.state_dir,
                    project_id=project_id,
                    revision=project["revision"],
                    source_kind="manual",
                    export_id=export_id,
                    local_ref=path,
                    sha256=digest,
                    identity=identity,
                )
            except FilmStoreError as exc:
                if exc.code == "folder_denied":
                    raise _SpeechOpenError(403, "folder_denied", exc.message) from exc
                if exc.code == "export_changed":
                    raise _SpeechOpenError(409, "identity_stale", exc.message) from exc
                raise _SpeechOpenError(422, "candidate_failed", f"这个文件没收下：{exc.message}") from exc

            if record.get("state") in {"failed", "check_failed"}:
                reason = _failed_check_reason(record)
                raise _SpeechOpenError(422, "candidate_failed", f"这个文件没收下：{reason}")

            version_id = str(record["versionId"])
            return _ok({"versionId": version_id})
        finally:
            _clear_receiving(app, project_id, run_id)
    except _SpeechOpenError as exc:
        return _failure(exc.status, exc.code, exc.message, details=exc.details or None)
    except DeskError as exc:
        return _failure(exc.status, exc.code, str(exc))


def script_bindings():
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

    open_spec: dict[str, Any] = {
        "op": "speech.open",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId", "runId"],
            "properties": {
                "projectId": nonempty,
                "runId": nonempty,
                "relink": {"type": "boolean"},
                **common_props,
            },
        },
        "responses": responses,
    }
    if (STATIC_ROOT / "pages" / "relay-open.js").is_file():
        open_spec["slots"] = [{"screen": "relay", "name": "bar", "module": "relay-open"}]

    receive_spec: dict[str, Any] = {
        "op": "speech.receive",
        "authorization": "browser",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId", "runId"],
            "properties": {
                "projectId": nonempty,
                "runId": nonempty,
                **common_props,
            },
        },
        "responses": responses,
    }

    return [
        (open_spec, _handle_open),
        (receive_spec, _handle_receive),
    ]

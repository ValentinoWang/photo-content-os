"""Save finalized local films to the user's phone drive via the configured local CLI."""
from __future__ import annotations
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue
    from studio.routes import RequestContext
    from studio.server import StudioApplication


from dataclasses import dataclass, field
from datetime import datetime, timezone
import fcntl
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import threading
import uuid
from typing import Any, Mapping

from scripts.atomic_write import write_json_atomic
from scripts.media import file_sha256
from scripts.media_ops import phone_drive
from studio._project_paths import ProjectStoreError
from studio.desk.runtime import current_execution
from studio.roughcut.film_store import (
    FilmStoreError,
    _safe_project_dir,
    list_films,
    show_film,
)

logger = logging.getLogger(__name__)

DRIVE_STATE_FILENAME = "phone-drive.json"
DRIVE_LOCK_FILENAME = "phone-drive.lock"
DRIVE_SCHEMA = "studio.film_drive.v1"
DRIVE_STATES = frozenset({"unconfigured", "broken", "idle", "uploading", "done", "failed", "stopped"})
_CLOUD_NAME_MAX_CHARS = 100
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f/\\]+")
_SPACE_RE = re.compile(r"\s+")
_SUFFIX_BAD_RE = re.compile(r"[^A-Za-z0-9._-]+")


@dataclass
class _UploadHandle:
    state_dir: Path
    project_id: str
    version_id: str
    run_id: str
    stop_event: threading.Event = field(default_factory=threading.Event)
    shutdown_event: threading.Event = field(default_factory=threading.Event)
    done_event: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None
    _proc_lock: threading.Lock = field(default_factory=threading.Lock)
    _proc: subprocess.Popen[bytes] | None = None

    def set_process(self, proc: subprocess.Popen[bytes] | None) -> None:
        with self._proc_lock:
            self._proc = proc
        if proc is not None and self.stop_event.is_set():
            phone_drive.terminate_process_group(proc)

    def current_process(self) -> subprocess.Popen[bytes] | None:
        with self._proc_lock:
            return self._proc


_ACTIVE_LOCK = threading.Lock()
_ACTIVE_UPLOADS: dict[tuple[str, str], _UploadHandle] = {}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_iso(raw: str) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _elapsed_seconds(started_at: str) -> int:
    dt = _parse_iso(started_at)
    if dt is None:
        return 0
    return max(0, int((datetime.now(timezone.utc) - dt).total_seconds()))


def format_bytes(size: int) -> str:
    """Format byte counts in concise human units matching Studio copy."""
    n = max(0, int(size))
    gb = 1024 ** 3
    mb = 1024 ** 2
    kb = 1024
    if n >= gb:
        return f"{n / gb:.1f} GB"
    if n >= 10 * mb:
        return f"{round(n / mb)} MB"
    if n >= mb:
        return f"{n / mb:.1f} MB"
    if n >= kb:
        return f"{max(1, round(n / kb))} KB"
    return f"{n} B"


def build_cloud_name(project_title: str, version_number: int, stored_path: Path) -> str:
    """Build `<作品名> 第 N 版.<原后缀>` without slashes, backslashes, or control chars."""
    raw_title = str(project_title or "").strip()
    cleaned_title = _CONTROL_RE.sub("", raw_title)
    cleaned_title = _SPACE_RE.sub(" ", cleaned_title).strip(" .")
    if not cleaned_title:
        cleaned_title = "未命名作品"

    num = version_number if isinstance(version_number, int) and version_number > 0 else 1
    raw_suffix = stored_path.suffix or ".mp4"
    clean_suffix = _SUFFIX_BAD_RE.sub("", raw_suffix)
    if not clean_suffix.startswith(".") or len(clean_suffix) < 2:
        clean_suffix = ".mp4"
    clean_suffix = clean_suffix[:16]

    tail = f" 第 {num} 版{clean_suffix}"
    max_title_len = max(8, _CLOUD_NAME_MAX_CHARS - len(tail))
    if len(cleaned_title) > max_title_len:
        cleaned_title = cleaned_title[:max_title_len].rstrip(" .") or "未命名作品"
    return f"{cleaned_title}{tail}"


def _failure(status: int, code: str, message: str, **extra: JsonValue) -> tuple[int, JsonRecord]:
    err: dict[str, Any] = {"code": code, "message": message}
    err.update(extra)
    return status, {"ok": False, "error": err}


def _active_key(base_dir: Path, project_id: str) -> tuple[str, str]:
    return (str(Path(base_dir).resolve()), project_id)


def _state_path(base_dir: Path, project_id: str) -> Path:
    return _safe_project_dir(base_dir, project_id) / DRIVE_STATE_FILENAME


def _lock_path(base_dir: Path, project_id: str) -> Path:
    return _safe_project_dir(base_dir, project_id) / DRIVE_LOCK_FILENAME


def _try_lock_file(lock_path: Path):
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_path.open("a+b")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return handle
    except BlockingIOError:
        handle.close()
        return None
    except OSError:
        handle.close()
        raise


def _release_lock_file(handle) -> None:
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError:
        logger.warning("film_drive.lock_unlock_failed")
    finally:
        try:
            handle.close()
        except OSError:
            logger.warning("film_drive.lock_close_failed")


def _read_state_doc(base_dir: Path, project_id: str) -> tuple[str, JsonRecord]:
    """Read `<films>/<hash>/phone-drive.json`; returns ('ok'|'absent'|'unreadable', doc)."""
    path = _state_path(base_dir, project_id)
    try:
        if path.is_symlink():
            logger.warning("film_drive.state_symlink")
            return "unreadable", {}
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return "absent", {"schema": DRIVE_SCHEMA, "projectId": project_id, "versions": {}}
    except OSError as exc:
        logger.warning("film_drive.state_read_failed error=%s", type(exc).__name__)
        return "unreadable", {}

    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        logger.warning("film_drive.state_json_invalid")
        return "unreadable", {}

    if not isinstance(data, dict) or not isinstance(data.get("versions"), dict):
        logger.warning("film_drive.state_shape_invalid")
        return "unreadable", {}
    return "ok", data


def _write_state_doc(base_dir: Path, project_id: str, doc: Mapping[str, JsonValue]) -> None:
    path = _state_path(base_dir, project_id)
    write_json_atomic(
        path,
        dict(doc),
        ensure_ascii=False,
        indent=2,
        trailing_newline=True,
        fsync=True,
        cleanup="error",
        ignore_cleanup_errors=True,
    )


def _update_version_record(
    base_dir: Path,
    project_id: str,
    version_id: str,
    record: Mapping[str, JsonValue],
) -> None:
    status, doc = _read_state_doc(base_dir, project_id)
    if status == "unreadable":
        doc = {"schema": DRIVE_SCHEMA, "projectId": project_id, "versions": {}}
    versions = dict(doc.get("versions") or {})
    versions[version_id] = dict(record)
    doc["schema"] = DRIVE_SCHEMA
    doc["projectId"] = project_id
    doc["versions"] = versions
    doc["updatedAt"] = _now_iso()
    _write_state_doc(base_dir, project_id, doc)


def _public_payload(
    *,
    configured: bool,
    config_state: str,
    state: str,
    version_id: str | None,
    final_version_id: str | None,
    record: Mapping[str, JsonValue] | None = None,
    message: str = "",
    error_code: str | None = None,
) -> JsonRecord:
    rec = record or {}
    started_at = rec.get("startedAt") if isinstance(rec.get("startedAt"), str) else None
    finished_at = rec.get("finishedAt") if isinstance(rec.get("finishedAt"), str) else None
    byte_size = rec.get("byteSize") if type(rec.get("byteSize")) is int and rec["byteSize"] >= 0 else None
    sha256 = rec.get("sha256") if isinstance(rec.get("sha256"), str) else None
    file_id = rec.get("fileId") if isinstance(rec.get("fileId"), str) else None
    cloud_name = rec.get("cloudName") if isinstance(rec.get("cloudName"), str) else None
    remaining = rec.get("remainingBytes") if type(rec.get("remainingBytes")) is int else None
    required = rec.get("requiredBytes") if type(rec.get("requiredBytes")) is int else None
    already = bool(rec.get("alreadyOnDrive", False))
    err_code = error_code if error_code is not None else (
        rec.get("errorCode") if isinstance(rec.get("errorCode"), str) else None
    )
    msg = message or (rec.get("errorMessage") if isinstance(rec.get("errorMessage"), str) else "")
    if state == "done" and not msg:
        msg = "已经在手机云盘里" if already else "已存到手机云盘"
    return {
        "configured": bool(configured),
        "configState": config_state,
        "state": state if state in DRIVE_STATES else "failed",
        "versionId": version_id,
        "finalVersionId": final_version_id,
        "startedAt": started_at,
        "finishedAt": finished_at,
        "elapsedSeconds": _elapsed_seconds(started_at) if state == "uploading" else 0,
        "byteSize": byte_size,
        "sha256": sha256,
        "fileId": file_id,
        "cloudName": cloud_name,
        "alreadyOnDrive": already,
        "errorCode": err_code,
        "message": msg,
        "remainingBytes": remaining,
        "requiredBytes": required,
    }


def _recover_if_interrupted(
    base_dir: Path,
    project_id: str,
    version_id: str,
    record: JsonRecord,
) -> JsonRecord:
    """Turn stale 'uploading' left by a closed/crashed Studio into '上次没传完'."""
    if record.get("state") != "uploading":
        return record
    key = _active_key(base_dir, project_id)
    with _ACTIVE_LOCK:
        active = _ACTIVE_UPLOADS.get(key)
    if active is not None and active.version_id == version_id and not active.done_event.is_set():
        return record
    try:
        lock_handle = _try_lock_file(_lock_path(base_dir, project_id))
    except OSError as exc:
        logger.warning("film_drive.lock_probe_failed error=%s", type(exc).__name__)
        return record
    if lock_handle is None:
        return record

    try:
        # Re-read under lock so a worker that finished before lock acquisition
        # is never overwritten with 'interrupted'.
        read_status, doc = _read_state_doc(base_dir, project_id)
        if read_status != "ok":
            return record
        latest = (doc.get("versions") or {}).get(version_id)
        if not isinstance(latest, dict):
            return record
        if latest.get("state") != "uploading" or latest.get("runId") != record.get("runId"):
            return latest
        with _ACTIVE_LOCK:
            active = _ACTIVE_UPLOADS.get(key)
        if active is not None and active.version_id == version_id and not active.done_event.is_set():
            return latest

        recovered = dict(latest)
        recovered["state"] = "failed"
        recovered["finishedAt"] = _now_iso()
        recovered["errorCode"] = "interrupted"
        recovered["errorMessage"] = "上次没传完"
        try:
            _update_version_record(base_dir, project_id, version_id, recovered)
        except OSError as exc:
            logger.warning("film_drive.recover_write_failed error=%s", type(exc).__name__)
        return recovered
    finally:
        _release_lock_file(lock_handle)


def drive_state(
    app: StudioApplication,
    project_id: str,
    *,
    version_id: str | None = None,
) -> JsonRecord:
    """Inspect config and persisted/live drive upload status for one project/version."""
    app.store.get_project(project_id)
    base_dir = Path(app.store.state_dir)
    films = list_films(base_dir, project_id=project_id)
    final_id = films.get("finalVersionId")
    final_version_id = final_id if isinstance(final_id, str) and final_id else None
    target_vid = version_id if isinstance(version_id, str) and version_id else final_version_id

    cfg = phone_drive.load_config(base_dir)
    if cfg.state == "absent":
        return _public_payload(
            configured=False,
            config_state="absent",
            state="unconfigured",
            version_id=target_vid,
            final_version_id=final_version_id,
        )
    if cfg.state != "ok":
        return _public_payload(
            configured=False,
            config_state="broken",
            state="broken",
            version_id=target_vid,
            final_version_id=final_version_id,
            error_code="command_missing",
            message=cfg.message or phone_drive.MSG_COMMAND_MISSING,
        )

    if not target_vid:
        return _public_payload(
            configured=True,
            config_state="ok",
            state="idle",
            version_id=None,
            final_version_id=final_version_id,
        )

    read_status, doc = _read_state_doc(base_dir, project_id)
    if read_status == "unreadable":
        return _public_payload(
            configured=True,
            config_state="ok",
            state="failed",
            version_id=target_vid,
            final_version_id=final_version_id,
            error_code="state_unreadable",
            message="云盘记录没读到，请再试一次",
        )

    raw_rec = (doc.get("versions") or {}).get(target_vid)
    if not isinstance(raw_rec, dict):
        return _public_payload(
            configured=True,
            config_state="ok",
            state="idle",
            version_id=target_vid,
            final_version_id=final_version_id,
        )

    rec = _recover_if_interrupted(base_dir, project_id, target_vid, raw_rec)
    state = str(rec.get("state") or "idle")
    if state not in {"idle", "uploading", "done", "failed", "stopped"}:
        state = "failed"
    return _public_payload(
        configured=True,
        config_state="ok",
        state=state,
        version_id=target_vid,
        final_version_id=final_version_id,
        record=rec,
    )


def save_to_drive(
    app: StudioApplication,
    project_id: str,
    *,
    version_id: str | None = None,
) -> tuple[int, JsonRecord]:
    """Validate finalized film, verify hash/dedupe/quota, and start background upload."""
    project = app.store.get_project(project_id)
    base_dir = Path(app.store.state_dir)

    cfg = phone_drive.load_config(base_dir)
    if cfg.state == "absent":
        return _failure(422, "drive_unconfigured", "这台电脑还没配手机云盘")
    if cfg.state != "ok" or cfg.command is None:
        return _failure(503, "command_missing", cfg.message or phone_drive.MSG_COMMAND_MISSING)
    command = cfg.command

    films = list_films(base_dir, project_id=project_id)
    final_id = films.get("finalVersionId")
    if not isinstance(final_id, str) or not final_id:
        return _failure(409, "not_final", "这一版还没定下来，定版以后才能存到手机云盘")
    if version_id is not None and version_id != final_id:
        return _failure(409, "not_final", "只能存已经定下来的那一版")
    target_vid = final_id

    film_rec = show_film(base_dir, project_id=project_id, version_id=target_vid, include_stored_path=True)
    stored_raw = film_rec.get("storedPath")
    expected_sha = str(film_rec.get("sha256") or "").lower()
    if not isinstance(stored_raw, str) or not stored_raw or not expected_sha:
        return _failure(404, "film_not_found", "没找到这一版成片文件")
    film_path = Path(stored_raw)

    lock_path = _lock_path(base_dir, project_id)
    key = _active_key(base_dir, project_id)

    # Acquire cross-process flock first to guarantee double-click only runs once.
    lock_handle = _try_lock_file(lock_path)
    if lock_handle is None:
        return 200, {"ok": True, "data": drive_state(app, project_id, version_id=target_vid)}

    run_id = uuid.uuid4().hex[:16]
    upload_handle = _UploadHandle(
        state_dir=base_dir.resolve(),
        project_id=project_id,
        version_id=target_vid,
        run_id=run_id,
    )
    started_worker = False
    try:
        with _ACTIVE_LOCK:
            existing_active = _ACTIVE_UPLOADS.get(key)
            if existing_active is not None and not existing_active.done_event.is_set():
                return 200, {"ok": True, "data": drive_state(app, project_id, version_id=target_vid)}
            _ACTIVE_UPLOADS[key] = upload_handle

        # Recompute film sha256 and size before talking to phone drive.
        try:
            actual_size = film_path.stat().st_size
            actual_sha = file_sha256(film_path)
        except OSError as exc:
            logger.warning("film_drive.film_hash_read_failed error=%s", type(exc).__name__)
            return _failure(409, "film_hash_mismatch", "成片文件读不到，先不能存到手机云盘")

        if actual_sha != expected_sha:
            logger.warning("film_drive.film_hash_mismatch")
            return _failure(409, "film_hash_mismatch", "成片文件和记录对不上，先不能存到手机云盘")

        version_num = film_rec.get("versionNumber")
        cloud_name = build_cloud_name(
            str(project.get("title") or "未命名作品"),
            version_num if isinstance(version_num, int) else 1,
            film_path,
        )

        # List remote files first: dedupe by sha256 and check remaining quota.
        try:
            listing = phone_drive.list_files(
                command,
                stop_event=upload_handle.stop_event,
                on_process=upload_handle.set_process,
            )
        except phone_drive.PhoneDriveStopped:
            now = _now_iso()
            stopped_rec = {
                "state": "failed" if upload_handle.shutdown_event.is_set() else "stopped",
                "startedAt": now,
                "finishedAt": now,
                "byteSize": actual_size,
                "sha256": actual_sha,
                "fileId": None,
                "cloudName": cloud_name,
                "alreadyOnDrive": False,
                "errorCode": "interrupted" if upload_handle.shutdown_event.is_set() else "stopped",
                "errorMessage": "上次没传完" if upload_handle.shutdown_event.is_set() else "已停下",
                "pid": os.getpid(),
                "runId": run_id,
            }
            _update_version_record(base_dir, project_id, target_vid, stopped_rec)
            return 200, {
                "ok": True,
                "data": _public_payload(
                    configured=True,
                    config_state="ok",
                    state=stopped_rec["state"],
                    version_id=target_vid,
                    final_version_id=final_id,
                    record=stopped_rec,
                ),
            }
        except phone_drive.PhoneDriveError as exc:
            if exc.code == "command_missing":
                return _failure(503, "command_missing", exc.message)
            now = _now_iso()
            failed_rec = {
                "state": "failed",
                "startedAt": now,
                "finishedAt": now,
                "byteSize": actual_size,
                "sha256": actual_sha,
                "fileId": None,
                "cloudName": cloud_name,
                "alreadyOnDrive": False,
                "errorCode": exc.code,
                "errorMessage": exc.message,
                "pid": os.getpid(),
                "runId": run_id,
            }
            _update_version_record(base_dir, project_id, target_vid, failed_rec)
            status = 422 if exc.code in {"quota_exceeded", "disk_low"} else 503
            return _failure(status, exc.code, exc.message)

        matched = next(
            (row for row in listing["files"] if row.get("sha256") == actual_sha),
            None,
        )
        if matched is not None:
            now = _now_iso()
            done_rec = {
                "state": "done",
                "startedAt": now,
                "finishedAt": now,
                "byteSize": actual_size,
                "sha256": actual_sha,
                "fileId": matched.get("id") or None,
                "cloudName": matched.get("name") or cloud_name,
                "alreadyOnDrive": True,
                "errorCode": None,
                "errorMessage": "已经在手机云盘里",
                "remainingBytes": None,
                "requiredBytes": None,
                "pid": os.getpid(),
                "runId": run_id,
            }
            _update_version_record(base_dir, project_id, target_vid, done_rec)
            return 200, {
                "ok": True,
                "data": _public_payload(
                    configured=True,
                    config_state="ok",
                    state="done",
                    version_id=target_vid,
                    final_version_id=final_id,
                    record=done_rec,
                    message="已经在手机云盘里",
                ),
            }

        remaining = max(0, listing["limit_bytes"] - listing["used_bytes"] - listing["reserved_bytes"])
        if remaining < actual_size:
            msg = f"手机云盘只剩 {format_bytes(remaining)}，这一版要 {format_bytes(actual_size)}。先在手机上删几个再存"
            now = _now_iso()
            quota_rec = {
                "state": "failed",
                "startedAt": now,
                "finishedAt": now,
                "byteSize": actual_size,
                "sha256": actual_sha,
                "fileId": None,
                "cloudName": cloud_name,
                "alreadyOnDrive": False,
                "errorCode": "quota_exceeded",
                "errorMessage": msg,
                "remainingBytes": remaining,
                "requiredBytes": actual_size,
                "pid": os.getpid(),
                "runId": run_id,
            }
            _update_version_record(base_dir, project_id, target_vid, quota_rec)
            return _failure(
                422,
                "quota_exceeded",
                msg,
                remainingBytes=remaining,
                requiredBytes=actual_size,
            )

        started_at = _now_iso()
        uploading_rec: dict[str, Any] = {
            "state": "uploading",
            "startedAt": started_at,
            "finishedAt": None,
            "byteSize": actual_size,
            "sha256": actual_sha,
            "fileId": None,
            "cloudName": cloud_name,
            "alreadyOnDrive": False,
            "errorCode": None,
            "errorMessage": None,
            "remainingBytes": None,
            "requiredBytes": None,
            "pid": os.getpid(),
            "runId": run_id,
        }
        _update_version_record(base_dir, project_id, target_vid, uploading_rec)

        def _worker() -> None:
            final_rec = dict(uploading_rec)
            try:
                receipt = phone_drive.upload_file(
                    command,
                    film_path,
                    cloud_name,
                    file_size=actual_size,
                    stop_event=upload_handle.stop_event,
                    on_process=upload_handle.set_process,
                )
                if receipt["sha256"] != actual_sha or receipt["size"] != actual_size:
                    logger.warning("film_drive.verify_mismatch")
                    final_rec["state"] = "failed"
                    final_rec["finishedAt"] = _now_iso()
                    final_rec["fileId"] = None
                    final_rec["errorCode"] = "verify_mismatch"
                    final_rec["errorMessage"] = "传过去的文件核对不上，请再试一次"
                else:
                    final_rec["state"] = "done"
                    final_rec["finishedAt"] = _now_iso()
                    final_rec["fileId"] = receipt["id"]
                    final_rec["cloudName"] = receipt["name"]
                    final_rec["errorCode"] = None
                    final_rec["errorMessage"] = None
            except phone_drive.PhoneDriveStopped:
                final_rec["finishedAt"] = _now_iso()
                if upload_handle.shutdown_event.is_set():
                    final_rec["state"] = "failed"
                    final_rec["errorCode"] = "interrupted"
                    final_rec["errorMessage"] = "上次没传完"
                else:
                    final_rec["state"] = "stopped"
                    final_rec["errorCode"] = "stopped"
                    final_rec["errorMessage"] = "已停下"
            except phone_drive.PhoneDriveError as exc:
                final_rec["state"] = "failed"
                final_rec["finishedAt"] = _now_iso()
                final_rec["errorCode"] = exc.code
                final_rec["errorMessage"] = exc.message
            except OSError as exc:
                logger.warning("film_drive.worker_os_error error=%s", type(exc).__name__)
                final_rec["state"] = "failed"
                final_rec["finishedAt"] = _now_iso()
                final_rec["errorCode"] = "upload_failed"
                final_rec["errorMessage"] = "没存到手机云盘，请再试一次"
            finally:
                try:
                    _update_version_record(base_dir, project_id, target_vid, final_rec)
                except OSError as exc:
                    logger.warning("film_drive.final_state_write_failed error=%s", type(exc).__name__)
                with _ACTIVE_LOCK:
                    if _ACTIVE_UPLOADS.get(key) is upload_handle:
                        del _ACTIVE_UPLOADS[key]
                upload_handle.done_event.set()
                _release_lock_file(lock_handle)

        worker = threading.Thread(
            target=_worker,
            name=f"film-drive-{target_vid[:16]}",
            daemon=True,
        )
        upload_handle.thread = worker
        worker.start()
        started_worker = True

        # When executed inside an approved desk job (CLI / AI), wait and forward job stop.
        exec_ctx = current_execution()
        if exec_ctx is not None:
            should_stop = exec_ctx.get("should_stop")
            while not upload_handle.done_event.wait(timeout=0.1):
                if callable(should_stop) and should_stop():
                    upload_handle.stop_event.set()
            worker.join(timeout=phone_drive.STOP_GRACE_SECONDS + 5.0)
            return 200, {"ok": True, "data": drive_state(app, project_id, version_id=target_vid)}

        return 200, {
            "ok": True,
            "data": _public_payload(
                configured=True,
                config_state="ok",
                state="uploading",
                version_id=target_vid,
                final_version_id=final_id,
                record=uploading_rec,
            ),
        }
    finally:
        if not started_worker:
            with _ACTIVE_LOCK:
                if _ACTIVE_UPLOADS.get(key) is upload_handle:
                    del _ACTIVE_UPLOADS[key]
            upload_handle.done_event.set()
            _release_lock_file(lock_handle)


def stop_drive_upload(
    app: StudioApplication,
    project_id: str,
    *,
    version_id: str | None = None,
) -> tuple[int, JsonRecord]:
    """Stop an active phone-drive upload for this project and wait for child exit."""
    app.store.get_project(project_id)
    base_dir = Path(app.store.state_dir)
    key = _active_key(base_dir, project_id)
    with _ACTIVE_LOCK:
        handle = _ACTIVE_UPLOADS.get(key)

    if handle is not None and (version_id is None or handle.version_id == version_id):
        handle.stop_event.set()
        if handle.thread is not None:
            handle.thread.join(timeout=phone_drive.STOP_GRACE_SECONDS + 6.0)
        else:
            handle.done_event.wait(timeout=phone_drive.STOP_GRACE_SECONDS + 6.0)

    return 200, {"ok": True, "data": drive_state(app, project_id, version_id=version_id)}


def close_uploads(app: StudioApplication) -> None:
    """Stop every active upload belonging to this app and wait for subprocesses to exit."""
    store = getattr(app, "store", None)
    state_dir = getattr(store, "state_dir", None)
    if state_dir is None:
        return
    resolved = Path(state_dir).resolve()
    with _ACTIVE_LOCK:
        handles = [h for h in _ACTIVE_UPLOADS.values() if h.state_dir == resolved]
    for handle in handles:
        handle.shutdown_event.set()
        handle.stop_event.set()
    for handle in handles:
        if handle.thread is not None:
            handle.thread.join(timeout=phone_drive.STOP_GRACE_SECONDS + 6.0)
        else:
            handle.done_event.wait(timeout=phone_drive.STOP_GRACE_SECONDS + 6.0)
        proc = handle.current_process()
        if proc is not None and proc.poll() is None:
            phone_drive.terminate_process_group(proc)


def _handle(ctx: RequestContext, op: str, value: JsonRecord):
    app = ctx.app
    try:
        project_id = value["projectId"]
        version_id = value.get("versionId")
        if op == "film.drive.show":
            data = drive_state(app, project_id, version_id=version_id)
            return 200, {"ok": True, "data": data}
        if op == "film.drive.save":
            return save_to_drive(app, project_id, version_id=version_id)
        if op == "film.drive.stop":
            return stop_drive_upload(app, project_id, version_id=version_id)
        return _failure(404, "route_not_found", "接口不存在")
    except FilmStoreError as exc:
        return _failure(exc.status, exc.code, exc.message)
    except ProjectStoreError as exc:
        status = {"project_not_found": 404, "project_id_invalid": 422}.get(exc.code, 503)
        return _failure(status, exc.code, "没找到这个作品，请回到项目列表重试")
    except PermissionError:
        return _failure(403, "folder_denied", "成片目录不让读，请检查文件夹权限")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        logger.warning("film_drive.handle_failed op=%s error=%s", op, type(exc).__name__)
        return _failure(503, "drive_unreadable", "云盘状态没读到，请再试一次")


def edit_bindings():
    text = {"type": "string", "minLength": 1}
    nullable_text = {"type": ["string", "null"]}
    nullable_int = {"type": ["integer", "null"]}
    failure = {"type": "object", "required": ["ok", "error"], "properties": {"ok": {"const": False}}}
    drive_schema = {
        "type": "object",
        "required": [
            "configured",
            "configState",
            "state",
            "versionId",
            "finalVersionId",
            "startedAt",
            "finishedAt",
            "elapsedSeconds",
            "byteSize",
            "sha256",
            "fileId",
            "cloudName",
            "alreadyOnDrive",
            "errorCode",
            "message",
            "remainingBytes",
            "requiredBytes",
        ],
        "properties": {
            "configured": {"type": "boolean"},
            "configState": {"enum": ["absent", "ok", "broken"]},
            "state": {"enum": sorted(DRIVE_STATES)},
            "versionId": nullable_text,
            "finalVersionId": nullable_text,
            "startedAt": nullable_text,
            "finishedAt": nullable_text,
            "elapsedSeconds": {"type": "integer", "minimum": 0},
            "byteSize": nullable_int,
            "sha256": nullable_text,
            "fileId": nullable_text,
            "cloudName": nullable_text,
            "alreadyOnDrive": {"type": "boolean"},
            "errorCode": nullable_text,
            "message": {"type": "string"},
            "remainingBytes": nullable_int,
            "requiredBytes": nullable_int,
        },
    }
    success = {
        "type": "object",
        "required": ["ok", "data"],
        "properties": {"ok": {"const": True}, "data": drive_schema},
    }
    error_responses = {
        str(code): failure
        for code in (400, 403, 404, 409, 422, 428, 500, 503)
    }
    params = {
        "type": "object",
        "additionalProperties": False,
        "required": ["projectId"],
        "properties": {
            "projectId": text,
            "versionId": text,
            "key": text,
            "revision": {"type": ["integer", "string"]},
        },
    }

    yield {
        "op": "film.drive.show",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "readOnly": True,
        "parameters": params,
        "responses": {"200": success, **error_responses},
    }, _handle

    yield {
        "op": "film.drive.save",
        "authorization": "approval",
        "cost": False,
        "stoppable": True,
        "resumable": False,
        "parameters": params,
        "responses": {"200": success, **error_responses},
    }, _handle

    yield {
        "op": "film.drive.stop",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": params,
        "responses": {"200": success, **error_responses},
    }, _handle

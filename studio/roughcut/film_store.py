"""Local film version store shared by manual drag-back, direct output, and native exports."""
from __future__ import annotations


import copy
import fcntl
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from scripts.atomic_write import atomic_write_stream, write_json_atomic
from scripts.media import file_sha256
from studio.roughcut.constants import (
    FILM_CHECK_TITLES,
    FILM_COPY_CHUNK_BYTES,
    FILM_FILENAME,
    FILM_LEDGER_FILENAME,
    FILM_LOCK_FILENAME,
    FILM_MAX_BYTES,
    FILM_SHA256_LEN,
    FILM_SOURCE_KINDS,
    FILM_SOURCE_LABELS,
    FILM_STATE_CHECKING,
    FILM_STATE_FAILED,
    FILM_STATE_PENDING,
    FILM_STATE_READY,
    FILM_VERSIONS_DIRNAME,
)
from studio.roughcut.film_checks import run_film_checks
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue


_SHA256_RE = re.compile(rf"^[0-9a-f]{{{FILM_SHA256_LEN}}}$")
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_thread_locks_guard = threading.Lock()
_thread_locks: dict[str, threading.RLock] = {}


class FilmStoreError(ValueError):
    """Structured error carrying HTTP status, stable code, and plain Chinese message."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(code)
        self.status = status
        self.code = code
        self.message = message


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _thread_lock_for(path: Path) -> threading.RLock:
    key = str(path.resolve())
    with _thread_locks_guard:
        lock = _thread_locks.get(key)
        if lock is None:
            lock = threading.RLock()
            _thread_locks[key] = lock
        return lock


@contextmanager
def _project_lock(project_dir: Path):
    project_dir.mkdir(parents=True, exist_ok=True)
    lock_path = project_dir / FILM_LOCK_FILENAME
    tlock = _thread_lock_for(lock_path)
    with tlock:
        with lock_path.open("a+b") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def clone_or_copy(src: Path, dst: Path) -> str:
    """Delegate to scripts.intake.clone_copy.clone_or_copy when present; otherwise CoW or atomic copy."""
    try:
        from intake.clone_copy import clone_or_copy as shared_clone  # type: ignore[import-not-found]
    except ImportError:
        shared_clone = None
    if callable(shared_clone):
        result = shared_clone(src, dst)
        return str(result or "shared")

    source = Path(src)
    destination = Path(dst)
    destination.parent.mkdir(parents=True, exist_ok=True)
    tmp = destination.with_name(f".{destination.name}.{secrets.token_hex(8)}.tmp")
    same_fs = False
    try:
        same_fs = source.stat().st_dev == destination.parent.stat().st_dev
    except OSError:
        same_fs = False
    try:
        if same_fs:
            cmd = (
                ["cp", "-c", str(source), str(tmp)]
                if sys.platform == "darwin"
                else ["cp", "--reflink=auto", str(source), str(tmp)]
            )
            proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=120)
            if proc.returncode == 0 and tmp.is_file():
                os.replace(tmp, destination)
                return "clone" if sys.platform == "darwin" else "reflink"
            tmp.unlink(missing_ok=True)
        with source.open("rb") as reader, atomic_write_stream(destination, binary=True) as writer:
            shutil.copyfileobj(reader, writer, length=FILM_COPY_CHUNK_BYTES)
        return "copy"
    finally:
        tmp.unlink(missing_ok=True)


def _safe_project_dir(base_dir: Path, project_id: str) -> Path:
    if not isinstance(project_id, str) or not _SAFE_ID_RE.match(project_id):
        raise FilmStoreError(422, "film_invalid", "作品编号无效，请重新打开项目")
    key = hashlib.sha256(project_id.encode("utf-8")).hexdigest()[:32]
    return Path(base_dir) / "films" / key


def _read_ledger(project_dir: Path, project_id: str) -> JsonRecord:
    path = project_dir / FILM_LEDGER_FILENAME
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {
            "schema": "studio.films.v1",
            "projectId": project_id,
            "currentVersionId": None,
            "finalVersionId": None,
            "lastUpdatedAt": None,
            "versions": [],
        }
    except PermissionError as exc:
        raise FilmStoreError(403, "folder_denied", "成片目录不让读，请检查文件夹权限") from exc
    except OSError as exc:
        raise FilmStoreError(503, "films_unreadable", "成片没读到，文件还在作品里") from exc
    try:
        data = json.loads(raw)
        if not isinstance(data, dict) or not isinstance(data.get("versions"), list):
            raise ValueError("invalid ledger shape")
        return data
    except (ValueError, TypeError) as exc:
        raise FilmStoreError(503, "films_unreadable", "成片记录坏了，文件还在作品里") from exc


def _write_ledger(project_dir: Path, ledger: Mapping[str, JsonValue]) -> None:
    write_json_atomic(
        project_dir / FILM_LEDGER_FILENAME,
        dict(ledger),
        ensure_ascii=False,
        indent=2,
        trailing_newline=True,
        fsync=True,
        cleanup="error",
        ignore_cleanup_errors=True,
    )


def _public_version(record: Mapping[str, JsonValue]) -> JsonRecord:
    out = copy.deepcopy(dict(record))
    out.pop("storedPath", None)
    shot_starts = out.get("shotStarts")
    if not (isinstance(shot_starts, list) and len(shot_starts) > 0):
        out.pop("shotStarts", None)
    return out


def _normalize_origin(
    *,
    source_kind: str,
    export_id: str,
    identity: Mapping[str, JsonValue] | None,
    imported_at: str,
    binding_mode: str | None = None,
) -> JsonRecord:
    bound = bool(identity and isinstance(identity, Mapping) and identity.get("jobId"))
    if bound:
        mode = "bound_identity"
    elif binding_mode == "binding_unreadable":
        mode = "binding_unreadable"
    else:
        mode = "local_only"
    origin: dict[str, Any] = {
        "sourceKind": source_kind,
        "exportId": export_id,
        "label": FILM_SOURCE_LABELS.get(source_kind, "导出"),
        "bound": bound,
        "mode": mode,
        "importedAt": imported_at,
    }
    if bound:
        origin["identity"] = {
            k: identity[k]
            for k in ("jobId", "photoProjectId", "photoProjectRevision")
            if identity and k in identity
        }
    return origin


def _close_open_checks(ledger: JsonRecord, now: str) -> bool:
    """Close any version left in pending_check/checking before starting a new check."""
    changed = False
    for row in ledger["versions"]:
        if row.get("state") in {FILM_STATE_PENDING, FILM_STATE_CHECKING} or row.get("checkOpen"):
            row["checkOpen"] = False
            row["closedAt"] = now
            if row.get("state") == FILM_STATE_CHECKING:
                row["state"] = FILM_STATE_PENDING
            changed = True
    return changed


def receive_film(
    base_dir: Path,
    *,
    project_id: str,
    revision: int | str,
    source_kind: str,
    export_id: str,
    local_ref: str | Path,
    sha256: str,
    plan_ref: str | Path | None = None,
    plan: Mapping[str, JsonValue] | None = None,
    identity: Mapping[str, JsonValue] | None = None,
    binding_mode: str | None = None,
    original_hashes: Mapping[Path, str] | None = None,
    recheck: bool = False,
    check_runner: Callable[..., JsonRecord] | None = None,
) -> JsonRecord:
    """Register immutable film input under lock, dedupe by sha256, run checks, and store version.

    Works with no handoff identity (local-only receipt) or with a bound identity.
    Does not upload any media or mutate original files.
    """
    if source_kind not in FILM_SOURCE_KINDS:
        raise FilmStoreError(422, "film_invalid", "来源类型不对，请重新放进来")
    if not isinstance(export_id, str) or not export_id.strip():
        raise FilmStoreError(422, "film_invalid", "缺少导出号，请重新导出")
    if not isinstance(sha256, str) or not _SHA256_RE.match(sha256.lower()):
        raise FilmStoreError(422, "film_invalid", "文件指纹格式不对，请重新选择")
    expected_sha = sha256.lower()
    export_key = export_id.strip()

    try:
        src = Path(local_ref).expanduser().resolve(strict=True)
    except FileNotFoundError as exc:
        raise FilmStoreError(422, "film_invalid", "没找到要收的成片文件") from exc
    except PermissionError as exc:
        raise FilmStoreError(403, "folder_denied", "成片文件不让读，请检查文件夹权限") from exc
    except OSError as exc:
        raise FilmStoreError(422, "film_invalid", "成片文件读不到，请重新放进来") from exc
    if not src.is_file():
        raise FilmStoreError(422, "film_invalid", "请选择一个视频文件")
    size = src.stat().st_size
    if size <= 0 or size > FILM_MAX_BYTES:
        raise FilmStoreError(422, "film_invalid", "成片文件大小不对，请重新导出")
    actual_sha = file_sha256(src)
    if actual_sha != expected_sha:
        raise FilmStoreError(422, "film_invalid", "成片文件和指纹对不上，请重新放进来")

    resolved_plan_ref = Path(plan_ref).expanduser() if plan_ref is not None else None
    project_dir = _safe_project_dir(base_dir, project_id)
    runner = check_runner or run_film_checks
    now = _now_iso()

    with _project_lock(project_dir):
        ledger = _read_ledger(project_dir, project_id)
        for existing in ledger["versions"]:
            if existing.get("exportId") == export_key and existing.get("sha256") != actual_sha:
                raise FilmStoreError(409, "export_changed", "同一个导出号的文件内容变了，没有覆盖原版本")

        same_sha = next((row for row in ledger["versions"] if row.get("sha256") == actual_sha), None)
        if same_sha is not None:
            existing_origin = same_sha.get("origin") if isinstance(same_sha.get("origin"), dict) else {}
            has_new_identity = bool(identity and isinstance(identity, Mapping) and identity.get("jobId"))
            repaired_binding = False
            if existing_origin.get("mode") == "binding_unreadable" and has_new_identity:
                same_sha["origin"] = _normalize_origin(
                    source_kind=existing_origin.get("sourceKind") or source_kind,
                    export_id=existing_origin.get("exportId") or export_key,
                    identity=identity,
                    imported_at=existing_origin.get("importedAt") or now,
                )
                same_sha["bound"] = True
                repaired_binding = True
            should_run_checks = bool(
                recheck
                or same_sha.get("state") in {FILM_STATE_PENDING, FILM_STATE_CHECKING}
                or same_sha.get("checkOpen")
            )
            if not should_run_checks:
                if repaired_binding:
                    ledger["lastUpdatedAt"] = now
                    _write_ledger(project_dir, ledger)
                out = _public_version(same_sha)
                out["deduped"] = True
                return out
            _close_open_checks(ledger, now)
            same_sha["state"] = FILM_STATE_CHECKING
            same_sha["checkOpen"] = True
            _write_ledger(project_dir, ledger)
            target_record = same_sha
            target_video = Path(same_sha["storedPath"])
            deduped = True
        else:
            _close_open_checks(ledger, now)
            version_number = max((int(r.get("versionNumber", 0)) for r in ledger["versions"]), default=0) + 1
            version_id = f"film_{version_number}_{uuid.uuid4().hex[:10]}"
            version_dir = project_dir / FILM_VERSIONS_DIRNAME / version_id
            version_dir.mkdir(parents=True, exist_ok=True)
            target_video = version_dir / FILM_FILENAME
            copy_mode = clone_or_copy(src, target_video)
            origin = _normalize_origin(
                source_kind=source_kind,
                export_id=export_key,
                identity=identity,
                imported_at=now,
                binding_mode=binding_mode,
            )
            target_record = {
                "versionId": version_id,
                "versionNumber": version_number,
                "label": f"第 {version_number} 版",
                "projectId": project_id,
                "revision": revision,
                "sourceKind": source_kind,
                "exportId": export_key,
                "sha256": actual_sha,
                "byteSize": size,
                "copyMode": copy_mode,
                "state": FILM_STATE_CHECKING,
                "checkOpen": True,
                "checks": [],
                "checkHistory": [],
                "errorCodes": [],
                "previewRef": None,
                "origin": origin,
                "bound": origin["bound"],
                "uploaded": False,
                "createdAt": now,
                "importedAt": now,
                "storedPath": str(target_video),
            }
            ledger["versions"].append(target_record)
            ledger["currentVersionId"] = version_id
            ledger["lastUpdatedAt"] = now
            # Persist immutable input before checks run.
            _write_ledger(project_dir, ledger)
            deduped = False

        try:
            checked = runner(
                target_video,
                source_kind=target_record["sourceKind"],
                plan=plan,
                plan_ref=resolved_plan_ref,
                original_hashes=original_hashes,
            )
            target_record["state"] = checked.get("state", FILM_STATE_FAILED)
            target_record["checks"] = list(checked.get("checks", []))
            target_record["errorCodes"] = list(checked.get("errorCodes", []))
            target_record["checkSummary"] = dict(checked.get("summary", {}))
            meta = checked.get("meta") or {}
            for field in (
                "durationSeconds",
                "width",
                "height",
                "fps",
                "frameCount",
                "colorTransfer",
                "colorPrimaries",
                "colorSpace",
                "pixFmt",
                "hdr",
            ):
                if meta.get(field) is not None:
                    target_record[field] = meta[field]
            shot_starts = checked.get("shotStarts")
            if isinstance(shot_starts, list) and len(shot_starts) > 0:
                target_record["shotStarts"] = list(shot_starts)
            elif plan is not None or resolved_plan_ref is not None:
                target_record.pop("shotStarts", None)
            history = list(target_record.get("checkHistory", []))
            history.append({
                "checkedAt": _now_iso(),
                "state": target_record["state"],
                "checks": copy.deepcopy(target_record["checks"]),
                "errorCodes": list(target_record["errorCodes"]),
            })
            target_record["checkHistory"] = history[-10:]
        except Exception as exc:
            target_record["state"] = FILM_STATE_FAILED
            target_record["errorCodes"] = ["check_execution_failed"]
            target_record["checks"] = [{
                "id": "picture",
                "title": "画面",
                "status": "fail",
                "detail": "检查没跑完，文件已留着，可以再查一次",
                "errorCodes": ["check_execution_failed"],
            }]
            target_record["lastError"] = type(exc).__name__
        finally:
            target_record["checkOpen"] = False
            target_record["checkedAt"] = _now_iso()
            ledger["currentVersionId"] = target_record["versionId"]
            ledger["lastUpdatedAt"] = target_record["checkedAt"]
            _write_ledger(project_dir, ledger)

        out = _public_version(target_record)
        out["deduped"] = deduped
        return out


def list_films(base_dir: Path, *, project_id: str) -> JsonRecord:
    """List stored local film versions for a project, newest first."""
    project_dir = _safe_project_dir(base_dir, project_id)
    with _project_lock(project_dir):
        ledger = _read_ledger(project_dir, project_id)
        versions = [_public_version(row) for row in reversed(ledger["versions"])]
        return {
            "projectId": project_id,
            "currentVersionId": ledger.get("currentVersionId"),
            "finalVersionId": ledger.get("finalVersionId"),
            "lastUpdatedAt": ledger.get("lastUpdatedAt"),
            "versions": versions,
        }


def film_media_map(base_dir: Path, *, project_id: str) -> dict[str, bool]:
    """Return {versionId: has_video} without exposing local paths.

    Poster thumbnails are generated on first request by the media route, so
    callers emit posterSrc whenever the video file itself exists.
    """
    project_dir = _safe_project_dir(base_dir, project_id)
    with _project_lock(project_dir):
        ledger = _read_ledger(project_dir, project_id)
        result: dict[str, bool] = {}
        for row in ledger["versions"]:
            vid = row.get("versionId")
            stored = row.get("storedPath")
            if not isinstance(vid, str) or not isinstance(stored, str) or not stored:
                continue
            try:
                has_video = Path(stored).is_file()
            except OSError:
                has_video = False
            result[vid] = has_video
        return result


def check_version_finalizable(record: Mapping[str, JsonValue]) -> None:
    """Reject versions with failed or unfinished checks; 'warn' and 'unknown' do not block."""
    checks = record.get("checks") or []
    failed_titles: list[str] = []
    for item in checks:
        if isinstance(item, Mapping) and item.get("status") == "fail":
            title = item.get("title") or FILM_CHECK_TITLES.get(str(item.get("id") or ""), "检查项")
            if title not in failed_titles:
                failed_titles.append(str(title))
    if failed_titles:
        raise FilmStoreError(409, "version_failed", f"「{'、'.join(failed_titles)}」没过，不能定为这一版")
    state = record.get("state")
    if state == FILM_STATE_FAILED:
        raise FilmStoreError(409, "version_failed", "这一版检查没过，不能定为这一版")
    if state in {FILM_STATE_PENDING, FILM_STATE_CHECKING}:
        raise FilmStoreError(409, "version_failed", "这一版还没检查完，不能定为这一版")
    if state != FILM_STATE_READY:
        raise FilmStoreError(409, "version_failed", "这一版检查状态异常，不能定为这一版")


def set_final(base_dir: Path, *, project_id: str, version_id: str) -> JsonRecord:
    """Persist finalVersionId in the project's film ledger under lock."""
    if not isinstance(version_id, str) or not version_id.strip():
        raise FilmStoreError(422, "film_invalid", "缺少成片版本号")
    project_dir = _safe_project_dir(base_dir, project_id)
    with _project_lock(project_dir):
        ledger = _read_ledger(project_dir, project_id)
        match = next(
            (
                row
                for row in ledger["versions"]
                if row.get("versionId") == version_id
                and (row.get("projectId") in (None, project_id))
            ),
            None,
        )
        if match is None:
            raise FilmStoreError(404, "film_not_found", "没找到这一版成片")
        check_version_finalizable(match)
        now = _now_iso()
        ledger["finalVersionId"] = version_id
        ledger["lastUpdatedAt"] = now
        _write_ledger(project_dir, ledger)
        return {
            "finalVersionId": version_id,
            "lastUpdatedAt": now,
            "version": _public_version(match),
        }


def show_film(base_dir: Path, *, project_id: str, version_id: str, include_stored_path: bool = False) -> JsonRecord:
    """Read one stored local film version and its preserved check details."""
    if not isinstance(version_id, str) or not version_id.strip():
        raise FilmStoreError(422, "film_invalid", "缺少成片版本号")
    project_dir = _safe_project_dir(base_dir, project_id)
    with _project_lock(project_dir):
        ledger = _read_ledger(project_dir, project_id)
        match = next((row for row in ledger["versions"] if row.get("versionId") == version_id), None)
        if match is None:
            raise FilmStoreError(404, "film_not_found", "没找到这一版成片")
        if include_stored_path:
            return copy.deepcopy(dict(match))
        return _public_version(match)

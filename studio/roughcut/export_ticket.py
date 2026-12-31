"""Concat desktop export ticket issuance, loopback return verification, and crash recovery.

Public API:
- issue_export(app, *, project_dir, project_id, revision, origin, studio_origin=None) -> dict
    Create a fresh export ticket (new exportId, nonce, ASCII outputPath), persist a
    SHA-256-hashed ledger entry at <state_dir>/export-tickets/<exportId>.json (0600),
    and atomically write <project_dir>/.studio-return.json (0600).
    Raises ExportTicketError(503, "export_unreadable", ...) if no live loopback port exists.
- receive_export(app, headers, body) -> tuple[int, dict]
    Verify the loopback callback strictly against Studio's ledger (never reading
    .studio-return.json), mark the ticket received, issue the next ticket so Concat
    can export again without closing, immediately return (202, payload), and hash/register
    via receive_film(source_kind="native", ...) in a background thread.
- resume_exports(app, *, project_id=None, probe_wait_seconds=3.0, synchronous=False,
                 refresh_origin=True) -> dict
    Update studioOrigin on open issued tickets when Studio restarts on a new port,
    resume registration for received tickets left behind by a crash, and detect completed
    offline exports whose files are stable for 3 seconds and readable by ffprobe.
- tickets_for(app, project_id) -> list[dict]
    Return public ticket records for a project (never exposing nonce or nonceSha256),
    newest first. Raises ExportTicketError(503, "export_unreadable", ...) if unreadable.
"""
from __future__ import annotations
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue
    from studio.server import StudioApplication


import copy
import fcntl
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import stat
import subprocess
import threading
import time
import urllib.parse
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from scripts.atomic_write import write_json_atomic
from scripts.media import file_sha256
from studio.direct.handoff_contract import bound_identity
from studio.roughcut.film_store import FilmStoreError, receive_film

logger = logging.getLogger(__name__)

TICKET_SCHEMA = "studio.export_ticket.v1"
TICKETS_DIRNAME = "export-tickets"
RETURN_MANIFEST_NAME = ".studio-return.json"
RETURN_PATH = "/api/concat/return"
VALID_ORIGINS = frozenset({"cut", "speech", "direct"})
TICKET_STATES = frozenset({"issued", "received", "registered", "failed"})
_EXPORT_ID_RE = re.compile(r"^ex_[0-9a-f]{16}$")
_SAFE_PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_STUDIO_ORIGIN_RE = re.compile(r"^http://(127\.0\.0\.1|localhost):([1-9][0-9]{0,4})$")
_OUTPUT_NAME_RE = re.compile(r"^export-[0-9]{8}-[0-9]{6}-[0-9]{2}\.mp4$")
_FAST_HASH_MAX_BYTES = 32 * 1024 * 1024
_STABILITY_WAIT_SECONDS = 3.0
_FFPROBE_TIMEOUT_SECONDS = 20

_locks_guard = threading.Lock()
_locks: dict[str, threading.RLock] = {}
_inflight_guard = threading.Lock()
_inflight: dict[str, threading.Thread] = {}


class ExportTicketError(ValueError):
    """Structured error with HTTP status, stable code, and plain Chinese message."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(code)
        self.status = status
        self.code = code
        self.message = message


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _tickets_dir(app: StudioApplication) -> Path:
    return Path(app.store.state_dir) / TICKETS_DIRNAME


def _ticket_path(app: StudioApplication, export_id: str) -> Path:
    return _tickets_dir(app) / f"{export_id}.json"


def _thread_lock_for(path: Path) -> threading.RLock:
    key = str(path.resolve())
    with _locks_guard:
        lock = _locks.get(key)
        if lock is None:
            lock = threading.RLock()
            _locks[key] = lock
        return lock


@contextmanager
def _file_lock(lock_path: Path):
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    tlock = _thread_lock_for(lock_path)
    with tlock:
        with lock_path.open("a+b") as handle:
            os.fchmod(handle.fileno(), 0o600)
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _header_get(headers: Mapping[str, JsonValue], name: str) -> str | None:
    if hasattr(headers, "get"):
        val = headers.get(name)
        if val is not None:
            return str(val)
    target = name.lower()
    items = headers.items() if hasattr(headers, "items") else ()
    for k, v in items:
        if str(k).lower() == target:
            return None if v is None else str(v)
    return None


def _is_printable_ascii_token(value: str) -> bool:
    return (
        isinstance(value, str)
        and bool(value)
        and all(0x21 <= ord(ch) <= 0x7E for ch in value)
    )


def _normalize_studio_origin(raw: str | None) -> str | None:
    if not isinstance(raw, str):
        return None
    candidate = raw.strip().rstrip("/")
    match = _STUDIO_ORIGIN_RE.match(candidate)
    if not match:
        return None
    port = int(match.group(2))
    if not (1 <= port <= 65535):
        return None
    host = "127.0.0.1" if match.group(1) in {"127.0.0.1", "localhost"} else match.group(1)
    return f"http://{host}:{port}"


def _live_studio_origin(app: StudioApplication) -> str | None:
    server = getattr(app, "server", None)
    addr = getattr(server, "server_address", None) if server is not None else None
    if isinstance(addr, (tuple, list)) and len(addr) >= 2:
        host, port = addr[0], addr[1]
        if isinstance(port, int) and 1 <= port <= 65535:
            host_str = str(host or "")
            if host_str in {"127.0.0.1", "0.0.0.0", "::", "::1", "localhost"}:
                return f"http://127.0.0.1:{port}"
    workflow = getattr(app, "video_workflow", None)
    wf_origin = getattr(workflow, "origin", None) if workflow is not None else None
    return _normalize_studio_origin(wf_origin)


def _write_json_0600(path: Path, data: Mapping[str, JsonValue]) -> None:
    write_json_atomic(
        path,
        dict(data),
        ensure_ascii=False,
        indent=2,
        trailing_newline=True,
        random_temp=True,
        temp_prefix=f".{path.name}.",
        temp_suffix=".tmp",
        fsync=True,
        cleanup="error",
        ignore_cleanup_errors=True,
        mode=0o600,
    )


def _read_ticket_file(path: Path) -> JsonRecord | None:
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    except PermissionError as exc:
        raise ExportTicketError(503, "export_unreadable", "导出记录暂时读不到，请检查权限后重试") from exc
    except OSError as exc:
        raise ExportTicketError(503, "export_unreadable", "导出记录暂时读不到，请稍后再试") from exc
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise ExportTicketError(403, "invalid_ticket", "回传凭据无效，请重新从制作台打开导出")
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError, TypeError) as exc:
        raise ExportTicketError(503, "export_unreadable", "导出记录已损坏或暂时读不到") from exc
    if (
        not isinstance(data, dict)
        or data.get("schema") != TICKET_SCHEMA
        or not isinstance(data.get("exportId"), str)
        or not _EXPORT_ID_RE.match(data["exportId"])
        or not isinstance(data.get("projectId"), str)
        or type(data.get("revision")) is not int
        or data.get("revision") < 1
        or data.get("origin") not in VALID_ORIGINS
        or not isinstance(data.get("nonceSha256"), str)
        or not isinstance(data.get("outputPath"), str)
        or not isinstance(data.get("projectDir"), str)
        or data.get("state") not in TICKET_STATES
    ):
        raise ExportTicketError(503, "export_unreadable", "导出记录内容无效，暂无法读取")
    return data


def _process_started_at(pid: int) -> str | None:
    """Return canonical UTC lstart string for pid via studio.desk.jobs._started, or None."""
    from studio.desk.jobs import JobError, _started

    try:
        return _started(pid)
    except JobError:
        return None


def is_export_owner_alive(record: Mapping[str, JsonValue]) -> bool | None:
    """Return True if the headless export owner process is alive, False if gone, None if unknown."""
    pid = record.get("pid")
    started_at = record.get("processStartedAt")
    if type(pid) is not int or pid <= 0 or not isinstance(started_at, str) or not started_at:
        return None
    from studio.desk.jobs import JobError, _started

    try:
        current = _started(pid)
    except JobError:
        return None
    if current is None:
        return False
    return current == started_at


def _public_ticket(record: Mapping[str, JsonValue]) -> JsonRecord:
    return {
        "exportId": record["exportId"],
        "projectId": record["projectId"],
        "revision": record["revision"],
        "origin": record["origin"],
        "state": record["state"],
        "outputPath": record["outputPath"],
        "projectDir": record["projectDir"],
        "studioOrigin": record.get("studioOrigin"),
        "returnPath": record.get("returnPath", RETURN_PATH),
        "issuedAt": record.get("issuedAt"),
        "receivedAt": record.get("receivedAt"),
        "registeredAt": record.get("registeredAt"),
        "versionId": record.get("versionId"),
        "nextExportId": record.get("nextExportId"),
        "errorCode": record.get("errorCode"),
        "errorMessage": record.get("errorMessage"),
        "headless": bool(record.get("headless", False)),
        "failedAt": record.get("failedAt"),
    }


def _stat_regular_output(output_path: str, project_dir: str, *, require_non_empty: bool = True) -> tuple[Path, os.stat_result]:
    path = Path(output_path)
    proj = Path(project_dir)
    if (
        not path.is_absolute()
        or path.suffix != ".mp4"
        or ".." in path.parts
        or path.stem == "studio-return"
        or path.parent != proj.parent
    ):
        raise ExportTicketError(403, "invalid_ticket", "回传的文件位置不对，已拒绝接收")
    try:
        st = os.lstat(path)
    except FileNotFoundError as exc:
        raise ExportTicketError(404, "export_missing", "没找到导出的成片文件，请确认导出已完成") from exc
    except PermissionError as exc:
        raise ExportTicketError(503, "export_unreadable", "导出的成片暂时读不到，请检查权限后重试") from exc
    except OSError as exc:
        raise ExportTicketError(503, "export_unreadable", "导出的成片暂时读不到，请稍后再试") from exc
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise ExportTicketError(403, "invalid_ticket", "回传的文件不是有效的成片文件")
    try:
        resolved = path.resolve(strict=True)
        expected_parent = proj.resolve(strict=True).parent
    except FileNotFoundError as exc:
        raise ExportTicketError(404, "export_missing", "没找到导出的成片文件，请确认导出已完成") from exc
    except OSError as exc:
        raise ExportTicketError(503, "export_unreadable", "导出的成片暂时读不到，请稍后再试") from exc
    if resolved.parent != expected_parent or resolved.name != path.name:
        raise ExportTicketError(403, "invalid_ticket", "回传的文件位置不对，已拒绝接收")
    if require_non_empty and st.st_size <= 0:
        raise ExportTicketError(404, "export_missing", "导出的成片文件是空的，请重新导出")
    return path, st


def _allocate_output_path(parent_dir: Path, reserved: set[str]) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    for seq in range(1, 100):
        name = f"export-{stamp}-{seq:02d}.mp4"
        candidate = parent_dir / name
        candidate_str = str(candidate)
        if candidate_str in reserved:
            continue
        try:
            os.lstat(candidate)
        except FileNotFoundError:
            return candidate
        except OSError:
            continue
    raise ExportTicketError(503, "export_unreadable", "当前目录待导出文件过多，请稍后再试")


def _iter_ticket_paths(app: StudioApplication) -> list[Path]:
    tdir = _tickets_dir(app)
    try:
        if not tdir.exists():
            return []
        return sorted(p for p in tdir.glob("*.json") if _EXPORT_ID_RE.match(p.stem))
    except PermissionError as exc:
        raise ExportTicketError(503, "export_unreadable", "导出记录目录暂时读不到，请检查权限") from exc
    except OSError as exc:
        raise ExportTicketError(503, "export_unreadable", "导出记录目录暂时读不到，请稍后再试") from exc


def _manifest_matches_export(project_dir: str, ticket: Mapping[str, JsonValue]) -> bool:
    manifest_path = Path(project_dir) / RETURN_MANIFEST_NAME
    try:
        st = os.lstat(manifest_path)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return False
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return False
    return (
        isinstance(manifest, dict)
        and manifest.get("exportId") == ticket.get("exportId")
        and manifest.get("outputPath") == ticket.get("outputPath")
        and manifest.get("projectId") == ticket.get("projectId")
        and manifest.get("revision") == ticket.get("revision")
        and manifest.get("origin") == ticket.get("origin")
        and isinstance(manifest.get("nonce"), str)
        and hmac.compare_digest(_sha256_text(manifest["nonce"]), str(ticket.get("nonceSha256") or ""))
    )


def _issue_export_locked(
    app: StudioApplication,
    *,
    proj_dir: Path,
    project_id: str,
    revision: int,
    origin: str,
    resolved_origin: str | None,
    headless: bool = False,
    write_manifest: bool = True,
) -> JsonRecord:
    tdir = _tickets_dir(app)
    reserved: set[str] = set()
    for path in _iter_ticket_paths(app):
        try:
            rec = _read_ticket_file(path)
        except ExportTicketError:
            continue
        if not rec:
            continue
        reserved.add(rec["outputPath"])

    export_id = f"ex_{secrets.token_hex(8)}"
    nonce = secrets.token_urlsafe(32)
    output_path = _allocate_output_path(proj_dir.parent, reserved)
    issued_at = _now_iso()
    ledger_record = {
        "schema": TICKET_SCHEMA,
        "exportId": export_id,
        "projectId": project_id,
        "revision": revision,
        "origin": origin,
        "projectDir": str(proj_dir),
        "outputPath": str(output_path),
        "studioOrigin": resolved_origin,
        "returnPath": RETURN_PATH,
        "nonceSha256": _sha256_text(nonce),
        "state": "issued",
        "issuedAt": issued_at,
        "receivedAt": None,
        "registeredAt": None,
        "versionId": None,
        "sha256": None,
        "byteSize": None,
        "mtimeNs": None,
        "inode": None,
        "nextExportId": None,
        "errorCode": None,
        "errorMessage": None,
    }
    if headless:
        pid = os.getpid()
        ledger_record["headless"] = True
        ledger_record["pid"] = pid
        ledger_record["processStartedAt"] = _process_started_at(pid)
        ledger_record["failedAt"] = None
    manifest = {
        "projectId": project_id,
        "revision": revision,
        "origin": origin,
        "exportId": export_id,
        "studioOrigin": resolved_origin,
        "returnPath": RETURN_PATH,
        "nonce": nonce,
        "outputPath": str(output_path),
    }
    manifest_path = proj_dir / RETURN_MANIFEST_NAME
    try:
        tdir.mkdir(parents=True, exist_ok=True)
        os.chmod(tdir, 0o700)
        _write_json_0600(_ticket_path(app, export_id), ledger_record)
        if write_manifest:
            _write_json_0600(manifest_path, manifest)
    except OSError as exc:
        raise ExportTicketError(503, "export_unreadable", "导出凭据保存失败，请检查目录权限") from exc
    result = {
        **manifest,
        "projectDir": str(proj_dir),
        "manifestPath": str(manifest_path) if write_manifest else None,
        "state": "issued",
        "issuedAt": issued_at,
    }
    if headless:
        result["headless"] = True
    return result


def issue_export(
    app: StudioApplication,
    *,
    project_dir: str | Path,
    project_id: str,
    revision: int,
    origin: str,
    studio_origin: str | None = None,
    headless: bool = False,
    write_manifest: bool = True,
) -> JsonRecord:
    """Issue a new export ticket for a Concat or Kdenlive project directory.

    origin must be one of "cut", "speech", or "direct".
    When studio_origin is omitted, reads the actual loopback port from app.server
    (never falling back to a hardcoded port). When write_manifest is False, skips
    writing Concat's .studio-return.json sidecar (used for Kdenlive / preflight records).
    """
    if origin not in VALID_ORIGINS:
        raise ExportTicketError(403, "invalid_ticket", "导出类型无效，请重新从制作台发起")
    if not isinstance(project_id, str) or not _SAFE_PROJECT_ID_RE.match(project_id):
        raise ExportTicketError(403, "invalid_ticket", "作品标识无效，请重新打开作品")
    if type(revision) is not int or revision < 1:
        raise ExportTicketError(403, "invalid_ticket", "作品版本无效，请重新打开作品")
    resolved_origin = (
        _normalize_studio_origin(studio_origin)
        if studio_origin is not None
        else _live_studio_origin(app)
    )
    if write_manifest and not resolved_origin:
        raise ExportTicketError(503, "export_unreadable", "制作台服务还没准备好，暂不能发起导出")
    try:
        proj_dir = Path(project_dir).expanduser().resolve(strict=True)
    except FileNotFoundError as exc:
        raise ExportTicketError(404, "export_missing", "工程目录不存在，请重新生成粗稿") from exc
    except OSError as exc:
        raise ExportTicketError(503, "export_unreadable", "工程目录暂时读不到，请检查权限") from exc
    if not proj_dir.is_dir():
        raise ExportTicketError(403, "invalid_ticket", "工程目录无效，请重新生成粗稿")
    if proj_dir.parent == proj_dir:
        raise ExportTicketError(403, "invalid_ticket", "工程目录位置无效，请重新生成粗稿")

    tdir = _tickets_dir(app)
    with _file_lock(tdir / ".lock"):
        return _issue_export_locked(
            app,
            proj_dir=proj_dir,
            project_id=project_id,
            revision=revision,
            origin=origin,
            resolved_origin=resolved_origin,
            headless=headless,
            write_manifest=write_manifest,
        )


def fail_export(
    app: StudioApplication,
    export_id: str,
    *,
    code: str,
    message: str,
) -> JsonRecord | None:
    """Mark an issued ticket as failed. Never mutates received, registered, or already-failed tickets."""
    if not isinstance(export_id, str) or not _EXPORT_ID_RE.match(export_id):
        raise ExportTicketError(403, "invalid_ticket", "导出号无效，先没动")
    ticket_file = _ticket_path(app, export_id)
    with _file_lock(ticket_file.with_suffix(".lock")):
        ticket = _read_ticket_file(ticket_file)
        if ticket is None:
            return None
        if ticket["state"] != "issued":
            return _public_ticket(ticket)
        ticket["state"] = "failed"
        ticket["errorCode"] = str(code or "export_failed")
        ticket["errorMessage"] = str(message or "没导出来，原来的草稿没有动，再试一次")
        ticket["failedAt"] = _now_iso()
        _write_json_0600(ticket_file, ticket)
        return _public_ticket(ticket)


def _duplicate_response(ticket: JsonRecord, st: os.stat_result) -> tuple[int, JsonRecord]:
    recorded_size = ticket.get("byteSize")
    recorded_mtime = ticket.get("mtimeNs")
    recorded_inode = ticket.get("inode")
    recorded_sha = ticket.get("sha256")
    meta_same = (
        recorded_size is not None
        and st.st_size == recorded_size
        and (recorded_mtime is None or st.st_mtime_ns == recorded_mtime)
        and (recorded_inode is None or st.st_ino == recorded_inode)
    )
    if recorded_sha:
        if not meta_same or st.st_size <= _FAST_HASH_MAX_BYTES:
            try:
                actual_sha = file_sha256(Path(ticket["outputPath"]))
            except FileNotFoundError as exc:
                raise ExportTicketError(404, "export_missing", "没找到导出的成片文件，请确认导出已完成") from exc
            except OSError as exc:
                raise ExportTicketError(503, "export_unreadable", "导出的成片暂时读不到，请稍后再试") from exc
            if actual_sha != recorded_sha:
                raise ExportTicketError(409, "export_changed", "同一个导出号的文件内容变了，原版本已保留")
    else:
        if not meta_same:
            raise ExportTicketError(409, "export_changed", "同一个导出号的文件内容变了，原版本已保留")
    return 202, {
        "ok": True,
        "exportId": ticket["exportId"],
        "state": ticket["state"],
        "versionId": ticket.get("versionId"),
        "nextExportId": ticket.get("nextExportId"),
        "deduped": True,
    }


def _register_ticket(app: StudioApplication, export_id: str) -> JsonRecord | None:
    ticket_file = _ticket_path(app, export_id)
    with _file_lock(ticket_file.with_suffix(".lock")):
        ticket = _read_ticket_file(ticket_file)
        if ticket is None:
            return None
        if ticket["state"] == "registered":
            return _public_ticket(ticket)
        if ticket["state"] == "failed" and ticket.get("errorCode") != "export_unreadable":
            return None
        if ticket["state"] not in {"received", "failed"}:
            return None
        output_path = ticket["outputPath"]
        project_dir = ticket["projectDir"]
        project_id = ticket["projectId"]
        revision = ticket["revision"]
        expected_size = ticket.get("byteSize")

    try:
        path, st_before = _stat_regular_output(output_path, project_dir)
        if expected_size is not None and st_before.st_size != expected_size:
            raise ExportTicketError(409, "export_changed", "导出的成片文件在登记前被改动了，原记录已保留")
        digest = file_sha256(path)
        _, st_after = _stat_regular_output(output_path, project_dir)
        if (
            st_after.st_size != st_before.st_size
            or st_after.st_mtime_ns != st_before.st_mtime_ns
            or st_after.st_ino != st_before.st_ino
        ):
            raise ExportTicketError(409, "export_changed", "导出的成片文件在登记过程中被改动了，原记录已保留")
        identity, binding_mode = bound_identity(app, project_id)
        version = receive_film(
            Path(app.store.state_dir),
            project_id=project_id,
            revision=revision,
            source_kind="native",
            export_id=export_id,
            local_ref=path,
            sha256=digest,
            identity=identity,
            binding_mode=binding_mode,
        )
    except ExportTicketError as exc:
        with _file_lock(ticket_file.with_suffix(".lock")):
            current = _read_ticket_file(ticket_file)
            if current and current["state"] != "registered":
                current["state"] = "failed"
                current["errorCode"] = exc.code
                current["errorMessage"] = exc.message
                _write_json_0600(ticket_file, current)
        logger.warning("export_ticket.register_failed export_id=%s code=%s", export_id, exc.code)
        return None
    except FilmStoreError as exc:
        code = exc.code if exc.code in {"export_changed", "export_missing", "export_unreadable"} else "export_unreadable"
        with _file_lock(ticket_file.with_suffix(".lock")):
            current = _read_ticket_file(ticket_file)
            if current and current["state"] != "registered":
                current["state"] = "failed"
                current["errorCode"] = code
                current["errorMessage"] = exc.message
                _write_json_0600(ticket_file, current)
        logger.warning("export_ticket.film_store_failed export_id=%s code=%s", export_id, exc.code)
        return None
    except OSError as exc:
        with _file_lock(ticket_file.with_suffix(".lock")):
            current = _read_ticket_file(ticket_file)
            if current and current["state"] != "registered":
                current["state"] = "failed"
                current["errorCode"] = "export_unreadable"
                current["errorMessage"] = "成片登记时暂时没读到文件，稍后会重试"
                _write_json_0600(ticket_file, current)
        logger.warning("export_ticket.register_io_error export_id=%s error=%s", export_id, type(exc).__name__)
        return None

    with _file_lock(ticket_file.with_suffix(".lock")):
        current = _read_ticket_file(ticket_file)
        if current is None:
            return None
        if current["state"] == "registered":
            return _public_ticket(current)
        current["state"] = "registered"
        current["versionId"] = version["versionId"]
        current["sha256"] = digest
        current["byteSize"] = st_after.st_size
        current["mtimeNs"] = st_after.st_mtime_ns
        current["inode"] = st_after.st_ino
        current["registeredAt"] = _now_iso()
        current["errorCode"] = None
        current["errorMessage"] = None
        _write_json_0600(ticket_file, current)
        return _public_ticket(current)


def _spawn_registration(app: StudioApplication, export_id: str) -> threading.Thread:
    key = f"{Path(app.store.state_dir).resolve()}::{export_id}"
    with _inflight_guard:
        existing = _inflight.get(key)
        if existing is not None and existing.is_alive():
            return existing

        def _worker():
            try:
                _register_ticket(app, export_id)
            finally:
                with _inflight_guard:
                    if _inflight.get(key) is threading.current_thread():
                        _inflight.pop(key, None)

        thread = threading.Thread(target=_worker, name=f"export-register-{export_id}", daemon=True)
        _inflight[key] = thread
        thread.start()
        return thread


def _is_inflight(app: StudioApplication, export_id: str) -> bool:
    key = f"{Path(app.store.state_dir).resolve()}::{export_id}"
    with _inflight_guard:
        thread = _inflight.get(key)
        return thread is not None and thread.is_alive()


def _wait_if_inflight(app: StudioApplication, export_id: str, timeout: float = 30.0) -> None:
    key = f"{Path(app.store.state_dir).resolve()}::{export_id}"
    with _inflight_guard:
        thread = _inflight.get(key)
    if thread is not None and thread.is_alive() and thread is not threading.current_thread():
        thread.join(timeout=timeout)


def _accept_received(
    app: StudioApplication,
    ticket_file: Path,
    ticket: JsonRecord,
    st: os.stat_result,
    *,
    synchronous: bool = False,
    defer_register: bool = False,
) -> tuple[int, JsonRecord]:
    export_id = ticket["exportId"]
    ticket["state"] = "received"
    ticket["receivedAt"] = _now_iso()
    ticket["byteSize"] = st.st_size
    ticket["mtimeNs"] = st.st_mtime_ns
    ticket["inode"] = st.st_ino
    ticket["errorCode"] = None
    ticket["errorMessage"] = None
    _write_json_0600(ticket_file, ticket)

    next_export_id: str | None = None
    origin_url = _live_studio_origin(app) or _normalize_studio_origin(ticket.get("studioOrigin"))
    if origin_url and Path(ticket["projectDir"]).is_dir():
        try:
            with _file_lock(_tickets_dir(app) / ".lock"):
                # Only issue a follow-up ticket when .studio-return.json still holds this exact ticket.
                if _manifest_matches_export(ticket["projectDir"], ticket):
                    next_ticket = _issue_export_locked(
                        app,
                        proj_dir=Path(ticket["projectDir"]),
                        project_id=ticket["projectId"],
                        revision=ticket["revision"],
                        origin=ticket["origin"],
                        resolved_origin=origin_url,
                    )
                    next_export_id = next_ticket["exportId"]
            if next_export_id is not None:
                ticket["nextExportId"] = next_export_id
                _write_json_0600(ticket_file, ticket)
        except ExportTicketError as exc:
            logger.warning("export_ticket.next_issue_failed export_id=%s code=%s", export_id, exc.code)

    if synchronous:
        if defer_register:
            # Caller will invoke _register_ticket after releasing the ticket file flock.
            return 202, {
                "ok": True,
                "exportId": export_id,
                "state": "received",
                "versionId": None,
                "nextExportId": next_export_id,
                "deduped": False,
            }
        result = _register_ticket(app, export_id)
        return 202, {
            "ok": True,
            "exportId": export_id,
            "state": result["state"] if result else "received",
            "versionId": result.get("versionId") if result else None,
            "nextExportId": next_export_id,
            "deduped": False,
        }

    _spawn_registration(app, export_id)
    return 202, {
        "ok": True,
        "exportId": export_id,
        "state": "received",
        "versionId": None,
        "nextExportId": next_export_id,
        "deduped": False,
    }


def receive_export(app: StudioApplication, headers: Mapping[str, JsonValue], body: Mapping[str, JsonValue]) -> tuple[int, JsonRecord]:
    """Verify a loopback Concat callback strictly against Studio's ticket ledger.

    Does not read .studio-return.json from the project folder and does not hash the
    output file before replying 202.
    """
    if not isinstance(body, Mapping):
        raise ExportTicketError(403, "invalid_ticket", "回传凭据无效，请重新从制作台打开导出")
    header_nonce = _header_get(headers, "X-Concat-Return-Nonce")
    export_id = body.get("exportId")
    project_id = body.get("projectId")
    revision = body.get("revision")
    origin = body.get("origin")
    body_nonce = body.get("nonce")
    output_path = body.get("outputPath")

    if (
        not isinstance(export_id, str)
        or not _EXPORT_ID_RE.match(export_id)
        or not isinstance(project_id, str)
        or not project_id.strip()
        or type(revision) is not int
        or revision < 1
        or origin not in VALID_ORIGINS
        or not _is_printable_ascii_token(body_nonce)
        or not _is_printable_ascii_token(header_nonce)
        or not isinstance(output_path, str)
        or not output_path.strip()
    ):
        raise ExportTicketError(403, "invalid_ticket", "回传凭据无效，请重新从制作台打开导出")
    if not hmac.compare_digest(body_nonce, header_nonce):
        raise ExportTicketError(403, "invalid_ticket", "回传凭据无效，请重新从制作台打开导出")

    ticket_file = _ticket_path(app, export_id)
    with _file_lock(ticket_file.with_suffix(".lock")):
        ticket = _read_ticket_file(ticket_file)
        if ticket is None:
            raise ExportTicketError(403, "invalid_ticket", "回传凭据无效，请重新从制作台打开导出")
        body_nonce_sha = _sha256_text(body_nonce)
        if not hmac.compare_digest(body_nonce_sha, ticket["nonceSha256"]):
            raise ExportTicketError(403, "invalid_ticket", "回传凭据无效，请重新从制作台打开导出")
        if (
            project_id != ticket["projectId"]
            or revision != ticket["revision"]
            or origin != ticket["origin"]
            or output_path != ticket["outputPath"]
        ):
            raise ExportTicketError(403, "invalid_ticket", "回传凭据与导出记录不匹配，已拒绝接收")
        if ticket["state"] == "failed" and ticket.get("errorCode") == "export_changed":
            raise ExportTicketError(409, "export_changed", "同一个导出号的文件内容变了，原版本已保留")

        _, st = _stat_regular_output(output_path, ticket["projectDir"])
        if ticket["state"] in {"received", "registered"}:
            return _duplicate_response(ticket, st)
        return _accept_received(app, ticket_file, ticket, st, synchronous=False)


def _ffprobe_playable(path: Path) -> bool:
    try:
        proc = subprocess.run(
            ["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)],
            capture_output=True,
            text=True,
            timeout=_FFPROBE_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    if proc.returncode != 0:
        return False
    try:
        probed = json.loads(proc.stdout)
        streams = probed.get("streams") or []
        has_video = any(isinstance(s, dict) and s.get("codec_type") == "video" for s in streams)
        duration = float((probed.get("format") or {}).get("duration") or 0.0)
        return has_video and duration > 0
    except (ValueError, TypeError):
        return False


def _refresh_manifest_origin(app: StudioApplication, ticket_file: Path, ticket: JsonRecord, new_origin: str) -> bool:
    if ticket.get("studioOrigin") == new_origin:
        return False
    manifest_path = Path(ticket["projectDir"]) / RETURN_MANIFEST_NAME
    try:
        st = os.lstat(manifest_path)
    except FileNotFoundError:
        return False
    except OSError:
        logger.warning("export_ticket.manifest_stat_failed export_id=%s", ticket["exportId"])
        return False
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return False
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        logger.warning("export_ticket.manifest_read_failed export_id=%s", ticket["exportId"])
        return False
    if (
        not isinstance(manifest, dict)
        or manifest.get("exportId") != ticket["exportId"]
        or manifest.get("outputPath") != ticket["outputPath"]
        or manifest.get("projectId") != ticket["projectId"]
        or manifest.get("revision") != ticket["revision"]
        or manifest.get("origin") != ticket["origin"]
        or not isinstance(manifest.get("nonce"), str)
        or not hmac.compare_digest(_sha256_text(manifest["nonce"]), ticket["nonceSha256"])
    ):
        return False
    updated = dict(manifest)
    updated["studioOrigin"] = new_origin
    try:
        _write_json_0600(manifest_path, updated)
        ticket["studioOrigin"] = new_origin
        _write_json_0600(ticket_file, ticket)
        return True
    except OSError:
        logger.warning("export_ticket.manifest_origin_update_failed export_id=%s", ticket["exportId"])
        return False


def resume_exports(
    app: StudioApplication,
    *,
    project_id: str | None = None,
    probe_wait_seconds: float = _STABILITY_WAIT_SECONDS,
    synchronous: bool = False,
    refresh_origin: bool = True,
    probe_offline: bool = True,
) -> JsonRecord:
    """Recover crashed/offline/unreadable exports and refresh studioOrigin on open issued tickets."""
    report: dict[str, Any] = {
        "refreshed": [],
        "resumed": [],
        "detected": [],
        "interrupted": [],
        "unreadable": [],
        "registering": 0,
    }
    try:
        paths = _iter_ticket_paths(app)
    except ExportTicketError as exc:
        logger.warning("export_ticket.resume_dir_unreadable code=%s", exc.code)
        report["unreadable"].append({"code": exc.code})
        return report

    live_origin = _live_studio_origin(app) if refresh_origin else None
    offline_candidates: list[tuple[Path, dict[str, Any], os.stat_result, bool]] = []
    registering_ids: set[str] = set()

    for path in paths:
        try:
            with _file_lock(path.with_suffix(".lock")):
                ticket = _read_ticket_file(path)
                if ticket is None:
                    continue
                if project_id is not None and ticket["projectId"] != project_id:
                    continue
                state = ticket["state"]
                export_id = ticket["exportId"]
                if state == "received" or (state == "failed" and ticket.get("errorCode") == "export_unreadable"):
                    report["resumed"].append(export_id)
                    if state == "received":
                        registering_ids.add(export_id)
                elif state == "issued":
                    is_headless = ticket.get("headless") is True
                    dead_headless = is_headless and (is_export_owner_alive(ticket) is False)
                    if live_origin and not dead_headless:
                        if _refresh_manifest_origin(app, path, ticket, live_origin):
                            report["refreshed"].append(export_id)
                    if dead_headless:
                        try:
                            _, st = _stat_regular_output(ticket["outputPath"], ticket["projectDir"])
                        except ExportTicketError:
                            ticket["state"] = "failed"
                            ticket["errorCode"] = "export_interrupted"
                            ticket["errorMessage"] = "导出被打断了，再点一次"
                            ticket["failedAt"] = _now_iso()
                            _write_json_0600(path, ticket)
                            report["interrupted"].append(export_id)
                            continue
                        offline_candidates.append((path, ticket, st, True))
                    elif probe_offline:
                        try:
                            _, st = _stat_regular_output(ticket["outputPath"], ticket["projectDir"])
                        except ExportTicketError:
                            continue
                        offline_candidates.append((path, ticket, st, False))
                elif _is_inflight(app, export_id):
                    registering_ids.add(export_id)
        except ExportTicketError as exc:
            logger.warning("export_ticket.resume_ticket_unreadable file=%s code=%s", path.name, exc.code)
            report["unreadable"].append({"exportId": path.stem, "code": exc.code})

    for export_id in report["resumed"]:
        if synchronous:
            _wait_if_inflight(app, export_id)
            _register_ticket(app, export_id)
            registering_ids.discard(export_id)
        else:
            _spawn_registration(app, export_id)
            registering_ids.add(export_id)

    report["registering"] = len(registering_ids)

    def _probe_offline_batch() -> None:
        wait_sec = max(0.0, float(probe_wait_seconds))
        if wait_sec > 0:
            time.sleep(wait_sec)
        for path, _snapshot, st_first, mark_interrupted_if_bad in offline_candidates:
            wait_export_id: str | None = None
            try:
                with _file_lock(path.with_suffix(".lock")):
                    current = _read_ticket_file(path)
                    if current is not None and current["state"] == "received":
                        if synchronous:
                            wait_export_id = current["exportId"]
                    elif current is not None and current["state"] == "issued":
                        try:
                            out_path, st_second = _stat_regular_output(current["outputPath"], current["projectDir"])
                        except ExportTicketError:
                            out_path, st_second = None, None
                        if (
                            out_path is not None
                            and st_second is not None
                            and st_second.st_size == st_first.st_size
                            and st_second.st_mtime_ns == st_first.st_mtime_ns
                            and st_second.st_ino == st_first.st_ino
                            and _ffprobe_playable(out_path)
                        ):
                            _accept_received(
                                app,
                                path,
                                current,
                                st_second,
                                synchronous=synchronous,
                                defer_register=synchronous,
                            )
                            if synchronous:
                                wait_export_id = current["exportId"]
                            report["detected"].append(current["exportId"])
                        elif mark_interrupted_if_bad:
                            current["state"] = "failed"
                            current["errorCode"] = "export_interrupted"
                            current["errorMessage"] = "导出被打断了，再点一次"
                            current["failedAt"] = _now_iso()
                            _write_json_0600(path, current)
                            report["interrupted"].append(current["exportId"])
            except ExportTicketError as exc:
                logger.warning("export_ticket.offline_probe_error file=%s code=%s", path.name, exc.code)
                report["unreadable"].append({"exportId": path.stem, "code": exc.code})
            if wait_export_id is not None:
                _wait_if_inflight(app, wait_export_id)
                _register_ticket(app, wait_export_id)

    if offline_candidates:
        if synchronous:
            _probe_offline_batch()
        else:
            threading.Thread(
                target=_probe_offline_batch,
                name="export-offline-probe",
                daemon=True,
            ).start()

    return report


def tickets_for(app: StudioApplication, project_id: str) -> list[JsonRecord]:
    """Return public ticket entries for a project, newest first."""
    if not isinstance(project_id, str) or not _SAFE_PROJECT_ID_RE.match(project_id):
        raise ExportTicketError(403, "invalid_ticket", "作品标识无效，请重新打开作品")
    results: list[dict[str, Any]] = []
    for path in _iter_ticket_paths(app):
        rec = _read_ticket_file(path)
        if rec and rec["projectId"] == project_id:
            results.append(_public_ticket(rec))
    results.sort(key=lambda item: (item.get("issuedAt") or "", item["exportId"]), reverse=True)
    return results


def _issued_headless_exports(app: StudioApplication, project_id: str) -> list[JsonRecord]:
    """Return ownership summary for issued headless export tickets of a project."""
    if not isinstance(project_id, str) or not _SAFE_PROJECT_ID_RE.match(project_id):
        raise ExportTicketError(403, "invalid_ticket", "作品标识无效，请重新打开作品")
    results: list[dict[str, Any]] = []
    for path in _iter_ticket_paths(app):
        rec = _read_ticket_file(path)
        if (
            rec
            and rec["projectId"] == project_id
            and rec.get("headless") is True
            and rec.get("state") == "issued"
        ):
            results.append({
                "exportId": rec["exportId"],
                "issuedAt": rec.get("issuedAt"),
                "pid": rec.get("pid"),
                "ownerAlive": is_export_owner_alive(rec),
            })
    results.sort(key=lambda item: (item.get("issuedAt") or "", item["exportId"]), reverse=True)
    return results


def active_headless_export(app: StudioApplication, project_id: str) -> JsonRecord | None:
    """Return {exportId, startedAt} for the newest live headless issued ticket, or None."""
    if not isinstance(project_id, str) or not _SAFE_PROJECT_ID_RE.match(project_id):
        raise ExportTicketError(403, "invalid_ticket", "作品标识无效，请重新打开作品")
    candidates: list[dict[str, Any]] = []
    for path in _iter_ticket_paths(app):
        rec = _read_ticket_file(path)
        if (
            rec
            and rec["projectId"] == project_id
            and rec.get("headless") is True
            and rec.get("state") == "issued"
            and is_export_owner_alive(rec) is True
        ):
            candidates.append(rec)
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item.get("issuedAt") or "", item["exportId"]), reverse=True)
    newest = candidates[0]
    return {"exportId": newest["exportId"], "startedAt": newest.get("issuedAt")}

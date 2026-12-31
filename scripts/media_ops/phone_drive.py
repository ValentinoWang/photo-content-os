"""Read local phone-drive CLI config and run list/upload commands safely.

Studio never talks to the remote drive directly and never touches credentials.
It reads `<state_dir>/phone-drive.json` and runs the configured argv directly
without a shell, in its own process group, with strict timeouts, a 4 MB stdout
cap, and SIGINT -> 5s -> SIGTERM cancellation.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
import re
import selectors
import signal
import stat
import subprocess
import threading
import time
from typing import Any, Callable, Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Literal
    from scripts.json_types import JsonRecord

logger = logging.getLogger(__name__)

CONFIG_FILENAME = "phone-drive.json"
CONFIG_MAX_BYTES = 64 * 1024
MAX_COMMAND_PARTS = 4
LS_TIMEOUT_SECONDS = 20.0
UPLOAD_MIN_TIMEOUT_SECONDS = 600.0
UPLOAD_SECONDS_PER_MB = 5.0
MAX_STDOUT_BYTES = 4 * 1024 * 1024
MAX_STDERR_BYTES = 64 * 1024
STOP_GRACE_SECONDS = 5.0
_POST_EXIT_DRAIN_SECONDS = 0.5
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")

MSG_COMMAND_MISSING = "手机云盘的命令找不到了"


class PhoneDriveError(RuntimeError):
    """Structured error from the local phone-drive CLI wrapper."""

    def __init__(self, code: str, message: str, *, returncode: int | None = None):
        super().__init__(code)
        self.code = code
        self.message = message
        self.returncode = returncode


class PhoneDriveStopped(PhoneDriveError):
    """Raised when an active phone-drive subprocess is stopped on request."""

    def __init__(self, message: str = "已停下"):
        super().__init__("stopped", message)


@dataclass(frozen=True)
class ConfigResult:
    """Result of reading `<state_dir>/phone-drive.json`."""

    state: Literal['absent', 'ok', 'broken']  # "absent" | "ok" | "broken"
    command: tuple[str, ...] | None
    message: str


def config_path(state_dir: Path) -> Path:
    return Path(state_dir) / CONFIG_FILENAME


def upload_timeout_seconds(file_size_bytes: int) -> float:
    """At least 10 minutes, plus 5 seconds per MB."""
    size = max(0, int(file_size_bytes))
    return UPLOAD_MIN_TIMEOUT_SECONDS + (size / (1024 * 1024)) * UPLOAD_SECONDS_PER_MB


def _has_control_or_null(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _validate_path_arg(raw: str, *, must_be_executable: bool) -> bool:
    if not raw or _has_control_or_null(raw):
        return False
    if raw.startswith("~") or not os.path.isabs(raw):
        return False
    path = Path(raw)
    if not path.is_absolute() or ".." in path.parts:
        return False
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return False
    if must_be_executable:
        return stat.S_ISREG(st.st_mode) and os.access(path, os.X_OK)
    return stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)


def _validate_command(raw_command: str | Sequence[str] | None) -> tuple[str, ...] | None:
    if not isinstance(raw_command, list) or not (1 <= len(raw_command) <= MAX_COMMAND_PARTS):
        return None
    parts: list[str] = []
    for idx, item in enumerate(raw_command):
        if not isinstance(item, str) or not item or _has_control_or_null(item):
            return None
        if idx == 0:
            if not _validate_path_arg(item, must_be_executable=True):
                return None
        elif item.startswith("-"):
            if "=" in item:
                _, rhs = item.split("=", 1)
                if rhs and ("/" in rhs or "\\" in rhs or rhs.startswith((".", "~"))):
                    if not _validate_path_arg(rhs, must_be_executable=False):
                        return None
        else:
            if not _validate_path_arg(item, must_be_executable=False):
                return None
        parts.append(item)
    return tuple(parts)


def load_config(state_dir: Path) -> ConfigResult:
    """Distinguish absent config from unreadable/malformed/missing-command config."""
    path = config_path(state_dir)
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return ConfigResult("absent", None, "")
    except OSError as exc:
        logger.warning("phone_drive.config_stat_failed error=%s", type(exc).__name__)
        return ConfigResult("broken", None, MSG_COMMAND_MISSING)

    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode) or st.st_size > CONFIG_MAX_BYTES:
        logger.warning("phone_drive.config_invalid reason=file_type_or_size")
        return ConfigResult("broken", None, MSG_COMMAND_MISSING)

    try:
        with path.open("rb") as fh:
            raw = fh.read(CONFIG_MAX_BYTES + 1)
    except OSError as exc:
        logger.warning("phone_drive.config_read_failed error=%s", type(exc).__name__)
        return ConfigResult("broken", None, MSG_COMMAND_MISSING)

    if len(raw) > CONFIG_MAX_BYTES:
        logger.warning("phone_drive.config_invalid reason=too_large")
        return ConfigResult("broken", None, MSG_COMMAND_MISSING)

    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError, TypeError):
        logger.warning("phone_drive.config_invalid reason=json_decode")
        return ConfigResult("broken", None, MSG_COMMAND_MISSING)

    if not isinstance(data, dict):
        logger.warning("phone_drive.config_invalid reason=not_object")
        return ConfigResult("broken", None, MSG_COMMAND_MISSING)

    command = _validate_command(data.get("command"))
    if command is None:
        logger.warning("phone_drive.config_invalid reason=command_invalid")
        return ConfigResult("broken", None, MSG_COMMAND_MISSING)

    return ConfigResult("ok", command, "")


def _signal_group(proc: subprocess.Popen[bytes], sig: int) -> None:
    try:
        os.killpg(proc.pid, sig)
    except ProcessLookupError:
        return
    except PermissionError:
        try:
            proc.send_signal(sig)
        except ProcessLookupError:
            return


def terminate_process_group(
    proc: subprocess.Popen[bytes],
    *,
    grace_seconds: float | None = None,
) -> None:
    """Stop a subprocess group: SIGINT first, then SIGTERM after 5s, SIGKILL if still wedged."""
    if proc.poll() is not None:
        return
    grace = STOP_GRACE_SECONDS if grace_seconds is None else max(0.05, float(grace_seconds))
    _signal_group(proc, signal.SIGINT)
    try:
        proc.wait(timeout=grace)
        return
    except subprocess.TimeoutExpired:
        logger.warning("phone_drive.stop_escalate signal=SIGTERM")

    _signal_group(proc, signal.SIGTERM)
    try:
        proc.wait(timeout=3.0)
        return
    except subprocess.TimeoutExpired:
        logger.warning("phone_drive.stop_escalate signal=SIGKILL")

    _signal_group(proc, signal.SIGKILL)
    try:
        proc.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        logger.warning("phone_drive.stop_wait_timeout")


def _classify_stderr(stderr_bytes: bytes) -> tuple[str, str]:
    text = stderr_bytes.decode("utf-8", errors="replace")
    if "files-quota-exceeded" in text:
        return "quota_exceeded", "手机云盘空间不够，先在手机上删几个再存"
    if "files-disk-low" in text:
        return "disk_low", "手机云盘空间紧张，先在手机上删几个再存"
    if "missing-secret" in text:
        return "missing_secret", "手机云盘还没连好，请先检查本机云盘设置"
    return "remote_failed", "手机云盘没收成功，请再试一次"


def _run_json_command(
    command: Sequence[str],
    extra_args: Sequence[str],
    *,
    timeout: float,
    stop_event: threading.Event | None = None,
    on_process: Callable[[subprocess.Popen[bytes] | None], None] | None = None,
    grace_seconds: float | None = None,
) -> JsonRecord:
    if stop_event is not None and stop_event.is_set():
        raise PhoneDriveStopped()

    argv = [*command, *extra_args]
    try:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            close_fds=True,
        )
    except (FileNotFoundError, PermissionError, OSError) as exc:
        logger.warning("phone_drive.spawn_failed error=%s", type(exc).__name__)
        raise PhoneDriveError("command_missing", MSG_COMMAND_MISSING) from exc

    if on_process is not None:
        on_process(proc)

    stdout_chunks: list[bytes] = []
    stderr_chunks: list[bytes] = []
    stdout_len = 0
    stderr_len = 0
    sel = selectors.DefaultSelector()
    deadline = time.monotonic() + max(0.05, float(timeout))
    exited_at: float | None = None

    try:
        assert proc.stdout is not None and proc.stderr is not None
        os.set_blocking(proc.stdout.fileno(), False)
        os.set_blocking(proc.stderr.fileno(), False)
        sel.register(proc.stdout, selectors.EVENT_READ, data="stdout")
        sel.register(proc.stderr, selectors.EVENT_READ, data="stderr")

        while True:
            if stop_event is not None and stop_event.is_set():
                terminate_process_group(proc, grace_seconds=grace_seconds)
                raise PhoneDriveStopped()

            now = time.monotonic()
            remaining = deadline - now
            if remaining <= 0:
                terminate_process_group(proc, grace_seconds=grace_seconds)
                logger.warning("phone_drive.timeout")
                raise PhoneDriveError("timeout", "手机云盘响应超时了，请再试一次")

            active_keys = sel.get_map()
            if not active_keys:
                if proc.poll() is not None:
                    break
                time.sleep(min(0.02, remaining))
                continue

            if proc.poll() is not None:
                if exited_at is None:
                    exited_at = now
                elif now - exited_at >= _POST_EXIT_DRAIN_SECONDS:
                    break

            events = sel.select(timeout=min(0.05, remaining))
            for key, _ in events:
                try:
                    chunk = os.read(key.fd, 65536)
                except BlockingIOError:
                    continue
                except OSError:
                    sel.unregister(key.fileobj)
                    continue
                if not chunk:
                    sel.unregister(key.fileobj)
                    continue
                if key.data == "stdout":
                    stdout_len += len(chunk)
                    if stdout_len > MAX_STDOUT_BYTES:
                        terminate_process_group(proc, grace_seconds=grace_seconds)
                        logger.warning("phone_drive.stdout_overflow")
                        raise PhoneDriveError("unreadable", "手机云盘返回的信息太大，没读到")
                    stdout_chunks.append(chunk)
                else:
                    if stderr_len < MAX_STDERR_BYTES:
                        keep = chunk[: MAX_STDERR_BYTES - stderr_len]
                        stderr_chunks.append(keep)
                        stderr_len += len(keep)

        if proc.poll() is None:
            remaining = max(0.05, deadline - time.monotonic())
            try:
                proc.wait(timeout=remaining)
            except subprocess.TimeoutExpired as exc:
                terminate_process_group(proc, grace_seconds=grace_seconds)
                logger.warning("phone_drive.timeout")
                raise PhoneDriveError("timeout", "手机云盘响应超时了，请再试一次") from exc
    finally:
        sel.close()
        if proc.stdout is not None:
            proc.stdout.close()
        if proc.stderr is not None:
            proc.stderr.close()
        if proc.poll() is None:
            terminate_process_group(proc, grace_seconds=grace_seconds)
        if on_process is not None:
            on_process(None)

    if proc.returncode != 0:
        code, message = _classify_stderr(b"".join(stderr_chunks))
        logger.warning("phone_drive.command_failed code=%s rc=%d", code, proc.returncode)
        raise PhoneDriveError(code, message, returncode=proc.returncode)

    raw_stdout = b"".join(stdout_chunks)
    try:
        parsed = json.loads(raw_stdout.decode("utf-8"))
    except (UnicodeError, ValueError, TypeError) as exc:
        logger.warning("phone_drive.invalid_json")
        raise PhoneDriveError("unreadable", "手机云盘返回的信息没读到，请再试一次") from exc

    if not isinstance(parsed, dict):
        logger.warning("phone_drive.invalid_json_type")
        raise PhoneDriveError("unreadable", "手机云盘返回的信息没读到，请再试一次")

    return parsed


def _is_nonneg_int(value: int | float | str | None) -> bool:
    return type(value) is int and value >= 0


def list_files(
    command: Sequence[str],
    *,
    timeout: float | None = None,
    stop_event: threading.Event | None = None,
    on_process: Callable[[subprocess.Popen[bytes] | None], None] | None = None,
    grace_seconds: float | None = None,
) -> JsonRecord:
    """Run `CMD files ls --json` and validate quota and file entries."""
    effective_timeout = LS_TIMEOUT_SECONDS if timeout is None else float(timeout)
    data = _run_json_command(
        command,
        ["files", "ls", "--json"],
        timeout=effective_timeout,
        stop_event=stop_event,
        on_process=on_process,
        grace_seconds=grace_seconds,
    )
    if data.get("state") != "ok":
        logger.warning("phone_drive.ls_bad_state")
        raise PhoneDriveError("unreadable", "手机云盘列表没读到，请再试一次")

    used = data.get("used_bytes")
    reserved = data.get("reserved_bytes")
    limit = data.get("limit_bytes")
    files = data.get("files")
    if not (
        _is_nonneg_int(used)
        and _is_nonneg_int(reserved)
        and _is_nonneg_int(limit)
        and isinstance(files, list)
    ):
        logger.warning("phone_drive.ls_invalid_fields")
        raise PhoneDriveError("unreadable", "手机云盘列表没读到，请再试一次")

    normalized_files: list[dict[str, Any]] = []
    for entry in files:
        if not isinstance(entry, dict):
            logger.warning("phone_drive.ls_invalid_entry")
            raise PhoneDriveError("unreadable", "手机云盘列表没读到，请再试一次")
        sha_raw = entry.get("sha256")
        sha = sha_raw.lower() if isinstance(sha_raw, str) and _SHA256_RE.match(sha_raw) else ""
        normalized_files.append({
            "id": str(entry.get("id") or ""),
            "name": str(entry.get("name") or ""),
            "size": entry.get("size") if _is_nonneg_int(entry.get("size")) else 0,
            "sha256": sha,
        })

    return {
        "state": "ok",
        "used_bytes": used,
        "reserved_bytes": reserved,
        "limit_bytes": limit,
        "files": normalized_files,
    }


def upload_file(
    command: Sequence[str],
    file_path: Path,
    cloud_name: str,
    *,
    file_size: int | None = None,
    timeout: float | None = None,
    stop_event: threading.Event | None = None,
    on_process: Callable[[subprocess.Popen[bytes] | None], None] | None = None,
    grace_seconds: float | None = None,
) -> JsonRecord:
    """Run `CMD files upload <abs_path> --name <cloud_name> --json` and validate receipt."""
    abs_path = Path(file_path).resolve()
    size = int(file_size) if file_size is not None else abs_path.stat().st_size
    effective_timeout = upload_timeout_seconds(size) if timeout is None else float(timeout)
    data = _run_json_command(
        command,
        ["files", "upload", str(abs_path), "--name", cloud_name, "--json"],
        timeout=effective_timeout,
        stop_event=stop_event,
        on_process=on_process,
        grace_seconds=grace_seconds,
    )
    file_obj = data.get("file")
    if not isinstance(file_obj, dict):
        logger.warning("phone_drive.upload_missing_file")
        raise PhoneDriveError("unreadable", "传完以后的回执没读到，请再试一次")

    file_id = file_obj.get("id")
    sha_raw = file_obj.get("sha256")
    returned_size = file_obj.get("size")
    if (
        not isinstance(file_id, str)
        or not file_id.strip()
        or not isinstance(sha_raw, str)
        or not _SHA256_RE.match(sha_raw)
        or not _is_nonneg_int(returned_size)
    ):
        logger.warning("phone_drive.upload_invalid_receipt")
        raise PhoneDriveError("unreadable", "传完以后的回执没读到，请再试一次")

    return {
        "id": file_id.strip(),
        "name": str(file_obj.get("name") or cloud_name),
        "size": returned_size,
        "sha256": sha_raw.lower(),
    }

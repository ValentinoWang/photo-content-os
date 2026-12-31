"""Returned edited media intake and external retouch app handoff (F16a)."""
from __future__ import annotations
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue
    from studio.routes import RequestContext
    from studio.server import StudioApplication


import errno
import hashlib
import os
import re
import shutil
import stat
import subprocess
import threading
import time
import urllib.parse
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO

from scripts.atomic_write import atomic_write_stream, write_json_atomic
from scripts.intake import asset_library_index, take_assets
from scripts.media import file_sha256, read_json_object
from scripts.runtime_paths import local_media_root
from studio.project_store import _lock_file, _unlock_file

ALLOWED_EXTENSIONS = frozenset({"jpg", "jpeg", "png", "heic", "tif", "tiff", "mov", "mp4"})
RETURN_ID_RE = re.compile(r"^[0-9a-f]{32}$")
PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
DEFAULT_APP_PATHS = {
    "wink": Path("/Applications/WinkStudio.app"),
    "meitu": Path("/Applications/美图秀秀.app"),
}
CHUNK_SIZE = 1024 * 1024
STABLE_SECONDS = 3.0
REPAIRED_DIR = "修好的"
TO_FIX_DIR = "待修"
TO_FIX_LEDGER_NAME = "to-fix.json"

# Lightweight per-(folder_path, name) observation updated only on explicit list polls.
_POLL_LOCK = threading.Lock()
_POLL_SEEN: dict[tuple[str, str], tuple[int, int, float]] = {}


class ReturnedMediaError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _today_stamp() -> str:
    return datetime.now().strftime("%Y%m%d")


def _media_root(app: StudioApplication) -> Path:
    root = getattr(app, "media_root", None)
    if root is not None:
        return Path(root).expanduser().resolve()
    return local_media_root().resolve()


def _state_dir(app: StudioApplication) -> Path:
    return Path(app.store.state_dir).expanduser().resolve()


def _receipt_dir(app: StudioApplication) -> Path:
    return _state_dir(app) / "returned"


def resolve_returned_frame(app: StudioApplication, raw_return_id: str) -> Path | None:
    """Resolve a cached returned-frame JPEG strictly by 32-hex returnId, never following symlinks."""
    if not isinstance(raw_return_id, str) or not RETURN_ID_RE.fullmatch(raw_return_id):
        raise ValueError("invalid return id")
    receipt_dir = _receipt_dir(app)
    try:
        rdir_st = receipt_dir.lstat()
    except OSError:
        return None
    if stat.S_ISLNK(rdir_st.st_mode) or not stat.S_ISDIR(rdir_st.st_mode):
        return None
    receipt_file = receipt_dir / f"{raw_return_id}.json"
    try:
        rfile_st = receipt_file.lstat()
    except OSError:
        return None
    if stat.S_ISLNK(rfile_st.st_mode) or not stat.S_ISREG(rfile_st.st_mode):
        return None
    try:
        if _read_receipt(app, raw_return_id) is None:
            return None
    except ReturnedMediaError:
        return None
    frames_dir = _state_dir(app) / "returned-frames"
    try:
        dir_st = frames_dir.lstat()
    except OSError:
        return None
    if stat.S_ISLNK(dir_st.st_mode) or not stat.S_ISDIR(dir_st.st_mode):
        return None
    try:
        resolved_dir = frames_dir.resolve(strict=True)
    except OSError:
        return None
    candidate = resolved_dir / f"{raw_return_id}.jpg"
    try:
        st = candidate.lstat()
    except OSError:
        return None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return None
    try:
        if candidate.parent.resolve(strict=True) != resolved_dir:
            return None
    except OSError:
        return None
    return candidate


def _receipt_path(app: StudioApplication, return_id: str) -> Path:
    return _receipt_dir(app) / f"{return_id}.json"


def _to_fix_ledger_path(app: StudioApplication) -> Path:
    return _receipt_dir(app) / TO_FIX_LEDGER_NAME


def _format_bytes_short(num_bytes: int) -> str:
    if num_bytes >= 1024 ** 3:
        return f"{num_bytes / (1024 ** 3):.1f} GB"
    if num_bytes >= 1024 ** 2:
        return f"{num_bytes / (1024 ** 2):.1f} MB"
    if num_bytes >= 1024:
        return f"{num_bytes / 1024:.0f} KB"
    return f"{max(0, num_bytes)} 字节"


def _app_paths(app: StudioApplication) -> dict[str, Path]:
    override = getattr(app, "returned_app_paths", None)
    if isinstance(override, dict):
        return {
            name: Path(override[name]) if name in override else default
            for name, default in DEFAULT_APP_PATHS.items()
        }
    return dict(DEFAULT_APP_PATHS)


def _downloads_dir(app: StudioApplication) -> Path:
    override = getattr(app, "returned_downloads_dir", None)
    if override is not None:
        return Path(override).expanduser()
    return Path.home() / "Downloads"


def _to_fix_dir(app: StudioApplication) -> Path:
    return _media_root(app) / TO_FIX_DIR


@contextmanager
def _publish_lock(app: StudioApplication):
    lock_dir = _receipt_dir(app)
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = lock_dir / ".publish.lock"
    with lock_path.open("a+b") as handle:
        _lock_file(handle)
        try:
            yield
        finally:
            _unlock_file(handle)


def _validate_file_name(raw_name: str, *, allow_percent_encoded: bool = False) -> str:
    if not isinstance(raw_name, str) or not raw_name:
        raise ReturnedMediaError(422, "unsupported_file", "文件名无效，请换一个文件再传")
    if allow_percent_encoded:
        lower = raw_name.lower()
        if "%2f" in lower or "%5c" in lower or "%00" in lower:
            raise ReturnedMediaError(422, "unsupported_file", "文件名不能包含斜杠或特殊字符")
        name = urllib.parse.unquote(raw_name)
    else:
        name = raw_name
    if (
        not name
        or name in {".", ".."}
        or name.startswith(".")
        or "/" in name
        or "\\" in name
        or "\x00" in name
        or any(ord(ch) < 32 for ch in name)
        or name != Path(name).name
    ):
        raise ReturnedMediaError(422, "unsupported_file", "文件名无效，请换一个文件再传")
    ext = Path(name).suffix.lower().lstrip(".")
    if ext not in ALLOWED_EXTENSIONS:
        raise ReturnedMediaError(422, "unsupported_file", "只支持常见图片和视频格式")
    return name


def _validate_return_id(raw_id: str | None) -> str:
    if not isinstance(raw_id, str) or not RETURN_ID_RE.fullmatch(raw_id):
        raise ReturnedMediaError(400, "invalid_parameters", "回传编号无效，请刷新页面后再试")
    return raw_id


def _validate_project_id(raw_id: str | None) -> str | None:
    if raw_id is None or raw_id == "":
        return None
    if not isinstance(raw_id, str) or not PROJECT_ID_RE.fullmatch(raw_id):
        raise ReturnedMediaError(400, "invalid_parameters", "作品编号无效")
    return raw_id


def _ensure_safe_subdir(media_root: Path, *parts: str) -> Path:
    """Create and verify subdirectories stay strictly inside media_root without symlinks."""
    current = media_root
    if current.is_symlink():
        raise ReturnedMediaError(422, "unsupported_file", "目标文件夹异常，先没有写入")
    resolved_root = current.resolve()
    for part in parts:
        if not part or part in {".", ".."} or "/" in part or "\\" in part or "\x00" in part:
            raise ReturnedMediaError(422, "unsupported_file", "目标文件夹无效")
        current = current / part
        if current.is_symlink():
            raise ReturnedMediaError(422, "unsupported_file", "目标文件夹异常，先没有写入")
        if current.exists() and not current.is_dir():
            raise ReturnedMediaError(503, "storage_unreadable", "目标文件夹读不到，先没有写入")
        try:
            current.mkdir(parents=False, exist_ok=True)
        except PermissionError as exc:
            raise ReturnedMediaError(403, "folder_denied", "没有写入这个文件夹的权限") from exc
        except OSError as exc:
            if exc.errno == errno.ENOSPC:
                raise ReturnedMediaError(507, "no_space", "磁盘空间不够了，先腾出空间再传") from exc
            raise ReturnedMediaError(503, "storage_unreadable", "目标文件夹现在用不了，请稍后再试") from exc
        resolved = current.resolve()
        if not resolved.is_relative_to(resolved_root):
            raise ReturnedMediaError(422, "unsupported_file", "目标文件夹异常，先没有写入")
    return current


def _check_free_space(target_dir: Path, needed_bytes: int) -> None:
    try:
        free = shutil.disk_usage(target_dir).free
    except OSError:
        return
    if free < needed_bytes:
        shortfall = needed_bytes - free
        raise ReturnedMediaError(
            507,
            "no_space",
            f"磁盘空间不够，还差 {_format_bytes_short(shortfall)}，请先腾出空间再传。",
        )


def _unique_target_path(dest_dir: Path, filename: str) -> Path:
    candidate = dest_dir / filename
    if not candidate.exists() and not candidate.is_symlink():
        return candidate
    stem = Path(filename).stem
    suffix = Path(filename).suffix
    for index in range(2, 10000):
        numbered = dest_dir / f"{stem} ({index}){suffix}"
        if not numbered.exists() and not numbered.is_symlink():
            return numbered
    raise ReturnedMediaError(507, "no_space", "同名文件太多，先整理文件夹再试")


def _read_receipt(app: StudioApplication, return_id: str) -> JsonRecord | None:
    path = _receipt_path(app, return_id)
    if not path.exists():
        return None
    try:
        data = read_json_object(path, error=ValueError)
    except (OSError, ValueError) as exc:
        raise ReturnedMediaError(503, "receipt_unreadable", "没能读到上次的回传记录，请先核对文件夹") from exc
    if not isinstance(data, dict) or data.get("returnId") != return_id:
        raise ReturnedMediaError(503, "receipt_unreadable", "上次的回传记录损坏，请先核对文件夹")
    return data


def _receipt_target_path(app: StudioApplication, receipt: JsonRecord) -> Path | None:
    raw_path = receipt.get("path")
    if not isinstance(raw_path, str) or not raw_path:
        return None
    target = Path(raw_path)
    repaired_root = (_media_root(app) / REPAIRED_DIR).resolve()
    try:
        if target.is_symlink():
            return None
        resolved_parent = target.parent.resolve()
        if not resolved_parent.is_relative_to(repaired_root):
            return None
        return resolved_parent / target.name
    except OSError:
        return None


def _read_receipt_state(app: StudioApplication, return_id: str) -> tuple[JsonRecord | None, Path | None, bool]:
    """Return (receipt, safe_final_path, final_exists)."""
    receipt = _read_receipt(app, return_id)
    if receipt is None:
        return None, None, False
    final_path = _receipt_target_path(app, receipt)
    if final_path is None:
        raise ReturnedMediaError(503, "receipt_unreadable", "上次的回传记录路径异常，请先核对文件夹")
    try:
        st = final_path.lstat()
        exists = not stat.S_ISLNK(st.st_mode) and stat.S_ISREG(st.st_mode)
    except FileNotFoundError:
        exists = False
    except OSError as exc:
        if _is_permission_error(exc):
            raise ReturnedMediaError(403, "folder_denied", "没有读取目标文件夹的权限") from exc
        raise ReturnedMediaError(503, "storage_unreadable", "目标文件现在读不到，请稍后再试") from exc
    return receipt, final_path, exists


def _cleanup_stale_staging(dest_dir: Path, return_id: str, keep: Path | None = None) -> None:
    try:
        for leftover in dest_dir.glob(f".{return_id}.*.staging"):
            if keep is not None and leftover == keep:
                continue
            try:
                leftover.unlink(missing_ok=True)
            except OSError:
                pass
    except OSError:
        pass


def _write_receipt(app: StudioApplication, receipt: JsonRecord) -> None:
    path = _receipt_path(app, receipt["returnId"])
    try:
        write_json_atomic(path, receipt, sort_keys=False, fsync=True, cleanup="error", ignore_cleanup_errors=True)
    except OSError as exc:
        if exc.errno == errno.ENOSPC:
            raise ReturnedMediaError(507, "no_space", "磁盘空间不够了，先腾出空间再传") from exc
        raise ReturnedMediaError(503, "receipt_unreadable", "回传记录没存好，请再试一次") from exc


def _publish_staged_file(
    app: StudioApplication,
    *,
    return_id: str,
    staging_path: Path,
    dest_dir: Path,
    filename: str,
    sha256_hex: str,
    byte_count: int,
    source_kind: str,
    project_id: str | None,
    extra: JsonRecord | None = None,
) -> tuple[JsonRecord, bool]:
    with _publish_lock(app):
        existing, existing_final, final_exists = _read_receipt_state(app, return_id)
        if existing is not None and final_exists:
            return existing, True
        if existing_final is not None:
            final_path = existing_final
            final_path.parent.mkdir(parents=True, exist_ok=True)
        else:
            final_path = _unique_target_path(dest_dir, filename)
        receipt: dict[str, Any] = {
            "returnId": return_id,
            "name": final_path.name,
            "path": str(final_path),
            "sha256": sha256_hex,
            "bytes": byte_count,
            "from": source_kind,
            "projectId": project_id,
            "at": _now_iso(),
        }
        if isinstance(extra, dict):
            for key, value in extra.items():
                if key not in receipt:
                    receipt[key] = value
        # Write the receipt BEFORE replacing into the final path so a crash
        # between the two steps reuses the same final name instead of creating (2).
        _write_receipt(app, receipt)
        os.replace(staging_path, final_path)
        _cleanup_stale_staging(final_path.parent, return_id)
        if dest_dir != final_path.parent:
            _cleanup_stale_staging(dest_dir, return_id)
        return receipt, False


def _stream_into_dest(
    app: StudioApplication,
    *,
    stream: BinaryIO,
    length: int,
    filename: str,
    return_id: str,
    source_kind: str,
    project_id: str | None,
    dest_dir_override: Path | None = None,
    extra: JsonRecord | None = None,
) -> tuple[JsonRecord, bool]:
    media_root = _media_root(app)
    dest_dir = dest_dir_override if dest_dir_override is not None else _ensure_safe_subdir(media_root, REPAIRED_DIR, _today_stamp())
    _check_free_space(dest_dir, length)
    staging_path = dest_dir / f".{return_id}.{os.getpid()}.{threading.get_ident()}.staging"
    digest = hashlib.sha256()
    received = 0
    try:
        try:
            with atomic_write_stream(staging_path, binary=True) as target:
                remaining = length
                while remaining > 0:
                    try:
                        chunk = stream.read(min(remaining, CHUNK_SIZE))
                    except OSError as exc:
                        raise ReturnedMediaError(409, "upload_broken", "上传中途断开了，没有留下半个文件，请再传一次") from exc
                    if not chunk:
                        raise ReturnedMediaError(409, "upload_broken", "上传中途断开了，没有留下半个文件，请再传一次")
                    target.write(chunk)
                    digest.update(chunk)
                    received += len(chunk)
                    remaining -= len(chunk)
        except ReturnedMediaError:
            raise
        except PermissionError as exc:
            raise ReturnedMediaError(403, "folder_denied", "没有写入这个文件夹的权限") from exc
        except OSError as exc:
            if exc.errno == errno.ENOSPC:
                raise ReturnedMediaError(507, "no_space", "磁盘空间不够了，先腾出空间再传") from exc
            raise ReturnedMediaError(503, "storage_unreadable", "文件没存好，请再试一次") from exc
        return _publish_staged_file(
            app,
            return_id=return_id,
            staging_path=staging_path,
            dest_dir=dest_dir,
            filename=filename,
            sha256_hex=digest.hexdigest(),
            byte_count=received,
            source_kind=source_kind,
            project_id=project_id,
            extra=extra,
        )
    finally:
        try:
            staging_path.unlink(missing_ok=True)
        except OSError:
            pass


def receive_stream(
    app: StudioApplication,
    stream: BinaryIO,
    *,
    length: int,
    raw_file_name: str | None,
    raw_return_id: str | None,
    raw_project_id: str | None = None,
) -> tuple[int, JsonRecord]:
    """Receive one streamed file from POST /api/footage/returned."""
    return_id = _validate_return_id(raw_return_id)
    filename = _validate_file_name(raw_file_name or "", allow_percent_encoded=True)
    project_id = _validate_project_id(raw_project_id)
    if not isinstance(length, int) or isinstance(length, bool) or length <= 0:
        raise ReturnedMediaError(400, "invalid_parameters", "文件大小无效，请重新选择后再传")
    existing, existing_final, final_exists = _read_receipt_state(app, return_id)
    if existing is not None and final_exists:
        return 200, {"ok": True, "data": existing}
    dest_dir_override = None
    if existing_final is not None:
        existing_final.parent.mkdir(parents=True, exist_ok=True)
        dest_dir_override = existing_final.parent
    receipt, _deduped = _stream_into_dest(
        app,
        stream=stream,
        length=length,
        filename=filename,
        return_id=return_id,
        source_kind="drop",
        project_id=project_id,
        dest_dir_override=dest_dir_override,
    )
    return 200, {"ok": True, "data": receipt}


def _parse_since(value: str | int | float | None) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
        except ValueError as exc:
            raise ReturnedMediaError(400, "invalid_parameters", "时间格式无效") from exc
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    raise ReturnedMediaError(400, "invalid_parameters", "时间格式无效")


def _folder_for_key(app: StudioApplication, folder_key: str) -> Path:
    if folder_key == "downloads":
        return _downloads_dir(app)
    if folder_key == "toFix":
        return _to_fix_dir(app)
    raise ReturnedMediaError(400, "invalid_parameters", "来源文件夹无效")


def _is_permission_error(exc: OSError) -> bool:
    return isinstance(exc, PermissionError) or exc.errno in {errno.EACCES, errno.EPERM}


def _record_to_fix_entry(app: StudioApplication, target: Path, *, sha256_hex: str, size: int) -> None:
    try:
        st = target.stat()
    except OSError as exc:
        raise ReturnedMediaError(503, "storage_unreadable", "待修副本信息没读到，原片没有动") from exc
    path = _to_fix_ledger_path(app)
    with _publish_lock(app):
        ledger: dict[str, Any] = {}
        if path.exists():
            try:
                loaded = read_json_object(path, error=ValueError)
            except (OSError, ValueError) as exc:
                raise ReturnedMediaError(503, "storage_unreadable", "待修记录没读到，请先核对文件夹") from exc
            if not isinstance(loaded, dict):
                raise ReturnedMediaError(503, "storage_unreadable", "待修记录损坏，请先核对文件夹")
            ledger = loaded
        ledger[target.name] = {
            "bytes": st.st_size if size is None else size,
            "mtimeNs": st.st_mtime_ns,
            "sha256": sha256_hex,
        }
        try:
            write_json_atomic(path, ledger, sort_keys=False, fsync=True, cleanup="error", ignore_cleanup_errors=True)
        except OSError as exc:
            if exc.errno == errno.ENOSPC:
                raise ReturnedMediaError(507, "no_space", "磁盘空间不够了，先腾出空间再试") from exc
            raise ReturnedMediaError(503, "storage_unreadable", "待修记录没存好，请再试一次") from exc


def _load_original_index_hashes(app: StudioApplication) -> set[str]:
    try:
        index = asset_library_index.load_index(app.asset_index_path)
    except (OSError, ValueError, asset_library_index.AssetIndexError) as exc:
        raise ReturnedMediaError(503, "storage_unreadable", "待修记录和素材索引都没读到，请稍后再试") from exc
    hashes: set[str] = set()
    for asset in index.get("assets", []):
        if not isinstance(asset, dict):
            continue
        if asset.get("originalAssetId"):
            continue
        top_sha = asset.get("source_sha256")
        if isinstance(top_sha, str) and top_sha:
            hashes.add(top_sha.lower())
        for version in asset.get("versions", []):
            if isinstance(version, dict):
                vsha = version.get("sha256")
                if isinstance(vsha, str) and vsha:
                    hashes.add(vsha.lower())
    return hashes


def _load_to_fix_filter(app: StudioApplication) -> tuple[JsonRecord | None, set[str] | None]:
    path = _to_fix_ledger_path(app)
    if not path.exists():
        return {}, None
    try:
        loaded = read_json_object(path, error=ValueError)
        if not isinstance(loaded, dict):
            raise ValueError("not an object")
        return loaded, None
    except (OSError, ValueError):
        # Do not pretend the ledger is empty when it cannot be read; fall back to
        # comparing file hashes against originals in the asset index.
        return None, _load_original_index_hashes(app)


def _scan_folder(
    folder_key: str,
    folder: Path,
    since_ts: float | None,
    *,
    to_fix_ledger: JsonRecord | None = None,
    original_hashes: set[str] | None = None,
) -> list[JsonRecord]:
    try:
        resolved_folder = folder.resolve(strict=True)
        entries = list(os.scandir(resolved_folder))
    except FileNotFoundError:
        return []
    except OSError as exc:
        if _is_permission_error(exc):
            raise ReturnedMediaError(403, "folder_denied", "没有读取这个文件夹的权限，请在系统设置里允许访问") from exc
        raise ReturnedMediaError(503, "storage_unreadable", "这个文件夹现在读不到，请稍后再试") from exc

    now_wall = time.time()
    now_mono = time.monotonic()
    folder_id = str(resolved_folder)
    seen_names: set[str] = set()
    items: list[dict[str, Any]] = []

    for entry in entries:
        name = entry.name
        if not name or name.startswith("."):
            continue
        ext = Path(name).suffix.lower().lstrip(".")
        if ext not in ALLOWED_EXTENSIONS:
            continue
        try:
            st = entry.stat(follow_symlinks=False)
        except FileNotFoundError:
            continue
        except OSError as exc:
            if _is_permission_error(exc):
                raise ReturnedMediaError(403, "folder_denied", "没有读取这个文件夹的权限，请在系统设置里允许访问") from exc
            continue
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            continue
        if folder_key == "toFix":
            if to_fix_ledger is not None:
                rec = to_fix_ledger.get(name)
                if isinstance(rec, dict) and rec.get("bytes") == st.st_size and rec.get("mtimeNs") == st.st_mtime_ns:
                    continue
            elif original_hashes is not None:
                try:
                    digest = file_sha256(resolved_folder / name).lower()
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    if _is_permission_error(exc):
                        raise ReturnedMediaError(403, "folder_denied", "没有读取这个文件夹的权限，请在系统设置里允许访问") from exc
                    raise ReturnedMediaError(503, "storage_unreadable", "待修文件现在读不到，请稍后再试") from exc
                if digest in original_hashes:
                    continue
        seen_names.add(name)
        key = (folder_id, name)
        with _POLL_LOCK:
            prev = _POLL_SEEN.get(key)
            if prev is None or prev[0] != st.st_size or prev[1] != st.st_mtime_ns:
                same_mtime_size_change = prev is not None and prev[1] == st.st_mtime_ns and prev[0] != st.st_size
                changed_at = now_mono if same_mtime_size_change else now_mono - max(0.0, now_wall - st.st_mtime)
                _POLL_SEEN[key] = (st.st_size, st.st_mtime_ns, changed_at)
            else:
                changed_at = prev[2]
        if since_ts is not None and st.st_mtime < since_ts:
            continue
        if now_wall - st.st_mtime < STABLE_SECONDS:
            continue
        if now_mono - changed_at < STABLE_SECONDS:
            continue
        items.append({
            "name": name,
            "folder": folder_key,
            "bytes": st.st_size,
            "mtime": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat().replace("+00:00", "Z"),
            "ext": ext,
        })

    with _POLL_LOCK:
        stale = [k for k in _POLL_SEEN if k[0] == folder_id and k[1] not in seen_names]
        for k in stale:
            _POLL_SEEN.pop(k, None)

    items.sort(key=lambda row: (row["mtime"], row["name"]), reverse=True)
    return items


def list_returned(app: StudioApplication, since: JsonValue = None) -> JsonRecord:
    since_ts = _parse_since(since)
    items: list[dict[str, Any]] = []
    items.extend(_scan_folder("downloads", _downloads_dir(app), since_ts))
    to_fix_ledger, original_hashes = _load_to_fix_filter(app)
    items.extend(
        _scan_folder(
            "toFix",
            _to_fix_dir(app),
            since_ts,
            to_fix_ledger=to_fix_ledger,
            original_hashes=original_hashes,
        )
    )
    items.sort(key=lambda row: (row["mtime"], row["name"]), reverse=True)
    return {"items": items}


def _copy_local_file_into_repaired(
    app: StudioApplication,
    source_path: Path,
    *,
    filename: str,
    return_id: str,
    source_kind: str,
    project_id: str | None,
    extra: JsonRecord | None = None,
) -> JsonRecord:
    existing, existing_final, final_exists = _read_receipt_state(app, return_id)
    if existing is not None and final_exists:
        return existing
    dest_dir_override = None
    if existing_final is not None:
        existing_final.parent.mkdir(parents=True, exist_ok=True)
        dest_dir_override = existing_final.parent
    try:
        st = source_path.lstat()
    except FileNotFoundError as exc:
        raise ReturnedMediaError(404, "file_gone", "找不到这个文件了，可能已被移走") from exc
    except OSError as exc:
        if _is_permission_error(exc):
            raise ReturnedMediaError(403, "folder_denied", "没有读取这个文件的权限") from exc
        raise ReturnedMediaError(503, "storage_unreadable", "这个文件现在读不到") from exc
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise ReturnedMediaError(422, "unsupported_file", "只支持普通图片或视频文件，不支持链接")
    if st.st_size <= 0:
        raise ReturnedMediaError(422, "unsupported_file", "这个文件是空的，请检查后再试")
    try:
        with source_path.open("rb") as handle:
            receipt, _ = _stream_into_dest(
                app,
                stream=handle,
                length=st.st_size,
                filename=filename,
                return_id=return_id,
                source_kind=source_kind,
                project_id=project_id,
                dest_dir_override=dest_dir_override,
                extra=extra,
            )
    except ReturnedMediaError:
        raise
    except OSError as exc:
        if _is_permission_error(exc):
            raise ReturnedMediaError(403, "folder_denied", "没有读取这个文件的权限") from exc
        raise ReturnedMediaError(503, "storage_unreadable", "读取这个文件时出错，原文件没有动") from exc
    return receipt


def _deterministic_return_id(prefix: str, key: str, *parts: str) -> str:
    payload = "\x00".join((prefix, key, *parts)).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:32]


def take_from_folder(
    app: StudioApplication,
    *,
    names: list[str],
    folder_key: str,
    key: str,
    project_id: str | None = None,
) -> JsonRecord:
    folder = _folder_for_key(app, folder_key)
    validated_project = _validate_project_id(project_id)
    try:
        resolved_folder = folder.resolve(strict=True)
    except FileNotFoundError as exc:
        raise ReturnedMediaError(404, "file_gone", "找不到这个文件夹了") from exc
    except OSError as exc:
        if _is_permission_error(exc):
            raise ReturnedMediaError(403, "folder_denied", "没有读取这个文件夹的权限") from exc
        raise ReturnedMediaError(503, "storage_unreadable", "这个文件夹现在读不到，请稍后再试") from exc
    if not resolved_folder.is_dir():
        raise ReturnedMediaError(404, "file_gone", "找不到这个文件夹了")

    receipts: list[dict[str, Any]] = []
    for raw_name in names:
        name = _validate_file_name(raw_name, allow_percent_encoded=False)
        candidate = resolved_folder / name
        try:
            st = candidate.lstat()
        except FileNotFoundError as exc:
            raise ReturnedMediaError(404, "file_gone", "有文件找不到了，可能已被移走") from exc
        except OSError as exc:
            if _is_permission_error(exc):
                raise ReturnedMediaError(403, "folder_denied", "没有读取这个文件夹的权限") from exc
            raise ReturnedMediaError(503, "storage_unreadable", "读取文件时出错，请稍后再试") from exc
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            raise ReturnedMediaError(422, "unsupported_file", "只支持普通图片或视频文件，不支持链接")
        resolved = candidate.resolve()
        if not resolved.is_relative_to(resolved_folder):
            raise ReturnedMediaError(422, "unsupported_file", "文件路径无效，先没有复制")
        return_id = _deterministic_return_id("take", key, folder_key, name)
        receipt = _copy_local_file_into_repaired(
            app,
            candidate,
            filename=name,
            return_id=return_id,
            source_kind="folder",
            project_id=validated_project,
        )
        receipts.append(receipt)
    return {"items": receipts}


def _default_choose_files() -> list[Path]:
    script = """
    try
        set picked to choose file with prompt "选修好的图片或视频" with multiple selections allowed
        set out to {}
        repeat with f in picked
            set end of out to POSIX path of f
        end repeat
        set AppleScript's text item delimiters to linefeed
        return out as text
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
        raise ReturnedMediaError(503, "chooser_unavailable", "没能打开选文件窗口，请再试一次") from exc
    return [Path(line) for line in result.stdout.splitlines() if line]


def choose_files(
    app: StudioApplication,
    *,
    key: str,
    project_id: str | None = None,
) -> JsonRecord:
    validated_project = _validate_project_id(project_id)
    chooser = getattr(app, "returned_file_chooser", None)
    selected = chooser() if callable(chooser) else _default_choose_files()
    if not selected:
        return {"items": []}
    receipts: list[dict[str, Any]] = []
    for raw_path in selected:
        path = Path(raw_path)
        name = _validate_file_name(path.name, allow_percent_encoded=False)
        return_id = _deterministic_return_id("choose", key, str(path))
        receipt = _copy_local_file_into_repaired(
            app,
            path,
            filename=name,
            return_id=return_id,
            source_kind="choose",
            project_id=validated_project,
        )
        receipts.append(receipt)
    return {"items": receipts}


def _copy_to_to_fix(app: StudioApplication, source_path: Path, expected_sha: str, size: int) -> Path:
    media_root = _media_root(app)
    dest_dir = _ensure_safe_subdir(media_root, TO_FIX_DIR)
    name = _validate_file_name(source_path.name, allow_percent_encoded=False)
    target = dest_dir / name
    if target.exists() and not target.is_symlink() and target.is_file():
        try:
            if target.stat().st_size == size and file_sha256(target) == expected_sha:
                _record_to_fix_entry(app, target, sha256_hex=expected_sha, size=size)
                return target
        except OSError:
            pass
    if target.exists() or target.is_symlink():
        target = _unique_target_path(dest_dir, name)
    _check_free_space(dest_dir, size)
    try:
        with source_path.open("rb") as src, atomic_write_stream(target, binary=True) as dst:
            while True:
                chunk = src.read(CHUNK_SIZE)
                if not chunk:
                    break
                dst.write(chunk)
    except PermissionError as exc:
        raise ReturnedMediaError(403, "folder_denied", "没有写入待修文件夹的权限") from exc
    except OSError as exc:
        if exc.errno == errno.ENOSPC:
            raise ReturnedMediaError(507, "no_space", "磁盘空间不够了，先腾出空间再试") from exc
        raise ReturnedMediaError(503, "storage_unreadable", "复制原片时出错，原片没有动") from exc
    _record_to_fix_entry(app, target, sha256_hex=expected_sha, size=size)
    return target


def _default_open_in(app_name: str, app_path: Path | None, file_paths: list[Path]) -> None:
    if app_name == "finder":
        cmd = ["/usr/bin/open", "-R", *(str(p) for p in file_paths)]
    else:
        cmd = ["/usr/bin/open", "-a", str(app_path), *(str(p) for p in file_paths)]
    try:
        subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ReturnedMediaError(503, "open_failed", "没能打开所选软件，副本已经放在待修文件夹里") from exc


def installed_apps(app: StudioApplication) -> dict[str, bool]:
    paths = _app_paths(app)
    return {name: paths[name].exists() for name in ("wink", "meitu")}


def open_in_app(app: StudioApplication, *, asset_ids: list[str], app_name: str) -> JsonRecord:
    if app_name not in {"wink", "meitu", "finder"}:
        raise ReturnedMediaError(400, "invalid_parameters", "不支持这个打开方式")
    try:
        index = asset_library_index.load_index(app.asset_index_path)
    except (OSError, ValueError, asset_library_index.AssetIndexError) as exc:
        raise ReturnedMediaError(503, "index_unreadable", "素材索引没读到，原片没有动") from exc

    media_root = _media_root(app)
    copies: list[dict[str, Any]] = []
    file_paths: list[Path] = []
    for asset_id in asset_ids:
        asset = asset_library_index.get_asset(index, asset_id)
        if not isinstance(asset, dict):
            raise ReturnedMediaError(404, "file_gone", "没找到这份素材")
        try:
            source_path, _rel, expected_sha, expected_size = take_assets._locate_verified_source(
                app, asset, media_root, index=index
            )
        except take_assets.TakeAssetsError as exc:
            if exc.code == "source_offline":
                raise ReturnedMediaError(404, "file_gone", exc.message) from exc
            raise ReturnedMediaError(exc.status, exc.code, exc.message) from exc
        dest_path = _copy_to_to_fix(app, source_path, expected_sha, expected_size)
        file_paths.append(dest_path)
        copies.append({
            "assetId": asset_id,
            "path": str(dest_path),
            "sha256": expected_sha,
            "bytes": expected_size,
        })

    app_path: Path | None = None
    if app_name != "finder":
        app_path = _app_paths(app)[app_name]
        if not app_path.exists():
            label = "Wink" if app_name == "wink" else "美图秀秀"
            raise ReturnedMediaError(
                409,
                "app_missing",
                f"这台电脑还没装{label}，待修的那份已经复制好了",
            )

    opener = getattr(app, "returned_app_opener", None)
    if callable(opener):
        opener(app_name, app_path, file_paths)
    else:
        _default_open_in(app_name, app_path, file_paths)
    return {"app": app_name, "copies": copies}


def _handle(ctx: RequestContext, op: str, value: JsonRecord) -> tuple[int, JsonRecord]:
    try:
        if op == "footage.returned.list":
            data = list_returned(ctx.app, value.get("since"))
        elif op == "footage.returned.take":
            data = take_from_folder(
                ctx.app,
                names=value["names"],
                folder_key=value["folder"],
                key=value["key"],
                project_id=value.get("projectId"),
            )
        elif op == "footage.returned.choose":
            data = choose_files(
                ctx.app,
                key=value["key"],
                project_id=value.get("projectId"),
            )
        elif op == "footage.returned.openIn":
            data = open_in_app(
                ctx.app,
                asset_ids=value["assetIds"],
                app_name=value["app"],
            )
        elif op == "footage.returned.apps":
            data = installed_apps(ctx.app)
        else:
            return 404, {"ok": False, "error": {"code": "route_not_found", "message": "接口不存在"}}
        return 200, {"ok": True, "data": data}
    except ReturnedMediaError as exc:
        return exc.status, {"ok": False, "error": {"code": exc.code, "message": exc.message}}
    except PermissionError:
        return 403, {"ok": False, "error": {"code": "folder_denied", "message": "没有读写这个文件夹的权限"}}
    except OSError as exc:
        if exc.errno == errno.ENOSPC:
            return 507, {"ok": False, "error": {"code": "no_space", "message": "磁盘空间不够了，先腾出空间再试"}}
        return 503, {"ok": False, "error": {"code": "storage_unreadable", "message": "文件操作暂时没完成，原文件没有动"}}


def _specs():
    text = {"type": "string", "minLength": 1, "maxLength": 256}
    nullable_text = {"type": ["string", "null"]}
    revision = {"type": ["integer", "string"]}
    failure = {"type": "object", "required": ["ok", "error"], "properties": {"ok": {"const": False}}}

    def ok(*names: str) -> JsonRecord:
        return {
            "type": "object",
            "required": ["ok", "data"],
            "properties": {"ok": {"const": True}, "data": {"type": "object", "required": list(names)}},
        }

    definitions = [
        (
            "footage.returned.list",
            True,
            {"since": {"type": ["string", "number", "null"]}},
            [],
            ("items",),
            ("400", "403", "503"),
        ),
        (
            "footage.returned.take",
            False,
            {
                "names": {"type": "array", "minItems": 1, "items": text},
                "folder": {"type": "string", "enum": ["downloads", "toFix"]},
                "projectId": nullable_text,
            },
            ["names", "folder", "key"],
            ("items",),
            ("400", "403", "404", "409", "422", "503", "507"),
        ),
        (
            "footage.returned.choose",
            False,
            {"projectId": nullable_text},
            ["key"],
            ("items",),
            ("400", "403", "404", "409", "422", "503", "507"),
        ),
        (
            "footage.returned.openIn",
            False,
            {
                "assetIds": {"type": "array", "minItems": 1, "items": text},
                "app": {"type": "string", "enum": ["wink", "meitu", "finder"]},
            },
            ["assetIds", "app", "key"],
            ("app", "copies"),
            ("400", "403", "404", "409", "422", "503", "507"),
        ),
        (
            "footage.returned.apps",
            True,
            {},
            [],
            ("wink", "meitu"),
            ("403", "503"),
        ),
    ]
    for op, read_only, fields, required, result_fields, error_codes in definitions:
        spec: dict[str, Any] = {
            "op": op,
            "authorization": "browser",
            "cost": False,
            "stoppable": False,
            "resumable": False,
            "parameters": {
                "type": "object",
                "additionalProperties": False,
                "required": required,
                "properties": {**fields, "key": text, "revision": revision},
            },
            "responses": {"200": ok(*result_fields), **{code: failure for code in error_codes}},
        }
        if read_only:
            spec["readOnly"] = True
        yield spec, _handle


def register(registry, bindings=()):
    for spec, handler in (*_specs(), *bindings):
        status, result = registry.register("footage", spec, handler)
        if status != 200:
            raise ValueError(result["error"]["code"])


__all__ = [
    "ALLOWED_EXTENSIONS",
    "ReturnedMediaError",
    "choose_files",
    "installed_apps",
    "list_returned",
    "open_in_app",
    "receive_stream",
    "register",
    "resolve_returned_frame",
    "take_from_folder",
]

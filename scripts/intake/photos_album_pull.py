#!/usr/bin/env python3
"""Pull unpulled originals (and edited versions) from an iCloud Photos album into inbox."""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue


_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT_DIR not in _sys.path:
    _sys.path.insert(0, _SCRIPTS_ROOT_DIR)

import argparse
import errno
import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Callable
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any

from atomic_write import write_json_atomic
from media import file_sha256, path_inside
from runtime_paths import local_media_root


DEFAULT_ALBUM = "进制作台"
DEFAULT_LIMIT = 20
DEFAULT_FLOOR_BYTES = 8 * 1024 * 1024 * 1024  # 8 GiB
APP_NAME = "PhotosAlbumExport.app"
BUNDLE_EXECUTABLE = "PhotosAlbumExport"
BUILD_SCHEMA_VERSION = "v1"
SIGN_IDENTITY_ENV = "PHOTOS_ALBUM_SIGN_IDENTITY"

RUN_MARKER = "photos-album-pull-run"
RUN_META_VERSION = 1
INTENT_VERSION = 1
LEDGER_VERSION = 1
PER_ITEM_TIMEOUT_SECONDS = 180
MAX_HELPER_TIMEOUT_SECONDS = 2 * 3600


def compute_helper_timeout(item_count: int) -> int:
    """Per-item 180s cap, total max 2 hours (7200s)."""
    count = max(1, int(item_count))
    return min(MAX_HELPER_TIMEOUT_SECONDS, count * PER_ITEM_TIMEOUT_SECONDS)

BUILD_FLAGS = (
    "-O",
    "-framework",
    "Foundation",
    "-framework",
    "Photos",
    "-framework",
    "AppKit",
    "-framework",
    "CoreLocation",
)

SOURCE_DIR = Path(__file__).resolve().parent / "photos_album"
SWIFT_SOURCE = SOURCE_DIR / "PhotosAlbumExport.swift"
PEOPLE_SWIFT_SOURCE = SOURCE_DIR / "PeopleAlbum.swift"
INFO_PLIST_SOURCE = SOURCE_DIR / "Info.plist"

ORIGINAL_RESOURCE_TYPES = frozenset({"photo", "video", "pairedVideo"})
EDITED_RESOURCE_TYPES = frozenset({"fullSizePhoto", "fullSizeVideo", "fullSizePairedVideo"})
EXPORTABLE_RESOURCE_TYPES = ORIGINAL_RESOURCE_TYPES | EDITED_RESOURCE_TYPES
PRIMARY_STEM_ORDER = (
    "photo",
    "video",
    "fullSizePhoto",
    "fullSizeVideo",
    "pairedVideo",
    "fullSizePairedVideo",
)

_HEX40_RE = re.compile(r"^[0-9A-Fa-f]{40}$")
_HEX64_RE = re.compile(r"^[0-9A-Fa-f]{64}$")
_SECURITY_ID_RE = re.compile(r"^\s*\d+\)\s+([0-9A-Fa-f]{40})\s+")
_QUOTED_TEXT_RE = re.compile(r'"[^"]*"')
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")

HelperLauncher = Callable[[Path, list[str], Path, int | None], int]


class NoSpaceError(OSError):
    """Raised when a local filesystem write fails with ENOSPC."""


class DiskDisconnectedError(OSError):
    """Raised when the external media volume is disconnected (ENXIO/EIO/root ENOENT/volume swap)."""


class VolumeMismatchError(DiskDisconnectedError):
    """Raised when a different volume is mounted at the expected target path."""


_HARDLINK_UNSUPPORTED_ERRNOS = frozenset(
    {
        getattr(errno, "ENOTSUP", errno.EOPNOTSUPP),
        errno.EOPNOTSUPP,
        errno.EPERM,
    }
)
_DISCONNECT_ERRNOS = frozenset(
    e for e in (errno.ENXIO, errno.EIO, getattr(errno, "ESTALE", None)) if isinstance(e, int)
)


def volume_mount_root(media_root: Path) -> Path | None:
    """If media_root is under /Volumes/<disk>, return Path('/Volumes/<disk>'), else None."""
    norm = Path(os.path.abspath(str(media_root)))
    parts = norm.parts
    if len(parts) >= 3 and parts[0] == "/" and parts[1] == "Volumes" and parts[2]:
        return Path("/Volumes") / parts[2]
    return None


def capture_volume_identity(media_root: Path) -> tuple[tuple[Path, int] | None, str | None]:
    """Verify media_root exists (never creating it) and record its volume mount/st_dev identity."""
    try:
        root_st = os.stat(media_root)
    except OSError:
        return None, "disk_disconnected"
    if not stat.S_ISDIR(root_st.st_mode):
        return None, "disk_disconnected"

    mount_root = volume_mount_root(media_root)
    if mount_root is not None:
        if not os.path.ismount(str(mount_root)):
            return None, "disk_disconnected"
        try:
            vol_st = os.stat(mount_root)
        except OSError:
            return None, "disk_disconnected"
        if int(root_st.st_dev) != int(vol_st.st_dev):
            return None, "disk_disconnected"
        return (mount_root, int(vol_st.st_dev)), None

    return (media_root, int(root_st.st_dev)), None


def verify_volume_identity(media_root: Path, expected: tuple[Path, int] | None) -> None:
    """Re-verify mount point and st_dev before creating directories, moving files, or writing the ledger."""
    if expected is None:
        if not check_media_root_connected(media_root):
            raise DiskDisconnectedError(errno.ENXIO, "media root disconnected")
        return
    check_path, expected_dev = expected
    mount_root = volume_mount_root(media_root)
    if mount_root is not None and check_path == mount_root:
        if not os.path.ismount(str(mount_root)):
            raise DiskDisconnectedError(errno.ENXIO, "external volume unmounted")
    try:
        vol_st = os.stat(check_path)
        root_st = os.stat(media_root)
    except OSError as exc:
        raise DiskDisconnectedError(exc.errno or errno.ENXIO, "media volume disconnected") from exc
    if not stat.S_ISDIR(root_st.st_mode):
        raise DiskDisconnectedError(errno.ENXIO, "media root is not a directory")
    if int(vol_st.st_dev) != expected_dev or int(root_st.st_dev) != expected_dev:
        raise DiskDisconnectedError(errno.ENXIO, "media volume device changed")


def check_media_root_connected(media_root: Path) -> bool:
    """Return True iff media_root currently exists as an accessible directory (and mounted if /Volumes)."""
    vol_id, err = capture_volume_identity(media_root)
    return err is None and vol_id is not None


def is_disk_disconnected_error(exc: OSError, media_root: Path | None = None) -> bool:
    if isinstance(exc, DiskDisconnectedError):
        return True
    if exc.errno in _DISCONNECT_ERRNOS:
        return True
    if exc.errno == errno.ENOENT and media_root is not None and not check_media_root_connected(media_root):
        return True
    return False


def write_json_checked(
    path: Path,
    data: JsonValue,
    *,
    media_root: Path | None = None,
    volume_identity: tuple[Path, int] | None = None,
    extra_volume_check: Callable[[], None] | None = None,
) -> None:
    if media_root is not None and volume_identity is not None:
        verify_volume_identity(media_root, volume_identity)
    if extra_volume_check is not None:
        extra_volume_check()
    try:
        write_json_atomic(path, data, sort_keys=True, cleanup="error")
    except OSError as exc:
        if isinstance(exc, VolumeMismatchError):
            raise
        if exc.errno == errno.ENOSPC:
            raise NoSpaceError(errno.ENOSPC, "no space left on device") from exc
        if is_disk_disconnected_error(exc, media_root):
            raise DiskDisconnectedError(exc.errno or errno.EIO, "media disk disconnected") from exc
        raise


def _matches(path: Path, digest: str) -> bool:
    """Only a missing path is absent. A conflict or read failure preserves both files."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode) or file_sha256(path) != digest:
        raise FileExistsError(errno.EEXIST, "conflicting file", path)
    return True


def _land_staged_file(src: Path, dst: Path, digest: str) -> None:
    try:
        os.link(src, dst)
    except FileExistsError:
        if not _matches(dst, digest):
            raise
    except OSError as exc:
        if exc.errno not in _HARDLINK_UNSUPPORTED_ERRNOS:
            raise
        if not _matches(dst, digest):
            # Under the pull lock, the ID suffix makes an outside same-name insert before rename an accepted race.
            os.rename(src, dst)
            return
    src.unlink()


def default_build_root() -> Path:
    return Path.home() / ".photo-content-os" / "photos-album-export"


def _redact_quoted(text: str) -> str:
    """Strip quoted certificate names before surfacing diagnostic strings."""
    return _QUOTED_TEXT_RE.sub('"<redacted>"', text or "").strip()


def _now_local() -> datetime:
    return datetime.now().astimezone()


def disk_free_bytes(path: Path) -> int | None:
    try:
        probe = path
        while not probe.exists() and probe.parent != probe:
            probe = probe.parent
        st = os.statvfs(probe)
        return int(st.f_bavail) * int(st.f_frsize)
    except OSError:
        return None


def _ledger_key(local_id: str, modification_date: str | None) -> str:
    return f"{local_id}||{modification_date or ''}"


def _is_valid_inbox_relpath(rel: JsonValue, media_root: Path) -> bool:
    if not isinstance(rel, str) or not rel or "\\" in rel or rel.startswith("/"):
        return False
    pure = PurePosixPath(rel)
    parts = pure.parts
    if len(parts) < 2 or parts[0] != "inbox":
        return False
    if any(p in {"", ".", ".."} for p in parts):
        return False
    inbox_root = media_root / "inbox"
    return path_inside(media_root / rel, inbox_root)


def _list_codesign_fingerprints() -> tuple[list[str] | None, str]:
    try:
        proc = subprocess.run(
            ["/usr/bin/security", "find-identity", "-v", "-p", "codesigning"],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return None, _redact_quoted(str(exc))
    if proc.returncode != 0:
        return None, _redact_quoted(proc.stderr or proc.stdout)
    fingerprints: list[str] = []
    for line in proc.stdout.splitlines():
        match = _SECURITY_ID_RE.match(line)
        if match:
            fp = match.group(1).upper()
            if fp not in fingerprints:
                fingerprints.append(fp)
    return fingerprints, ""


def _resolve_signing_identity(build_root: Path) -> tuple[str | None, str | None, str]:
    """Return (sign_arg, fingerprint_to_record, error_code_or_empty).

    Never logs or returns certificate names. Never falls back to ad-hoc '-'.
    """
    env_identity = os.environ.get(SIGN_IDENTITY_ENV, "").strip()
    available, _ = _list_codesign_fingerprints()
    if available is None:
        return None, None, "sign_identity_query_failed"

    saved_path = build_root / "sign-identity.txt"
    if env_identity:
        if env_identity == "-":
            return None, None, "no_sign_identity"
        if _HEX40_RE.match(env_identity):
            fp = env_identity.upper()
            if fp not in available:
                return None, None, "no_sign_identity"
            return fp, fp, ""
        if not available:
            return None, None, "no_sign_identity"
        return env_identity, None, ""

    if saved_path.exists():
        try:
            saved_fp = saved_path.read_text(encoding="utf-8").strip().upper()
        except OSError:
            return None, None, "sign_identity_unreadable"
        if not _HEX40_RE.match(saved_fp):
            return None, None, "sign_identity_unreadable"
        if saved_fp in available:
            return saved_fp, saved_fp, ""
        if not available:
            return None, None, "no_sign_identity"
        return None, None, "sign_identity_missing"

    if not available:
        return None, None, "no_sign_identity"
    chosen = available[0]
    return chosen, chosen, ""


def _compute_build_hash(
    swift_path: Path,
    plist_path: Path,
    sign_key: str,
) -> str:
    digest = hashlib.sha256()
    digest.update(BUILD_SCHEMA_VERSION.encode("utf-8"))
    digest.update(b"\0")
    digest.update(swift_path.read_bytes())
    digest.update(b"\0")
    digest.update(PEOPLE_SWIFT_SOURCE.read_bytes())
    digest.update(b"\0")
    digest.update(plist_path.read_bytes())
    digest.update(b"\0")
    digest.update(json.dumps(list(BUILD_FLAGS), ensure_ascii=False).encode("utf-8"))
    digest.update(b"\0")
    digest.update(sign_key.encode("utf-8"))
    return digest.hexdigest()


def _verify_codesign(app_path: Path) -> bool:
    try:
        proc = subprocess.run(
            ["/usr/bin/codesign", "--verify", "--strict", str(app_path)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def build_app(
    *,
    build_root: Path | None = None,
    swift_source: Path = SWIFT_SOURCE,
    info_plist: Path = INFO_PLIST_SOURCE,
) -> JsonRecord:
    if sys.platform != "darwin":
        return {
            "ok": False,
            "code": "unsupported_platform",
            "message": "仅支持在 macOS 上编译照片导出小程序。",
        }

    root = (build_root or default_build_root()).expanduser().resolve()
    if not swift_source.is_file() or not PEOPLE_SWIFT_SOURCE.is_file() or not info_plist.is_file():
        return {
            "ok": False,
            "code": "source_missing",
            "message": "缺少照片导出小程序源码或 Info.plist。",
        }

    swiftc = shutil.which("swiftc") or "/usr/bin/swiftc"
    if not Path(swiftc).is_file():
        return {
            "ok": False,
            "code": "swiftc_missing",
            "message": "本机未找到 swiftc，无法编译照片导出小程序。",
        }

    root.mkdir(parents=True, exist_ok=True)
    sign_arg, record_fp, sign_err = _resolve_signing_identity(root)
    if sign_err or not sign_arg:
        messages = {
            "no_sign_identity": "未找到可用的代码签名身份，已拒绝临时签名。",
            "sign_identity_missing": "之前记录的签名证书已失效，请检查证书或设置环境变量后重试。",
            "sign_identity_unreadable": "签名指纹记录文件无法读取或格式损坏，请修复后重试。",
            "sign_identity_query_failed": "无法读取本机代码签名身份列表。",
        }
        return {
            "ok": False,
            "code": sign_err or "no_sign_identity",
            "message": messages.get(sign_err or "no_sign_identity", "代码签名身份不可用。"),
        }

    sign_hash_token = record_fp or hashlib.sha256(sign_arg.encode("utf-8")).hexdigest()
    build_hash = _compute_build_hash(swift_source, info_plist, sign_hash_token)
    app_path = root / APP_NAME
    binary_path = app_path / "Contents" / "MacOS" / BUNDLE_EXECUTABLE
    plist_path = app_path / "Contents" / "Info.plist"
    meta_path = root / "build-meta.json"
    saved_fp_path = root / "sign-identity.txt"

    if (
        app_path.is_dir()
        and binary_path.is_file()
        and plist_path.is_file()
        and meta_path.is_file()
    ):
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            meta = None
        if (
            isinstance(meta, dict)
            and meta.get("build_hash") == build_hash
            and _verify_codesign(app_path)
        ):
            return {
                "ok": True,
                "code": "ok",
                "rebuilt": False,
                "app_path": str(app_path),
                "build_hash": build_hash,
                "sign_fingerprint": record_fp,
                "message": "照片导出小程序已是最新且签名有效，无需重编。",
            }

    staging_app = root / f"{APP_NAME}.building.{os.getpid()}.{uuid.uuid4().hex[:8]}"
    backup_app = root / f"{APP_NAME}.old.{os.getpid()}.{uuid.uuid4().hex[:8]}"
    try:
        staged_macos = staging_app / "Contents" / "MacOS"
        staged_macos.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(info_plist, staging_app / "Contents" / "Info.plist")
        staged_binary = staged_macos / BUNDLE_EXECUTABLE

        compile_cmd = [
            swiftc,
            *BUILD_FLAGS,
            str(swift_source),
            str(PEOPLE_SWIFT_SOURCE),
            "-o",
            str(staged_binary),
        ]
        compiled = subprocess.run(compile_cmd, capture_output=True, text=True, timeout=180)
        if compiled.returncode != 0:
            return {
                "ok": False,
                "code": "build_failed",
                "detail": _redact_quoted((compiled.stderr or compiled.stdout)[-1000:]),
                "message": "编译照片导出小程序失败。",
            }

        signed = subprocess.run(
            ["/usr/bin/codesign", "--force", "--sign", sign_arg, "--timestamp=none", str(staging_app)],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if signed.returncode != 0:
            return {
                "ok": False,
                "code": "codesign_failed",
                "detail": _redact_quoted((signed.stderr or signed.stdout)[-1000:]),
                "message": "照片导出小程序代码签名失败。",
            }

        if not _verify_codesign(staging_app):
            return {
                "ok": False,
                "code": "codesign_verify_failed",
                "message": "照片导出小程序签名校验未通过。",
            }

        if app_path.exists():
            os.replace(app_path, backup_app)
        try:
            os.replace(staging_app, app_path)
        except OSError:
            if backup_app.exists() and not app_path.exists():
                os.replace(backup_app, app_path)
            raise
        if backup_app.exists():
            shutil.rmtree(backup_app, ignore_errors=True)

        if record_fp:
            tmp_fp = root / f".sign-identity.txt.tmp.{os.getpid()}"
            tmp_fp.write_text(record_fp + "\n", encoding="utf-8")
            os.replace(tmp_fp, saved_fp_path)

        write_json_checked(
            meta_path,
            {
                "schema_version": BUILD_SCHEMA_VERSION,
                "build_hash": build_hash,
                "sign_fingerprint": record_fp,
                "built_at": _now_local().isoformat(),
            },
        )
    except NoSpaceError:
        return {
            "ok": False,
            "code": "no_space",
            "message": "编译输出目录磁盘已满。",
        }
    finally:
        if staging_app.exists():
            shutil.rmtree(staging_app, ignore_errors=True)
        if backup_app.exists():
            shutil.rmtree(backup_app, ignore_errors=True)

    return {
        "ok": True,
        "code": "ok",
        "rebuilt": True,
        "app_path": str(app_path),
        "build_hash": build_hash,
        "sign_fingerprint": record_fp,
        "message": "照片导出小程序已编译并完成签名校验。",
    }


def launch_helper_app(
    app_path: Path,
    helper_args: list[str],
    result_path: Path,
    timeout: int | None = None,
) -> int:
    """Launch the standalone .app via macOS /usr/bin/open -W -n so TCC binds to the .app."""
    if sys.platform != "darwin":
        raise RuntimeError("unsupported_platform")
    cmd = ["/usr/bin/open", "-W", "-n", str(app_path), "--args", *helper_args]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    return proc.returncode


def invoke_helper(
    helper_args: list[str],
    *,
    result_path: Path,
    build_root: Path | None = None,
    launcher: HelperLauncher | None = None,
    timeout: int | None = None,
) -> JsonRecord:
    active_launcher = launcher or launch_helper_app
    app_path = (build_root or default_build_root()).expanduser().resolve() / APP_NAME
    if launcher is None:
        if sys.platform != "darwin":
            return {
                "ok": False,
                "code": "unsupported_platform",
                "message": "仅支持在 macOS 上访问本机照片库。",
            }
        built = build_app(build_root=build_root)
        if not built.get("ok"):
            return built
        app_path = Path(built["app_path"])

    try:
        rc = active_launcher(app_path, helper_args, result_path, timeout)
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "code": "helper_timeout",
            "message": "照片导出小程序运行超时。",
        }
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        code = "unsupported_platform" if str(exc) == "unsupported_platform" else "helper_launch_failed"
        return {
            "ok": False,
            "code": code,
            "message": "无法启动照片导出小程序。",
        }

    if not result_path.is_file():
        if rc == 28:
            return {
                "ok": False,
                "code": "no_space",
                "message": "写入导出结果文件时磁盘已满。",
            }
        return {
            "ok": False,
            "code": "helper_result_unreadable",
            "message": "未收到照片导出小程序的结果文件。",
        }
    try:
        data = json.loads(result_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {
            "ok": False,
            "code": "helper_result_unreadable",
            "message": "照片导出小程序的结果文件损坏或无法读取。",
        }
    if not isinstance(data, dict):
        return {
            "ok": False,
            "code": "helper_result_unreadable",
            "message": "照片导出小程序返回的结果格式无效。",
        }
    return data


def auth_failure_payload(authorization: str, extra: JsonRecord | None = None) -> JsonRecord:
    messages = {
        "not_determined": "尚未授予照片访问权限，请运行 status --prompt 完成授权。",
        "denied": "照片访问权限已被拒绝，请在系统设置→隐私与安全性→照片中开启完全访问。",
        "restricted": "照片访问受系统策略限制，无法读取相册。",
        "limited": "当前仅为部分照片权限（limited），可能看不到相册里的全部照片，请在系统设置改为完全访问。",
    }
    code = f"auth_{authorization}" if authorization in messages else "auth_unknown"
    payload: dict[str, Any] = {
        "ok": False,
        "code": code,
        "authorization": authorization,
        "limited": authorization == "limited",
        "message": messages.get(authorization, "无法确认照片访问权限。"),
    }
    if extra:
        payload.update(extra)
    return payload


def check_status(
    *,
    album: str = DEFAULT_ALBUM,
    prompt: bool = False,
    build_root: Path | None = None,
    launcher: HelperLauncher | None = None,
) -> JsonRecord:
    with tempfile.TemporaryDirectory(prefix="photos-album-status-") as tmp:
        result_path = Path(tmp) / "status.json"
        args = ["--mode", "status", "--album", album, "--result", str(result_path)]
        if prompt:
            args.append("--prompt")
        raw = invoke_helper(
            args,
            result_path=result_path,
            build_root=build_root,
            launcher=launcher,
            timeout=180 if prompt else 60,
        )

    if raw.get("code") in {
        "unsupported_platform",
        "no_sign_identity",
        "sign_identity_missing",
        "sign_identity_unreadable",
        "sign_identity_query_failed",
        "build_failed",
        "codesign_failed",
        "codesign_verify_failed",
        "swiftc_missing",
        "source_missing",
        "helper_timeout",
        "helper_launch_failed",
        "helper_result_unreadable",
        "auth_timeout",
        "no_space",
    }:
        return {
            "ok": False,
            "code": raw["code"],
            "authorization": raw.get("authorization"),
            "limited": bool(raw.get("limited", False)),
            "album": album,
            "message": raw.get("message") or "检查照片权限失败。",
        }

    authorization = raw.get("authorization")
    if not isinstance(authorization, str):
        return {
            "ok": False,
            "code": "helper_result_unreadable",
            "album": album,
            "message": "照片导出小程序未返回授权状态。",
        }

    extra = {
        "album": album,
        "album_found": raw.get("album_found"),
        "album_count": raw.get("album_count"),
        "asset_count": raw.get("asset_count"),
    }
    if authorization != "authorized":
        return auth_failure_payload(authorization, extra)

    if raw.get("album_count") is not None and isinstance(raw.get("album_count"), int) and raw["album_count"] > 1:
        return {
            "ok": True,
            "code": "authorized",
            "authorization": "authorized",
            "limited": False,
            **extra,
            "message": f"照片权限已完全开启，但找到 {raw['album_count']} 个同名相册「{album}」，请保留唯一一个。",
        }
    if raw.get("album_found") is False:
        return {
            "ok": True,
            "code": "authorized",
            "authorization": "authorized",
            "limited": False,
            **extra,
            "message": f"照片权限已完全开启，但尚未找到相册「{album}」。",
        }
    count_desc = f"，当前共有 {raw['asset_count']} 项" if isinstance(raw.get("asset_count"), int) else ""
    return {
        "ok": True,
        "code": "authorized",
        "authorization": "authorized",
        "limited": False,
        **extra,
        "message": f"照片权限已完全开启，已找到相册「{album}」{count_desc}。",
    }


@contextmanager
def acquire_file_lock(lock_path: Path):
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            yield False
            return
        try:
            yield True
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)
    except BaseException:
        raise


def _validate_file_record(frow: JsonValue, media_root: Path) -> bool:
    if not isinstance(frow, dict):
        return False
    rel = frow.get("relativePath")
    sha = frow.get("sha256")
    rtype = frow.get("resourceType")
    orig = frow.get("originalFilename")
    if not _is_valid_inbox_relpath(rel, media_root):
        return False
    if not isinstance(sha, str) or not _HEX64_RE.match(sha):
        return False
    if not isinstance(rtype, str) or not rtype:
        return False
    if not isinstance(orig, str) or not orig:
        return False
    return True


def _load_ledger(ledger_path: Path, media_root: Path) -> tuple[JsonRecord | None, str | None]:
    if not check_media_root_connected(media_root):
        return None, "disk_disconnected"
    if ledger_path.is_symlink():
        return None, "ledger_unreadable"
    if not ledger_path.exists():
        if not check_media_root_connected(media_root):
            return None, "disk_disconnected"
        return {"version": LEDGER_VERSION, "entries": {}, "failures": {}}, None
    try:
        raw = json.loads(ledger_path.read_text(encoding="utf-8"))
    except OSError as exc:
        if is_disk_disconnected_error(exc, media_root):
            return None, "disk_disconnected"
        return None, "ledger_unreadable"
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None, "ledger_unreadable"
    if not isinstance(raw, dict):
        return None, "ledger_unreadable"
    version = raw.get("version")
    if type(version) is not int or version != LEDGER_VERSION:
        return None, "ledger_unreadable"
    entries = raw.get("entries")
    if not isinstance(entries, dict):
        return None, "ledger_unreadable"

    for key, entry in entries.items():
        if not isinstance(key, str) or not key or not isinstance(entry, dict):
            return None, "ledger_unreadable"
        local_id = entry.get("localIdentifier")
        if not isinstance(local_id, str) or not local_id:
            return None, "ledger_unreadable"
        if "modificationDate" not in entry or "creationDate" not in entry:
            return None, "ledger_unreadable"
        mod_date = entry["modificationDate"]
        creation_date = entry["creationDate"]
        if mod_date is not None and not isinstance(mod_date, str):
            return None, "ledger_unreadable"
        if creation_date is not None and not isinstance(creation_date, str):
            return None, "ledger_unreadable"
        if key != _ledger_key(local_id, mod_date):
            return None, "ledger_unreadable"
        if not isinstance(entry.get("album"), str) or not entry["album"]:
            return None, "ledger_unreadable"
        if not isinstance(entry.get("pulledAt"), str) or not entry["pulledAt"]:
            return None, "ledger_unreadable"
        files = entry.get("files")
        if not isinstance(files, list) or len(files) == 0:
            return None, "ledger_unreadable"
        for frow in files:
            if not _validate_file_record(frow, media_root):
                return None, "ledger_unreadable"

    failures = raw.get("failures")
    if failures is None:
        raw["failures"] = {}
    else:
        if not isinstance(failures, dict):
            return None, "ledger_unreadable"
        for fkey, fval in failures.items():
            if not isinstance(fkey, str) or not fkey or not isinstance(fval, dict):
                return None, "ledger_unreadable"
            flocal = fval.get("localIdentifier")
            if not isinstance(flocal, str) or not flocal or "modificationDate" not in fval:
                return None, "ledger_unreadable"
            fmod = fval["modificationDate"]
            if fmod is not None and not isinstance(fmod, str):
                return None, "ledger_unreadable"
            if fkey != _ledger_key(flocal, fmod):
                return None, "ledger_unreadable"
            fcount = fval.get("count")
            if type(fcount) is not int or fcount < 1:
                return None, "ledger_unreadable"
            if not isinstance(fval.get("code"), str) or not fval["code"]:
                return None, "ledger_unreadable"
            if not isinstance(fval.get("lastFailedAt"), str) or not fval["lastFailedAt"]:
                return None, "ledger_unreadable"

    return raw, None


def _prior_hashes_by_local_id(ledger: JsonRecord) -> dict[str, dict[str, str]]:
    """Map localIdentifier -> {sha256: relativePath} from existing ledger entries."""
    mapping: dict[str, dict[str, str]] = {}
    for entry in ledger.get("entries", {}).values():
        local_id = entry.get("localIdentifier")
        if not isinstance(local_id, str) or not local_id:
            continue
        bucket = mapping.setdefault(local_id, {})
        for frow in entry.get("files", []):
            digest = frow.get("sha256")
            rel = frow.get("relativePath")
            if isinstance(digest, str) and isinstance(rel, str):
                bucket.setdefault(digest, rel)
    return mapping


def _is_owned_run_dir(child: Path) -> bool:
    if not child.name.startswith("run-") or child.is_symlink() or not child.is_dir():
        return False
    meta_path = child / "run.json"
    if meta_path.is_symlink() or not meta_path.is_file():
        return False
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False
    if not isinstance(meta, dict):
        return False
    return (
        meta.get("marker") == RUN_MARKER
        and type(meta.get("version")) is int
        and meta.get("version") == RUN_META_VERSION
        and meta.get("run_id") == child.name
    )


def _probe_app_lock(run_dir: Path) -> str:
    """Return 'free', 'busy', or 'unreadable' for <run_dir>/.app.lock."""
    lock_path = run_dir / ".app.lock"
    if lock_path.is_symlink():
        return "unreadable"
    if not lock_path.exists():
        return "free"
    try:
        fd = os.open(str(lock_path), os.O_RDWR)
    except FileNotFoundError:
        return "free"
    except OSError:
        return "unreadable"
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK):
                return "busy"
            return "unreadable"
        fcntl.flock(fd, fcntl.LOCK_UN)
        return "free"
    finally:
        os.close(fd)


def _validate_commit_intent(intent: JsonValue, run_dir: Path, media_root: Path) -> bool:
    if not isinstance(intent, dict):
        return False
    if type(intent.get("version")) is not int or intent.get("version") != INTENT_VERSION:
        return False
    if intent.get("run_dir") != run_dir.name:
        return False
    local_id = intent.get("localIdentifier")
    if not isinstance(local_id, str) or not local_id:
        return False
    if "modificationDate" not in intent or "creationDate" not in intent:
        return False
    mod_date = intent["modificationDate"]
    creation_date = intent["creationDate"]
    if mod_date is not None and not isinstance(mod_date, str):
        return False
    if creation_date is not None and not isinstance(creation_date, str):
        return False
    if intent.get("ledgerKey") != _ledger_key(local_id, mod_date):
        return False
    if not isinstance(intent.get("album"), str) or not intent["album"]:
        return False
    if not isinstance(intent.get("pulledAt"), str) or not intent["pulledAt"]:
        return False
    moves = intent.get("moves")
    skipped = intent.get("skippedExisting")
    if not isinstance(moves, list) or not isinstance(skipped, list):
        return False
    if len(moves) + len(skipped) == 0:
        return False
    for mv in moves:
        if not isinstance(mv, dict):
            return False
        staged = mv.get("stagedPath")
        rel = mv.get("destRelPath")
        sha = mv.get("sha256")
        if not isinstance(staged, str) or not staged:
            return False
        if not path_inside(Path(staged), run_dir):
            return False
        if not _is_valid_inbox_relpath(rel, media_root):
            return False
        if not isinstance(sha, str) or not _HEX64_RE.match(sha):
            return False
        if not isinstance(mv.get("resourceType"), str) or not mv["resourceType"]:
            return False
        if not isinstance(mv.get("originalFilename"), str) or not mv["originalFilename"]:
            return False
    for sk in skipped:
        if not _validate_file_record(sk, media_root):
            return False
    return True


def _finish_intent(
    intent: JsonRecord,
    media_root: Path,
    volume_identity: tuple[Path, int] | None,
    ledger: JsonRecord,
    ledger_path: Path,
    *,
    recovering: bool = False,
    on_before_ledger_write: Callable[[], None] | None = None,
    extra_volume_check: Callable[[], None] | None = None,
) -> None:
    moves = intent["moves"]
    pending = []
    for mv in moves:
        src = Path(mv["stagedPath"])
        dst = media_root / mv["destRelPath"]
        digest = mv["sha256"]
        # Fresh sources were hashed when planning. On restart verify the whole group first.
        if recovering:
            present = _matches(src, digest)
            if _matches(dst, digest):
                continue
            if not present:
                raise FileNotFoundError(errno.ENOENT, "missing source and destination", src)
        pending.append((src, dst, digest))

    for src, dst, digest in pending:
        verify_volume_identity(media_root, volume_identity)
        if extra_volume_check is not None:
            extra_volume_check()
        dst.parent.mkdir(parents=True, exist_ok=True)
        _land_staged_file(src, dst, digest)

    if on_before_ledger_write is not None:
        on_before_ledger_write()
    key = intent["ledgerKey"]
    entry = {k: intent[k] for k in ("localIdentifier", "modificationDate", "creationDate", "album", "pulledAt")}
    entry["files"] = [
        {"relativePath": mv["destRelPath"], "sha256": mv["sha256"],
         "resourceType": mv["resourceType"], "originalFilename": mv["originalFilename"]}
        for mv in moves
    ] + intent["skippedExisting"]
    if recovering and key in ledger["entries"]:
        return
    ledger["entries"][key] = entry
    ledger["failures"].pop(key, None)
    write_json_checked(
        ledger_path,
        ledger,
        media_root=media_root,
        volume_identity=volume_identity,
        extra_volume_check=extra_volume_check,
    )


def _recover_staging_intents(
    staging_root: Path,
    media_root: Path,
    ledger: JsonRecord,
    ledger_path: Path,
    *,
    volume_identity: tuple[Path, int] | None = None,
    extra_volume_check: Callable[[], None] | None = None,
) -> tuple[list[JsonRecord], str | None, str | None]:
    """Forward-only recovery of owned run-* directories. Never deletes or overwrites inbox files."""
    actions: list[dict[str, Any]] = []
    if not staging_root.is_dir():
        return actions, None, None

    for child in sorted(staging_root.iterdir()):
        if not _is_owned_run_dir(child):
            continue

        lock_state = _probe_app_lock(child)
        if lock_state == "busy":
            return actions, "busy", "上次导出小程序仍在运行，已保留暂存目录并停止。"
        if lock_state == "unreadable":
            return actions, "recovery_unreadable", "无法检测上次导出进程锁状态，已保留现场并停止。"

        intent_path = child / "commit-intent.json"
        if intent_path.is_symlink():
            return actions, "recovery_unreadable", "恢复清单为非法软链接，已保留现场并停止。"

        if not intent_path.exists():
            shutil.rmtree(child)
            actions.append({"run_dir": child.name, "action": "cleaned_unused_run"})
            continue

        try:
            intent = json.loads(intent_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return actions, "recovery_unreadable", "恢复清单损坏或无法读取，已保留现场并停止。"

        if not _validate_commit_intent(intent, child, media_root):
            return actions, "recovery_unreadable", "恢复清单字段无效，已保留现场并停止。"

        ledger_key = intent["ledgerKey"]
        try:
            _finish_intent(
                intent,
                media_root,
                volume_identity,
                ledger,
                ledger_path,
                recovering=True,
                extra_volume_check=extra_volume_check,
            )
        except VolumeMismatchError:
            return actions, "volume_mismatch", "恢复时检测到同名异盘，已保留现场并停止。"
        except OSError as exc:
            if exc.errno == errno.ENOSPC:
                return actions, "no_space", "恢复时磁盘已满，已保留现场。"
            if is_disk_disconnected_error(exc, media_root):
                return actions, "disk_disconnected", "恢复时素材盘已断开连接，已保留现场。"
            return actions, "recovery_unreadable", "恢复文件缺失、内容冲突或无法读写，已保留现场。"
        intent_path.unlink(missing_ok=True)
        shutil.rmtree(child)
        actions.append({"run_dir": child.name, "action": "recovered_forward", "ledgerKey": ledger_key})

    return actions, None, None


def _validate_original_filename(raw_name: JsonValue) -> tuple[str | None, str | None]:
    """Validate originalFilename: reject separators/control chars; strip leading dots; reject if empty."""
    if not isinstance(raw_name, str) or not raw_name.strip():
        return None, "invalid_filename"
    if "/" in raw_name or "\\" in raw_name:
        return None, "invalid_filename"
    if _CONTROL_CHAR_RE.search(raw_name):
        return None, "invalid_filename"
    base = Path(raw_name).name
    if base != raw_name or base in {".", ".."}:
        return None, "invalid_filename"
    cleaned = base.lstrip(".")
    if not cleaned or not cleaned.strip():
        return None, "invalid_filename"
    stem = Path(cleaned).stem
    if not stem or stem in {".", ".."}:
        return None, "invalid_filename"
    return cleaned, None


def _evaluate_live_groups(
    is_live_photo: bool,
    filtered_resources: list[JsonRecord],
) -> tuple[list[JsonRecord], list[str], str | None]:
    """Validate Live Photo original & edited groups.

    - Original half-pair -> fail entire item with live_pair_incomplete.
    - Complete original + edited still only -> keep edited still (_已修).
    - Complete original + edited pairedVideo only -> drop edited pairedVideo, record edited_pair_incomplete warning.
    """
    if not is_live_photo:
        return filtered_resources, [], None

    present_types = {str(r.get("type", "")) for r in filtered_resources}
    has_orig_photo = "photo" in present_types
    has_orig_video = "pairedVideo" in present_types
    has_edit_photo = "fullSizePhoto" in present_types
    has_edit_video = "fullSizePairedVideo" in present_types

    if has_orig_photo != has_orig_video:
        return [], [], "live_pair_incomplete"
    if not has_orig_photo and not has_orig_video:
        if has_edit_photo and has_edit_video:
            return filtered_resources, [], None
        return [], [], "live_pair_incomplete"

    warnings: list[str] = []
    if has_edit_video and not has_edit_photo:
        kept = [r for r in filtered_resources if r.get("type") != "fullSizePairedVideo"]
        warnings.append("edited_pair_incomplete")
        return kept, warnings, None

    return filtered_resources, warnings, None


def _pick_base_stem(resources: list[JsonRecord]) -> str:
    by_type = {str(r.get("type", "")): r for r in resources}
    for rtype in PRIMARY_STEM_ORDER:
        if rtype in by_type:
            return Path(by_type[rtype]["validatedFilename"]).stem
    return Path(resources[0]["validatedFilename"]).stem


def _asset_sort_key(asset: JsonRecord, failures: JsonRecord) -> tuple[int, int, str, str]:
    local_id = str(asset.get("localIdentifier", ""))
    mod = asset.get("modificationDate")
    key = _ledger_key(local_id, mod if isinstance(mod, str) else None)
    fail_entry = failures.get(key)
    fail_count = fail_entry.get("count", 0) if isinstance(fail_entry, dict) else 0
    created = asset.get("creationDate")
    if isinstance(created, str) and created:
        return (fail_count, 0, created, local_id)
    return (fail_count, 1, "", local_id)


def _record_item_failure(
    ledger: JsonRecord,
    ledger_path: Path,
    *,
    local_id: str,
    modification_date: str | None,
    media_root: Path,
    volume_identity: tuple[Path, int],
    code: str,
    now_iso: str,
    extra_volume_check: Callable[[], None] | None = None,
) -> None:
    key = _ledger_key(local_id, modification_date)
    prev = ledger["failures"].get(key)
    prev_count = prev["count"] if isinstance(prev, dict) and isinstance(prev.get("count"), int) else 0
    ledger["failures"][key] = {
        "localIdentifier": local_id,
        "modificationDate": modification_date,
        "count": prev_count + 1,
        "code": code,
        "lastFailedAt": now_iso,
    }
    write_json_checked(
        ledger_path,
        ledger,
        media_root=media_root,
        volume_identity=volume_identity,
        extra_volume_check=extra_volume_check,
    )


def _commit_single_item(
    *,
    item: JsonRecord,
    album: str,
    run_dir: Path,
    media_root: Path,
    inbox_batch_dir: Path,
    ledger: JsonRecord,
    ledger_path: Path,
    prior_hashes: dict[str, str],
    volume_identity: tuple[Path, int] | None = None,
    now_fn: Callable[[], datetime] = _now_local,
    on_before_ledger_write: Callable[[], None] | None = None,
    extra_volume_check: Callable[[], None] | None = None,
) -> JsonRecord:
    local_id = str(item.get("localIdentifier", ""))
    mod_date = item.get("modificationDate")
    mod_date_str = mod_date if isinstance(mod_date, str) else None
    creation_date = item.get("creationDate")
    creation_date_str = creation_date if isinstance(creation_date, str) else None
    is_live = bool(item.get("isLivePhoto", False))
    raw_resources = item.get("resources")
    if not isinstance(raw_resources, list):
        return {"ok": False, "localIdentifier": local_id, "code": "invalid_export_result", "message": "导出结果缺少资源列表。"}

    filtered = [r for r in raw_resources if isinstance(r, dict) and r.get("type") in EXPORTABLE_RESOURCE_TYPES]
    if not filtered:
        return {"ok": False, "localIdentifier": local_id, "code": "no_exportable_resources", "message": "没有可落地的资源文件。"}

    kept_resources, warnings, live_err = _evaluate_live_groups(is_live, filtered)
    if live_err:
        return {"ok": False, "localIdentifier": local_id, "code": live_err, "message": "实况照片原片缺少静态图或动态小视频，已跳过。"}

    prepared: list[dict[str, Any]] = []
    for res in kept_resources:
        validated_name, name_err = _validate_original_filename(res.get("originalFilename"))
        if name_err or not validated_name:
            return {"ok": False, "localIdentifier": local_id, "code": "invalid_filename", "message": "原文件名包含非法字符或去点后为空，已拒绝。"}

        staged_rel = res.get("stagedFilename")
        if not isinstance(staged_rel, str) or "/" in staged_rel or "\\" in staged_rel or not staged_rel:
            return {"ok": False, "localIdentifier": local_id, "code": "invalid_staged_file", "message": "暂存文件名非法。"}
        staged_path = run_dir / staged_rel
        if not path_inside(staged_path, run_dir) or not staged_path.is_file() or staged_path.is_symlink():
            return {"ok": False, "localIdentifier": local_id, "code": "staged_file_missing", "message": "暂存导出文件缺失或不可读。"}

        digest = file_sha256(staged_path)
        prepared.append(
            {
                "type": str(res["type"]),
                "originalFilename": str(res["originalFilename"]),
                "validatedFilename": validated_name,
                "stagedPath": staged_path,
                "sha256": digest,
            }
        )

    # Group-level dedup (Point 5): skip a group ONLY if every file in that group already exists in prior_hashes.
    orig_group = [r for r in prepared if r["type"] in ORIGINAL_RESOURCE_TYPES]
    edit_group = [r for r in prepared if r["type"] in EDITED_RESOURCE_TYPES]

    to_land: list[dict[str, Any]] = []
    skipped_same_hash: list[dict[str, Any]] = []
    for group in (orig_group, edit_group):
        if not group:
            continue
        if all(r["sha256"] in prior_hashes for r in group):
            for r in group:
                skipped_same_hash.append(
                    {
                        "relativePath": prior_hashes[r["sha256"]],
                        "sha256": r["sha256"],
                        "resourceType": r["type"],
                        "originalFilename": r["originalFilename"],
                    }
                )
        else:
            to_land.extend(group)

    inbox_root = media_root / "inbox"
    pulled_at = now_fn().isoformat()
    key = _ledger_key(local_id, mod_date_str)
    intent_path = run_dir / "commit-intent.json"
    base_stem = _pick_base_stem(prepared)

    moves_plan: list[dict[str, Any]] = []
    suffix = hashlib.sha256(local_id.encode("utf-8")).hexdigest()[:8]
    seen_names = set()
    for res in to_land:
        edited = "_已修" if res["type"] in EDITED_RESOURCE_TYPES else ""
        name = f"{base_stem}{edited}_{suffix}{Path(res['validatedFilename']).suffix}"
        dest = inbox_batch_dir / name
        if name.casefold() in seen_names or not path_inside(dest, inbox_batch_dir) or not path_inside(dest, inbox_root):
            return {"ok": False, "localIdentifier": local_id, "code": "invalid_filename",
                    "message": "组内文件重名或目标路径越界。"}
        seen_names.add(name.casefold())
        moves_plan.append({
            "stagedPath": str(res["stagedPath"]),
            "destRelPath": dest.relative_to(media_root).as_posix(),
            "sha256": res["sha256"],
            "resourceType": res["type"],
            "originalFilename": res["originalFilename"],
        })

    intent = {
        "version": INTENT_VERSION, "run_dir": run_dir.name, "ledgerKey": key,
        "localIdentifier": local_id, "modificationDate": mod_date_str, "creationDate": creation_date_str,
        "album": album, "pulledAt": pulled_at, "moves": moves_plan, "skippedExisting": skipped_same_hash,
    }
    write_json_checked(
        intent_path,
        intent,
        media_root=media_root,
        volume_identity=volume_identity,
        extra_volume_check=extra_volume_check,
    )
    try:
        _finish_intent(
            intent,
            media_root,
            volume_identity,
            ledger,
            ledger_path,
            on_before_ledger_write=on_before_ledger_write,
            extra_volume_check=extra_volume_check,
        )
    except VolumeMismatchError:
        raise
    except OSError as exc:
        if exc.errno == errno.ENOSPC:
            raise NoSpaceError(errno.ENOSPC, "no space left on device") from exc
        if is_disk_disconnected_error(exc, media_root):
            raise DiskDisconnectedError(exc.errno or errno.EIO, "media disk disconnected") from exc
        return {"ok": False, "localIdentifier": local_id, "code": "move_incomplete",
                "stopBatch": True, "preserveRunDir": True,
                "message": "目标内容冲突或文件移动失败，已保留现场并停止。"}
    intent_path.unlink(missing_ok=True)

    result: dict[str, Any] = {
        "ok": True,
        "localIdentifier": local_id,
        "modificationDate": mod_date_str,
        "landedFiles": [mv["destRelPath"] for mv in moves_plan],
        "skippedSameHashFiles": [sk["relativePath"] for sk in skipped_same_hash],
    }
    if warnings:
        result["warnings"] = warnings
    return result


def _check_dual_disk_space(
    *,
    external_root: Path,
    local_disk_path: Path | None,
    floor_bytes: int,
    free_bytes_fn: Callable[[Path], int | None],
) -> JsonRecord | None:
    """Verify external disk and optional local disk meet the free-space floor."""
    checks: list[tuple[str, Path, str, str]] = [
        ("external", external_root, "无法读取素材盘可用空间，已停止导出。", "磁盘可用空间低于底线，已停止拉取。"),
    ]
    if local_disk_path is not None:
        checks.append(
            ("local", local_disk_path, "无法读取本机可用空间，已停止导出。", "本机可用空间低于底线，已停止拉取。")
        )
    for disk_name, probe_path, unreadable_msg, low_msg in checks:
        avail = free_bytes_fn(probe_path)
        if avail is None:
            return {
                "ok": False,
                "code": "space_unreadable",
                "disk": disk_name,
                "floor_bytes": floor_bytes,
                "message": unreadable_msg,
            }
        if avail < floor_bytes:
            return {
                "ok": False,
                "code": "no_space",
                "disk": disk_name,
                "available_bytes": avail,
                "floor_bytes": floor_bytes,
                "shortfall_bytes": floor_bytes - avail,
                "message": low_msg,
            }
    return None


def _select_album_batch(
    *,
    album: str,
    limit: int,
    dry_run: bool,
    ledger: JsonRecord,
    recovery_actions: list[JsonRecord],
    build_root: Path | None,
    launcher: HelperLauncher | None,
) -> tuple[list[JsonRecord] | None, dict[str, int], JsonRecord | None]:
    """List an album, filter pulled items, sort oldest-first, and apply limit/dry-run."""
    with tempfile.TemporaryDirectory(prefix="photos-album-list-") as tmp:
        list_result_path = Path(tmp) / "list.json"
        list_raw = invoke_helper(
            ["--mode", "list", "--album", album, "--result", str(list_result_path)],
            result_path=list_result_path,
            build_root=build_root,
            launcher=launcher,
            timeout=120,
        )

    if not list_raw.get("ok"):
        auth = list_raw.get("authorization")
        if isinstance(auth, str) and auth != "authorized" and str(list_raw.get("code", "")).startswith("auth_"):
            return None, {}, auth_failure_payload(auth, {"album": album})
        code = str(list_raw.get("code") or "list_failed")
        default_msgs = {
            "album_not_found": f"照片库里找不到相册「{album}」。",
            "album_ambiguous": f"照片库里存在多个同名相册「{album}」，请只保留一个。",
        }
        return None, {}, {
            "ok": False,
            "code": code,
            "authorization": auth,
            "limited": bool(list_raw.get("limited", False)),
            "album": album,
            "message": default_msgs.get(code, list_raw.get("message") or "读取相册列表失败。"),
        }

    authorization = list_raw.get("authorization")
    if authorization != "authorized":
        visible_assets = list_raw.get("assets") if isinstance(list_raw.get("assets"), list) else []
        return None, {}, auth_failure_payload(
            str(authorization or "unknown"),
            {"album": album, "visible_asset_count": len(visible_assets)},
        )

    assets = list_raw.get("assets")
    if not isinstance(assets, list):
        return None, {}, {
            "ok": False,
            "code": "helper_result_unreadable",
            "album": album,
            "message": "相册列表结果格式无效。",
        }

    if not assets:
        return None, {}, {
            "ok": True,
            "code": "album_empty",
            "album": album,
            "total_in_album": 0,
            "skipped_already_pulled": 0,
            "pulled": [],
            "failed": [],
            "recovered": recovery_actions,
            "message": f"相册「{album}」里目前没有照片。",
        }

    entries = ledger["entries"]
    failures = ledger["failures"]
    pending: list[dict[str, Any]] = []
    skipped_already_pulled = 0
    for asset in assets:
        if not isinstance(asset, dict) or not isinstance(asset.get("localIdentifier"), str):
            continue
        mod = asset.get("modificationDate")
        key = _ledger_key(asset["localIdentifier"], mod if isinstance(mod, str) else None)
        if key in entries:
            skipped_already_pulled += 1
        else:
            pending.append(asset)

    pending.sort(key=lambda a: _asset_sort_key(a, failures))
    batch = pending[:limit]
    stats = {"total_in_album": len(assets), "skipped_already_pulled": skipped_already_pulled}

    if dry_run:
        return None, stats, {
            "ok": True,
            "code": "dry_run",
            "album": album,
            **stats,
            "pending_total": len(pending),
            "planned_count": len(batch),
            "planned": [
                {
                    "localIdentifier": a["localIdentifier"],
                    "creationDate": a.get("creationDate"),
                    "modificationDate": a.get("modificationDate"),
                    "mediaType": a.get("mediaType"),
                    "isLivePhoto": bool(a.get("isLivePhoto", False)),
                }
                for a in batch
            ],
            "message": f"预演完成：相册「{album}」共有 {len(assets)} 项，待取 {len(pending)} 项，本次将取 {len(batch)} 项。",
        }

    if not batch:
        return None, stats, {
            "ok": True,
            "code": "nothing_new",
            "album": album,
            **stats,
            "pulled": [],
            "failed": [],
            "recovered": recovery_actions,
            "message": f"相册「{album}」里的 {len(assets)} 项都已取过，没有新增。",
        }

    return batch, stats, None


def _pull_core(
    *,
    album: str | None,
    selected_items: list[JsonRecord] | None,
    source_label: str,
    limit: int | None,
    dry_run: bool,
    inbox_subdir: str | None,
    floor_bytes: int,
    local_disk_path: Path | None,
    media_root: Path | None,
    build_root: Path | None,
    launcher: HelperLauncher | None,
    free_bytes_fn: Callable[[Path], int | None],
    now_fn: Callable[[], datetime],
    on_before_ledger_write: Callable[[], None] | None,
    extra_volume_check: Callable[[], None] | None,
) -> JsonRecord:
    """Unified lock, recovery, space check, export, landing, and ledger update implementation."""
    selected_mode = selected_items is not None
    base_ctx: dict[str, Any] = {} if selected_mode else {"album": album}

    def _run_volume_check(root_path: Path, vol_id: tuple[Path, int]) -> None:
        verify_volume_identity(root_path, vol_id)
        if extra_volume_check is not None:
            extra_volume_check()

    root = local_media_root(media_root)
    vol_identity, vol_err = capture_volume_identity(root)
    if vol_err or vol_identity is None:
        res: dict[str, Any] = {
            "ok": False,
            "code": "disk_disconnected",
            **base_ctx,
            "message": "素材盘未挂载或已断开连接，已停止拉取且未退回写本机。",
        }
        if not selected_mode:
            res["media_root"] = str(root)
        return res

    state_dir = root / ".desk-state"
    ledger_path = state_dir / "photos-album-pull.json"
    lock_path = state_dir / "photos-album-pull.lock"
    staging_root = root / ".photos-album-staging"

    try:
        _run_volume_check(root, vol_identity)
        with acquire_file_lock(lock_path) as acquired:
            if not acquired:
                return {
                    "ok": False,
                    "code": "busy",
                    **base_ctx,
                    "message": "已有另一个拉取任务正在运行，请稍后再试。",
                }

            _run_volume_check(root, vol_identity)
            ledger, ledger_err = _load_ledger(ledger_path, root)
            if ledger_err == "disk_disconnected":
                return {
                    "ok": False,
                    "code": "disk_disconnected",
                    **base_ctx,
                    "message": "读取台账时素材盘已断开连接，未按空台账处理。",
                }
            if ledger_err or ledger is None:
                res = {
                    "ok": False,
                    "code": "ledger_unreadable",
                    **base_ctx,
                    "message": "已取记录文件损坏或格式不合法，已停止以免漏片或重复落地。",
                }
                if not selected_mode:
                    res["ledger_path"] = str(ledger_path)
                return res

            recovery_actions: list[dict[str, Any]] = []
            if not dry_run:
                try:
                    recovery_actions, rec_err, rec_msg = _recover_staging_intents(
                        staging_root,
                        root,
                        ledger,
                        ledger_path,
                        volume_identity=vol_identity,
                        extra_volume_check=extra_volume_check,
                    )
                except NoSpaceError:
                    return {
                        "ok": False,
                        "code": "no_space",
                        "disk": "external",
                        **base_ctx,
                        "recovered": recovery_actions,
                        "message": "恢复写账本时磁盘已满，已保留现场并停止。",
                    }
                if rec_err:
                    return {
                        "ok": False,
                        "code": rec_err,
                        **base_ctx,
                        "recovered": recovery_actions,
                        "message": rec_msg or "恢复上次未完成批次失败，已保留现场并停止。",
                    }

            already_pulled: list[dict[str, Any]] = []
            album_stats: dict[str, int] = {}
            if selected_mode:
                assert selected_items is not None
                entries = ledger["entries"]
                batch: list[dict[str, Any]] = []
                for item in selected_items:
                    lid = item["localIdentifier"]
                    mod = item["modificationDate"]
                    if item["hasModificationDate"]:
                        key = _ledger_key(lid, mod)
                        if key in entries:
                            already_pulled.append(
                                {
                                    "ok": True,
                                    "localIdentifier": lid,
                                    "modificationDate": mod,
                                    "landedFiles": [f["relativePath"] for f in entries[key].get("files", [])],
                                    "skippedAlreadyPulled": True,
                                }
                            )
                            continue
                    batch.append(item)
                if not batch:
                    return {
                        "ok": True,
                        "code": "nothing_new",
                        "pulled": [],
                        "already_pulled": already_pulled,
                        "failed": [],
                        "recovered": recovery_actions,
                        "message": "勾选的原片均已存在于外接盘台账，无需重复导出。",
                    }
            else:
                assert album is not None and limit is not None
                selected_batch, album_stats, early = _select_album_batch(
                    album=album,
                    limit=limit,
                    dry_run=dry_run,
                    ledger=ledger,
                    recovery_actions=recovery_actions,
                    build_root=build_root,
                    launcher=launcher,
                )
                if early is not None:
                    return early
                assert selected_batch is not None
                batch = selected_batch

            space_err = _check_dual_disk_space(
                external_root=root,
                local_disk_path=local_disk_path,
                floor_bytes=floor_bytes,
                free_bytes_fn=free_bytes_fn,
            )
            if space_err is not None:
                space_res = {**space_err, **base_ctx, "recovered": recovery_actions}
                if selected_mode:
                    space_res.update({"pulled": [], "already_pulled": already_pulled, "failed": []})
                return space_res

            now_dt = now_fn()
            subdir_name = (
                inbox_subdir.strip()
                if isinstance(inbox_subdir, str) and inbox_subdir.strip()
                else f"手机相册_{now_dt.strftime('%Y-%m-%d')}"
            )
            inbox_batch_dir = root / "inbox" / subdir_name
            if not path_inside(inbox_batch_dir, root / "inbox"):
                return {"ok": False, "code": "invalid_argument", **base_ctx, "message": "目标收件箱子目录无效。"}

            run_id = f"run-{now_dt.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}"
            run_dir = staging_root / run_id
            try:
                _run_volume_check(root, vol_identity)
                run_dir.mkdir(parents=True, mode=0o700)
                write_json_checked(
                    run_dir / "run.json",
                    {"marker": RUN_MARKER, "version": RUN_META_VERSION, "run_id": run_id},
                    media_root=root,
                    volume_identity=vol_identity,
                    extra_volume_check=extra_volume_check,
                )
            except NoSpaceError:
                shutil.rmtree(run_dir, ignore_errors=True)
                err_res: dict[str, Any] = {
                    "ok": False,
                    "code": "no_space",
                    "disk": "external",
                    **base_ctx,
                    "recovered": recovery_actions,
                    "message": "创建运行目录标记时磁盘已满，已停止拉取。",
                }
                if selected_mode:
                    err_res.update({"pulled": [], "already_pulled": already_pulled, "failed": []})
                return err_res

            preserve_run_dir_for_recovery = False
            batch_meta_by_id = {a["localIdentifier"]: a for a in batch}

            def _with_mode_fields(
                payload: JsonRecord,
                *,
                include_inbox: bool = False,
            ) -> JsonRecord:
                out = {**base_ctx, **payload, "recovered": recovery_actions}
                if selected_mode:
                    out["already_pulled"] = already_pulled
                elif include_inbox:
                    out["inbox_dir"] = inbox_batch_dir.relative_to(root).as_posix()
                    out.update(album_stats)
                return out

            try:
                ids_file = run_dir / "ids.json"
                export_result_path = run_dir / "export-result.json"
                write_json_checked(
                    ids_file,
                    {"ids": [a["localIdentifier"] for a in batch]},
                    media_root=root,
                    volume_identity=vol_identity,
                    extra_volume_check=extra_volume_check,
                )

                helper_args = ["--mode", "export"]
                if not selected_mode and album is not None:
                    helper_args.extend(["--album", album])
                helper_args.extend(
                    [
                        "--dest",
                        str(run_dir),
                        "--ids-file",
                        str(ids_file),
                        "--floor-bytes",
                        str(floor_bytes),
                        "--result",
                        str(export_result_path),
                    ]
                )
                # Item 14: Per-item 180s cap, total max 2h; on timeout preserve staging and never kill Photos.app.
                export_raw = invoke_helper(
                    helper_args,
                    result_path=export_result_path,
                    build_root=build_root,
                    launcher=launcher,
                    timeout=compute_helper_timeout(len(batch)),
                )

                auth = export_raw.get("authorization")
                if isinstance(auth, str) and auth != "authorized":
                    extra_auth: dict[str, Any] = {**base_ctx, "recovered": recovery_actions}
                    if selected_mode:
                        extra_auth.update({"pulled": [], "already_pulled": already_pulled, "failed": []})
                    return auth_failure_payload(auth, extra_auth)

                items_list = export_raw.get("items")
                if not isinstance(items_list, list):
                    code = str(export_raw.get("code") or "export_failed")
                    if code == "helper_timeout":
                        preserve_run_dir_for_recovery = True
                    msg = "导出勾选原片失败。" if selected_mode else (export_raw.get("message") or "导出照片失败。")
                    fail_payload: dict[str, Any] = {"ok": False, "code": code, "message": msg}
                    if selected_mode:
                        fail_payload.update({"pulled": [], "failed": []})
                    return _with_mode_fields(fail_payload)

                prior_hashes_map = _prior_hashes_by_local_id(ledger)
                pulled_items: list[dict[str, Any]] = []
                failed_items: list[dict[str, Any]] = []
                stopped_reason: str | None = (
                    str(export_raw["stopped_reason"])
                    if isinstance(export_raw.get("stopped_reason"), str) and export_raw["stopped_reason"]
                    else None
                )

                for exp_item in items_list:
                    if not isinstance(exp_item, dict):
                        continue
                    local_id = str(exp_item.get("localIdentifier", ""))
                    batch_asset = batch_meta_by_id.get(local_id, {})
                    item_mod = exp_item.get("modificationDate")
                    if not isinstance(item_mod, str):
                        raw_bmod = batch_asset.get("modificationDate")
                        item_mod = raw_bmod if isinstance(raw_bmod, str) else None

                    if not exp_item.get("ok"):
                        item_code = str(exp_item.get("code") or "export_failed")
                        item_msg = (
                            "导出原片失败。" if selected_mode else (exp_item.get("message") or "导出失败。")
                        )
                        failed_items.append({"localIdentifier": local_id, "code": item_code, "message": item_msg})
                        if item_code in {"no_space", "space_unreadable"}:
                            stopped_reason = item_code
                            break
                        if local_id:
                            _record_item_failure(
                                ledger,
                                ledger_path,
                                local_id=local_id,
                                modification_date=item_mod,
                                media_root=root,
                                volume_identity=vol_identity,
                                code=item_code,
                                now_iso=now_fn().isoformat(),
                                extra_volume_check=extra_volume_check,
                            )
                        continue

                    exact_key = _ledger_key(local_id, item_mod)
                    if exact_key in ledger["entries"]:
                        already_pulled.append(
                            {
                                "ok": True,
                                "localIdentifier": local_id,
                                "modificationDate": item_mod,
                                "landedFiles": [f["relativePath"] for f in ledger["entries"][exact_key].get("files", [])],
                                "skippedAlreadyPulled": True,
                            }
                        )
                        continue

                    try:
                        outcome = _commit_single_item(
                            item=exp_item,
                            album=source_label,
                            run_dir=run_dir,
                            media_root=root,
                            inbox_batch_dir=inbox_batch_dir,
                            ledger=ledger,
                            ledger_path=ledger_path,
                            prior_hashes=prior_hashes_map.get(local_id, {}),
                            volume_identity=vol_identity,
                            now_fn=now_fn,
                            on_before_ledger_write=on_before_ledger_write,
                            extra_volume_check=extra_volume_check,
                        )
                    except VolumeMismatchError:
                        preserve_run_dir_for_recovery = True
                        stopped_reason = "volume_mismatch"
                        failed_items.append(
                            {"localIdentifier": local_id, "code": "volume_mismatch", "message": "写入外接盘时检测到同名异盘。"}
                        )
                        break
                    except DiskDisconnectedError:
                        preserve_run_dir_for_recovery = True
                        stopped_reason = "disk_disconnected"
                        failed_items.append(
                            {"localIdentifier": local_id, "code": "disk_disconnected", "message": "写入素材盘时连接断开。"}
                        )
                        break
                    except NoSpaceError:
                        preserve_run_dir_for_recovery = (run_dir / "commit-intent.json").exists()
                        stopped_reason = "no_space"
                        failed_items.append(
                            {"localIdentifier": local_id, "code": "no_space", "message": "写提交清单或账本时磁盘已满。"}
                        )
                        break
                    except BaseException:
                        preserve_run_dir_for_recovery = True
                        raise

                    if outcome["ok"]:
                        pulled_items.append(outcome)
                        bucket = prior_hashes_map.setdefault(local_id, {})
                        entry = ledger["entries"].get(_ledger_key(local_id, outcome.get("modificationDate")), {})
                        for frow in entry.get("files", []):
                            bucket.setdefault(frow["sha256"], frow["relativePath"])
                    else:
                        if outcome.get("preserveRunDir"):
                            preserve_run_dir_for_recovery = True
                        failed_items.append(
                            {
                                "localIdentifier": local_id,
                                "code": outcome["code"],
                                "message": outcome["message"],
                            }
                        )
                        if outcome.get("stopBatch"):
                            stopped_reason = str(outcome["code"])
                            break
                        if local_id and outcome["code"] not in {"no_space", "space_unreadable", "move_incomplete"}:
                            _record_item_failure(
                                ledger,
                                ledger_path,
                                local_id=local_id,
                                modification_date=item_mod,
                                media_root=root,
                                volume_identity=vol_identity,
                                code=str(outcome["code"]),
                                now_iso=now_fn().isoformat(),
                                extra_volume_check=extra_volume_check,
                            )

                if stopped_reason:
                    stop_messages = {
                        "no_space": f"磁盘空间不足已停止，本次先落地 {len(pulled_items)} 项，失败 {len(failed_items)} 项。",
                        "space_unreadable": f"无法读取磁盘余量已停止，本次先落地 {len(pulled_items)} 项，失败 {len(failed_items)} 项。",
                        "move_incomplete": f"移动文件进收件箱中途失败，已保留现场并停止本批（本次先完成 {len(pulled_items)} 项）。",
                        "disk_disconnected": f"素材盘已断开连接，已停止本批且未退回写本机（本次先完成 {len(pulled_items)} 项）。",
                        "volume_mismatch": f"检测到同名异盘，已停止本批且未写入（本次先完成 {len(pulled_items)} 项）。",
                    }
                    return _with_mode_fields(
                        {
                            "ok": False,
                            "code": stopped_reason,
                            "pulled": pulled_items,
                            "failed": failed_items,
                            "message": stop_messages.get(stopped_reason, f"批次已中止（{stopped_reason}）。"),
                        },
                        include_inbox=True,
                    )

                if failed_items:
                    single_only = not pulled_items and (not selected_mode or not already_pulled) and len(failed_items) == 1
                    code = failed_items[0]["code"] if single_only else "partial_failed"
                    return _with_mode_fields(
                        {
                            "ok": False,
                            "code": code,
                            "pulled": pulled_items,
                            "failed": failed_items,
                            "message": f"已落地 {len(pulled_items)} 项，另有 {len(failed_items)} 项失败。",
                        },
                        include_inbox=True,
                    )

                ok_msg = (
                    f"已按标识精准落地 {len(pulled_items)} 项原片。"
                    if selected_mode
                    else f"已从相册「{album}」拉取 {len(pulled_items)} 项到 {inbox_batch_dir.relative_to(root).as_posix()}。"
                )
                return _with_mode_fields(
                    {"ok": True, "code": "ok", "pulled": pulled_items, "failed": [], "message": ok_msg},
                    include_inbox=True,
                )
            except VolumeMismatchError:
                preserve_run_dir_for_recovery = True
                err = {"ok": False, "code": "volume_mismatch", "message": "检测到同名异盘，已停止拉取且未写入。"}
                if selected_mode:
                    err.update({"pulled": [], "failed": []})
                return _with_mode_fields(err)
            except DiskDisconnectedError:
                preserve_run_dir_for_recovery = True
                err = {"ok": False, "code": "disk_disconnected", "message": "素材盘已断开连接，已停止拉取且未退回写本机。"}
                if selected_mode:
                    err.update({"pulled": [], "failed": []})
                return _with_mode_fields(err)
            except NoSpaceError:
                preserve_run_dir_for_recovery = (run_dir / "commit-intent.json").exists()
                err = {"ok": False, "code": "no_space", "disk": "external", "message": "写暂存清单或记录时磁盘已满，已停止拉取。"}
                if selected_mode:
                    err.update({"pulled": [], "failed": []})
                return _with_mode_fields(err)
            finally:
                if (
                    not preserve_run_dir_for_recovery
                    and not (run_dir / "commit-intent.json").exists()
                    and _probe_app_lock(run_dir) == "free"
                ):
                    shutil.rmtree(run_dir, ignore_errors=True)
    except VolumeMismatchError:
        return {
            "ok": False,
            "code": "volume_mismatch",
            **base_ctx,
            "message": "当前路径挂载的是另一块同名外接盘，已停止拉取且未写入。",
        }
    except OSError as exc:
        if is_disk_disconnected_error(exc, root):
            return {
                "ok": False,
                "code": "disk_disconnected",
                **base_ctx,
                "message": "访问素材盘时连接断开，已停止拉取且未退回写本机。",
            }
        raise


def pull_album(
    *,
    album: str = DEFAULT_ALBUM,
    limit: int = DEFAULT_LIMIT,
    dry_run: bool = False,
    floor_bytes: int = DEFAULT_FLOOR_BYTES,
    media_root: Path | None = None,
    build_root: Path | None = None,
    launcher: HelperLauncher | None = None,
    free_bytes_fn: Callable[[Path], int | None] = disk_free_bytes,
    now_fn: Callable[[], datetime] = _now_local,
    on_before_ledger_write: Callable[[], None] | None = None,
) -> JsonRecord:
    if limit <= 0:
        return {"ok": False, "code": "invalid_argument", "message": "--limit 必须大于 0。"}
    if floor_bytes < 0:
        return {"ok": False, "code": "invalid_argument", "message": "--floor-bytes 不能为负数。"}
    return _pull_core(
        album=album,
        selected_items=None,
        source_label=album,
        limit=limit,
        dry_run=dry_run,
        inbox_subdir=None,
        floor_bytes=floor_bytes,
        local_disk_path=None,
        media_root=media_root,
        build_root=build_root,
        launcher=launcher,
        free_bytes_fn=free_bytes_fn,
        now_fn=now_fn,
        on_before_ledger_write=on_before_ledger_write,
        extra_volume_check=None,
    )


def pull_selected_assets(
    *,
    asset_items: list[JsonRecord],
    source_label: str = "phone_selected",
    inbox_subdir: str | None = None,
    floor_bytes: int = DEFAULT_FLOOR_BYTES,
    local_disk_path: Path | None = None,
    media_root: Path | None = None,
    build_root: Path | None = None,
    launcher: HelperLauncher | None = None,
    free_bytes_fn: Callable[[Path], int | None] = disk_free_bytes,
    now_fn: Callable[[], datetime] = _now_local,
    on_before_ledger_write: Callable[[], None] | None = None,
    extra_volume_check: Callable[[], None] | None = None,
) -> JsonRecord:
    """Pull an exact set of Photos localIdentifiers to the selected external disk."""
    if floor_bytes < 0:
        return {"ok": False, "code": "invalid_argument", "message": "空间底线不能为负数。"}
    if not isinstance(source_label, str) or not source_label.strip():
        return {"ok": False, "code": "invalid_argument", "message": "来源标识不能为空。"}

    normalized_items: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for raw in asset_items:
        if not isinstance(raw, dict):
            return {"ok": False, "code": "invalid_argument", "message": "待取项格式无效。"}
        lid = raw.get("localIdentifier")
        if not isinstance(lid, str) or not lid.strip():
            return {"ok": False, "code": "invalid_argument", "message": "待取项缺少有效的本地标识。"}
        if lid in seen_ids:
            continue
        seen_ids.add(lid)
        mod_val = raw.get("modificationDate")
        if mod_val is not None and not isinstance(mod_val, str):
            return {"ok": False, "code": "invalid_argument", "message": "待取项修改时间格式无效。"}
        normalized_items.append(
            {
                "localIdentifier": lid,
                "hasModificationDate": "modificationDate" in raw,
                "modificationDate": mod_val,
            }
        )

    if not normalized_items:
        return {
            "ok": True,
            "code": "nothing_new",
            "pulled": [],
            "already_pulled": [],
            "failed": [],
            "recovered": [],
            "message": "没有待取原片。",
        }

    return _pull_core(
        album=None,
        selected_items=normalized_items,
        source_label=source_label.strip(),
        limit=None,
        dry_run=False,
        inbox_subdir=inbox_subdir,
        floor_bytes=floor_bytes,
        local_disk_path=local_disk_path,
        media_root=media_root,
        build_root=build_root,
        launcher=launcher,
        free_bytes_fn=free_bytes_fn,
        now_fn=now_fn,
        on_before_ledger_write=on_before_ledger_write,
        extra_volume_check=extra_volume_check,
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="从 macOS 照片库指定相册只读拉取未取过的原片到制作台 inbox。"
    )
    parser.add_argument("--json", dest="top_json", action="store_true", help="输出结构化 JSON")
    sub = parser.add_subparsers(dest="command", required=True)

    p_build = sub.add_parser("build", help="编译并签名独立 PhotosAlbumExport.app")
    p_build.add_argument("--json", action="store_true", help="输出结构化 JSON")

    p_status = sub.add_parser("status", help="检查照片库授权状态与相册可见性")
    p_status.add_argument("--album", default=DEFAULT_ALBUM, help=f"相册名，默认「{DEFAULT_ALBUM}」")
    p_status.add_argument("--prompt", action="store_true", help="未决定授权时弹出系统授权框")
    p_status.add_argument("--json", action="store_true", help="输出结构化 JSON")

    p_pull = sub.add_parser("pull", help="拉取相册中尚未取过的原片和已修版本")
    p_pull.add_argument("--album", default=DEFAULT_ALBUM, help=f"相册名，默认「{DEFAULT_ALBUM}」")
    p_pull.add_argument("--limit", type=int, default=DEFAULT_LIMIT, help=f"单次最多取多少项，默认 {DEFAULT_LIMIT}")
    p_pull.add_argument("--dry-run", action="store_true", help="只列出待取计划，不导出不落盘")
    p_pull.add_argument("--floor-bytes", type=int, default=DEFAULT_FLOOR_BYTES, help="磁盘最低保留字节数，默认 8 GiB")
    p_pull.add_argument("--json", action="store_true", help="输出结构化 JSON")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    as_json = bool(getattr(args, "json", False) or getattr(args, "top_json", False))

    if args.command == "build":
        result = build_app()
    elif args.command == "status":
        result = check_status(album=args.album, prompt=args.prompt)
    elif args.command == "pull":
        result = pull_album(
            album=args.album,
            limit=args.limit,
            dry_run=args.dry_run,
            floor_bytes=args.floor_bytes,
        )
    else:
        result = {"ok": False, "code": "invalid_command", "message": "未知子命令。"}

    if as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(result.get("message") or ("完成。" if result.get("ok") else "失败。"))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())

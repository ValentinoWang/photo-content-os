#!/usr/bin/env python3
"""Same-volume copy-on-write cloning with safe streamed-copy fallback."""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT_DIR not in _sys.path:
    _sys.path.insert(0, _SCRIPTS_ROOT_DIR)

import ctypes
import errno
import os
import secrets
import sys
from pathlib import Path
from typing import Callable

from atomic_write import atomic_write_stream

CLONE_MIN_FREE_BYTES = 200 * 1024 * 1024
_FICLONE = 0x40049409
_UNSUPPORTED_ERRNOS = frozenset({
    errno.EXDEV,
    errno.ENOTSUP,
    errno.EOPNOTSUPP,
    errno.EINVAL,
    errno.ENOSYS,
})


def _same_device(source: Path, destination_dir: Path) -> bool:
    try:
        return os.stat(source).st_dev == os.stat(destination_dir).st_dev
    except OSError:
        return False


def can_same_device_clone(source: Path, destination_dir: Path) -> bool:
    """Return True when the platform and filesystem device allow trying a CoW clone."""
    if not (sys.platform == "darwin" or sys.platform.startswith("linux")):
        return False
    return _same_device(Path(source), Path(destination_dir))


def _try_clone(source: Path, destination: Path) -> None:
    """Invoke OS copy-on-write cloning (clonefile on macOS, FICLONE on Linux)."""
    src = Path(source)
    dst = Path(destination)
    if not _same_device(src, dst.parent):
        raise OSError(errno.EXDEV, "cross-device clone not supported")
    if sys.platform == "darwin":
        libc = ctypes.CDLL(None, use_errno=True)
        clonefile = libc.clonefile
        clonefile.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32]
        clonefile.restype = ctypes.c_int
        if clonefile(os.fsencode(src), os.fsencode(dst), 0) != 0:
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err), str(dst))
        return
    if sys.platform.startswith("linux"):
        import fcntl
        tmp = dst.with_name(f".{dst.name}.{secrets.token_hex(8)}.clone.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
        try:
            with os.fdopen(fd, "wb") as dst_handle:
                with src.open("rb") as src_handle:
                    fcntl.ioctl(dst_handle.fileno(), _FICLONE, src_handle.fileno())
                dst_handle.flush()
                os.fsync(dst_handle.fileno())
            os.replace(tmp, dst)
        except BaseException:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        return
    raise OSError(errno.ENOTSUP, "copy-on-write clone not supported")


def _fsync_file(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    except OSError as exc:
        if exc.errno != errno.EINVAL:
            raise
    finally:
        os.close(fd)


def clone_or_copy(
    source: Path,
    destination: Path,
    *,
    chunk_size: int = 1024 * 1024,
    before_copy_check: Callable[[int], None] | None = None,
) -> str:
    """Write ``source`` to ``destination`` via CoW clone when supported, else stream-copy.

    Returns ``"cloned"`` or ``"copied"``.
    """
    src = Path(source)
    dst = Path(destination)
    if _same_device(src, dst.parent):
        try:
            _try_clone(src, dst)
            _fsync_file(dst)
            return "cloned"
        except OSError as exc:
            if exc.errno not in _UNSUPPORTED_ERRNOS:
                raise
            try:
                dst.unlink(missing_ok=True)
            except OSError:
                pass

    source_size = src.stat().st_size
    if before_copy_check is not None:
        before_copy_check(source_size)
    with src.open("rb") as src_handle:
        with atomic_write_stream(dst, binary=True) as dst_handle:
            while chunk := src_handle.read(chunk_size):
                dst_handle.write(chunk)
    return "copied"

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonValue



def _atomic_temp_path(path: Path, *, hidden_temp: bool) -> Path:
    if hidden_temp:
        return path.with_name(f".{path.name}.tmp")
    return path.with_suffix(f"{path.suffix}.tmp")


def write_json_atomic(
    path: Path,
    data: JsonValue | Callable[[], JsonValue],
    *,
    sort_keys: bool = False,
    hidden_temp: bool = False,
    trailing_newline: bool = True,
    ensure_ascii: bool = False,
    indent: int | None = 2,
    allow_nan: bool = True,
    atomic: bool = True,
    random_temp: bool = False,
    temp_prefix: str | None = None,
    temp_suffix: str = '',
    temp_path: Path | None = None,
    fsync: bool = False,
    cleanup: str = 'never',
    ignore_cleanup_errors: bool = False,
    create_parent: bool = True,
    mode: int | None = None,
    encoding: str | None = 'utf-8',
    newline: str | None = None,
    data_factory: bool = False,
) -> None:
    """Write JSON atomically: mkdir + temp file + os.replace.

    Skeleton taken from edit_backends/handoff_pack.py's write_json(). That
    function always passes sort_keys=True; this shared version defaults to
    False (most JSON writers in this codebase do not sort keys) and leaves
    it to each caller to pass what its own current output already does.
    """
    def write(handle):
        json.dump(data() if data_factory else data, handle, ensure_ascii=ensure_ascii, indent=indent, sort_keys=sort_keys, allow_nan=allow_nan)
        if trailing_newline:
            handle.write("\n")
    _write_content(path, write, binary=False, atomic=atomic, hidden_temp=hidden_temp,
                   random_temp=random_temp, temp_prefix=temp_prefix, temp_suffix=temp_suffix,
                   temp_path=temp_path, fsync=fsync, cleanup=cleanup,
                   ignore_cleanup_errors=ignore_cleanup_errors, create_parent=create_parent,
                   mode=mode, encoding=encoding, newline=newline)


def _write_content(path, writer, *, binary, atomic=True, hidden_temp=False,
                   random_temp=False, temp_prefix=None, temp_suffix='', temp_path=None,
                   fsync=False, cleanup='never', ignore_cleanup_errors=False,
                   create_parent=True, mode=None, encoding='utf-8', newline=None):
    if cleanup not in {'never', 'always', 'error', 'write_error', 'replace_error'}:
        raise ValueError('invalid cleanup policy')
    if create_parent:
        path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    phase = 'write'
    try:
        if atomic and random_temp:
            fd, name = tempfile.mkstemp(dir=path.parent, prefix=temp_prefix, suffix=temp_suffix)
            temporary = Path(name)
            try:
                if mode is not None:
                    os.fchmod(fd, mode)
                handle = os.fdopen(fd, 'wb' if binary else 'w', **({} if binary else {'encoding': encoding, 'newline': newline}))
            except BaseException:
                os.close(fd)
                raise
        else:
            temporary = (temp_path or _atomic_temp_path(path, hidden_temp=hidden_temp)) if atomic else path
            handle = temporary.open('wb' if binary else 'w', **({} if binary else {'encoding': encoding, 'newline': newline}))
            if mode is not None:
                try:
                    os.fchmod(handle.fileno(), mode)
                except BaseException:
                    handle.close()
                    raise
        with handle:
            writer(handle)
            if fsync:
                handle.flush()
                os.fsync(handle.fileno())
        phase = 'replace'
        if atomic:
            os.replace(temporary, path)
        phase = 'done'
    finally:
        should_clean = atomic and temporary is not None and (cleanup == 'always' or
                       (cleanup == 'error' and phase != 'done') or
                       (cleanup == 'write_error' and phase == 'write') or
                       (cleanup == 'replace_error' and phase == 'replace'))
        if should_clean:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                if not ignore_cleanup_errors:
                    raise


def write_text_atomic(path: Path, text: str | Callable[[], str], **options) -> None:
    _write_content(path, lambda handle: handle.write(text() if callable(text) else text), binary=False, **options)


def write_bytes_atomic(path: Path, data: bytes, **options) -> None:
    _write_content(path, lambda handle: handle.write(data), binary=True, **options)




def atomic_write_text(path: Path, text: str, *, encoding='utf-8', newline=None) -> None:
    """Publish text while preserving the destination's link and permissions."""
    with atomic_write_stream(path, encoding=encoding, newline=newline) as handle:
        handle.write(text)


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Publish a complete binary value atomically."""
    with atomic_write_stream(path, binary=True) as handle:
        handle.write(data)


from contextlib import contextmanager
import secrets
import stat


@contextmanager
def atomic_write_stream(path: Path, *, binary=False, encoding='utf-8', newline=None):
    """Publish a stream only after its contents have been flushed and synced."""
    destination = Path(path).resolve()
    try:
        mode = stat.S_IMODE(destination.stat().st_mode)
    except FileNotFoundError:
        mode = None

    # O_EXCL ensures that every writer owns its staging file; 0666 lets the
    # operating system apply the current umask without changing global state.
    while True:
        temporary = destination.with_name(f'.{destination.name}.{secrets.token_hex(16)}.tmp')
        try:
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
            break
        except FileExistsError:
            continue
    try:
        try:
            handle = os.fdopen(fd, 'wb' if binary else 'w', **({} if binary else {'encoding': encoding, 'newline': newline}))
        except BaseException:
            os.close(fd)
            raise
        with handle:
            yield handle
            handle.flush()
            if mode is not None:
                os.fchmod(handle.fileno(), mode)
            os.fsync(handle.fileno())
        os.replace(temporary, destination)
    except BaseException:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            # Cleanup must not conceal the error that prevented publication.
            pass
        raise


@contextmanager
def atomic_write_log_stream(path: Path):
    """Publish diagnostics even when the operation writing them fails."""
    import sys

    destination = Path(path).resolve()
    try:
        mode = stat.S_IMODE(destination.stat().st_mode)
    except FileNotFoundError:
        mode = None
    while True:
        temporary = destination.with_name(f'.{destination.name}.{secrets.token_hex(16)}.tmp')
        try:
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
            break
        except FileExistsError:
            continue
    try:
        try:
            handle = os.fdopen(fd, 'w')
        except BaseException:
            os.close(fd)
            raise
        try:
            yield handle
        finally:
            active_error = sys.exc_info()[0] is not None
            try:
                with handle:
                    handle.flush()
                    if mode is not None:
                        os.fchmod(handle.fileno(), mode)
                    os.fsync(handle.fileno())
                os.replace(temporary, destination)
            except OSError:
                if not active_error:
                    raise
    finally:
        active_error = sys.exc_info()[0] is not None
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            if not active_error:
                raise

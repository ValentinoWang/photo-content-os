"""Local directory grants. Only a short-lived opaque reference crosses pages."""
from __future__ import annotations

import errno
import os
import secrets
import stat
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from time import monotonic

from scripts.runtime_paths import local_media_root
from studio._project_paths import read_json
from studio.desk.sessions import DeskError
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Literal, NotRequired, TypedDict

    class FolderChoice(TypedDict):
        cancelled: bool
        folderRef: NotRequired[str]
        workspaceLabel: NotRequired[str]
        sourceMode: NotRequired[Literal["workspace", "selection"]]



class FolderError(DeskError):
    def __init__(self, message='文件夹有变化，请重新选择。', *, permission=False):
        super().__init__(403, 'folder_denied', message)
        self.permission = permission


def _read_error(exc):
    if isinstance(exc, PermissionError):
        return FolderError('没有读取这个文件夹的权限。', permission=True)
    if isinstance(exc, FileNotFoundError) or exc.errno in {
        errno.EIO, errno.ENXIO, errno.ENODEV, errno.ESTALE, errno.ENOTCONN,
    }:
        return FolderError('文件夹读不到，盘可能拔掉了。请接好后重新选择。')
    return FolderError('文件夹读不到，请重新选择。')


def _choose_directory() -> Path | None:
    # The Studio host is a Mac. Do not launch a GUI from the HTTP worker thread.
    script = """
    try
        return POSIX path of (choose folder with prompt "选一个素材文件夹")
    on error number -128
        return ""
    end try
    """
    try:
        result = subprocess.run(['/usr/bin/osascript', '-e', script], check=True,
                                capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
        raise FolderError('没能打开文件夹选择窗口，请再试一次。') from exc
    value = result.stdout.removesuffix('\n')
    return Path(value) if value else None


@dataclass(frozen=True)
class _Folder:
    path: Path
    device: int
    inode: int
    label: str
    mode: Literal["workspace", "selection"]
    external: bool


def _check_scope(path: Path, state_dir: Path):
    home = Path.home().resolve()
    protected = (state_dir, (home / '.photo-content-os').resolve(), home / 'Library',
                 Path('/System'), Path('/Library'), Path('/Applications'), Path('/usr'),
                 Path('/etc'), Path('/private/etc'), Path('/bin'), Path('/sbin'),
                 Path('/dev'), Path('/proc'), Path('/sys'), Path('/boot'), Path('/var/lib'),
                 Path('/private/var/db'), Path('/private/var/root'))
    if (path.is_mount() or path.parent == Path('/Volumes')
            or path in (home, Path('/Volumes'), Path('/private'), Path('/private/var'), Path('/var'))
            or path in home.parents or path in state_dir.parents
            or any(path.is_relative_to(base) for base in protected)):
        raise FolderError('这个范围太大，选里面的一个文件夹。')


def _inspect(path: Path, state_dir: Path) -> _Folder:
    try:
        if not path.is_absolute():
            raise FolderError()
        link = path.is_symlink()
        path = path.resolve(strict=True)
        _check_scope(path, state_dir)
        if link:
            raise FolderError('请选择原文件夹。')
        root = local_media_root()
        if path == root:
            raise FolderError('这个范围太大，选里面的一个文件夹。')
        external = root not in path.parents
        info = path.stat()
        with os.scandir(path) as entries:
            next(entries, None)
        marker = path / 'project-manifest.json'
        try:
            marker_info = marker.lstat()
        except FileNotFoundError:
            # A missing volume must not be mistaken for a missing manifest.
            if not os.path.samestat(info, path.stat()):
                raise FolderError()
            return _Folder(path, info.st_dev, info.st_ino, path.name, 'selection', external)
        if external:
            raise FolderError('这个工程文件夹不在「照片筛选」里，先搬进去再连接。')
        if not stat.S_ISREG(marker_info.st_mode):
            raise FolderError('工程文件读不到，请检查后再连接。')
        saved = read_json(marker)
        title = saved.get('title') if isinstance(saved, dict) else None
        if not isinstance(title, str) or not title.strip() or '/' in title or '\\' in title:
            raise FolderError('工程名称读不到，请检查后再连接。')
        return _Folder(path, info.st_dev, info.st_ino, title.strip(), 'workspace', False)
    except OSError as exc:
        raise _read_error(exc) from exc
    except (RuntimeError, ValueError) as exc:
        # read_json wraps filesystem errors in ProjectStoreError.
        cause = exc.__cause__ or exc.__context__
        if isinstance(cause, OSError):
            raise _read_error(cause) from exc
        raise FolderError('文件夹或工程文件读不到，请检查后再选。') from exc


class _Grants:
    def __init__(self):
        self.lock = threading.Lock()
        self.entries = {}

    def issue(self, folder):
        with self.lock:
            now = monotonic()
            self.entries = {k: v for k, v in self.entries.items() if v[0] > now}
            if len(self.entries) >= 128:
                self.entries.pop(next(iter(self.entries)))
            ref = secrets.token_urlsafe(32)
            self.entries[ref] = (now + 300, folder)
            return ref

    def get(self, ref):
        with self.lock:
            entry = self.entries.get(ref)
            if not entry or entry[0] <= monotonic():
                raise FolderError('上次的选择已失效，请重新选择文件夹。')
            return entry[1]


def _grants(app):
    return vars(app).setdefault('_folder_grants', _Grants())


def pick_folder(app, dropped_path: str | None = None) -> FolderChoice:
    path = _choose_directory() if dropped_path is None else Path(dropped_path)
    if path is None:
        return {'cancelled': True}
    folder = _inspect(path, app.store.state_dir)
    return {'cancelled': False, 'folderRef': _grants(app).issue(folder),
            'workspaceLabel': folder.label, 'sourceMode': folder.mode}


def _resolve(app, ref: str) -> _Folder:
    folder = _grants(app).get(ref)
    if _inspect(folder.path, app.store.state_dir) != folder:
        raise FolderError()
    return folder


def resolve_folder(app, folder_ref: str) -> Path:
    """F01 resolves the same grant locally, without another path from the client."""
    return _resolve(app, folder_ref).path

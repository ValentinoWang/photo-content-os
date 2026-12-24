"""Studio owns the in-memory browser grant. Agent files never carry that grant."""
from __future__ import annotations

import re
import secrets
import stat
from contextlib import contextmanager
from http.cookies import CookieError, SimpleCookie
from pathlib import Path
from threading import Lock
from time import monotonic
from urllib.parse import urlsplit

from scripts.media import write_text_atomic
from studio.project_store import _lock_file, _unlock_file


class DeskError(Exception):
    def __init__(self, status: int, code: str, message: str):
        self.status, self.code = status, code
        super().__init__(message)


def _denied():
    return DeskError(403, "browser_required", "请在本机工作台中确认。")


@contextmanager
def _locked(path: Path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a+b") as handle:
        _lock_file(handle)
        try:
            yield
        finally:
            _unlock_file(handle)


class _Sessions:
    def __init__(self, state_dir, url):
        self.state_dir = Path(state_dir).expanduser().resolve()
        self.origin = url.rstrip("/")
        parsed = urlsplit(self.origin)
        if (parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
                or parsed.username is not None or parsed.path or parsed.query or parsed.fragment):
            raise _denied()
        self.host = parsed.netloc
        self._name = f"studio_{parsed.port or 80}"
        self._lock = Lock()
        self._ticket = secrets.token_urlsafe(32)
        self._deadline = monotonic() + 120
        self._cookie = None
        self._grant = object()

    @property
    def link(self):
        return self.origin + "/_studio/session#" + (self._ticket or "")

    def exchange(self, ticket: str) -> str:
        with self._lock:
            if (not self._ticket or monotonic() >= self._deadline or not ticket.isascii()
                    or not secrets.compare_digest(self._ticket, ticket)):
                raise _denied()
            self._ticket = None
            self._cookie = secrets.token_urlsafe(32)
            self._deadline = monotonic() + 86400
            return f"{self._name}={self._cookie}; Path=/; HttpOnly; SameSite=Strict"

    def browser(self, headers):
        """Resolve each decision from server request headers, never a JSON actor."""
        if headers.get("Host") != self.host or headers.get("Origin") != self.origin:
            raise _denied()
        try:
            cookie = SimpleCookie(headers.get("Cookie", ""))[self._name].value
        except (CookieError, KeyError):
            raise _denied() from None
        if not cookie.isascii() or not self._cookie or not secrets.compare_digest(cookie, self._cookie):
            raise _denied()
        self.require_browser(self._grant)
        return self._grant

    def require_browser(self, actor):
        if actor is not self._grant or self._cookie is None or monotonic() >= self._deadline:
            raise _denied()

    def verify_agent(self, identity: str, token: str) -> bool:
        """Check an existing identity without provisioning a new one on a miss."""
        if not isinstance(token, str) or not token.isascii() or not token:
            return False
        stored = self.agent_token(identity, provision=False)
        return bool(stored) and secrets.compare_digest(stored, token)

    def agent_token(self, identity: str, *, provision=True) -> str:
        """Provision a local agent explicitly. Never rotate on a read failure."""
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", identity):
            raise ValueError("无法识别请求方。")
        path = self.state_dir / "agents" / (identity + ".token")
        try:
            with _locked(path):
                try:
                    info = path.lstat()
                except FileNotFoundError:
                    if not provision:
                        return ""
                    token = secrets.token_urlsafe(32)
                    write_text_atomic(path, token, mode=0o600, random_temp=True,
                                      cleanup="always", fsync=True)
                    return token
                if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600:
                    raise PermissionError("凭据权限异常。")
                token = path.read_text(encoding="ascii")
                if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
                    raise ValueError("凭据内容损坏。")
                return token
        except (OSError, ValueError) as exc:
            raise DeskError(503, "credential_unreadable", "无法读取本机凭据。") from exc


def issue_session(state_dir: Path, url: str) -> _Sessions:
    return _Sessions(state_dir, url)

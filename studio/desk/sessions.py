"""Studio owns the in-memory browser grant. Agent files never carry that grant."""
from __future__ import annotations

import re
import secrets
import stat
import sys
from contextlib import contextmanager
from http.cookies import CookieError, SimpleCookie
from pathlib import Path
from threading import Lock
from time import monotonic
from urllib.parse import urlsplit

from scripts.atomic_write import write_json_atomic
from scripts.media import read_json_object, utc_now_iso, write_text_atomic
from studio.project_store import _lock_file, _unlock_file

REVOKED_ERROR_MESSAGE = "这个助手的权限已经撤掉了。要接着用，请在制作台「设置 › AI 助手」里点「重新允许」。"
_AGENT_USED_THROTTLE_SECONDS = 60.0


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
        self._tickets = {}
        self._grants = {}
        self._agent_used_at = {}
        self._last_open = None
        self._ticket = None

    def _issue(self):
        now = monotonic()
        self._tickets = {key: end for key, end in self._tickets.items() if end > now}
        ticket = secrets.token_urlsafe(32)
        self._tickets[ticket] = now + 120
        return ticket

    @property
    def link(self):
        with self._lock:
            if self._ticket is None:
                self._ticket = self._issue()
            ticket = self._ticket if self._ticket in self._tickets else ""
            return self.origin + "/_studio/session#" + ticket

    def open_browser(self, opener):
        """Only the Studio process receives the URL. Coalesce concurrent requests."""
        with self._lock:
            now = monotonic()
            if self._last_open is not None and now - self._last_open < 1:
                return
            self._last_open = now
            ticket = self._issue()
            link = self.origin + "/_studio/session#" + ticket
        try:
            opener(link)
        except (OSError, RuntimeError):
            with self._lock:
                self._tickets.pop(ticket, None)
                if self._last_open == now:
                    self._last_open = None
            raise DeskError(503, "browser_unavailable", "无法打开本机浏览器。") from None

    def exchange(self, ticket: str) -> str:
        with self._lock:
            now = monotonic()
            if not isinstance(ticket, str) or self._tickets.pop(ticket, 0) <= now:
                raise _denied()
            cookie = secrets.token_urlsafe(32)
            if len(self._grants) >= 4:
                del self._grants[next(iter(self._grants))]
            self._grants[cookie] = (object(), now + 86400)
            return f"{self._name}={cookie}; Path=/; HttpOnly; SameSite=Strict"

    def browser(self, headers):
        """Resolve each decision from server request headers, never a JSON actor."""
        if headers.get("Host") != self.host or headers.get("Origin") != self.origin:
            raise _denied()
        try:
            cookie = SimpleCookie(headers.get("Cookie", ""))[self._name].value
        except (CookieError, KeyError):
            raise _denied() from None
        with self._lock:
            now = monotonic()
            grant = self._grants.get(cookie)
            if not grant or now >= grant[1]:
                raise _denied()
            self._grants[cookie] = (grant[0], now + 86400)
            return grant[0]

    def require_browser(self, actor):
        with self._lock:
            if not any(actor is grant and monotonic() < end for grant, end in self._grants.values()):
                raise _denied()

    def _record_agent_used(self, identity: str) -> None:
        now = monotonic()
        with self._lock:
            prev = self._agent_used_at.get(identity)
            if prev is not None and now - prev < _AGENT_USED_THROTTLE_SECONDS:
                return
            self._agent_used_at[identity] = now
        meta_path = self.state_dir / "agents" / f"{identity}.meta.json"
        try:
            with _locked(meta_path):
                write_json_atomic(
                    meta_path,
                    {"lastUsedAt": utc_now_iso()},
                    sort_keys=True,
                    mode=None if sys.platform == "win32" else 0o600,
                    fsync=True,
                    random_temp=True,
                    cleanup="always",
                )
        except (OSError, ValueError):
            # Recording usage must never block a valid agent request.
            pass

    def verify_agent(self, identity: str, token: str) -> bool:
        """Check an existing identity without provisioning a new one on a miss."""
        if not isinstance(token, str) or not token.isascii() or not token:
            return False
        stored = self.agent_token(identity, provision=False)
        ok = bool(stored) and secrets.compare_digest(stored, token)
        if ok:
            self._record_agent_used(identity)
        return ok

    def agent_token(self, identity: str, *, provision=True) -> str:
        return agent_token(self.state_dir, identity, provision=provision)


def _revoked_path(state_dir: Path) -> Path:
    return Path(state_dir).expanduser().resolve() / "agents" / "revoked.json"


def _read_revoked_unlocked(ledger: Path) -> dict[str, str]:
    try:
        info = ledger.lstat()
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise DeskError(503, "revocation_unreadable", "无法读取已撤掉的助手名单。") from exc
    if not stat.S_ISREG(info.st_mode):
        raise DeskError(503, "revocation_unreadable", "无法读取已撤掉的助手名单。")
    try:
        loaded = read_json_object(ledger, error=ValueError)
        if not all(isinstance(k, str) and isinstance(v, str) for k, v in loaded.items()):
            raise ValueError("invalid revocation ledger entry")
        return dict(loaded)
    except (OSError, ValueError) as exc:
        raise DeskError(503, "revocation_unreadable", "无法读取已撤掉的助手名单。") from exc


def read_revoked(state_dir: Path) -> dict[str, str]:
    ledger = _revoked_path(state_dir)
    with _locked(ledger):
        return _read_revoked_unlocked(ledger)


def agent_token(state_dir: Path, identity: str, *, provision=True) -> str:
    """Provision a local agent explicitly. Never rotate on a read failure."""
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", identity):
        raise ValueError("无法识别请求方。")
    agents_dir = Path(state_dir).expanduser().resolve() / "agents"
    ledger = agents_dir / "revoked.json"
    path = agents_dir / (identity + ".token")
    try:
        # Always lock revoked.json before <id>.token to avoid deadlocks with revoke/allow.
        with _locked(ledger), _locked(path):
            if provision:
                if identity in _read_revoked_unlocked(ledger):
                    raise DeskError(403, "agent_revoked", REVOKED_ERROR_MESSAGE)
            try:
                info = path.lstat()
            except FileNotFoundError:
                if not provision:
                    return ""
                token = secrets.token_urlsafe(32)
                write_text_atomic(path, token, mode=None if sys.platform == "win32" else 0o600, random_temp=True,
                                  cleanup="always", fsync=True)
                return token
            if not stat.S_ISREG(info.st_mode) or (sys.platform != "win32" and stat.S_IMODE(info.st_mode) != 0o600):
                raise PermissionError("凭据权限异常。")
            if not provision and identity in _read_revoked_unlocked(ledger):
                return ""
            token = path.read_text(encoding="ascii")
            if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
                raise ValueError("凭据内容损坏。")
            return token
    except DeskError:
        raise
    except (OSError, ValueError) as exc:
        raise DeskError(503, "credential_unreadable", "无法读取本机凭据。") from exc


def issue_session(state_dir: Path, url: str) -> _Sessions:
    return _Sessions(state_dir, url)

"""Test helper for Studio browser-session headers and 428 approval replay."""
from __future__ import annotations

import http.client
import json
from weakref import WeakKeyDictionary

from studio.desk.sessions import issue_session

_COOKIES: WeakKeyDictionary[object, tuple[str, str]] = WeakKeyDictionary()


def ensure_session(server, app=None):
    session = getattr(server, "desk_sessions", None)
    if session is None:
        if app is None:
            raise RuntimeError("server lacks desk_sessions and no app was provided")
        app.server = server
        origin = f"http://127.0.0.1:{server.server_port}"
        session = server.desk_sessions = issue_session(app.store.state_dir, origin)
    return session


def session_cookie(server, app=None) -> tuple[str, str]:
    cached = _COOKIES.get(server)
    if cached is not None:
        return cached
    session = ensure_session(server, app=app)
    cookie = session.exchange(session.link.split("#")[1]).split(";")[0]
    pair = (cookie, session.origin)
    _COOKIES[server] = pair
    return pair


def browser_headers(server, *, csrf: str | None = None, headers: dict | None = None, app=None) -> dict[str, str]:
    cookie, origin = session_cookie(server, app=app)
    merged = {"Cookie": cookie, "Origin": origin}
    if csrf:
        merged["X-Content-OS-CSRF"] = csrf
    if headers:
        merged.update(headers)
    return merged


def approve_ask(server, ask_id: str, csrf: str, *, app=None) -> tuple[int, dict]:
    cookie, origin = session_cookie(server, app=app)
    host = f"127.0.0.1:{server.server_port}"
    conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
    try:
        payload = json.dumps({"askId": ask_id, "decision": "approve"}).encode("utf-8")
        conn.request(
            "POST",
            "/api/desk/run/asks.decide",
            payload,
            {
                "Host": host,
                "Origin": origin,
                "Cookie": cookie,
                "X-Content-OS-CSRF": csrf,
                "Content-Type": "application/json",
            },
        )
        resp = conn.getresponse()
        raw = resp.read()
        return resp.status, json.loads(raw)
    finally:
        conn.close()

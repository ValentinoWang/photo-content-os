"""B05. All requests, clocks, secrets and provider receipts are local to a test."""
import logging
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Barrier, Thread
from urllib.parse import urlsplit

import pytest

from scripts import launch_studio
from studio.desk import approvals
from studio.desk.approvals import decide_once, request_ask
from studio.desk.sessions import DeskError, issue_session


QUOTE = dict(actor="agent-a", op="select", targets=["clip"], digest="abc",
             revision=1, key="one", calls=2, cap=1.2)


def test_ready_exchanges_link_once_without_logging(tmp_path, monkeypatch, caplog, capsys):
    links = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    host = f"127.0.0.1:{server.server_port}"
    origin = "http://" + host

    def serve(**kwargs):
        kwargs["on_ready"](origin + "/")
        return server

    def run(**kwargs):
        thread = Thread(target=ThreadingHTTPServer.serve_forever, args=(server, 0.01))
        thread.start()
        try:
            url = urlsplit(links[0])
            assert url.fragment and not url.query
            with closing(HTTPConnection(host, timeout=3)) as client:
                client.request("GET", url.path)
                page = client.getresponse()
                assert page.status == 200 and b"location.hash" in page.read()

            def exchange(source):
                with closing(HTTPConnection(host, timeout=3)) as client:
                    client.request("POST", url.path, url.fragment, {"Origin": source})
                    response = client.getresponse()
                    response.read()
                    return response.status, response.getheader("Set-Cookie")

            assert exchange("http://localhost:1") == (403, None)
            status, cookie = exchange(origin)
            assert status == 204 and "HttpOnly" in cookie and "SameSite=Strict" in cookie
            assert exchange(origin) == (403, None)
            headers = {"Host": host, "Origin": origin, "Cookie": cookie.split(";")[0]}
            assert server.desk_sessions.browser(headers)
            with pytest.raises(DeskError):
                server.desk_sessions.browser({**headers, "Origin": origin + "0"})
            logs = caplog.text + "".join(capsys.readouterr())
            assert f"Local state: {tmp_path}" in logs
            assert url.fragment not in logs and headers["Cookie"].split("=")[1] not in logs
        finally:
            server.shutdown()
            thread.join()

    caplog.set_level(logging.INFO)
    monkeypatch.setattr(server, "serve_forever", run)
    monkeypatch.setattr(launch_studio, "serve", serve)
    monkeypatch.setattr(launch_studio, "configure_logging", lambda: None)
    monkeypatch.setattr(launch_studio, "_open_local", links.append)
    monkeypatch.setattr(sys, "argv", ["studio", "--state-dir", str(tmp_path)])
    assert launch_studio.main() == 0


@pytest.fixture
def desk(tmp_path):
    return issue_session(tmp_path, "http://127.0.0.1:8765/")


def browser(desk):
    cookie = desk.exchange(urlsplit(desk.link).fragment)
    return desk.browser({"Host": "127.0.0.1:8765", "Origin": "http://127.0.0.1:8765",
                         "Cookie": cookie.split(";")[0]})


def test_only_browser_can_sign_and_agent_files_are_private(tmp_path, desk):
    credentials = [desk.agent_token(name) for name in ("agent-a", "agent-b")]
    assert credentials[0] != credentials[1]
    assert desk.verify_agent("agent-a", credentials[0])
    assert not desk.verify_agent("agent-b", credentials[0])
    assert not desk.verify_agent("unregistered", credentials[0])
    files = list(tmp_path.rglob("*.token"))
    assert len(files) == 2
    if sys.platform != "win32":
        assert all(path.stat().st_mode & 0o777 == 0o600 for path in files)
    assert desk.agent_token("agent-a") == credentials[0]
    ask = request_ask(tmp_path, **QUOTE, confirmed=True)
    assert ask["state"] == "pending"
    for actor in [*credentials, {"confirmed": True, "actor": "browser"}, "browser", None]:
        with pytest.raises(DeskError) as caught:
            decide_once(desk, ask["askId"], actor=actor, decision="approve",
                        current=lambda: QUOTE, execute=pytest.fail)
        assert (caught.value.status, caught.value.code) == (403, "browser_required")
    files[0].write_bytes(b"\xff")
    with pytest.raises(DeskError) as caught:
        for name in ("agent-a", "agent-b"):
            desk.agent_token(name)
    assert caught.value.__cause__ and files[0].read_bytes() == b"\xff"


def test_unreadable_intent_never_recreates_pending_ask(tmp_path, desk):
    ask = request_ask(tmp_path, **QUOTE)
    actor = browser(desk)
    pending = decide_once(desk, ask["askId"], actor=actor, decision="approve",
                          current=lambda: QUOTE, execute=lambda _: {"charged": "unknown"})
    assert pending["state"] == "charge_unknown"
    record = next(tmp_path.rglob("*.json"))
    record.write_bytes(b"{")
    with pytest.raises(DeskError) as caught:
        request_ask(tmp_path, **QUOTE)
    assert caught.value.__cause__ and record.read_bytes() == b"{"
    with pytest.raises(DeskError) as caught:
        decide_once(desk, ask["askId"], actor=actor, decision="approve",
                    current=lambda: QUOTE, execute=pytest.fail)
    assert caught.value.code == "ask_unreadable"


@pytest.mark.parametrize("change", [
    {"digest": "other"}, {"revision": 2}, {"calls": 3}, {"cap": 1.21},
    {"targets": ["other"]}, {"op": "delete"}, {"key": "two"}, {"actor": "agent-b"},
])
def test_studio_rechecks_before_execution(tmp_path, desk, change):
    ask = request_ask(tmp_path, **QUOTE)
    with pytest.raises(DeskError) as caught:
        decide_once(desk, ask["askId"], actor=browser(desk), decision="approve",
                    current=lambda: {**QUOTE, **change}, execute=pytest.fail)
    assert (caught.value.status, caught.value.code) == (409, "ask_changed")
    assert request_ask(tmp_path, **QUOTE) == ask


def test_list_asks_keeps_good_rows_and_marks_expiry(tmp_path, monkeypatch):
    from scripts.atomic_write import write_text_atomic

    monkeypatch.setattr(approvals, "_now", lambda: 10)
    first = request_ask(tmp_path, **QUOTE, expiresAt=12)
    second = request_ask(tmp_path, **dict(QUOTE, key="two"))
    write_text_atomic(tmp_path / "asks" / "bad.json", "{")
    monkeypatch.setattr(approvals, "_now", lambda: 12)
    rows = {row["askId"]: row for row in approvals.list_asks(tmp_path)}
    assert rows["bad"]["state"] == "unreadable"
    assert rows[first["askId"]]["state"] == "expired"
    item = rows[second["askId"]]
    assert item["state"] == "pending"
    assert all(item[name] == QUOTE[name] for name in ("actor", "op", "targets", "calls", "cap"))
    assert "key" not in item and "digest" not in item


def test_deadline_and_refusal_are_final(tmp_path, desk, monkeypatch):
    now = 1800000000
    monkeypatch.setattr(approvals, "_now", lambda: now)
    args = dict(actor=browser(desk), current=lambda: QUOTE, execute=pytest.fail)
    ask = request_ask(tmp_path, **QUOTE, expiresAt=now + 90000)
    now += 86400
    with pytest.raises(DeskError) as caught:
        decide_once(desk, ask["askId"], decision="approve", **args)
    assert (caught.value.status, caught.value.code) == (410, "expired")
    second = request_ask(tmp_path, **dict(QUOTE, key="second"), expiresAt=now + 1)
    now += 1
    with pytest.raises(DeskError) as caught:
        decide_once(desk, second["askId"], decision="approve", **args)
    assert caught.value.code == "expired"
    third = request_ask(tmp_path, **dict(QUOTE, key="third"))
    for decision in ("reject", "approve"):
        result = decide_once(desk, third["askId"], decision=decision, **args)
        assert result == dict(third, state="rejected")


def test_double_click_returns_one_durable_receipt(tmp_path, desk):
    ask = request_ask(tmp_path, **QUOTE)
    with pytest.raises(DeskError) as caught:
        request_ask(tmp_path, **dict(QUOTE, cap=9))
    assert caught.value.code == "ask_changed"
    actor = browser(desk)
    calls = []
    barrier = Barrier(2)

    def execute(execution_id):
        calls.append(execution_id)
        return {"charged": 1.2}

    def click(_):
        barrier.wait(timeout=5)
        return decide_once(desk, ask["askId"], actor=actor, decision="approve",
                           current=lambda: QUOTE, execute=execute)

    with ThreadPoolExecutor(2) as pool:
        first, second = pool.map(click, range(2))
    assert calls == [first["executionId"]]
    assert first == second == request_ask(tmp_path, **QUOTE)
    assert first["receipt"] == {"charged": 1.2} and first["state"] == "completed"


@pytest.mark.parametrize("failure", [SystemExit, TimeoutError])
def test_uncertain_charge_only_reconciles_after_restart(tmp_path, desk, failure):
    ask = request_ask(tmp_path, **QUOTE)
    calls = []

    def interrupt(execution_id):
        calls.append(execution_id)
        raise failure()

    args = dict(decision="approve", current=lambda: QUOTE)
    with pytest.raises(failure):
        decide_once(desk, ask["askId"], actor=browser(desk), execute=interrupt, **args)
    restarted = issue_session(tmp_path, "http://127.0.0.1:8765/")
    args.update(actor=browser(restarted), execute=pytest.fail)
    pending = decide_once(restarted, ask["askId"], **args)
    assert pending["state"] == "charge_unknown" and calls == [pending["executionId"]]
    receipt = {"charged": 1.2}
    result = decide_once(restarted, ask["askId"], reconcile={calls[0]: receipt}.__getitem__, **args)
    assert result == request_ask(tmp_path, **QUOTE) == dict(pending, state="completed", receipt=receipt)


def test_reconnect_keeps_four_independent_grants(tmp_path, monkeypatch):
    from studio.desk import sessions
    now = 0
    monkeypatch.setattr(sessions, "monotonic", lambda: now)
    desk = issue_session(tmp_path, "http://127.0.0.1:8765")
    opened, grants = [], []
    for now in range(5):
        desk.open_browser(opened.append)
        desk.open_browser(opened.append)
        assert len(opened) == now + 1
        ticket = urlsplit(opened[-1]).fragment
        cookie = desk.exchange(ticket)
        with pytest.raises(DeskError):
            desk.exchange(ticket)
        headers = {"Host": desk.host, "Origin": desk.origin, "Cookie": cookie.split(";")[0]}
        grants.append((headers, desk.browser(headers)))
        for before, grant in grants[-4:]:
            assert desk.browser(before) is grant
    with pytest.raises(DeskError):
        desk.require_browser(grants[0][1])
    # Sliding expiry: the last loop iteration (now=4) touched grants[1..4], so refresh only grants[-1] before 86404.
    now = 86403
    assert desk.browser(grants[-1][0]) is grants[-1][1]
    now = 86404
    with pytest.raises(DeskError):
        desk.browser(grants[1][0])
    desk.require_browser(grants[-1][1])


def test_windows_persists_ask_and_reads_agent_without_posix_modes(tmp_path, desk, monkeypatch):
    import os
    original = os.open

    def files_only(path, *args, **kwargs):
        if os.path.isdir(path):
            raise PermissionError
        return original(path, *args, **kwargs)

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(os, "open", files_only)
    monkeypatch.delattr(os, "fchmod", raising=False)
    token = desk.agent_token("local")
    next(tmp_path.rglob("*.token")).chmod(0o666)
    assert desk.verify_agent("local", token)
    ask = request_ask(tmp_path, **QUOTE)
    assert request_ask(tmp_path, **QUOTE) == ask


def test_macos_opener_keeps_ticket_off_process_arguments(monkeypatch, desk):
    calls = []
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(launch_studio.subprocess, "run", lambda argv, **kw: calls.append((argv, kw)))
    desk.open_browser(launch_studio._open_local)
    argv, kwargs = calls[0]
    assert "/_studio/session#" in kwargs["input"]
    assert argv == ["/usr/bin/osascript", "-"]


def test_quote_freezes_frames_and_via_when_present(tmp_path, desk):
    quoted = dict(QUOTE, frames=9, via="Codex")
    ask = request_ask(tmp_path, **quoted)
    rows = {row["askId"]: row for row in approvals.list_asks(tmp_path)}
    assert rows[ask["askId"]]["frames"] == 9
    assert rows[ask["askId"]]["via"] == "Codex"
    actor = browser(desk)
    for change in ({"frames": 10}, {"via": "Claude"}, {"frames": None}):
        with pytest.raises(DeskError) as caught:
            decide_once(desk, ask["askId"], actor=actor, decision="approve",
                        current=lambda c=change: {**quoted, **c}, execute=pytest.fail)
        assert (caught.value.status, caught.value.code) == (409, "ask_changed")


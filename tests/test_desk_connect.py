"""Tests for DESK_WHOAMI_COMMAND (--studio), outdated CLI handling, and desk.connect route."""
from __future__ import annotations

import json
import logging
import sys
import textwrap
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

SYSTEM = Path(__file__).resolve().parents[1]
SCRIPTS = SYSTEM / "scripts"
if str(SYSTEM) not in sys.path:
    sys.path.insert(0, str(SYSTEM))
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from scripts.intake import trip_text_defaults as ttd  # noqa: E402
from studio.desk.sessions import agent_token, issue_session  # noqa: E402
from studio.project_store import ProjectStore  # noqa: E402
from studio.script_sheet import constants as ss_constants  # noqa: E402
from studio.script_sheet import desk_port as dp  # noqa: E402
from studio.server import StudioApplication  # noqa: E402
from tests.test_desk_runtime import _raw_http  # noqa: E402


FAKE_CONNECT_CLI_SOURCE = textwrap.dedent(
    '''\
    #!/usr/bin/env python3
    """Fake mediapilot CLI for desk.connect and whoami --studio tests."""
    from __future__ import annotations

    import fcntl
    import json
    import os
    import sys
    import time
    from contextlib import contextmanager
    from pathlib import Path
    from typing import Any


    @contextmanager
    def _lock(state_path: Path):
        lock_path = state_path.with_suffix(state_path.suffix + ".lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("a+", encoding="utf-8") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


    def _read(path: Path) -> dict[str, Any]:
        return json.loads(path.read_text(encoding="utf-8"))


    def _write(path: Path, data: dict[str, Any]) -> None:
        tmp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)


    def _emit(obj: dict[str, Any], rc: int = 0) -> int:
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\\n")
        sys.stdout.flush()
        return rc


    def main() -> int:
        argv = sys.argv[1:]
        if len(argv) < 2 or argv[0] != "--state":
            sys.stderr.write("missing --state\\n")
            return 2
        state_path = Path(argv[1])
        cmd = argv[2:]

        with _lock(state_path):
            state = _read(state_path)
            state.setdefault("calls", []).append(list(cmd))
            _write(state_path, state)

        if cmd == ["--version", "--json"]:
            return _emit(
                {
                    "name": "mediapilot",
                    "version": state.get("version", "0.6.0"),
                    "capabilities": state.get(
                        "capabilities",
                        ["footage_text_v1", "footage_defaults_v1", "desk_photos_v1"],
                    ),
                    "service": state.get("service", "https://desk.example"),
                },
                0,
            )

        if cmd == ["whoami", "--json"]:
            return _emit(
                {
                    "ok": True,
                    "data": {
                        "user_id": "plain-user",
                        "tenant_id": "plain-tenant",
                        "service": "https://desk.example",
                    },
                },
                0,
            )

        if cmd == ["whoami", "--studio", "--json"]:
            mode = state.get("whoamiMode", "ok")
            if mode == "old_flag":
                sys.stderr.write("usage: mediapilot whoami\\nmediapilot: error: unrecognized arguments: --studio\\n")
                return 2
            if mode == "old_json_unsupported":
                return _emit(
                    {"ok": False, "error": {"code": "unsupported_operation", "say": "unknown option --studio"}},
                    2,
                )
            if mode == "old_json_invalid_args":
                return _emit(
                    {"ok": False, "error": {"code": "invalid_arguments", "say": "unrecognized arguments: --studio"}},
                    2,
                )
            if mode == "unlinked":
                return _emit(
                    {"ok": False, "error": {"code": "unauthenticated", "say": "还没登录策划台", "retry": "login"}},
                    3,
                )
            return _emit(
                {
                    "ok": True,
                    "data": state.get(
                        "whoamiData",
                        {
                            "user_id": "studio-user",
                            "tenant_id": "studio-tenant",
                            "service": "https://desk.example",
                        },
                    ),
                },
                0,
            )

        if cmd == ["footage", "list", "--json"]:
            lmode = state.get("listMode", "ok")
            if lmode == "unlinked":
                return _emit(
                    {"ok": False, "error": {"code": "footage_studio_required", "say": "请先连上策划台", "retry": "login"}},
                    3,
                )
            if lmode == "offline":
                return _emit(
                    {"ok": False, "error": {"code": "retry_later", "say": "策划台暂时连不上", "retry": "later"}},
                    5,
                )
            return _emit({"ok": True, "data": {"trips": []}}, 0)

        if cmd == ["footage", "defaults", "--json"]:
            return _emit(
                {
                    "ok": True,
                    "data": {
                        "autoSend": True,
                        "withThumb": True,
                        "autoPick": True,
                        "skipWords": ["孩子"],
                        "creatorsMayEdit": False,
                    },
                },
                0,
            )

        if cmd[:2] == ["login", "--studio"]:
            delay = float(state.get("loginDelay", 0.0))
            if delay > 0:
                time.sleep(delay)
            with _lock(state_path):
                fresh = _read(state_path)
            lmode = fresh.get("loginMode", "waiting")
            if lmode == "waiting":
                return _emit(
                    {
                        "ok": False,
                        "data": {"user_code": fresh.get("userCode", "123456")},
                        "waiting": {"on": "user", "url": fresh.get("loginUrl", "https://desk.example/pair?code=verify-1")},
                        "next": [],
                    },
                    4,
                )
            if lmode == "connected":
                return _emit(
                    {
                        "ok": True,
                        "data": {
                            "tenant_id": "studio-tenant",
                            "user_id": "studio-user",
                            "grant_id": "grant-studio-1",
                            "device_name": "制作台",
                            "expires_at": fresh.get("expiresAt", "2027-12-30T10:00:00+08:00"),
                            "scopes": ["photos:read", "photos:write"],
                        },
                        "next": [],
                    },
                    0,
                )
            if lmode == "device_not_paired":
                return _emit(
                    {"ok": False, "error": {"code": "device_not_paired", "say": "这台电脑还没和策划台配对"}},
                    3,
                )
            if lmode in {"not_logged_in", "unauthenticated", "auth_expired", "token_expired",
                         "quota_exhausted", "rate_limited", "timeout", "code_expired",
                         "device_code_expired", "challenge_expired"}:
                return _emit({"ok": False, "error": {"code": lmode, "say": "这组数字过期了"}}, 3)
            if lmode == "expired":
                return _emit(
                    {"ok": False, "error": {"code": "expired", "say": "这组数字过期了"}},
                    3,
                )
            if lmode == "offline":
                return _emit(
                    {"ok": False, "error": {"code": "retry_later", "say": "网络断开了", "retry": "later"}},
                    5,
                )
            if lmode == "old_flag":
                sys.stderr.write("usage: mediapilot login\\nmediapilot: error: unrecognized arguments: --studio\\n")
                return 2
            return _emit(
                {"ok": False, "error": {"code": "internal_error", "say": "服务暂时出错"}},
                1,
            )

        sys.stderr.write(f"unrecognized arguments: {' '.join(cmd)}\\n")
        return 2


    if __name__ == "__main__":
        raise SystemExit(main())
    '''
)


def _make_fake_cli(base: Path, **overrides: Any) -> tuple[list[str], Path]:
    base.mkdir(parents=True, exist_ok=True)
    script = base / "fake_connect_cli.py"
    script.write_text(FAKE_CONNECT_CLI_SOURCE, encoding="utf-8")
    script.chmod(0o755)
    state_path = base / "state.json"
    state: dict[str, Any] = {
        "version": "0.6.0",
        "capabilities": ["footage_text_v1", "footage_defaults_v1", "desk_photos_v1"],
        "service": "https://desk.example",
        "whoamiMode": "ok",
        "listMode": "ok",
        "loginMode": "waiting",
        "loginDelay": 0.0,
        "userCode": "123456",
        "loginUrl": "https://desk.example/pair?code=verify-9988",
        "expiresAt": "2027-12-30T10:00:00+08:00",
        "calls": [],
    }
    state.update(overrides)
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    return [sys.executable, str(script), "--state", str(state_path)], state_path


def _update_state(state_path: Path, **patch: Any) -> None:
    cur = json.loads(state_path.read_text(encoding="utf-8"))
    cur.update(patch)
    state_path.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")


def _write_binding(state_dir: Path, agent_dir: Path, workspace: Path) -> None:
    agent_dir.mkdir(parents=True, exist_ok=True)
    workspace.mkdir(parents=True, exist_ok=True)
    dev_dir = state_dir / "device"
    dev_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "destination": "https://desk.example",
        "agentDir": str(agent_dir.resolve()),
        "workspace": str(workspace.resolve()),
        "deviceId": "dev_test_studio_1",
        "enabled": True,
    }
    (dev_dir / "binding.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _start_server(state_dir: Path, cli_cmd: list[str]):
    store = ProjectStore(state_dir)
    app = StudioApplication(store)
    app.planning_command = cli_cmd
    server = ThreadingHTTPServer(("127.0.0.1", 0), app.handler())
    port = server.server_address[1]
    base = f"http://127.0.0.1:{port}"
    app.video_workflow.origin = base
    app.server = server
    server.desk_sessions = issue_session(state_dir, base + "/")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    cookie = server.desk_sessions.exchange(server.desk_sessions.link.split("#")[1]).split(";")[0]
    _bs, bs_body = _raw_http(port, "GET", "/api/bootstrap")
    csrf = bs_body["csrfToken"]
    web_headers = {"Cookie": cookie, "X-Content-OS-CSRF": csrf, "Origin": base}
    ag_token = agent_token(state_dir, "test-agent")
    agent_headers = {
        "X-Desk-Agent": "test-agent",
        "Authorization": f"Bearer {ag_token}",
        "X-Content-OS-CSRF": csrf,
    }
    return server, app, port, web_headers, agent_headers


def test_whoami_uses_studio_flag_and_flags_outdated_cli_not_unlinked(tmp_path: Path):
    """DESK_WHOAMI_COMMAND uses --studio; old CLI rejecting --studio raises DeskUnsupported, not DeskDenied."""
    assert ss_constants.DESK_WHOAMI_COMMAND == ("whoami", "--studio")

    dp.clear_footage_caches()
    cmd, state_path = _make_fake_cli(tmp_path / "cli")
    port = dp.DeskPort(cmd)
    identity = port.whoami()
    assert identity["userId"] == "studio-user"
    assert identity["tenantId"] == "studio-tenant"
    calls = json.loads(state_path.read_text(encoding="utf-8"))["calls"]
    assert ["whoami", "--studio", "--json"] in calls
    assert ["whoami", "--json"] not in calls

    # Old CLI rejecting --studio via stderr or JSON must raise DeskUnsupported("电脑端版本旧了..."), never DeskDenied.
    for old_mode in ("old_flag", "old_json_unsupported", "old_json_invalid_args"):
        dp.clear_footage_caches()
        _update_state(state_path, whoamiMode=old_mode)
        with pytest.raises(dp.DeskUnsupported) as exc_info:
            port.whoami()
        assert "电脑端版本旧了" in exc_info.value.say
        assert exc_info.value.code == "desktop_outdated"

        # load_send_defaults must report unsupported, never unlinked.
        store = ProjectStore(tmp_path / f"state_{old_mode}")
        app = StudioApplication(store)
        app.planning_command = cmd
        res = ttd.load_send_defaults(app)
        assert res["status"] == "hold"
        assert res["reason"] == "unsupported"
        assert res["reason"] != "unlinked"


def test_desk_connect_all_six_scenarios_cache_clear_auth_and_no_secret_logs(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    """Verify desk.connect HTTP auth, all 6 states, link-cache invalidation, and zero secret persistence/logging."""
    dp.clear_footage_caches()
    state_dir = tmp_path / "studio_state"
    cli_cmd, cli_state = _make_fake_cli(tmp_path / "cli", listMode="unlinked")
    server, app, port, web_headers, agent_headers = _start_server(state_dir, cli_cmd)

    try:
        # Authorization: browser required (agent rejected with 403), extra params rejected with 400.
        st_agent, body_agent = _raw_http(port, "POST", "/api/desk/run/desk.connect", body={}, headers=agent_headers)
        assert st_agent == 403
        assert body_agent["ok"] is False

        st_bad, body_bad = _raw_http(
            port, "POST", "/api/desk/run/desk.connect", body={"unexpected": 1}, headers=web_headers
        )
        assert st_bad == 400
        assert body_bad["ok"] is False

        # 1. Not paired (no binding.json).
        st1, b1 = _raw_http(port, "POST", "/api/desk/run/desk.connect", body={}, headers=web_headers)
        assert st1 == 200 and b1["ok"] is True
        assert b1["data"]["state"] == "not_paired"
        assert "配对码" in b1["data"]["message"]

        # Create binding for paired scenarios.
        _write_binding(state_dir, tmp_path / "agent_dir", tmp_path / "workspace")

        # 1b. Remote device_not_paired also classifies as not_paired.
        _update_state(cli_state, loginMode="device_not_paired")
        st1b, b1b = _raw_http(port, "POST", "/api/desk/run/desk.connect", body={}, headers=web_headers)
        assert st1b == 200 and b1b["ok"] is True
        assert b1b["data"]["state"] == "not_paired"

        # 2. Waiting approval: returns url + grouped 6-digit code, never writes them to logs or state_dir.
        secret_url = "https://desk.example/pair?code=verify-secret-7744"
        secret_code_raw = "739284"
        _update_state(cli_state, loginMode="waiting", userCode=secret_code_raw, loginUrl=secret_url)
        with caplog.at_level(logging.DEBUG):
            st2, b2 = _raw_http(port, "POST", "/api/desk/run/desk.connect", body={}, headers=web_headers)
        assert st2 == 200 and b2["ok"] is True
        assert b2["data"] == {"state": "waiting", "url": secret_url, "userCode": "739 284"}
        assert secret_url not in caplog.text
        assert "739 284" not in caplog.text
        assert secret_code_raw not in caplog.text
        for p in state_dir.rglob("*"):
            if p.is_file():
                content = p.read_text(encoding="utf-8", errors="ignore")
                assert secret_url not in content
                assert "739 284" not in content
                assert secret_code_raw not in content

        # 3. Expired code.
        _update_state(cli_state, loginMode="expired")
        st3, b3 = _raw_http(port, "POST", "/api/desk/run/desk.connect", body={}, headers=web_headers)
        assert st3 == 200 and b3["ok"] is True
        assert b3["data"]["state"] == "expired"
        assert b3["data"]["message"] == "过了时间，这组数字不能用了。"
        assert "phone_desk" not in b3["data"]["message"]

        for code, expected in {
            **dict.fromkeys(("auth_expired", "token_expired", "not_logged_in", "unauthenticated"),
                            "策划台的登录过期了，点「再试一次」重新连。"),
            **dict.fromkeys(("code_expired", "device_code_expired", "challenge_expired"),
                            "过了时间，这组数字不能用了。"),
            "quota_exhausted": "策划台这个月的额度用完了。",
            "rate_limited": "点得太快了，等一会儿再试。",
            "timeout": "等太久没回应，等一会儿再试。",
        }.items():
            _update_state(cli_state, loginMode=code)
            status, body = _raw_http(port, "POST", "/api/desk/run/desk.connect", body={}, headers=web_headers)
            assert status == 200
            assert body["data"]["state"] == ("expired" if code.endswith("code_expired") or code == "challenge_expired" else "error")
            assert body["data"]["message"] == expected

        # 4. Offline / network error.
        _update_state(cli_state, loginMode="offline")
        st4, b4 = _raw_http(port, "POST", "/api/desk/run/desk.connect", body={}, headers=web_headers)
        assert st4 == 200 and b4["ok"] is True
        assert b4["data"]["state"] == "error"
        assert b4["data"]["message"] == "暂时连不上策划台，等一会儿再试。"
        assert "retry_later" not in b4["data"]["message"]

        # 5. Outdated desktop CLI (missing capability and unrecognized --studio).
        for patch in (
            {"capabilities": ["footage_text_v1"], "loginMode": "waiting"},
            {"capabilities": ["footage_text_v1", "desk_photos_v1"], "loginMode": "old_flag"},
        ):
            dp.clear_footage_caches()
            _update_state(cli_state, **patch)
            st5, b5 = _raw_http(port, "POST", "/api/desk/run/desk.connect", body={}, headers=web_headers)
            assert st5 == 200 and b5["ok"] is True
            assert b5["data"]["state"] == "error"
            assert "电脑端版本旧了" in b5["data"]["message"]
            assert "desktop_outdated" not in b5["data"]["message"]

        # 6. Connected: primes link cache as unlinked first, then verifies desk.connect clears cache immediately.
        dp.clear_footage_caches()
        _update_state(
            cli_state,
            capabilities=["footage_text_v1", "footage_defaults_v1", "desk_photos_v1"],
            listMode="unlinked",
            loginMode="connected",
            expiresAt="2027-12-30T10:00:00+08:00",
        )
        desk = dp.port_for(app)
        assert desk.footage_state() == "unlinked"  # cached for 5s
        _update_state(cli_state, listMode="ok")
        assert desk.footage_state() == "unlinked"  # still served from cache before desk.connect

        st6, b6 = _raw_http(port, "POST", "/api/desk/run/desk.connect", body={}, headers=web_headers)
        assert st6 == 200 and b6["ok"] is True
        assert b6["data"] == {"state": "connected", "expiresDate": "2027-12-30"}
        # Cache must have been cleared by desk.connect so footage_state() sees ready without waiting for TTL.
        assert desk.footage_state() == "ready"
    finally:
        server.shutdown()
        server.server_close()


def test_desk_connect_single_flight_rejects_concurrent_call(tmp_path: Path):
    """Only one desk.connect may run at a time per state_dir; concurrent call gets 409 and recovers after."""
    dp.clear_footage_caches()
    state_dir = tmp_path / "studio_state_sf"
    _write_binding(state_dir, tmp_path / "agent_dir", tmp_path / "workspace")
    cli_cmd, cli_state = _make_fake_cli(tmp_path / "cli_sf", loginMode="waiting", loginDelay=0.6)
    server, _app, port, web_headers, _ = _start_server(state_dir, cli_cmd)

    try:
        first_result: dict[str, Any] = {}

        def _run_first() -> None:
            st, body = _raw_http(port, "POST", "/api/desk/run/desk.connect", body={}, headers=web_headers)
            first_result["status"] = st
            first_result["body"] = body

        t1 = threading.Thread(target=_run_first)
        t1.start()
        time.sleep(0.15)

        st2, b2 = _raw_http(port, "POST", "/api/desk/run/desk.connect", body={}, headers=web_headers)
        assert st2 == 409
        assert b2["ok"] is False
        assert b2["error"]["code"] == "connect_in_progress"

        t1.join(timeout=10.0)
        assert first_result["status"] == 200
        assert first_result["body"]["data"]["state"] == "waiting"

        # After first completes, next call succeeds cleanly.
        _update_state(cli_state, loginDelay=0.0, loginMode="connected")
        st3, b3 = _raw_http(port, "POST", "/api/desk/run/desk.connect", body={}, headers=web_headers)
        assert st3 == 200 and b3["ok"] is True
        assert b3["data"]["state"] == "connected"
    finally:
        server.shutdown()
        server.server_close()

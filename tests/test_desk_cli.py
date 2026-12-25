"""B07 uses an isolated home, an actual loopback transport and synthetic operations."""
import json
import os
import shutil
import socket
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from threading import Barrier, Thread

import pytest

from scripts import launch_studio
from scripts.atomic_write import atomic_write_text
from studio.desk import cli
from studio.desk.approvals import decide_once, request_ask
from studio.desk.registry import Registry
from studio.desk.sessions import DeskError, issue_session


@contextmanager
def serving(server):
    thread = Thread(target=server.serve_forever, args=(0.02,))
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


@pytest.fixture
def studio(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
    monkeypatch.delenv("CLAUDECODE", raising=False)
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    registry = Registry()
    calls = []

    def run(headers, op, value):
        assert headers["X-Content-OS-CSRF"] == "local"
        assert desk.verify_agent(headers["X-Desk-Agent"], headers["Authorization"].removeprefix("Bearer "))
        calls.append((op, value, headers))
        if op == "works.list":
            return 200, {"ok": True, "items": list(range(30))}
        if op == "cut.draft":
            return 202, {"ok": True, "jobId": "j1", "state": "queued"}
        return 428, {"ok": False, "error": {"code": "approval_required"},
                     "askId": "a1", "cost": {"calls": 2}}

    for op, properties in (
        ("works.list", {"limit": {"type": "integer", "minimum": 1}}),
        ("cut.draft", {"projectId": {"type": "string"}, "revision": {"type": "integer"},
                       "key": {"type": "string"}}),
        ("film.submit", {}), ("settings.budget", {}), ("asks.approve", {}),
        ("settings.show", {}), ("shots.draft", {"confirmed": {"type": "boolean"}}),
    ):
        params = dict(type="object", properties=properties, additionalProperties=False)
        if op == "cut.draft":
            params["required"] = list(properties)
        registry.register("base", dict(op=op, parameters=params, authorization="agent",
                                       cost=op == "film.submit", stoppable=False, resumable=False,
                                       responses={s: {"type": "object"} for s in ("200", "202", "428")}), run)

    class Handler(BaseHTTPRequestHandler):
        def reply(self, status, value):
            self.send_response(status)
            self.end_headers()
            self.wfile.write(json.dumps(value).encode())

        def do_GET(self):
            self.reply(200, {"/api/health": server.health, "/api/bootstrap": {"ok": True, "csrfToken": "local"},
                             "/api/desk/catalog": registry.catalog()}[self.path])

        def do_POST(self):
            value = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            assert self.path.startswith("/api/desk/run/")
            self.reply(*registry.dispatch(self.headers, self.path.split("/")[-1], value))

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.health = {"ok": True, "status": "ready", "localOnly": True}
    desk = issue_session(tmp_path / ".photo-content-os/studio", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setattr(cli, "_spawn", lambda *_: pytest.fail("restarted a live service"))
    with serving(server):
        yield server, calls


def test_catalog_to_run_and_single_json(studio, capsys, tmp_path):
    server, calls = studio

    def invoke(*args, code=0):
        assert cli.main(list(args), port=server.server_port) == code
        out = capsys.readouterr().out
        assert len(out.splitlines()) == 1
        body = json.loads(out)
        assert {"ok", "data", "next", "waiting", "cost"} <= body.keys()
        assert str(tmp_path) not in out and "Bearer" not in out
        return body

    help_data = invoke("help", "--json")["data"]
    assert {c["op"] for c in help_data["commands"]} == {"works.list", "cut.draft", "film.submit"}
    for args in (("works", "list", "--limit", "0"), ("settings", "show"), ("asks", "approve"),
                 ("cut", "draft"), ("film", "submit", "--confirmed"), ("shots", "draft", "--confirmed")):
        assert invoke(*args, code=2)["error"]["code"] == "invalid_parameters"
    assert not calls
    assert invoke("works", "list")["data"]["items"] == list(range(20))
    assert calls[-1][1] == {"limit": 20}
    assert invoke("works", "list", "--limit=3")["data"]["items"] == [0, 1, 2]
    job = invoke("cut", "draft", "--project-id", "demo", "--revision", "1")
    assert job["waiting"]["on"] == "job" and "jobs show j1" in job["next"][0]["cmd"]
    invoke("cut", "draft", "--revision=1", "--project-id=demo")
    invoke("cut", "draft", "--revision=2", "--project-id=demo")
    first, second, changed = calls[-3:]
    assert first[1]["key"] == second[1]["key"] == first[2]["Idempotency-Key"]
    assert changed[1]["key"] != first[1]["key"]
    ask = invoke("film", "submit", code=4)
    assert ask["ok"] and ask["waiting"]["on"] == "user" and ask["data"]["askId"] == "a1"
    assert ask["cost"]["calls"] == 2 and "#" not in ask["waiting"]["url"]
    token = next(tmp_path.rglob("*.token"))
    token.write_bytes(b"bad")
    assert invoke("works", "list", code=5)["error"]["code"] == "credential_unreadable"
    assert token.read_bytes() == b"bad"
    server.health = {"ok": True, "status": "ready", "localOnly": False}
    assert invoke("help", "--json", code=5)["ok"] is False


def test_list_keeps_studio_urls_and_marks_local_fields(monkeypatch, studio, capsys):
    server, _ = studio
    work = {"id": "w1", "coverUrl": "/media/covers/w1.jpg",
            "posterUrl": "/api/direct/samples?poster=s1", "previewUrl": "/api/projects/w1/video-preview/c1"}
    data = {"items": [work], "cover": "/cover/w1.jpg", "sample": "/samples/s1.mp4"}
    monkeypatch.setattr(Registry, "dispatch", lambda *_: (200, {"ok": True, "data": data}))

    def read_list():
        assert cli.main(["works", "list", "--limit=1"], port=server.server_port) == 0
        body = json.loads(capsys.readouterr().out)
        assert body["ok"] is True
        return body["data"]

    assert read_list() == data
    data.update(source="/private/example", cache="/tmp/example")
    home_file = str(PurePosixPath("/", "Users", "demo", "example"))
    data["items"] = [{**work, "original": home_file, "backup": "/Volumes/demo/example",
                      "clip": {"id": "c1", "path": r"D:\clips\example"}}]
    assert read_list() == {
        "items": [{**work, "omitted": ["original", "backup"], "clip": {"id": "c1", "omitted": ["path"]}}],
        "cover": "/cover/w1.jpg", "sample": "/samples/s1.mp4",
        "omitted": ["source", "cache"],
    }


def test_v3_failures_preserve_retry_and_partial_results(monkeypatch, studio, capsys):
    server, _ = studio
    token = cli.agent_token(cli._state(), "mediapilot-desk")
    for status, payload, code in (
        (409, {"ok": False, "error": {"code": "charge_unknown"}}, 5),
        (200, {}, 5),
        (200, {"ok": "/tmp/example"}, 5),
        (200, {"ok": True, "data": {"path": "/private/example", "ticket": "secret"}}, 5),
        (200, {"ok": True, "data": {"items": [{"url": "/_studio/session#secret"}]}}, 5),
        (200, {"ok": True, "data": {"coverUrl": "/media/" + token}}, 5),
        (200, {"ok": True, "data": {"files": ["/tmp/example", "/media/" + token]}}, 5),
        (403, {"ok": False, "error": {"code": "denied"}}, 3),
        (403, {"ok": False, "error": {"code": "folder_denied", "message": "成片目录不让读"}}, 3),
        (403, {"ok": False, "error": {"code": "outside_allowed", "message": "成片文件不在允许读取的目录里"}}, 3),
        (409, {"ok": False, "error": {"code": "revision_conflict"}}, 5),
        (207, {"ok": True, "data": {"failed": ["part"]}}, 6),
        (503, {"ok": False, "error": {"code": "busy", "message": "/private/example"}}, 5),
    ):
        monkeypatch.setattr(Registry, "dispatch", lambda *_: (status, payload))
        assert cli.main(["works", "list"], port=server.server_port) == code
        body = json.loads(capsys.readouterr().out)
        assert body["ok"] is (code == 6) and "/private/" not in str(body)
        if status == 200:
            assert body["error"]["code"] == "invalid_response"
            assert token not in str(body) and "secret" not in str(body)
        if code == 6:
            assert body["data"]["failed"] == ["part"]
        if status == 403 and payload["error"]["code"] == "folder_denied":
            assert body["error"]["code"] == "folder_denied"
            assert body["error"]["say"] == "有个文件夹不让读，请在这台电脑的系统设置里允许制作台读取。"
        if status == 403 and payload["error"]["code"] == "outside_allowed":
            assert body["error"]["code"] == "outside_allowed"
            assert body["error"]["say"] == "文件不在允许读取的目录里。"
        if status == 409:
            expected = ("charge_unknown", "reconcile") if payload["error"]["code"] == "charge_unknown" else (
                "version_changed", "reread")
            assert (body["error"]["code"], body["error"]["retry"]) == expected


def test_double_launch_and_installed_wrapper(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[1]
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "brew").write_text("#!/bin/sh\nexit 0\n")
    (tools / "brew").chmod(0o755)
    monkeypatch.setenv("PATH", str(tools) + os.pathsep + os.environ["PATH"])
    checkout = tmp_path / "isolated checkout"
    scripts = checkout / "scripts"
    scripts.mkdir(parents=True)
    for name in ("install_deps.sh", "mediapilot-desk"):
        shutil.copy2(root / "scripts" / name, scripts)
    subprocess.run(["bash", str(scripts / "install_deps.sh")], cwd=tmp_path, check=True, timeout=10)
    installed = tmp_path / ".local/bin/mediapilot-desk"
    assert installed.resolve() == scripts / "mediapilot-desk"
    # A synthetic interpreter verifies binding and lossless forwarding without touching the default port.
    interpreter = checkout / ".venv/bin/python"
    interpreter.parent.mkdir(parents=True)
    atomic_write_text(interpreter, '#!/bin/sh\nprintf "%s\\n" "$0" "$5" "$6"\n')
    interpreter.chmod(0o755)
    result = subprocess.run([installed, "works", "a b"], cwd=tmp_path, timeout=10, text=True,
                            capture_output=True, check=True)
    assert result.stdout.splitlines() == [str(interpreter), "works", "a b"]
    # Reserve a random port. The child, not a test thread, starts accepting requests.
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    fake = tmp_path / "launch_studio.py"
    fake.write_text("""
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
assert '--no-browser' in sys.argv and '--host' in sys.argv and '127.0.0.1' in sys.argv
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        assert self.path == '/api/health'
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"ok":true,"localOnly":true,"status":"ready"}')
HTTPServer(('127.0.0.1', int(sys.argv[sys.argv.index('--port')+1])), Handler).serve_forever()
""")
    starts = []
    popen = subprocess.Popen

    def spawn(cmd, **kwargs):
        assert cmd[0] == sys.executable and Path(cmd[1]).name == fake.name
        starts.append(popen([cmd[0], str(fake), *cmd[2:]], **kwargs))
        return starts[-1]

    monkeypatch.setattr(subprocess, "Popen", spawn)
    barrier = Barrier(2)

    def launch(_):
        barrier.wait(timeout=5)
        cli._ensure_studio(port)

    try:
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(launch, range(2)))
        cli._ensure_studio(port)
        assert len(starts) == 1 and starts[0].poll() is None
    finally:
        for child in starts:
            child.terminate()
            child.wait(timeout=5)


@pytest.fixture
def browser_server(tmp_path, monkeypatch):
    links = []
    monkeypatch.setattr(launch_studio, "_open_local", links.append)
    quote = dict(actor="test", op="select", targets=["clip"], digest="abc",
                 revision=1, key="one", calls=0, cap=0)
    ask = request_ask(tmp_path, **quote)

    class Home(BaseHTTPRequestHandler):
        def log_request(self, code="-", size="-"):
            # This server shares stderr with the CLI under test.
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<button onclick=\"fetch('/approve',{method:'POST'}).then(r=>"
                             b"document.title=String(r.status))\">OK</button>")

        def do_POST(self):
            assert self.path == "/approve"
            try:
                decide_once(desk, ask["askId"], actor=desk.browser(self.headers), decision="approve",
                            current=lambda: quote, execute=lambda _: {"done": True})
                self.send_response(204)
            except DeskError as error:
                self.send_response(error.status)
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Home)
    origin = f"http://127.0.0.1:{server.server_port}"
    desk = issue_session(tmp_path, origin)
    server.RequestHandlerClass = launch_studio._session_handler(Home, desk)
    with serving(server):
        yield server.server_port, origin, links


def test_no_args_reopens_only_locally(browser_server, monkeypatch, capsys):
    from http.client import HTTPConnection
    port, origin, links = browser_server
    monkeypatch.setattr(cli, "_ensure_studio", lambda _: None)
    for _ in range(2):
        assert cli.main([], port=port) == 0
        out = capsys.readouterr()
        assert json.loads(out.out)["ok"] and not out.err and "#" not in out.out
    assert len(links) == 1 and links[0].startswith(origin + "/_studio/session#")
    for headers in ({}, {"Origin": "http://localhost:1"}, {"Origin": origin, "Host": "localhost:1"}):
        client = HTTPConnection("127.0.0.1", port, timeout=3)
        try:
            client.request("POST", "/_studio/open", headers=headers)
            assert client.getresponse().status == 403
        finally:
            client.close()
    assert len(links) == 1


def test_browser_grant_lands_at_home_and_replay_cannot_approve(browser_server, monkeypatch, capsys):
    from scripts.qa.capture_nfd_gallery import _resolve_node_and_playwright, _resolve_browser_executable
    if os.environ.get("PHOTO_CONTENT_OS_DEVBOX") and not os.environ.get("PLAYWRIGHT_MODULE"):
        pytest.skip("开发机缺少可用的 Playwright 或 Chromium，详见环境准备日志")
    node, module = _resolve_node_and_playwright()
    port, _, links = browser_server
    monkeypatch.setattr(cli, "_ensure_studio", lambda _: None)
    assert cli.main([], port=port) == 0
    capsys.readouterr()
    script = """
import fs from 'node:fs';
const {chromium} = await import(process.argv[1]);
const browser = await chromium.launch({executablePath:process.argv[2] || undefined});
try {
  const link = fs.readFileSync(0, 'utf8');
  for (let visit = 0; visit < 2; visit++) {
    const page = await browser.newPage();
    await page.goto(link, {waitUntil:'commit'});
    await page.waitForURL(new URL(link).origin + '/');
    if (page.url() !== new URL(link).origin + '/') throw Error('address');
    await page.locator('button').click();
    await page.waitForFunction(() => document.title.length > 0);
    console.log(await page.title());
    await page.close();
  }
} finally { await browser.close(); }
"""
    run = subprocess.run([node, "--input-type=module", "-e", script, module, _resolve_browser_executable() or ""],
                         input=links[0], capture_output=True, text=True, timeout=75)
    assert run.returncode == 0, run.stderr.replace(links[0], "[redacted]")[-500:]
    assert run.stdout.splitlines() == ["204", "403"]


def test_cli_identity_claude_code(studio, monkeypatch, capsys):
    server, calls = studio
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    assert cli.main(["works", "list"], port=server.server_port) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
    assert calls[-1][2]["X-Desk-Agent"] == "claude-code"


def test_cli_identity_codex(studio, monkeypatch, capsys):
    server, calls = studio
    monkeypatch.delenv("CLAUDECODE", raising=False)
    monkeypatch.setenv("CODEX_THREAD_ID", "thread-synthetic-1")
    assert cli.main(["works", "list"], port=server.server_port) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
    assert calls[-1][2]["X-Desk-Agent"] == "codex"


def test_cli_identity_default_cli(studio, monkeypatch, capsys):
    server, calls = studio
    monkeypatch.delenv("CLAUDECODE", raising=False)
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    assert cli.main(["works", "list"], port=server.server_port) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
    assert calls[-1][2]["X-Desk-Agent"] == "mediapilot-desk"


def test_tags_topics_commands_and_footage_open_path_allowlist(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
    monkeypatch.delenv("CLAUDECODE", raising=False)
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)

    registry = Registry()

    def run(_headers, op, _value):
        if op == "footage.open":
            return 200, {
                "ok": True,
                "data": {
                    "assetId": "a1",
                    "path": "/Users/demo/.photo-content-os/fetch-cache/abc-2000-5000.mp4",
                    "message": "/Users/demo/secret-message.txt",
                    "nested": {"path": "/Users/demo/nested-secret.mp4"},
                },
            }
        if op == "works.list":
            return 200, {
                "ok": True,
                "data": {"path": "/Users/demo/should-be-redacted.mp4", "items": []},
            }
        return 200, {"ok": True, "data": {"items": []}}

    for op, props in (
        ("tags.list", {"limit": {"type": "integer", "minimum": 1}}),
        ("topics.list", {"limit": {"type": "integer", "minimum": 1}}),
        ("works.list", {"limit": {"type": "integer", "minimum": 1}}),
        ("footage.open", {"assetId": {"type": "string"}, "key": {"type": "string"}}),
    ):
        params = dict(type="object", properties=props, additionalProperties=False)
        if op == "footage.open":
            params["required"] = ["assetId", "key"]
        registry.register(
            "base",
            dict(op=op, parameters=params, authorization="agent", cost=False,
                 stoppable=False, resumable=False, responses={"200": {"type": "object"}}),
            run,
        )

    class Handler(BaseHTTPRequestHandler):
        def reply(self, status, value):
            self.send_response(status)
            self.end_headers()
            self.wfile.write(json.dumps(value).encode())

        def do_GET(self):
            self.reply(200, {
                "/api/health": {"ok": True, "status": "ready", "localOnly": True},
                "/api/bootstrap": {"ok": True, "csrfToken": "local"},
                "/api/desk/catalog": registry.catalog(),
            }[self.path])

        def do_POST(self):
            value = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.reply(*registry.dispatch(self.headers, self.path.split("/")[-1], value))

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    issue_session(tmp_path / ".photo-content-os/studio", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setattr(cli, "_spawn", lambda *_: pytest.fail("restarted a live service"))
    with serving(server):
        # tags list and topics list are accepted and dispatched
        for cmd in (["tags", "list"], ["topics", "list"]):
            assert cli.main(cmd, port=server.server_port) == 0
            assert json.loads(capsys.readouterr().out)["ok"] is True

        # footage.open preserves data.path ONLY; message and nested.path are still redacted
        assert cli.main(["footage", "open", "a1"], port=server.server_port) == 0
        opened = json.loads(capsys.readouterr().out)
        assert opened["ok"] is True
        assert opened["data"]["path"] == "/Users/demo/.photo-content-os/fetch-cache/abc-2000-5000.mp4"
        assert "message" not in opened["data"]
        assert "message" in opened["data"]["omitted"]
        assert "path" not in opened["data"]["nested"]
        assert "path" in opened["data"]["nested"]["omitted"]

        # Another op returning absolute path named "path" is STILL redacted
        assert cli.main(["works", "list"], port=server.server_port) == 0
        works = json.loads(capsys.readouterr().out)
        assert "path" not in works["data"]
        assert "path" in works["data"]["omitted"]

        # Secret token inside footage.open data.path is still rejected
        token = cli.agent_token(cli._state(), "mediapilot-desk")
        monkeypatch.setattr(Registry, "dispatch", lambda *_: (
            200, {"ok": True, "data": {"path": f"/tmp/{token}/clip.mp4"}}
        ))
        assert cli.main(["footage", "open", "a1"], port=server.server_port) == 5
        rejected = json.loads(capsys.readouterr().out)
        assert rejected["error"]["code"] == "invalid_response"
        assert token not in json.dumps(rejected)


def test_footage_open_slow_waits_with_stderr_notice_and_other_op_times_out(monkeypatch, tmp_path, capsys):
    import threading

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
    monkeypatch.delenv("CLAUDECODE", raising=False)
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)

    assert cli.FOOTAGE_OPEN_TIMEOUT_SECONDS == 30 * 60
    assert cli.DEFAULT_REQUEST_TIMEOUT == 10

    registry = Registry()
    release_slow_works = threading.Event()

    def run(_headers, op, _value):
        if op == "footage.open":
            threading.Event().wait(12.0)
            return 200, {
                "ok": True,
                "data": {"assetId": "a1", "path": "/Volumes/T7/clip.mp4"},
            }
        release_slow_works.wait(12.0)
        return 200, {"ok": True, "data": {"items": []}}

    for op, props, req in (
        ("footage.open", {"assetId": {"type": "string"}, "key": {"type": "string"}}, ["assetId", "key"]),
        ("works.list", {"limit": {"type": "integer", "minimum": 1}}, None),
    ):
        params = dict(type="object", properties=props, additionalProperties=False)
        if req:
            params["required"] = req
        registry.register(
            "base",
            dict(op=op, parameters=params, authorization="agent", cost=False,
                 stoppable=False, resumable=False,
                 responses={s: {"type": "object"} for s in ("200", "404", "409", "422", "500", "503")}),
            run,
        )

    class Handler(BaseHTTPRequestHandler):
        def reply(self, status, value):
            try:
                self.send_response(status)
                self.end_headers()
                self.wfile.write(json.dumps(value).encode())
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_GET(self):
            self.reply(200, {
                "/api/health": {"ok": True, "status": "ready", "localOnly": True},
                "/api/bootstrap": {"ok": True, "csrfToken": "local"},
                "/api/desk/catalog": registry.catalog(),
            }[self.path])

        def do_POST(self):
            value = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.reply(*registry.dispatch(self.headers, self.path.split("/")[-1], value))

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    issue_session(tmp_path / ".photo-content-os/studio", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setattr(cli, "_spawn", lambda *_: pytest.fail("restarted a live service"))
    with serving(server):
        try:
            # footage.open taking 12s succeeds, emits notice on stderr, keeps stdout clean JSON
            assert cli.main(["footage", "open", "a1"], port=server.server_port) == 0
            captured = capsys.readouterr()
            assert "正在核对原片，大文件第一次要几分钟" in captured.err
            assert "正在核对原片" not in captured.out
            lines = captured.out.splitlines()
            assert len(lines) == 1
            parsed = json.loads(lines[0])
            assert parsed["ok"] is True
            assert parsed["data"]["path"] == "/Volumes/T7/clip.mp4"

            # Another op taking 12s still times out at 10s
            assert cli.main(["works", "list"], port=server.server_port) == 5
            captured_other = capsys.readouterr()
            assert "正在核对原片" not in captured_other.err
            other = json.loads(captured_other.out)
            assert other["ok"] is False
            assert other["error"]["code"] == "studio_unavailable"
        finally:
            release_slow_works.set()


def test_error_message_policy_for_footage_open_and_other_ops(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
    monkeypatch.delenv("CLAUDECODE", raising=False)
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)

    registry = Registry()
    next_response = {"status": 500, "body": {"ok": False, "error": {"code": "boom", "message": "Internal DB error"}}}

    def run(_headers, _op, _value):
        return next_response["status"], json.loads(json.dumps(next_response["body"]))

    for op, props, req in (
        ("footage.open", {"assetId": {"type": "string"}, "key": {"type": "string"}}, ["assetId", "key"]),
        ("works.list", {"limit": {"type": "integer", "minimum": 1}}, None),
    ):
        params = dict(type="object", properties=props, additionalProperties=False)
        if req:
            params["required"] = req
        registry.register(
            "base",
            dict(op=op, parameters=params, authorization="agent", cost=False,
                 stoppable=False, resumable=False,
                 responses={s: {"type": "object"} for s in ("200", "404", "409", "422", "500", "503")}),
            run,
        )

    class Handler(BaseHTTPRequestHandler):
        def reply(self, status, value):
            self.send_response(status)
            self.end_headers()
            self.wfile.write(json.dumps(value).encode())

        def do_GET(self):
            self.reply(200, {
                "/api/health": {"ok": True, "status": "ready", "localOnly": True},
                "/api/bootstrap": {"ok": True, "csrfToken": "local"},
                "/api/desk/catalog": registry.catalog(),
            }[self.path])

        def do_POST(self):
            value = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.reply(*registry.dispatch(self.headers, self.path.split("/")[-1], value))

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    issue_session(tmp_path / ".photo-content-os/studio", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setattr(cli, "_spawn", lambda *_: pytest.fail("restarted a live service"))
    with serving(server):
        # 1) Other op returning 500 with English message -> generic Chinese sentence
        next_response.update(status=500, body={"ok": False, "error": {"code": "boom", "message": "Internal DB error"}})
        assert cli.main(["works", "list"], port=server.server_port) == 5
        other_500 = json.loads(capsys.readouterr().out)
        assert other_500["error"]["say"] == "工作台暂时无法处理，请稍后再试。"
        assert "Internal DB error" not in json.dumps(other_500)

        # 2) Other op returning 404 with English message -> generic 404 sentence
        next_response.update(status=404, body={"ok": False, "error": {"code": "missing", "message": "Not found in store"}})
        assert cli.main(["works", "list"], port=server.server_port) == 2
        other_404 = json.loads(capsys.readouterr().out)
        assert other_404["error"]["say"] == "请检查命令和填写的内容。"

        # 3) footage.open clean Chinese message -> preserved
        next_response.update(status=409, body={"ok": False, "error": {"code": "drive_offline", "message": "在「T7素材盘」上，插上再取"}})
        assert cli.main(["footage", "open", "a1"], port=server.server_port) == 5
        clean_msg = json.loads(capsys.readouterr().out)
        assert clean_msg["error"]["say"] == "在「T7素材盘」上，插上再取"

        # 4) footage.open message containing absolute path anywhere -> replaced with generic sentence
        for bad_msg in (
            "打开 /Users/x/a.mov 失败",
            "在/Users/x/a.mov上出错",
            "磁盘 /Volumes/T7/clip.mov 断开",
            "找不到 C:\\Media\\clip.mov",
            "文件 /custom/dir/a.mov 坏了",
        ):
            next_response.update(status=503, body={"ok": False, "error": {"code": "asset_unreadable", "message": bad_msg}})
            assert cli.main(["footage", "open", "a1"], port=server.server_port) == 5
            res = json.loads(capsys.readouterr().out)
            assert res["error"]["say"] == "工作台暂时无法处理，请稍后再试。"

        # 5) footage.open 422 message with path -> generic 422 sentence
        next_response.update(status=422, body={"ok": False, "error": {"code": "invalid_range", "message": "读取 /Users/x/a.mov 失败"}})
        assert cli.main(["footage", "open", "a1"], port=server.server_port) == 2
        res_422 = json.loads(capsys.readouterr().out)
        assert res_422["error"]["say"] == "请检查命令和填写的内容。"

        # 6) footage.open non-string message -> generic sentence
        next_response.update(status=503, body={"ok": False, "error": {"code": "asset_unreadable", "message": {"bad": 1}}})
        assert cli.main(["footage", "open", "a1"], port=server.server_port) == 5
        res_non_str = json.loads(capsys.readouterr().out)
        assert res_non_str["error"]["say"] == "工作台暂时无法处理，请稍后再试。"

        # 7) footage.open say containing absolute path -> generic sentence
        next_response.update(status=503, body={"ok": False, "error": {"code": "asset_unreadable", "say": "读取 /Users/x/a.mov 失败"}})
        assert cli.main(["footage", "open", "a1"], port=server.server_port) == 5
        res_say_path = json.loads(capsys.readouterr().out)
        assert res_say_path["error"]["say"] == "工作台暂时无法处理，请稍后再试。"


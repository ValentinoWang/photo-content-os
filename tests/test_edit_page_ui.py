"""E09b tests for refine/edit screen (edit.js): static contracts, real walkthrough, 5 async states, and captures."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from edit_backends.editors import concat_adapter, relink_sources
from edit_backends.interface import BackendError
from scripts.atomic_write import atomic_write_text, write_json_atomic
from studio.desk import cli
from studio.desk.sessions import issue_session
from studio.project_store import ProjectStore
from studio.roughcut import application as roughcut_app
from studio.roughcut import refine_session
from studio.roughcut.export_ticket import issue_export, receive_export
from studio.server import StudioApplication
from tests._support import SHORT_TAPS_JS
from tests.test_refine_session import _build_env, _make_video

PAGE_JS = ROOT / "studio/static/pages/edit.js"
STATIC_DIR = ROOT / "studio/static"
TYPO_CSS = ROOT / "design/generated/typography-tokens.css"


def _resolve_playwright():
    try:
        from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright

        node, module = _resolve_node_and_playwright()
        executable = _resolve_browser_executable() or ""
        return node, module, executable
    except Exception:
        module = os.environ.get("PLAYWRIGHT_MODULE")
        if not module:
            pytest.skip("Playwright browser unavailable in this environment")
        return "node", module, os.environ.get("VIDEO_RENDER_BROWSER") or ""


@contextmanager
def _studio_server(state_dir: Path, *, concat_ready: bool = True, doctor_checks=None):
    app = StudioApplication(ProjectStore(state_dir))
    if doctor_checks is not None:
        app.doctor_checks = doctor_checks
    else:
        app.doctor_checks = [
            {"id": "concat", "status": "ready" if concat_ready else "missing"},
            {"id": "kdenlive", "status": "missing"},
            {"id": "edit_tool_openchatcut", "status": "missing"},
            {"id": "jianying", "status": "missing"},
        ]
    app.doctor_checked_at = "2026-12-25T00:00:00Z"
    server = ThreadingHTTPServer(("127.0.0.1", 0), app.handler())
    port = server.server_port
    origin = f"http://127.0.0.1:{port}"
    app.video_workflow.origin = origin
    app.server = server
    server.desk_sessions = issue_session(state_dir, f"{origin}/")
    worker = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    worker.start()
    try:
        session = server.desk_sessions
        raw_cookie = session.exchange(session.link.split("#")[1]).split(";")[0]
        cookie_name, cookie_value = raw_cookie.split("=", 1)
        csrf = cli._request(port, "/api/bootstrap")[1]["csrfToken"]

        def post(op: str, *, web: bool = False, **value):
            auth = {"Cookie": raw_cookie, "Origin": origin} if web else {}
            return cli._request(
                port,
                "/api/desk/run/" + op,
                body=value,
                headers={"X-Content-OS-CSRF": csrf, **auth},
            )

        yield app, origin, cookie_name, cookie_value, csrf, post
    finally:
        app.review_jobs.close()
        server.shutdown()
        worker.join(timeout=5)
        server.server_close()


def _enrich_edl(env) -> None:
    service = roughcut_app.for_application(env.app)
    record = service.store.read_state(env.project_id)
    draft_pub = record["draft_published"]
    attempt_dir = env.workspace / draft_pub["artifact_index"][draft_pub["project_artifact_id"]]["allowed_root"]
    edl_path = attempt_dir / "06_edit_decision_list.json"
    edl = json.loads(edl_path.read_text(encoding="utf-8"))
    if edl.get("clips"):
        edl["clips"][0]["purpose"] = "山路"
        edl["clips"][0]["speed"] = 1.0
        edl["clips"][0]["audio_gain_db"] = -6.0
    edl["audio_beds"] = [
        {"source": str(env.workspace / "wind_river.wav"), "timeline_start_sec": 0.0, "timeline_end_sec": 2.4}
    ]
    write_json_atomic(edl_path, edl, ensure_ascii=False, indent=2, cleanup="error")


def _schema_keys(obj, prefix=""):
    if isinstance(obj, dict):
        out = {prefix: sorted(obj.keys())}
        for k, v in obj.items():
            if isinstance(v, dict):
                out.update(_schema_keys(v, f"{prefix}.{k}"))
            elif isinstance(v, list) and v and isinstance(v[0], dict):
                out.update(_schema_keys(v[0], f"{prefix}.{k}[]"))
        return out
    return {}


def test_edit_static_contracts_and_css_hygiene():
    assert PAGE_JS.exists(), "missing studio/static/pages/edit.js"
    js = PAGE_JS.read_text(encoding="utf-8")

    # Module export and lifecycle
    assert "export async function mount(" in js
    assert "adoptedStyleSheets" in js
    assert "ed-slim" in js
    assert "visibilitychange" in js
    assert "window.addEventListener('focus'" in js

    # Owned design IDs
    for did in ("edit-phone", "edit-head", "edit-area"):
        assert did in js, f"missing designId {did}"

    # Required copy & controls
    for phrase in (
        "配乐卡点",
        "回到刚排好的样子",
        "现在这一份会留着",
        "交给别的软件",
        "先看交接说明",
        "导出成片",
        "精修要在电脑上做，窗口窄的时候只能看。",
        "正在导出，已经",
        "导完才能打开",
        "正在导出，等它完成再打开",
        "正在打开",
        "再打开一次",
        "再导一次",
        "重新找",
        "去看成片",
        "还没有草稿",
        "出草稿",
        "波形没读到",
        "时长没读到",
        "没读到全部镜头，先列用上的",
        "这个镜头没用进来，在 ",
    ):
        assert phrase in js, f"missing required copy: {phrase}"

    # No fallback hardcoded 1-second duration
    assert "maxEnd > 0 ? maxEnd : 1" not in js, "must not default unknown duration to 1 second"

    # Forbidden unimplemented items
    for forbidden in ("校运会", ">标题<", ">转场<", "换一个镜头", "只留声音", "换样式", "素材都在", "素材齐了"):
        assert forbidden not in js, f"forbidden string present: {forbidden}"

    # Error handling uses .told
    assert "toldOr(" in js

    # CSS hygiene
    css = js.split("const STYLES = `", 1)[1].split("`;", 1)[0]
    assert ":where(.ed-shell button)" in css, "button reset must wrap whole selector in :where()"
    assert ".ed-shell :where(button)" not in css, "scoped :where(button) beats .btn specificity"
    assert re.search(r"\.ed-mon-media,\.ed-mon-img\{[^}]*object-fit:contain", css), "preview must use object-fit:contain"
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", css), "hardcoded hex color in edit.js CSS"
    assert not re.search(r"\brgba?\(", css), "hardcoded rgb/rgba color in edit.js CSS"
    assert not re.search(r"font-size\s*:", css), "hardcoded font-size in edit.js CSS"
    no_hover = re.sub(r"@media\s*\(hover:\s*hover\)\s*\{(?:[^{}]|\{[^{}]*\})*\}", "", css)
    assert ":hover" not in no_hover, "found :hover outside @media (hover:hover)"

    # Class name collision check
    ed_classes = set(re.findall(r"\.(ed-[a-z0-9_-]+)", css))
    other_classes = set()
    for name in ("review.css", "review-cut.css", "workflow.css", "direct.css", "styles.css"):
        txt = (STATIC_DIR / name).read_text(encoding="utf-8")
        other_classes |= set(re.findall(r"\.([a-zA-Z_][a-zA-Z0-9_-]*)", txt))
    collisions = sorted(ed_classes & other_classes)
    assert not collisions, f"CSS class collisions: {collisions}"

    # All CSS vars resolve
    styles_txt = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")
    typo_txt = TYPO_CSS.read_text(encoding="utf-8")
    defs = set(re.findall(r"(--[a-zA-Z0-9_-]+)\s*:", styles_txt + "\n" + typo_txt + "\n" + css))
    used = set(re.findall(r"var\((--[a-zA-Z0-9_-]+)", css))
    unknown = sorted(used - defs)
    assert not unknown, f"unknown CSS variables: {unknown}"

    # No inline style="..." attributes (Studio enforces CSP style-src 'self')
    assert 'style="' not in js, "inline style attribute forbidden under CSP style-src 'self'"

    # JS syntax check
    proc = subprocess.run(["node", "--check", str(PAGE_JS)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr


def test_edit_real_server_five_async_states(tmp_path, monkeypatch):
    """Trigger exporting, exportError, 409 export_in_progress, opening, openError from the real server."""
    node, module, executable = _resolve_playwright()
    env = _build_env(tmp_path, monkeypatch, concat_ready=True, include_draft=True, include_sources=True)
    _enrich_edl(env)
    monkeypatch.setattr(cli, "_state", lambda: env.store.state_dir)

    export_started = threading.Event()
    export_release = threading.Event()
    open_started = threading.Event()
    open_release = threading.Event()
    fail_next_export = {"flag": False}
    fail_next_open = {"flag": False}

    export_mp4 = tmp_path / "slow_export.mp4"
    _make_video(export_mp4, duration=1.0, color="green")

    def _fake_export(mcp, project, output_path, state, timeout_s, delivery_spec=None):
        export_started.set()
        export_release.wait(timeout=15)
        if fail_next_export["flag"]:
            raise RuntimeError("concat_export_failed_boom")
        shutil.copy2(export_mp4, output_path)
        return {}

    class _DummyMCP:
        def __init__(self, *a, **kw):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def call(self, tool, args):
            if tool == "timeline_read":
                return json.loads(env.state_ref["concat_json"].read_text(encoding="utf-8"))
            if tool in ("project_open", "project_close"):
                return {"ok": True}
            return {}

    monkeypatch.setattr(concat_adapter, "ConcatMCP", _DummyMCP)
    monkeypatch.setattr(
        concat_adapter,
        "_read_timeline",
        lambda *a, **kw: json.loads(env.state_ref["concat_json"].read_text(encoding="utf-8")),
    )
    monkeypatch.setattr(concat_adapter, "_check_project_rate", lambda state: 30.0)
    monkeypatch.setattr(concat_adapter, "_video_stream", lambda path: {"width": 320, "height": 180, "r_frame_rate": "30"})
    monkeypatch.setattr(concat_adapter, "_delivery_spec", lambda *a, **kw: {})
    monkeypatch.setattr(concat_adapter, "_export", _fake_export)

    orig_open_editor = refine_session._open_editor_project

    def _slow_open(*args, **kwargs):
        open_started.set()
        open_release.wait(timeout=15)
        if fail_next_open["flag"]:
            return refine_session._failure(503, "editor_unavailable", "Concat 没装好，请去设置看看")
        return refine_session._ok(200, {"opened": True, "alreadyOpen": False, "window": "dual"})

    monkeypatch.setattr(refine_session, "_open_editor_project", _slow_open)
    monkeypatch.setattr(refine_session, "_OPEN_WAIT_SECONDS", 0.2)

    with _studio_server(env.store.state_dir, concat_ready=True) as (app, origin, cookie_name, cookie_value, csrf, post):
        # 1. Start slow export on real server
        st_e, body_e = post("edit.export", projectId=env.project_id)
        assert st_e == 202, body_e
        if not export_started.wait(timeout=10):
            _, show_dbg = post("edit.show", projectId=env.project_id)
            raise AssertionError(f"export thread never started; exportError={show_dbg['data'].get('exportError')} exporting={show_dbg['data'].get('exporting')} stage={show_dbg['data'].get('stage')}")

        # 2. While exporting, cut.open returns 409 export_in_progress
        st_409, body_409 = post("cut.open", projectId=env.project_id)
        assert st_409 == 409 and body_409["error"]["code"] == "export_in_progress", body_409

        # 3. Verify browser shows 正在导出 + 导完才能打开, then recovers after export finishes
        script = r"""
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PW_MODULE);
const opts = { headless: true };
if (process.env.BROWSER_EXE) opts.executablePath = process.env.BROWSER_EXE;
const browser = await chromium.launch(opts);
try {
  const ctx = await browser.newContext({ viewport: { width: 1594, height: 884 }, reducedMotion: 'reduce' });
  await ctx.addCookies([{ name: process.env.COOKIE_NAME, value: process.env.COOKIE_VALUE, url: process.env.STUDIO_ORIGIN }]);
  const page = await ctx.newPage();
  await page.goto(`${process.env.STUDIO_ORIGIN}/#view=edit&projectId=${encodeURIComponent(process.env.PROJECT_ID)}`, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('[data-ed-primary]');
  await page.waitForFunction(() => (document.querySelector('[data-ed-primary]')?.textContent || '').includes('正在导出'), { timeout: 10000 });
  assert.equal(await page.locator('[data-ed-primary]').isDisabled(), true);
  assert.equal(await page.locator('[data-ed-open-btn]').isDisabled(), true);
  assert.ok((await page.locator('[data-ed-open-hint]').innerText()).includes('导完才能打开'));
  await ctx.close();
} finally {
  await browser.close();
}
"""
        env_vars = {
            **os.environ,
            "PW_MODULE": module,
            "BROWSER_EXE": executable,
            "STUDIO_ORIGIN": origin,
            "PROJECT_ID": env.project_id,
            "COOKIE_NAME": cookie_name,
            "COOKIE_VALUE": cookie_value,
        }
        proc = subprocess.run([node, "--input-type=module", "-e", script], env=env_vars, capture_output=True, text=True, timeout=60)
        assert proc.returncode == 0, f"{proc.stdout}\n{proc.stderr}"

        # Release failing export -> edit.show exposes exportError
        fail_next_export["flag"] = True
        export_release.set()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            _, s = post("edit.show", projectId=env.project_id)
            if s["data"]["exporting"] is None and s["data"]["exportError"] is not None:
                break
            time.sleep(0.1)
        assert s["data"]["exportError"] is not None

        # Check exportError renders 再导一次
        script_err = r"""
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PW_MODULE);
const opts = { headless: true };
if (process.env.BROWSER_EXE) opts.executablePath = process.env.BROWSER_EXE;
const browser = await chromium.launch(opts);
try {
  const ctx = await browser.newContext({ viewport: { width: 1594, height: 884 }, reducedMotion: 'reduce' });
  await ctx.addCookies([{ name: process.env.COOKIE_NAME, value: process.env.COOKIE_VALUE, url: process.env.STUDIO_ORIGIN }]);
  const page = await ctx.newPage();
  await page.goto(`${process.env.STUDIO_ORIGIN}/#view=edit&projectId=${encodeURIComponent(process.env.PROJECT_ID)}`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => (document.querySelector('[data-ed-banners]')?.textContent || '').includes('再导一次'), { timeout: 10000 });
  await ctx.close();
} finally {
  await browser.close();
}
"""
        proc = subprocess.run([node, "--input-type=module", "-e", script_err], env=env_vars, capture_output=True, text=True, timeout=60)
        assert proc.returncode == 0, f"{proc.stdout}\n{proc.stderr}"

        # 4. Trigger slow opening -> 202 {"opening": true} -> fails -> openError
        fail_next_open["flag"] = True
        st_o, body_o = post("cut.open", projectId=env.project_id)
        assert st_o == 202 and body_o["data"].get("opening") is True, body_o
        assert open_started.wait(timeout=10)

        script_open = r"""
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PW_MODULE);
const opts = { headless: true };
if (process.env.BROWSER_EXE) opts.executablePath = process.env.BROWSER_EXE;
const browser = await chromium.launch(opts);
try {
  const ctx = await browser.newContext({ viewport: { width: 1594, height: 884 }, reducedMotion: 'reduce' });
  await ctx.addCookies([{ name: process.env.COOKIE_NAME, value: process.env.COOKIE_VALUE, url: process.env.STUDIO_ORIGIN }]);
  const page = await ctx.newPage();
  await page.goto(`${process.env.STUDIO_ORIGIN}/#view=edit&projectId=${encodeURIComponent(process.env.PROJECT_ID)}`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => (document.querySelector('[data-ed-banners]')?.textContent || '').includes('正在打开'), { timeout: 10000 });
  await ctx.close();
} finally {
  await browser.close();
}
"""
        proc = subprocess.run([node, "--input-type=module", "-e", script_open], env=env_vars, capture_output=True, text=True, timeout=60)
        assert proc.returncode == 0, f"{proc.stdout}\n{proc.stderr}"

        open_release.set()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            _, s = post("edit.show", projectId=env.project_id)
            if s["data"]["opening"] is None and s["data"]["openError"] is not None:
                break
            time.sleep(0.1)
        assert s["data"]["openError"] is not None
        assert "Concat" in s["data"]["openError"]["message"]

        monkeypatch.setattr(refine_session, "_open_editor_project", orig_open_editor)


def test_edit_real_walkthrough_states_and_captures(tmp_path, monkeypatch):
    node, module, executable = _resolve_playwright()
    env = _build_env(tmp_path, monkeypatch, concat_ready=True, include_draft=True, include_sources=True)
    _enrich_edl(env)
    monkeypatch.setattr(cli, "_state", lambda: env.store.state_dir)

    # Fake OS editor launcher (server-side only)
    open_calls: list[list[str]] = []
    orig_run = subprocess.run

    def _fake_run(cmd, *args, **kwargs):
        if isinstance(cmd, (list, tuple)) and cmd and str(cmd[0]) in ("/usr/bin/open", "/usr/bin/osascript"):
            open_calls.append([str(x) for x in cmd])
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return orig_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", _fake_run)

    # Clean evidence directory before capture
    evidence_dir = Path.home() / ".photo-content-os/evidence/pdesk-e09b"
    if evidence_dir.exists():
        shutil.rmtree(evidence_dir)
    evidence_dir.mkdir(parents=True, exist_ok=True)
    fixture_dir = tmp_path / "edit_fixtures"
    fixture_dir.mkdir(parents=True, exist_ok=True)

    # Generate 18 distinct synthetic 320x180 PNG images, 1 portrait 4-corner PNG, and 1 52s synthetic MP4.
    import struct
    import zlib

    def _write_png(path: Path, width: int, height: int, pixel_fn) -> None:
        raw = bytearray()
        for y in range(height):
            raw.append(0)
            for x in range(width):
                r, g, b = pixel_fn(x, y, width, height)
                raw.extend((r & 255, g & 255, b & 255))
        def _chunk(tag: bytes, data: bytes) -> bytes:
            return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
        png = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + _chunk(b"IEND", b"")
        path.write_bytes(png)

    shot_palettes = [
        ((38, 62, 74), (196, 132, 86)),
        ((52, 84, 102), (168, 206, 224)),
        ((64, 78, 72), (186, 198, 178)),
        ((88, 112, 84), (218, 224, 182)),
        ((42, 72, 98), (124, 166, 196)),
        ((24, 34, 52), (222, 164, 92)),
        ((74, 118, 152), (210, 222, 232)),
        ((102, 118, 92), (206, 192, 148)),
        ((118, 76, 48), (236, 186, 102)),
        ((34, 62, 48), (144, 188, 136)),
        ((68, 62, 58), (178, 162, 144)),
        ((58, 76, 86), (172, 196, 208)),
        ((112, 78, 62), (234, 168, 112)),
        ((48, 86, 110), (148, 194, 212)),
        ((108, 118, 122), (214, 222, 226)),
        ((38, 92, 96), (138, 202, 198)),
        ((54, 102, 112), (166, 208, 216)),
        ((46, 50, 56), (156, 164, 170)),
        ((76, 106, 68), (192, 214, 152)),
    ]
    for i, (c1, c2) in enumerate(shot_palettes):
        def _grad(x, y, w, h, a=c1, b=c2, idx=i):
            t = (y / max(1, h - 1)) * 0.7 + ((x + idx * 17) % w) / max(1, w) * 0.3
            return (
                int(a[0] + (b[0] - a[0]) * t),
                int(a[1] + (b[1] - a[1]) * t),
                int(a[2] + (b[2] - a[2]) * t),
            )
        _write_png(fixture_dir / f"shot-{i}.png", 160, 90, _grad)

    def _portrait_corners(x, y, w, h):
        # 4 distinct bright corners: red TL, green TR, blue BL, yellow BR
        if y < h // 2 and x < w // 2:
            return (240, 40, 40)
        if y < h // 2 and x >= w // 2:
            return (40, 220, 40)
        if y >= h // 2 and x < w // 2:
            return (40, 80, 240)
        return (240, 220, 40)

    _write_png(fixture_dir / "portrait.png", 90, 160, _portrait_corners)

    preview_mp4 = fixture_dir / "preview52.mp4"
    ff = subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "color=c=#3a6274:s=320x180:r=10:d=52",
            "-c:v", "libx264", "-preset", "ultrafast", "-tune", "stillimage",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            str(preview_mp4),
        ],
        capture_output=True, text=True, timeout=30,
    )
    assert ff.returncode == 0, ff.stderr

    sample_path = tmp_path / "real-edit-show.json"
    metrics_path = evidence_dir / "metrics.json"

    with _studio_server(env.store.state_dir, concat_ready=True) as (app, origin, cookie_name, cookie_value, csrf, post):
        st_code, real_show = post("edit.show", projectId=env.project_id)
        assert st_code == 200, real_show
        write_json_atomic(sample_path, real_show["data"], ensure_ascii=False, indent=2, cleanup="error")
        assert _schema_keys(real_show["data"])[""] == sorted(real_show["data"].keys())
        assert "ambience" in real_show["data"]
        for c in real_show["data"]["clips"]:
            assert {"id", "name", "frame", "start", "end", "scene", "speed", "gainDb"}.issubset(c.keys())

        script = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PW_MODULE);

const ORIGIN = process.env.STUDIO_ORIGIN;
const PID = process.env.PROJECT_ID;
const COOKIE_NAME = process.env.COOKIE_NAME;
const COOKIE_VALUE = process.env.COOKIE_VALUE;
const FIXTURE_DIR = process.env.FIXTURE_DIR;
const SAMPLE = JSON.parse(fs.readFileSync(process.env.SAMPLE_PATH, 'utf8'));
const EVIDENCE_DIR = process.env.EVIDENCE_DIR;
const METRICS_PATH = process.env.METRICS_PATH;

const launchOpts = { headless: true };
if (process.env.BROWSER_EXE) launchOpts.executablePath = process.env.BROWSER_EXE;
const browser = await chromium.launch(launchOpts);

async function installFixtureRoutes(page) {
  await page.route('**/__fixture__/**', async route => {
    const urlPath = new URL(route.request().url()).pathname;
    const fname = path.basename(urlPath);
    const full = path.join(FIXTURE_DIR, fname);
    if (!fs.existsSync(full)) {
      await route.fulfill({ status: 404, body: 'not found' });
      return;
    }
    const stat = fs.statSync(full);
    if (fname.endsWith('.mp4')) {
      const range = route.request().headers()['range'];
      if (range) {
        const m = /bytes=(\d+)-(\d*)/.exec(range);
        const start = m ? Number(m[1]) : 0;
        const end = m && m[2] ? Math.min(Number(m[2]), stat.size - 1) : stat.size - 1;
        const buf = Buffer.alloc(Math.max(0, end - start + 1));
        const fd = fs.openSync(full, 'r');
        fs.readSync(fd, buf, 0, buf.length, start);
        fs.closeSync(fd);
        await route.fulfill({
          status: 206,
          headers: {
            'Content-Type': 'video/mp4',
            'Accept-Ranges': 'bytes',
            'Content-Range': `bytes ${start}-${end}/${stat.size}`,
            'Content-Length': String(buf.length),
          },
          body: buf,
        });
        return;
      }
      await route.fulfill({
        status: 200,
        headers: { 'Content-Type': 'video/mp4', 'Accept-Ranges': 'bytes', 'Content-Length': String(stat.size) },
        body: fs.readFileSync(full),
      });
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: 'image/png',
      body: fs.readFileSync(full),
    });
  });
}

async function hydrateDraftShell(page) {
  await page.evaluate(() => {
    const badge = document.querySelector('#home-count');
    if (badge) { badge.textContent = '3'; badge.hidden = false; }
    const acct = document.querySelector('.acct');
    if (acct) {
      acct.hidden = false;
      const st = acct.querySelector('[data-deskstate]');
      if (st) st.textContent = '策划台已连上';
      const line = acct.querySelector('[data-deskline]');
      if (line) line.textContent = '在等新稿';
      const name = acct.querySelector('[data-account]');
      if (name) name.textContent = '山野的装备柜';
      const av = acct.querySelector('.av');
      if (av) av.textContent = '野';
    }
  });
}

async function openContext(viewport, dpr = 1) {
  const ctx = await browser.newContext({ viewport, deviceScaleFactor: dpr, reducedMotion: 'reduce' });
  await ctx.addCookies([{ name: COOKIE_NAME, value: COOKIE_VALUE, url: ORIGIN }]);
  const page = await ctx.newPage();
  const errors = [];
  page.on('pageerror', e => errors.push(String(e)));
  await installFixtureRoutes(page);
  return { ctx, page, errors };
}

async function waitEditReady(page) {
  await page.waitForSelector('[data-design-id="edit-head"]');
  await page.waitForFunction(() => {
    const s = document.querySelector('[data-ed-sub]')?.textContent || '';
    return s && s !== '读取中';
  }, { timeout: 15000 });
}

// Exact 200 music bars (height / 36) copied from draft studio.html tk mus SVG.
const DRAFT_PEAKS = [
  0.081, 0.081, 0.119, 0.15, 0.178, 0.2, 0.25, 0.308, 0.3, 0.289, 0.325, 0.325, 0.342, 0.325, 0.264, 0.253, 0.206, 0.267, 0.306, 0.242,
  0.297, 0.297, 0.356, 0.261, 0.286, 0.275, 0.15, 0.544, 0.747, 0.739, 0.856, 0.856, 0.853, 0.822, 0.794, 0.919, 0.8, 0.772, 0.864, 0.825,
  0.731, 0.731, 0.692, 0.953, 0.697, 0.769, 0.922, 0.747, 0.797, 0.828, 0.947, 0.947, 0.825, 0.858, 0.856, 0.869, 0.692, 0.736, 0.883, 0.778,
  0.797, 0.797, 0.983, 0.786, 0.831, 0.944, 0.822, 0.725, 0.744, 0.844, 0.733, 0.733, 0.75, 0.806, 0.894, 0.872, 0.839, 0.919, 0.708, 0.839,
  0.858, 0.858, 0.669, 0.661, 0.342, 0.583, 0.731, 0.778, 0.806, 0.831, 0.778, 0.778, 0.772, 0.911, 0.739, 0.761, 0.944, 0.744, 0.733, 0.806,
  0.9, 0.9, 0.867, 0.911, 0.9, 0.85, 0.925, 0.875, 0.903, 0.839, 0.853, 0.853, 0.914, 0.736, 0.772, 0.831, 0.794, 0.736, 0.908, 0.942,
  0.814, 0.814, 0.775, 0.825, 0.85, 0.736, 0.728, 0.911, 0.714, 0.778, 0.861, 0.861, 0.758, 0.783, 0.747, 0.281, 0.231, 0.236, 0.794, 0.906,
  0.7, 0.7, 0.725, 0.911, 0.694, 0.811, 0.939, 0.833, 0.828, 0.883, 0.908, 0.908, 0.828, 0.817, 0.889, 0.783, 0.797, 0.781, 1.0, 0.728,
  0.717, 0.717, 0.911, 0.778, 0.753, 0.772, 0.786, 0.725, 0.714, 0.842, 0.731, 0.731, 0.758, 0.789, 0.867, 0.783, 0.789, 0.864, 0.783, 0.719,
  0.839, 0.839, 0.811, 0.822, 0.744, 0.856, 0.758, 0.783, 0.861, 0.8, 0.181, 0.181, 0.208, 0.183, 0.075, 0.056, 0.056, 0.056, 0.056, 0.056,
];

// Exact 207 ambience bars (50 + 45 + 70 + 42, height / 24) copied from draft studio.html tk amb SVG.
const DRAFT_AMB_PEAKS = [
  [
    0.429, 0.475, 0.517, 0.537, 0.562, 0.625, 0.912, 0.954, 0.904, 1.0, 0.958, 0.942, 0.921, 0.9, 0.967, 0.879, 0.908, 0.95, 0.358, 0.296,
    0.337, 0.408, 0.367, 0.575, 0.517, 0.55, 0.604, 0.588, 0.662, 0.925, 0.954, 0.946, 0.979, 0.892, 0.942, 0.958, 0.917, 0.925, 0.862, 0.954,
    0.925, 0.829, 0.938, 0.929, 0.942, 0.867, 0.858, 0.504, 0.258, 0.092,
  ],
  [
    0.442, 0.517, 0.525, 0.562, 0.625, 0.912, 0.954, 0.904, 1.0, 0.958, 0.825, 0.921, 0.967, 0.908, 0.908, 0.95, 0.358, 0.296, 0.383, 0.408,
    0.367, 0.575, 0.55, 0.604, 0.588, 0.662, 0.925, 0.954, 0.979, 0.912, 0.942, 0.958, 0.917, 0.925, 0.862, 0.954, 0.925, 0.925, 0.938, 0.938,
    0.942, 0.858, 0.567, 0.258, 0.092,
  ],
  [
    0.083, 0.442, 0.475, 0.517, 0.525, 0.562, 0.525, 0.625, 0.525, 0.912, 0.954, 0.896, 1.0, 0.908, 0.958, 0.942, 0.763, 0.921, 0.896, 0.967,
    0.908, 0.879, 0.908, 0.883, 0.95, 0.358, 0.292, 0.296, 0.267, 0.408, 0.283, 0.367, 0.317, 0.575, 0.517, 0.55, 0.525, 0.604, 0.588, 0.571,
    0.662, 0.925, 0.954, 0.925, 0.946, 0.979, 0.888, 0.942, 0.796, 0.958, 0.904, 0.917, 0.925, 0.862, 0.9, 0.954, 0.925, 0.642, 0.829, 0.938,
    0.929, 0.938, 0.942, 0.867, 0.858, 0.629, 0.504, 0.258, 0.179, 0.083,
  ],
  [
    0.442, 0.517, 0.525, 0.562, 0.625, 0.912, 0.954, 1.0, 0.958, 0.942, 0.921, 0.967, 0.908, 0.908, 0.95, 0.358, 0.296, 0.408, 0.367, 0.329,
    0.575, 0.55, 0.604, 0.571, 0.925, 0.954, 0.946, 0.979, 0.942, 0.958, 0.917, 0.925, 0.9, 0.954, 0.842, 0.938, 0.929, 0.942, 0.867, 0.629,
    0.379, 0.108,
  ],
];
const DRAFT_SAVED_ISO = (() => {
  const dt = new Date(2026, 11, 25, 21, 34, 0);
  return dt.toISOString();
})();

function makeRichDraftSample(overrides = {}) {
  const base = JSON.parse(JSON.stringify(SAMPLE));
  base.desk = Object.assign({}, base.desk, {
    title: '两天一夜 · 进山',
    filmLabel: '第 3 版',
  }, overrides.desk || {});
  if (!('draft' in overrides)) {
    base.draft = {
      label: '第 4 版草稿',
      savedAt: DRAFT_SAVED_ISO,
      changedByUser: false,
      stale: false,
    };
  }
  if (!('spec' in overrides)) {
    base.spec = { width: 1920, height: 1080, fps: 60 };
  }
  if (!('clips' in overrides)) {
    base.clips = [
      { id: 'c1', name: '山脊背影', frame: '/__fixture__/shot-0.png', start: 0.0, end: 3.2, scene: '出发', speed: 1.0, gainDb: -6.0 },
      { id: 'c2', name: '山谷和河', frame: '/__fixture__/shot-1.png', start: 3.2, end: 6.0, scene: '出发', speed: 1.0, gainDb: -6.0 },
      { id: 'c3', name: '盘山公路', frame: '/__fixture__/shot-2.png', start: 6.0, end: 10.1, scene: '山路', speed: 1.0, gainDb: -6.0 },
      { id: 'c4', name: '山顶草坡', frame: '/__fixture__/shot-3.png', start: 10.1, end: 12.7, scene: '山路', speed: 1.0, gainDb: -6.0 },
      { id: 'c5', name: '峡湾', frame: '/__fixture__/shot-4.png', start: 12.7, end: 16.1, scene: '湖边', speed: 1.0, gainDb: -6.0 },
      { id: 'c6', name: '天黑的人影', frame: '/__fixture__/shot-5.png', start: 16.1, end: 19.0, scene: '夜里', speed: 1.0, gainDb: -6.0 },
      { id: 'c7', name: '公路转弯', frame: '/__fixture__/shot-6.png', start: 19.0, end: 21.4, scene: '山路', speed: 1.0, gainDb: -6.0 },
      { id: 'c8', name: '芦苇', frame: '/__fixture__/shot-7.png', start: 21.4, end: 24.4, scene: '湖边', speed: 1.0, gainDb: null },
      { id: 'c9', name: '农舍日落', frame: '/__fixture__/shot-8.png', start: 24.4, end: 27.1, scene: '夜里', speed: 1.0, gainDb: null },
      { id: 'c10', name: '林间路', frame: '/__fixture__/shot-9.png', start: 27.1, end: 30.4, scene: '山路', speed: 1.0, gainDb: -6.0 },
      { id: 'c11', name: '铁轨', frame: '/__fixture__/shot-10.png', start: 30.4, end: 32.6, scene: '铁路', speed: 1.0, gainDb: null },
      { id: 'c12', name: '铁路桥', frame: '/__fixture__/shot-11.png', start: 32.6, end: 35.2, scene: '铁路', speed: 1.0, gainDb: null },
      { id: 'c13', name: '码头日落', frame: '/__fixture__/shot-12.png', start: 35.2, end: 38.8, scene: '湖边', speed: 1.0, gainDb: null },
      { id: 'c14', name: '湖边站着', frame: '/__fixture__/shot-13.png', start: 38.8, end: 41.3, scene: '湖边', speed: 1.0, gainDb: null },
      { id: 'c15', name: '雾里的人', frame: '/__fixture__/shot-14.png', start: 41.3, end: 44.4, scene: '人像', speed: 1.0, gainDb: null },
      { id: 'c16', name: '划船', frame: '/__fixture__/shot-15.png', start: 44.4, end: 47.2, scene: '湖边', speed: 1.0, gainDb: null },
      { id: 'c17', name: '小船', frame: '/__fixture__/shot-16.png', start: 47.2, end: 49.6, scene: '湖边', speed: 1.0, gainDb: null },
      { id: 'c18', name: '手里的相机', frame: '/__fixture__/shot-17.png', start: 49.6, end: 52.0, scene: '人像', speed: 1.0, gainDb: null },
    ];
    base.subtitles = [
      { text: '这趟没做攻略', start: 0.6, end: 4.6 },
      { text: '第一天全在开车', start: 5.2, end: 10.0 },
      { text: '到山顶才想起来吃饭', start: 11.2, end: 16.6 },
      { text: '天黑前刚好下山', start: 18.8, end: 23.2 },
      { text: '第二天去了湖边', start: 26.8, end: 31.6 },
      { text: '雾大得看不见人', start: 34.2, end: 39.0 },
      { text: '有人在划船', start: 41.6, end: 45.2 },
      { text: '下次还想来', start: 47.4, end: 50.8 },
    ];
    base.ambience = [
      { name: '出发车声', start: 0.0, end: 10.1 },
      { name: '山风和公路', start: 12.7, end: 21.7 },
      { name: '林间鸟叫', start: 27.1, end: 41.1 },
      { name: '湖边水声', start: 43.4, end: 51.8 },
    ];
    base.music = { title: '夏夜公路' };
    base.musicSongs = [
      { title: '夏夜公路', start: 0.0, end: 52.0, offset: 0.0, duration: 52.0, peaks: DRAFT_PEAKS },
    ];
    base.duration = 52.0;
    base.preview = '/__fixture__/preview52.mp4';
  }
  return Object.assign(base, overrides, overrides.desk ? { desk: base.desk } : {});
}

async function seekAndSelectCurve(page) {
  const libClip = page.locator('[data-ed-lib-clip="6"]');
  if (await libClip.isVisible()) {
    await libClip.click();
  } else {
    await page.locator('[data-ed-tl-clip="6"]').click();
  }
  await page.evaluate(() => {
    const v = document.querySelector('[data-ed-video]');
    const tb = document.querySelector('[data-ed-tb2]');
    if (tb) {
      const r = tb.getBoundingClientRect();
      tb.dispatchEvent(new MouseEvent('click', { bubbles: true, clientX: r.left + r.width * (19.12 / 52.0), clientY: r.top + 4 }));
    }
    if (v && v.readyState >= 1) v.currentTime = 19.12;
  });
  await page.waitForFunction(() => {
    const t = document.querySelector('[data-ed-cur]')?.textContent || '';
    return /^0:19\.\d\d$/.test(t);
  }, undefined, { timeout: 5000 });
}

async function routeShow(page, payloadFn) {
  await page.route('**/api/desk/run/edit.show', async route => {
    const data = typeof payloadFn === 'function' ? payloadFn() : payloadFn;
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ ok: true, data }),
    });
  });
}

function makeRichDraftShots() {
  const mk = (id, name, scene, frame, status) => ({
    id,
    name,
    title: name.replace(/\s+\d+$/, ''),
    scene,
    scene_name: scene,
    status,
    kind: 'video',
    frames: frame ? [frame] : [],
    duration: 2.8,
  });
  return {
    stage: 'review',
    review: {
      shots: [
        // 出发: 2 usable + 7 unused = 9 total (most shots -> first after 全部)
        mk('u-dep-01', '出发收拾 01', '出发', '/__fixture__/shot-0.png', 'usable'),
        mk('u-dep-02', '上车出发 01', '出发', '/__fixture__/shot-1.png', 'usable'),
        mk('x-dep-03', '出发备选 03', '出发', '/__fixture__/shot-0.png', 'unused'),
        mk('x-dep-04', '出发备选 04', '出发', '/__fixture__/shot-0.png', 'unused'),
        mk('x-dep-05', '出发备选 05', '出发', '/__fixture__/shot-0.png', 'unused'),
        mk('x-dep-06', '出发备选 06', '出发', '/__fixture__/shot-0.png', 'unused'),
        mk('x-dep-07', '出发备选 07', '出发', '/__fixture__/shot-0.png', 'unused'),
        mk('x-dep-08', '出发备选 08', '出发', '/__fixture__/shot-0.png', 'unused'),
        mk('x-dep-09', '出发备选 09', '出发', '/__fixture__/shot-0.png', 'unused'),
        // 山路: exact 8 draft shots in draft order; 8th (草地歇脚 01) not in timeline
        mk('c1', '山脊背影 01', '山路', '/__fixture__/shot-0.png', 'selected'),
        mk('c2', '山谷和河 01', '山路', '/__fixture__/shot-1.png', 'selected'),
        mk('c3', '盘山公路 01', '山路', '/__fixture__/shot-2.png', 'selected'),
        mk('c7', '公路转弯 01', '山路', '/__fixture__/shot-6.png', 'selected'),
        mk('c4', '山顶草坡 01', '山路', '/__fixture__/shot-3.png', 'selected'),
        mk('c10', '林间路 01', '山路', '/__fixture__/shot-9.png', 'selected'),
        mk('c6', '天黑的人影 01', '山路', '/__fixture__/shot-5.png', 'selected'),
        mk('u-grass-01', '草地歇脚 01', '山路', '/__fixture__/shot-18.png', 'usable'),
        // 湖边: 6 selected
        mk('c5', '峡湾 01', '湖边', '/__fixture__/shot-4.png', 'selected'),
        mk('c8', '芦苇 01', '湖边', '/__fixture__/shot-7.png', 'selected'),
        mk('c13', '码头日落 01', '湖边', '/__fixture__/shot-12.png', 'selected'),
        mk('c14', '湖边站着 01', '湖边', '/__fixture__/shot-13.png', 'selected'),
        mk('c16', '划船 01', '湖边', '/__fixture__/shot-15.png', 'selected'),
        mk('c17', '小船 01', '湖边', '/__fixture__/shot-16.png', 'selected'),
        // 铁路: 2 selected + 2 unused = 4 total
        mk('c11', '铁轨 01', '铁路', '/__fixture__/shot-10.png', 'selected'),
        mk('c12', '铁路桥 01', '铁路', '/__fixture__/shot-11.png', 'selected'),
        mk('x-rail-03', '铁路备选 03', '铁路', '/__fixture__/shot-10.png', 'unused'),
        mk('x-rail-04', '铁路备选 04', '铁路', '/__fixture__/shot-11.png', 'unused'),
        // 夜里: 1 selected + 2 unused = 3 total
        mk('c9', '农舍日落 01', '夜里', '/__fixture__/shot-8.png', 'selected'),
        mk('x-night-02', '夜里备选 02', '夜里', '/__fixture__/shot-8.png', 'unused'),
        mk('x-night-03', '夜里备选 03', '夜里', '/__fixture__/shot-8.png', 'unused'),
        // 人像: 2 selected
        mk('c15', '雾里的人 01', '人像', '/__fixture__/shot-14.png', 'selected'),
        mk('c18', '手里的相机 01', '人像', '/__fixture__/shot-17.png', 'selected'),
      ],
    },
  };
}

async function routeShots(page, payloadFn) {
  await page.route('**/api/desk/run/shots.show', async route => {
    const res = typeof payloadFn === 'function' ? await payloadFn() : payloadFn;
    if (res && res.__httpStatus) {
      await route.fulfill({
        status: res.__httpStatus,
        contentType: 'application/json',
        body: JSON.stringify(res.body),
      });
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ ok: true, data: res }),
    });
  });
}

function makeAmbPeaks(n, seed = 1) {
  const out = [];
  for (let i = 0; i < n; i++) {
    const v = 0.14 + 0.78 * Math.abs(Math.sin((i + seed * 1.7) * 0.63)) * (0.45 + 0.55 * Math.abs(Math.cos((i + seed) * 0.27)));
    out.push(Number(Math.min(1, v).toFixed(4)));
  }
  return out;
}

function makeDraftAmbWaves(ambience) {
  return (ambience || []).map((item, idx) => ({
    start: item.start,
    end: item.end,
    peaks: DRAFT_AMB_PEAKS[idx] || makeAmbPeaks(Math.max(1, Math.min(400, Math.round((item.end - item.start) * 4))), idx + 1),
  }));
}

async function routeWaves(page, payloadFn) {
  await page.route('**/api/desk/run/edit.waves', async route => {
    const data = typeof payloadFn === 'function' ? payloadFn() : payloadFn;
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ ok: true, data }),
    });
  });
}

const metrics = {};

try {
  // 1. Real walkthrough WITHOUT page.route: sidebar slim toggle x3 + real handoff menu + reset modal
  const { ctx, page, errors } = await openContext({ width: 1594, height: 884 }, 2);
  await page.goto(`${ORIGIN}/#view=projects`, { waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(300);
  const sideWidthBefore = await page.evaluate(() => document.querySelector('#app > .side')?.getBoundingClientRect().width || 0);
  assert.ok(sideWidthBefore > 200, `expected wide sidebar before edit, got ${sideWidthBefore}`);

  for (let round = 0; round < 3; round++) {
    await page.goto(`${ORIGIN}/#view=edit&projectId=${encodeURIComponent(PID)}`, { waitUntil: 'domcontentloaded' });
    await waitEditReady(page);
    await page.waitForSelector('[data-design-id="edit-area"]');
    const slimW = await page.evaluate(() => document.querySelector('#app > .side')?.getBoundingClientRect().width || 0);
    assert.equal(Math.round(slimW), 60, `round ${round}: expected 60px slim sidebar, got ${slimW}`);
    await page.click('[data-ed-back]');
    await page.waitForTimeout(250);
    const backW = await page.evaluate(() => document.querySelector('#app > .side')?.getBoundingClientRect().width || 0);
    assert.equal(Math.round(backW), Math.round(sideWidthBefore), `round ${round}: sidebar did not restore width`);
  }

  // Re-enter edit for real handoff note & reset dialog checks
  await page.goto(`${ORIGIN}/#view=edit&projectId=${encodeURIComponent(PID)}`, { waitUntil: 'domcontentloaded' });
  await waitEditReady(page);
  await page.waitForSelector('[data-design-id="edit-area"]');

  const tabs = await page.locator('[data-ed-tab]').allInnerTexts();
  assert.deepEqual(tabs, ['素材', '声音', '字幕']);

  await page.click('[data-ed-menu] summary');
  const menuText = await page.locator('[data-ed-mn]').innerText();
  assert.ok(menuText.includes('Kdenlive') && menuText.includes('ChatCut') && menuText.includes('剪辑清单') && menuText.includes('先看交接说明'));
  await page.click('[data-ed-handoff="note"]');
  await page.waitForSelector('dialog[open] pre');
  assert.ok((await page.locator('dialog[open] pre').innerText()).includes('剪辑交接说明'));
  await page.click('dialog[open] [data-ed-dlg-close]');

  await page.click('[data-ed-reset]');
  await page.waitForSelector('dialog[open] p');
  assert.ok((await page.locator('dialog[open] p').innerText()).includes('现在这一份会留着'));
  await page.click('dialog[open] [data-ed-cancel]');

  assert.deepEqual(errors, []);
  await ctx.close();

  // 2. Interactive checks & draft-matched desktop/mobile captures (HTTP route overrides using real schema shape)
  const rich = makeRichDraftSample();
  const richShots = makeRichDraftShots();
  const richWaves = { status: 'ready', waves: makeDraftAmbWaves(rich.ambience) };
  const u = await openContext({ width: 1594, height: 884 }, 2);
  await routeShow(u.page, rich);
  await routeShots(u.page, richShots);
  await routeWaves(u.page, richWaves);
  await u.page.goto(`${ORIGIN}/#view=edit&projectId=${encodeURIComponent(PID)}`, { waitUntil: 'domcontentloaded' });
  await waitEditReady(u.page);
  await hydrateDraftShell(u.page);
  await u.page.waitForSelector('[data-ed-lib-unused="u-grass-01"]');
  await u.page.waitForSelector('[data-ed-lib-clip="6"]');
  await u.page.waitForSelector('.ed-amb-wave rect');

  // Scene pills match draft order (following shots.show)
  const scenes = await u.page.locator('[data-ed-scene]').allInnerTexts();
  assert.ok(scenes.includes('全部') && scenes.includes('山路') && scenes.includes('湖边') && scenes.includes('铁路') && scenes.includes('夜里') && scenes.includes('人像'));
  assert.deepEqual(scenes, ['全部', '出发', '山路', '湖边', '铁路', '夜里', '人像'], `scene order mismatch: ${JSON.stringify(scenes)}`);

  // Click 山路: exact 8 draft shots in order, first 7 checked, 8th (草地歇脚 01) unchecked
  await u.page.click('[data-ed-scene="山路"]');
  const roadCells = await u.page.evaluate(() => [...document.querySelectorAll('.ed-cells li button')].map(b => ({
    name: b.querySelector('.ty-body')?.textContent?.trim() || '',
    checked: Boolean(b.querySelector('.ed-ic-check')),
    unusedId: b.dataset.edLibUnused || '',
    clipIdx: b.dataset.edLibClip ?? '',
  })));
  assert.deepEqual(roadCells.map(c => c.name), [
    '山脊背影 01', '山谷和河 01', '盘山公路 01', '公路转弯 01',
    '山顶草坡 01', '林间路 01', '天黑的人影 01', '草地歇脚 01',
  ], `山路 cells mismatch: ${JSON.stringify(roadCells)}`);
  assert.deepEqual(roadCells.map(c => c.checked), [true, true, true, true, true, true, true, false]);
  assert.equal(roadCells[7].unusedId, 'u-grass-01');
  await u.page.click('[data-ed-scene=""]');

  // Left clip click syncs playhead, timeline, right panel
  await u.page.click('[data-ed-lib-clip="6"]');
  assert.equal(await u.page.locator('[data-ed-clipname]').innerText(), '公路转弯');
  assert.equal(await u.page.locator('[data-ed-cur]').innerText(), '0:19.00');
  assert.equal(await u.page.locator('[data-ed-tl-clip="6"]').getAttribute('aria-current'), 'true');

  // Clicking unused shot does NOT jump timeline and shows hint
  await u.page.click('[data-ed-lib-unused="u-grass-01"]');
  assert.equal(await u.page.locator('[data-ed-clipname]').innerText(), '公路转弯');
  assert.equal(await u.page.locator('[data-ed-cur]').innerText(), '0:19.00');
  assert.ok((await u.page.locator('[data-ed-banners]').innerText()).includes('这个镜头没用进来，在 Concat 里加'));
  await u.page.click('[data-ed-lib-clip="6"]');
  assert.equal((await u.page.locator('[data-ed-banners]').innerText()).includes('这个镜头没用进来'), false);

  // Verify no overlap on timeline
  const noOverlap = await u.page.evaluate(() => {
    const c6 = document.querySelector('[data-ed-tl-clip="6"]')?.getBoundingClientRect();
    const c7 = document.querySelector('[data-ed-tl-clip="7"]')?.getBoundingClientRect();
    return Boolean(c6 && c7 && c6.right <= c7.left + 2);
  });
  assert.equal(noOverlap, true, 'TIMELINE_CLIP_OVERLAP');

  // Timeline clip click syncs all three
  await u.page.click('[data-ed-tl-clip="12"]');
  assert.equal(await u.page.locator('[data-ed-clipname]').innerText(), '码头日落');
  assert.equal(await u.page.locator('[data-ed-cur]').innerText(), '0:35.20');

  // Zoom in twice then zoom out twice restores original width
  const w0 = await u.page.evaluate(() => document.querySelector('[data-ed-tracks]').getBoundingClientRect().width);
  await u.page.click('[data-ed-zoom-in]');
  await u.page.click('[data-ed-zoom-in]');
  const w2 = await u.page.evaluate(() => document.querySelector('[data-ed-tracks]').getBoundingClientRect().width);
  assert.ok(w2 > w0 * 1.8);
  await u.page.click('[data-ed-zoom-out]');
  await u.page.click('[data-ed-zoom-out]');
  const wBack = await u.page.evaluate(() => document.querySelector('[data-ed-tracks]').getBoundingClientRect().width);
  assert.ok(Math.abs(wBack - w0) <= 1);

  // Seek to ~19.12s and select 公路转弯
  await seekAndSelectCurve(u.page);
  assert.equal(await u.page.locator('[data-ed-meta]').innerText(), '1920 × 1080，60 帧');
  assert.ok((await u.page.locator('[data-ed-sub]').innerText()).includes('第 4 版草稿，21:34 自动存过'));

  // Item 1: .btn borders and padding not wiped by reset
  const btnMetrics = await u.page.evaluate(() => {
    const pick = sel => {
      const el = document.querySelector(sel);
      if (!el) return null;
      const cs = getComputedStyle(el);
      return {
        bw: parseFloat(cs.borderTopWidth),
        padL: parseFloat(cs.paddingLeft),
        padR: parseFloat(cs.paddingRight),
        bg: cs.backgroundColor,
        color: cs.color,
      };
    };
    return {
      reset: pick('[data-ed-reset]'),
      primary: pick('[data-ed-primary]'),
      openBtn: pick('[data-ed-open-btn]'),
      propGo: pick('[data-ed-open-clip]'),
    };
  });
  assert.ok(btnMetrics.reset.bw >= 1, `reset button missing border: ${JSON.stringify(btnMetrics.reset)}`);
  assert.ok(btnMetrics.reset.padL >= 10 && btnMetrics.reset.padR >= 10, `reset button missing padding: ${JSON.stringify(btnMetrics.reset)}`);
  assert.ok(btnMetrics.primary.padL >= 10 && btnMetrics.primary.padR >= 10, `primary button missing padding: ${JSON.stringify(btnMetrics.primary)}`);
  metrics.btnMetrics = btnMetrics;

  // Item 8: enabled action buttons use bright ink, NOT muted gray
  const mutedColor = await u.page.evaluate(() => getComputedStyle(document.querySelector('.ed-tools-msg')).color);
  assert.notEqual(btnMetrics.openBtn.color, mutedColor, 'openBtn text must be bright when enabled');
  assert.notEqual(btnMetrics.propGo.color, mutedColor, 'propGo text must be bright when enabled');

  // Item 2: slim sidebar 44x42 button centered in 60px rail, SVG centered inside button (<=2px diff)
  const railChecks = await u.page.evaluate(() => {
    const side = document.querySelector('#app > .side').getBoundingClientRect();
    const btns = [...document.querySelectorAll('#app > .side .nav button')];
    return btns.map(btn => {
      const br = btn.getBoundingClientRect();
      const svg = btn.querySelector('svg');
      const sr = svg ? svg.getBoundingClientRect() : null;
      return {
        label: btn.getAttribute('aria-label'),
        w: Math.round(br.width),
        h: Math.round(br.height),
        btnCenterDiffX: Number(Math.abs((br.left + br.width / 2) - (side.left + side.width / 2)).toFixed(2)),
        iconCenterDiffX: sr ? Number(Math.abs((sr.left + sr.width / 2) - (br.left + br.width / 2)).toFixed(2)) : 99,
        iconCenterDiffY: sr ? Number(Math.abs((sr.top + sr.height / 2) - (br.top + br.height / 2)).toFixed(2)) : 99,
      };
    });
  });
  for (const rc of railChecks) {
    assert.ok(Math.abs(rc.w - 44) <= 1 && Math.abs(rc.h - 42) <= 1, `rail cell size bad: ${JSON.stringify(rc)}`);
    assert.ok(rc.btnCenterDiffX <= 2, `rail cell not centered: ${JSON.stringify(rc)}`);
    assert.ok(rc.iconCenterDiffX <= 2 && rc.iconCenterDiffY <= 2, `rail icon not centered: ${JSON.stringify(rc)}`);
  }
  metrics.railChecks = railChecks;

  // Item 4: single music wave rendered (NOT 波形没读到), 200 bars, quiet bar color within 4 per RGB channel of #40585B
  const waveBars = await u.page.locator('.ed-mus-wave rect').count();
  assert.equal(waveBars, 200, `expected 200 music wave bars, got ${waveBars}`);
  assert.equal((await u.page.locator('.ed-mus').innerText()).includes('波形没读到'), false);
  const musDimColor = await u.page.evaluate(() => {
    const rect = document.querySelector('.ed-mus-wave rect[fill="var(--ed-mus-dim)"]');
    if (!rect) return null;
    const raw = getComputedStyle(rect).fill;
    const mRgb = raw.match(/rgba?\((\d+),\s*(\d+),\s*(\d+)/);
    if (mRgb) return [Number(mRgb[1]), Number(mRgb[2]), Number(mRgb[3])];
    const mSrgb = raw.match(/color\(srgb\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)/);
    if (mSrgb) return [Math.round(Number(mSrgb[1]) * 255), Math.round(Number(mSrgb[2]) * 255), Math.round(Number(mSrgb[3]) * 255)];
    return null;
  });
  assert.ok(Array.isArray(musDimColor) && musDimColor.length === 3, `missing --ed-mus-dim fill: ${musDimColor}`);
  for (let i = 0; i < 3; i++) {
    const target = [64, 88, 91][i];
    assert.ok(Math.abs(musDimColor[i] - target) <= 4, `--ed-mus-dim ch${i}: got ${JSON.stringify(musDimColor)} expected [64,88,91] tol=4`);
  }
  metrics.musDimColor = musDimColor;

  // Item 0: draft colors (<=6 per RGB channel), right button placement, hundredths rounding
  await u.page.evaluate(() => {
    const v = document.querySelector('[data-ed-video]');
    if (v) {
      Object.defineProperty(v, 'paused', { configurable: true, get: () => false });
      Object.defineProperty(v, 'ended', { configurable: true, get: () => false });
      Object.defineProperty(v, 'currentTime', { configurable: true, get: () => 19.119, set: () => {} });
      v.dispatchEvent(new Event('timeupdate'));
    }
  });
  assert.equal(await u.page.locator('[data-ed-cur]').innerText(), '0:19.12', '19.119 must round to 0:19.12');
  await u.page.evaluate(() => {
    const v = document.querySelector('[data-ed-video]');
    if (v) {
      Object.defineProperty(v, 'currentTime', { configurable: true, get: () => 19.996, set: () => {} });
      v.dispatchEvent(new Event('timeupdate'));
    }
  });
  assert.equal(await u.page.locator('[data-ed-cur]').innerText(), '0:20.00', '19.996 must round to 0:20.00');
  await u.page.evaluate(() => {
    const v = document.querySelector('[data-ed-video]');
    if (v) {
      delete v.paused;
      delete v.ended;
      delete v.currentTime;
    }
  });
  await seekAndSelectCurve(u.page);
  const e09cColors = await u.page.evaluate(() => {
    const parseCssColor = raw => {
      if (!raw) return null;
      const mRgb = raw.match(/rgba?\((\d+),\s*(\d+),\s*(\d+)/);
      if (mRgb) return [Number(mRgb[1]), Number(mRgb[2]), Number(mRgb[3])];
      const mSrgb = raw.match(/color\(srgb\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)/);
      if (mSrgb) return [Math.round(Number(mSrgb[1]) * 255), Math.round(Number(mSrgb[2]) * 255), Math.round(Number(mSrgb[3]) * 255)];
      return null;
    };
    const rgb = sel => {
      const el = document.querySelector(sel);
      return el ? parseCssColor(getComputedStyle(el).color) : null;
    };
    const bg = sel => {
      const el = document.querySelector(sel);
      return el ? parseCssColor(getComputedStyle(el).backgroundColor) : null;
    };
    const subEl = document.querySelector('.ed-prop-sub');
    const goEl = document.querySelector('[data-ed-open-clip]');
    const propEl = document.querySelector('.ed-prop');
    const captDesktopSize = parseFloat(getComputedStyle(document.querySelector('[data-ed-capt]')).fontSize);
    const backEl = document.querySelector('[data-ed-back]');
    const backR = backEl.getBoundingClientRect();
    const titleR = document.querySelector('[data-ed-title]').getBoundingClientRect();
    const cvR = document.querySelector('.ed-cells .ed-cv').getBoundingClientRect();
    const chkR = document.querySelector('.ed-cells .ed-ic-check').getBoundingClientRect();
    const chkSvgR = document.querySelector('.ed-cells .ed-ic-check .ed-ic').getBoundingClientRect();
    return {
      capInk: rgb('.ed-cap .ty-label'),
      capBg: bg('.ed-cap button'),
      clipInk: rgb('.ed-vid .ed-clip-lbl'),
      clipBg: bg('.ed-vid button'),
      propDimInk: rgb('.ed-prop .ed-dim'),
      propVals: [...document.querySelectorAll('.ed-pr .ed-val')].map(el => parseCssColor(getComputedStyle(el).color)),
      musicTitle: rgb('.ed-mus-title'),
      viewBg: bg('.ed-view'),
      libBg: bg('.ed-lib'),
      propBg: bg('.ed-prop'),
      tlBg: bg('.ed-tl'),
      libCurrentOutline: getComputedStyle(document.querySelector('.ed-cells button[aria-current="true"] .ed-cv')).outlineStyle,
      libCvAfterShadow: getComputedStyle(document.querySelector('.ed-cells .ed-cv'), '::after').boxShadow,
      clipLblStyle: (() => {
        const el = document.querySelector('.ed-vid .ed-clip-lbl');
        const cs = getComputedStyle(el);
        return { ws: cs.whiteSpace, to: cs.textOverflow, ov: cs.overflow, sh: el.scrollHeight, ch: el.clientHeight };
      })(),
      zoomGap: Number((document.querySelector('[data-ed-zoom-in]').getBoundingClientRect().left - document.querySelector('[data-ed-zoom-out]').getBoundingClientRect().right).toFixed(1)),
      subBottom: subEl ? Math.round(subEl.getBoundingClientRect().bottom) : 0,
      goTop: goEl ? Math.round(goEl.getBoundingClientRect().top) : 0,
      goBottom: goEl ? Math.round(goEl.getBoundingClientRect().bottom) : 0,
      propBottom: propEl ? Math.round(propEl.getBoundingClientRect().bottom) : 0,
      captDesktopSize,
      backW: Math.round(backR.width),
      backH: Math.round(backR.height),
      backRadius: getComputedStyle(backEl).borderRadius,
      titleLeft: Math.round(titleR.left),
      cvRatio: Number((cvR.width / cvR.height).toFixed(2)),
      chkDiffX: Number(Math.abs((chkSvgR.left + chkSvgR.width / 2) - (chkR.left + chkR.width / 2)).toFixed(2)),
      chkDiffY: Number(Math.abs((chkSvgR.top + chkSvgR.height / 2) - (chkR.top + chkR.height / 2)).toFixed(2)),
    };
  });
  const closeRgb = (actual, target, tol = 6, label = '') => {
    assert.ok(Array.isArray(actual) && actual.length === 3, `${label}: missing color ${actual}`);
    for (let i = 0; i < 3; i++) {
      assert.ok(Math.abs(actual[i] - target[i]) <= tol, `${label} ch${i}: got ${JSON.stringify(actual)} expected ${JSON.stringify(target)} tol=${tol}`);
    }
  };
  closeRgb(e09cColors.capInk, [228, 235, 235], 3, 'capInk');
  closeRgb(e09cColors.clipInk, [214, 236, 238], 3, 'clipInk');
  closeRgb(e09cColors.clipBg, [36, 70, 74], 3, 'clipBg');
  closeRgb(e09cColors.propDimInk, [125, 140, 142], 2, 'propDimInk');
  assert.ok(e09cColors.propVals.length >= 2, `expected speed/gain values: ${JSON.stringify(e09cColors.propVals)}`);
  e09cColors.propVals.forEach((c, idx) => closeRgb(c, [228, 235, 235], 3, `propVal${idx}`));
  assert.equal(e09cColors.backW, 88, `back button width must be 88, got ${e09cColors.backW}`);
  assert.equal(e09cColors.backH, 36, `back button height must be 36, got ${e09cColors.backH}`);
  assert.equal(e09cColors.backRadius, '8px', `back button radius must be 8px, got ${e09cColors.backRadius}`);
  assert.ok(Math.abs(e09cColors.titleLeft - 174) <= 2, `desktop title left expected ~174, got ${e09cColors.titleLeft}`);
  assert.ok(Math.abs(e09cColors.cvRatio - 1.6) <= 0.05, `left thumb ratio must be 16:10 (~1.6), got ${e09cColors.cvRatio}`);
  assert.ok(e09cColors.chkDiffX <= 1 && e09cColors.chkDiffY <= 1, `checkmark must be centered in circle: ${JSON.stringify(e09cColors)}`);
  closeRgb(e09cColors.musicTitle, [111, 208, 216], 6, 'musicTitle');
  closeRgb(e09cColors.viewBg, [10, 16, 16], 6, 'viewBg');
  closeRgb(e09cColors.libBg, [21, 31, 33], 6, 'libBg');
  closeRgb(e09cColors.propBg, [21, 31, 33], 6, 'propBg');
  closeRgb(e09cColors.tlBg, [21, 31, 33], 6, 'tlBg');
  closeRgb(e09cColors.capBg, [59, 74, 77], 2, 'capBg-l38a');
  closeRgb(e09cColors.viewBg, [10, 15, 16], 2, 'viewBg-l38a');
  closeRgb(e09cColors.libBg, [21, 30, 32], 2, 'libBg-l38a');
  closeRgb(e09cColors.propBg, [21, 30, 32], 2, 'propBg-l38a');
  closeRgb(e09cColors.tlBg, [21, 30, 32], 2, 'tlBg-l38a');
  assert.equal(e09cColors.libCurrentOutline, 'none', 'left current thumb must not have cyan outline');
  assert.ok(e09cColors.libCvAfterShadow && e09cColors.libCvAfterShadow.includes('inset'), `left thumb missing 1px inset border: ${e09cColors.libCvAfterShadow}`);
  assert.equal(e09cColors.clipLblStyle.ws, 'nowrap');
  assert.equal(e09cColors.clipLblStyle.to, 'ellipsis');
  assert.ok(e09cColors.clipLblStyle.sh <= e09cColors.clipLblStyle.ch + 1, `timeline clip label must stay 1 line: ${JSON.stringify(e09cColors.clipLblStyle)}`);
  assert.ok(Math.abs(e09cColors.zoomGap - 4) <= 0.5, `zoom button gap must be 4px, got ${e09cColors.zoomGap}`);
  // Item 5: direct proportional wave bar heights and 0.62 threshold
  const waveCheck = await u.page.evaluate(() => {
    const musRects = [...document.querySelectorAll('.ed-mus-wave rect')].map(r => ({
      h: parseFloat(r.getAttribute('height')),
      fill: r.getAttribute('fill'),
    }));
    const ambRects = [...document.querySelectorAll('.ed-amb-wave rect')].map(r => ({
      h: parseFloat(r.getAttribute('height')),
      fill: r.getAttribute('fill'),
    }));
    return {
      musCount: musRects.length,
      musBright: musRects.filter(r => r.fill === 'var(--hi)').length,
      musFirst: musRects[0],
      musIdx27: musRects[27], // 0.544 -> dim (<0.62), h=19.6
      musIdx28: musRects[28], // 0.747 -> bright (>=0.62), h=26.9
      ambCount: ambRects.length,
      ambBright: ambRects.filter(r => r.fill === 'var(--ed-amb-hi)').length,
      ambFirst: ambRects[0], // 0.429 -> dim, h=10.3
      ambIdx5: ambRects[5],  // 0.625 -> bright, h=15.0
    };
  });
  assert.equal(waveCheck.musCount, 200);
  assert.equal(waveCheck.musBright, 157, `music bright bar count must match draft 157: ${JSON.stringify(waveCheck)}`);
  assert.ok(Math.abs(waveCheck.musFirst.h - 2.9) <= 0.15 && waveCheck.musFirst.fill === 'var(--ed-mus-dim)');
  assert.ok(Math.abs(waveCheck.musIdx27.h - 19.6) <= 0.15 && waveCheck.musIdx27.fill === 'var(--ed-mus-dim)');
  assert.ok(Math.abs(waveCheck.musIdx28.h - 26.9) <= 0.15 && waveCheck.musIdx28.fill === 'var(--hi)');
  assert.equal(waveCheck.ambCount, 207);
  assert.equal(waveCheck.ambBright, 131, `ambience bright bar count must match draft 131: ${JSON.stringify(waveCheck)}`);
  assert.ok(Math.abs(waveCheck.ambFirst.h - 10.3) <= 0.15 && waveCheck.ambFirst.fill === 'var(--ed-amb-dim)');
  assert.ok(Math.abs(waveCheck.ambIdx5.h - 15.0) <= 0.15 && waveCheck.ambIdx5.fill === 'var(--ed-amb-hi)');
  metrics.waveCheck = waveCheck;
  assert.ok(e09cColors.goTop - e09cColors.subBottom <= 40, `right button should follow subtitle text: ${JSON.stringify(e09cColors)}`);
  assert.ok(e09cColors.propBottom - e09cColors.goBottom > 120, `right button must not stick to bottom: ${JSON.stringify(e09cColors)}`);
  metrics.e09cColors = e09cColors;

  // Clip without subtitle: button sits directly under 现场声 / clip summary
  await u.page.click('[data-ed-tl-clip="7"]');
  const noSubGap = await u.page.evaluate(() => {
    const prop = document.querySelector('.ed-prop');
    const go = document.querySelector('[data-ed-open-clip]');
    const prev = go?.parentElement?.previousElementSibling;
    return {
      gap: prev && go ? Math.round(go.getBoundingClientRect().top - prev.getBoundingClientRect().bottom) : 999,
      bottomSpace: prop && go ? Math.round(prop.getBoundingClientRect().bottom - go.getBoundingClientRect().bottom) : 0,
    };
  });
  assert.ok(noSubGap.gap <= 40 && noSubGap.bottomSpace > 120, `no-subtitle right button gap bad: ${JSON.stringify(noSubGap)}`);
  await seekAndSelectCurve(u.page);

  // Item 5: ambience track shows real amber vertical SVG bars, NO border, NO inner text, keeps title
  const ambCheck = await u.page.evaluate(() => {
    const btns = [...document.querySelectorAll('[data-ed-tl-amb]')];
    return btns.map(b => {
      const svg = b.querySelector('.ed-amb-wave');
      const bars = b.querySelectorAll('.ed-amb-wave rect');
      const bcs = getComputedStyle(b);
      const scs = svg ? getComputedStyle(svg) : null;
      const firstRect = bars[0];
      const vb = svg ? (svg.getAttribute('viewBox') || '').split(/\s+/).map(Number) : [];
      return {
        text: b.textContent.trim(),
        title: b.getAttribute('title') || '',
        barCount: bars.length,
        hasFlatBar: Boolean(b.querySelector('.ed-amb-bar')),
        borderW: parseFloat(bcs.borderTopWidth) || 0,
        padT: scs ? parseFloat(scs.paddingTop) || 0 : -1,
        padB: scs ? parseFloat(scs.paddingBottom) || 0 : -1,
        padL: scs ? parseFloat(scs.paddingLeft) || 0 : -1,
        padR: scs ? parseFloat(scs.paddingRight) || 0 : -1,
        vbH: vb[3] || 0,
        rectW: firstRect ? firstRect.getAttribute('width') : '',
        rectRx: firstRect ? firstRect.getAttribute('rx') : '',
        stepX: bars.length >= 2 ? Number(bars[1].getAttribute('x')) - Number(bars[0].getAttribute('x')) : 0,
      };
    });
  });
  assert.equal(ambCheck.length, 4);
  assert.deepEqual(ambCheck.map(a => a.barCount), [50, 45, 70, 42], `ambience bar counts must match draft 207: ${JSON.stringify(ambCheck)}`);
  for (const ac of ambCheck) {
    assert.equal(ac.text, '', `ambience bar must not show text inside: ${JSON.stringify(ac)}`);
    assert.ok(ac.title.length > 0, 'ambience bar must keep title');
    assert.ok(ac.barCount >= 10, `expected amber waveform bars: ${JSON.stringify(ac)}`);
    assert.equal(ac.hasFlatBar, false, `unexpected flat bar when peaks exist: ${JSON.stringify(ac)}`);
    assert.equal(ac.borderW, 0, `ambience segment must not have 1px border: ${JSON.stringify(ac)}`);
    assert.equal(ac.padT, 3, `ambience wave paddingTop must be 3: ${JSON.stringify(ac)}`);
    assert.equal(ac.padB, 3, `ambience wave paddingBottom must be 3: ${JSON.stringify(ac)}`);
    assert.equal(ac.padL, 0, `ambience wave paddingLeft must be 0: ${JSON.stringify(ac)}`);
    assert.equal(ac.padR, 0, `ambience wave paddingRight must be 0: ${JSON.stringify(ac)}`);
    assert.equal(ac.vbH, 24, `ambience wave viewBox height must be 24: ${JSON.stringify(ac)}`);
    assert.equal(ac.rectW, '2.4', `ambience rect width must be 2.4: ${JSON.stringify(ac)}`);
    assert.equal(ac.rectRx, '1', `ambience rect rx must be 1: ${JSON.stringify(ac)}`);
    assert.equal(ac.stepX, 4, `ambience rect step must be 4: ${JSON.stringify(ac)}`);
  }

  const tyBody = await u.page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--ty-body-size').trim());
  assert.ok(tyBody, '--ty-body-size missing');
  const overflowU = await u.page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  assert.ok(overflowU <= 1, `overflowU=${overflowU}`);

  const measureCapt = async page => page.evaluate(() => {
    const capt = document.querySelector('[data-ed-capt]');
    const mon = document.querySelector('.ed-mon');
    if (!capt || !mon || capt.hidden) return null;
    const cr = capt.getBoundingClientRect();
    const fr = mon.getBoundingClientRect();
    const cs = getComputedStyle(capt);
    const range = document.createRange();
    range.selectNodeContents(capt);
    const textRect = range.getBoundingClientRect();
    const bottomPx = fr.bottom - cr.bottom;
    const expectedBottomPx = fr.height * 0.12;
    return {
      text: capt.textContent,
      fontSize: parseFloat(cs.fontSize),
      lineHeight: parseFloat(cs.lineHeight),
      fontWeight: cs.fontWeight,
      bottomPx: Math.round(bottomPx * 100) / 100,
      frameH: Math.round(fr.height * 100) / 100,
      expectedBottomPx: Math.round(expectedBottomPx * 100) / 100,
      bottomGapDiffPx: Math.round(Math.abs(bottomPx - expectedBottomPx) * 100) / 100,
      topPx: Math.round((cr.top - fr.top) * 100) / 100,
      textTopAbs: Math.round(textRect.top * 10) / 10,
      textWidthPx: Math.round(textRect.width * 100) / 100,
      classes: capt.className,
    };
  });

  metrics.u1594 = await u.page.evaluate(() => {
    const pick = sel => {
      const el = document.querySelector(sel);
      if (!el) return null;
      const r = el.getBoundingClientRect();
      const s = getComputedStyle(el);
      return { left: Math.round(r.left), top: Math.round(r.top), width: Math.round(r.width), height: Math.round(r.height), fontSize: s.fontSize, bg: s.backgroundColor };
    };
    return {
      side: pick('#app > .side'),
      head: pick('[data-design-id="edit-head"]'),
      area: pick('[data-design-id="edit-area"]'),
      lib: pick('.ed-lib'),
      view: pick('.ed-view'),
      prop: pick('.ed-prop'),
      tl: pick('.ed-tl'),
      mon: pick('.ed-mon'),
      trans: pick('.ed-trans'),
      tools: pick('.ed-tools'),
      tracks: pick('.ed-tracks'),
      cap: pick('.ed-cap'),
      vid: pick('.ed-vid'),
      amb: pick('.ed-amb'),
      mus: pick('.ed-mus'),
    };
  });
  assert.equal(metrics.u1594.side.width, 60);
  assert.equal(metrics.u1594.lib.width, 268);
  assert.equal(metrics.u1594.prop.width, 236);
  assert.equal(metrics.u1594.tl.height, 286);
  const uCapt = await measureCapt(u.page);
  assert.ok(uCapt, 'desktop 1594 caption should be visible');
  assert.equal(uCapt.fontSize, 24, `desktop 1594 caption fontSize=${JSON.stringify(uCapt)}`);
  assert.ok(Math.abs(uCapt.lineHeight - 33.6) <= 0.1, `desktop 1594 caption lineHeight=${JSON.stringify(uCapt)}`);
  assert.equal(uCapt.fontWeight, '600', `desktop 1594 caption fontWeight=${JSON.stringify(uCapt)}`);
  assert.ok(uCapt.bottomGapDiffPx <= 1, `desktop 1594 caption bottom 12% diff > 1px: ${JSON.stringify(uCapt)}`);
  assert.ok(Math.abs(uCapt.textTopAbs - 449) <= 2, `desktop 1594 caption textTop expected ~449: ${JSON.stringify(uCapt)}`);
  assert.ok(uCapt.classes.includes('ty-page-title') && !uCapt.classes.includes('ty-card-title'), `desktop 1594 caption classes: ${uCapt.classes}`);
  metrics.u1594.capt = uCapt;

  // Item 12: before full screenshot, click 山路 and scroll left cells to top
  await u.page.click('[data-ed-scene="山路"]');
  await u.page.evaluate(() => {
    const c = document.querySelector('.ed-cells');
    if (c) c.scrollTop = 0;
  });
  await u.page.waitForFunction(() => [...document.querySelectorAll('.ed-cells img')].every(img => img.complete && img.naturalWidth > 0), undefined, { timeout: 10000 });
  await u.page.screenshot({ path: path.join(EVIDENCE_DIR, 'edit-u-full.png'), fullPage: false, animations: 'disabled' });
  await u.ctx.close();

  // Desktop 1920x1080 (1x)
  const d1 = await openContext({ width: 1920, height: 1080 }, 1);
  await routeShow(d1.page, rich);
  await routeShots(d1.page, richShots);
  await routeWaves(d1.page, richWaves);
  await d1.page.goto(`${ORIGIN}/#view=edit&projectId=${encodeURIComponent(PID)}`, { waitUntil: 'domcontentloaded' });
  await waitEditReady(d1.page);
  await hydrateDraftShell(d1.page);
  await d1.page.waitForSelector('[data-ed-lib-unused="u-grass-01"]');
  await seekAndSelectCurve(d1.page);
  await d1.page.click('[data-ed-scene="山路"]');
  await d1.page.evaluate(() => {
    const c = document.querySelector('.ed-cells');
    if (c) c.scrollTop = 0;
  });
  await d1.page.waitForSelector('.ed-amb-wave rect');
  await d1.page.waitForFunction(() => [...document.querySelectorAll('.ed-cells img')].every(img => img.complete && img.naturalWidth > 0), undefined, { timeout: 10000 });
  metrics.d1920 = await d1.page.evaluate(() => {
    const pick = sel => {
      const el = document.querySelector(sel);
      if (!el) return null;
      const r = el.getBoundingClientRect();
      return { left: Math.round(r.left), top: Math.round(r.top), width: Math.round(r.width), height: Math.round(r.height) };
    };
    return {
      side: pick('#app > .side'),
      head: pick('[data-design-id="edit-head"]'),
      area: pick('[data-design-id="edit-area"]'),
      lib: pick('.ed-lib'),
      view: pick('.ed-view'),
      prop: pick('.ed-prop'),
      tl: pick('.ed-tl'),
      trans: pick('.ed-trans'),
      tools: pick('.ed-tools'),
      cap: pick('.ed-cap'),
      vid: pick('.ed-vid'),
      amb: pick('.ed-amb'),
      mus: pick('.ed-mus'),
      sideW: Math.round(document.querySelector('#app > .side').getBoundingClientRect().width),
      libW: Math.round(document.querySelector('.ed-lib').getBoundingClientRect().width),
      propW: Math.round(document.querySelector('.ed-prop').getBoundingClientRect().width),
      tlH: Math.round(document.querySelector('.ed-tl').getBoundingClientRect().height),
      overflow: document.documentElement.scrollWidth - window.innerWidth,
    };
  });
  assert.equal(metrics.d1920.sideW, 60);
  assert.equal(metrics.d1920.tlH, 286);
  assert.ok(metrics.d1920.overflow <= 1);
  const dCapt = await measureCapt(d1.page);
  assert.ok(dCapt, 'desktop 1920 caption should be visible');
  assert.equal(dCapt.fontSize, 24, `desktop 1920 caption fontSize=${JSON.stringify(dCapt)}`);
  assert.ok(Math.abs(dCapt.lineHeight - 33.6) <= 0.1, `desktop 1920 caption lineHeight=${JSON.stringify(dCapt)}`);
  assert.equal(dCapt.fontWeight, '600', `desktop 1920 caption fontWeight=${JSON.stringify(dCapt)}`);
  assert.ok(dCapt.bottomGapDiffPx <= 1, `desktop 1920 caption bottom 12% diff > 1px: ${JSON.stringify(dCapt)}`);
  assert.ok(dCapt.classes.includes('ty-page-title') && !dCapt.classes.includes('ty-card-title'), `desktop 1920 caption classes: ${dCapt.classes}`);
  metrics.d1920.capt = dCapt;
  await d1.page.screenshot({ path: path.join(EVIDENCE_DIR, 'edit-d-full.png'), fullPage: false, animations: 'disabled' });
  await d1.ctx.close();

  // Narrow-tall desktop 1280x1100: caption must stay wholly inside .ed-mon-frame,
  // with its bottom edge 5%..15% of frame height above the frame bottom.
  const tallCtx = await openContext({ width: 1280, height: 1100 }, 1);
  await routeShow(tallCtx.page, rich);
  await routeWaves(tallCtx.page, richWaves);
  await tallCtx.page.goto(`${ORIGIN}/#view=edit&projectId=${encodeURIComponent(PID)}`, { waitUntil: 'domcontentloaded' });
  await waitEditReady(tallCtx.page);
  await seekAndSelectCurve(tallCtx.page);
  const tallCapt = await tallCtx.page.evaluate(() => {
    const capt = document.querySelector('[data-ed-capt]');
    const frame = document.querySelector('.ed-mon-frame');
    if (!capt || !frame || capt.hidden) return null;
    const cr = capt.getBoundingClientRect();
    const fr = frame.getBoundingClientRect();
    const bottomGap = fr.bottom - cr.bottom;
    return {
      insideFrame: frame.contains(capt),
      topIn: cr.top >= fr.top - 0.5,
      bottomIn: cr.bottom <= fr.bottom + 0.5,
      leftIn: cr.left >= fr.left - 0.5,
      rightIn: cr.right <= fr.right + 0.5,
      bottomGapPx: Number(bottomGap.toFixed(2)),
      frameH: Number(fr.height.toFixed(2)),
      bottomRatio: Number((bottomGap / fr.height).toFixed(4)),
    };
  });
  assert.ok(tallCapt, '1280x1100 caption should be visible');
  assert.ok(
    tallCapt.topIn && tallCapt.bottomIn && tallCapt.leftIn && tallCapt.rightIn,
    `1280x1100 caption must lie wholly inside .ed-mon-frame: ${JSON.stringify(tallCapt)}`,
  );
  assert.equal(tallCapt.insideFrame, true, `1280x1100 caption must be a child of .ed-mon-frame: ${JSON.stringify(tallCapt)}`);
  assert.ok(
    tallCapt.bottomRatio >= 0.05 && tallCapt.bottomRatio <= 0.15,
    `1280x1100 caption bottom ratio must be within 5%..15% of frame height: ${JSON.stringify(tallCapt)}`,
  );
  metrics.tall1280 = tallCapt;
  await tallCtx.ctx.close();

  // Mobile 390x844 (2x) + Item 9 auto-scroll checks
  const m1 = await openContext({ width: 390, height: 844 }, 2);
  await routeShow(m1.page, rich);
  await routeShots(m1.page, richShots);
  await routeWaves(m1.page, richWaves);
  await m1.page.goto(`${ORIGIN}/#view=edit&projectId=${encodeURIComponent(PID)}`, { waitUntil: 'domcontentloaded' });
  await waitEditReady(m1.page);
  await hydrateDraftShell(m1.page);
  await seekAndSelectCurve(m1.page);
  await m1.page.waitForSelector('.ed-amb-wave rect');
  const editShortTaps = await m1.page.evaluate(() => {
    __SHORT_TAPS_JS__
    const prev = document.querySelector('[data-ed-prev]');
    const next = document.querySelector('[data-ed-next]');
    return {
      short: shortTaps('.ed-cap button, .ed-vid button, .ed-amb button'),
      prevSeen: prev ? Math.round(prev.getBoundingClientRect().height) : 0,
      prevTap: prev ? tapHeight(prev) : 0,
      nextSeen: next ? Math.round(next.getBoundingClientRect().height) : 0,
      nextTap: next ? tapHeight(next) : 0,
    };
  });
  assert.deepEqual(editShortTaps.short, [], `mobile edit has short tap targets: ${JSON.stringify(editShortTaps.short)}`);
  assert.equal(editShortTaps.prevSeen, 32);
  assert.ok(editShortTaps.prevTap >= 40, `prev cut tapHeight=${editShortTaps.prevTap}`);
  assert.equal(editShortTaps.nextSeen, 32);
  assert.ok(editShortTaps.nextTap >= 40, `next cut tapHeight=${editShortTaps.nextTap}`);
  metrics.editShortTaps = editShortTaps;
  const mobileCaptSize = await m1.page.evaluate(() => parseFloat(getComputedStyle(document.querySelector('[data-ed-capt]')).fontSize));
  assert.ok(mobileCaptSize <= 16 && mobileCaptSize < e09cColors.captDesktopSize - 4, `mobile caption should be smaller: mobile=${mobileCaptSize} desktop=${e09cColors.captDesktopSize}`);
  const mCapt = await measureCapt(m1.page);
  assert.ok(mCapt, 'mobile 390 caption should be visible');
  assert.equal(mCapt.fontSize, 16, `mobile 390 caption fontSize=${JSON.stringify(mCapt)}`);
  assert.ok(Math.abs(mCapt.lineHeight - 22.4) <= 0.1, `mobile 390 caption lineHeight=${JSON.stringify(mCapt)}`);
  assert.equal(mCapt.fontWeight, '600', `mobile 390 caption fontWeight=${JSON.stringify(mCapt)}`);
  assert.ok(mCapt.bottomGapDiffPx <= 1, `mobile 390 caption bottom 12% diff > 1px: ${JSON.stringify(mCapt)}`);
  assert.ok(mCapt.classes.includes('ty-card-title') && !mCapt.classes.includes('ty-page-title'), `mobile 390 caption classes: ${mCapt.classes}`);
  metrics.mobileCaptSize = mobileCaptSize;
  const mobileCheck = await m1.page.evaluate(() => {
    const openBtn = document.querySelector('[data-ed-open-btn]');
    const openVisible = Boolean(openBtn && openBtn.getBoundingClientRect().width > 0 && getComputedStyle(openBtn).display !== 'none');
    const scroller = document.querySelector('.ed-tracks-scroll');
    const ph = document.querySelector('[data-ed-ph]');
    const phX = ph && scroller ? (ph.getBoundingClientRect().left - scroller.getBoundingClientRect().left) : -1;
    const pick = sel => {
      const el = document.querySelector(sel);
      if (!el) return null;
      const r = el.getBoundingClientRect();
      return { left: Math.round(r.left), top: Math.round(r.top), width: Math.round(r.width), height: Math.round(r.height) };
    };
    const backEl = document.querySelector('[data-ed-back]');
    const backR = backEl ? backEl.getBoundingClientRect() : null;
    const backAfter = backEl ? getComputedStyle(backEl, '::after') : null;
    const backHitH = backR
      ? Math.max(Math.round(backR.height), backAfter && backAfter.content !== 'none' ? Math.round(parseFloat(backAfter.height) || 0) : 0)
      : 0;
    const titleR = document.querySelector('[data-ed-title]')?.getBoundingClientRect();
    return {
      pageOverflow: document.documentElement.scrollWidth - window.innerWidth,
      tlCanScroll: Boolean(scroller && scroller.scrollWidth > scroller.clientWidth),
      scrollLeft: scroller ? Math.round(scroller.scrollLeft) : 0,
      phX: Math.round(phX),
      openVisible,
      hasPhoneBanner: document.body.innerText.includes('精修要在电脑上做，窗口窄的时候只能看。'),
      backW: backR ? Math.round(backR.width) : 0,
      backH: backR ? Math.round(backR.height) : 0,
      backHitH,
      backRadius: backEl ? getComputedStyle(backEl).borderRadius : '',
      titleLeft: titleR ? Math.round(titleR.left) : 0,
      phone: pick('[data-design-id="edit-phone"]'),
      head: pick('[data-design-id="edit-head"]'),
      area: pick('[data-design-id="edit-area"]'),
      view: pick('.ed-view'),
      tl: pick('.ed-tl'),
    };
  });
  assert.equal(mobileCheck.openVisible, false);
  assert.equal(mobileCheck.hasPhoneBanner, true);
  assert.equal(mobileCheck.tlCanScroll, true);
  assert.ok(mobileCheck.pageOverflow <= 1, `pageOverflow=${mobileCheck.pageOverflow}`);
  assert.ok(mobileCheck.phX > 150 && mobileCheck.phX < 340, `expected mobile playhead middle-right, got phX=${mobileCheck.phX}`);
  assert.equal(mobileCheck.backW, 88, `mobile back width must be 88, got ${mobileCheck.backW}`);
  assert.equal(mobileCheck.backH, 36, `mobile back height must be 36, got ${mobileCheck.backH}`);
  assert.ok(mobileCheck.backHitH >= 40, `mobile back hit height must be >= 40, got ${mobileCheck.backHitH}`);
  assert.equal(mobileCheck.backRadius, '8px', `mobile back radius must be 8px, got ${mobileCheck.backRadius}`);
  assert.ok(Math.abs(mobileCheck.titleLeft - 110) <= 2, `mobile title left expected ~110, got ${mobileCheck.titleLeft}`);
  metrics.m390 = mobileCheck;
  metrics.m390.capt = mCapt;

  await m1.page.screenshot({ path: path.join(EVIDENCE_DIR, 'edit-m-full.png'), fullPage: false, animations: 'disabled' });

  // User manual scroll must NOT be stolen on refresh
  const manualScroll = await m1.page.evaluate(() => {
    const s = document.querySelector('.ed-tracks-scroll');
    s.scrollLeft = 40;
    s.dispatchEvent(new Event('scroll'));
    return s.scrollLeft;
  });
  await m1.page.evaluate(() => window.dispatchEvent(new Event('focus')));
  await m1.page.waitForTimeout(150);
  const afterRefreshScroll = await m1.page.evaluate(() => document.querySelector('.ed-tracks-scroll').scrollLeft);
  assert.ok(Math.abs(afterRefreshScroll - manualScroll) <= 2, `refresh stole scrollLeft: ${manualScroll} -> ${afterRefreshScroll}`);
  // Explicit jump DOES scroll playhead into view
  await m1.page.click('[data-ed-next]');
  const afterJumpPhX = await m1.page.evaluate(() => {
    const s = document.querySelector('.ed-tracks-scroll').getBoundingClientRect();
    const ph = document.querySelector('[data-ed-ph]').getBoundingClientRect();
    return Math.round(ph.left - s.left);
  });
  assert.ok(afterJumpPhX > 120 && afterJumpPhX < 360, `jump did not scroll playhead into view: ${afterJumpPhX}`);
  // Viewport switch desktop <-> mobile keeps caption styles synced
  await seekAndSelectCurve(m1.page);
  await m1.page.setViewportSize({ width: 1594, height: 884 });
  await m1.page.waitForFunction(() => document.querySelector('[data-ed-capt]')?.classList.contains('ty-page-title'), undefined, { timeout: 5000 });
  const mToDCapt = await measureCapt(m1.page);
  assert.ok(mToDCapt && mToDCapt.fontSize === 24 && Math.abs(mToDCapt.lineHeight - 33.6) <= 0.1 && mToDCapt.fontWeight === '600' && mToDCapt.bottomGapDiffPx <= 1, `mobile->desktop caption mismatch: ${JSON.stringify(mToDCapt)}`);
  await m1.page.setViewportSize({ width: 390, height: 844 });
  await m1.page.waitForFunction(() => document.querySelector('[data-ed-capt]')?.classList.contains('ty-card-title'), undefined, { timeout: 5000 });
  const dToMCapt = await measureCapt(m1.page);
  assert.ok(dToMCapt && dToMCapt.fontSize === 16 && Math.abs(dToMCapt.lineHeight - 22.4) <= 0.1 && dToMCapt.fontWeight === '600' && dToMCapt.bottomGapDiffPx <= 1, `desktop->mobile caption mismatch: ${JSON.stringify(dToMCapt)}`);
  await m1.ctx.close();

  // 2b. Dedicated assertions for Items 4, 6, 7, 10, 11
  // Item 4: Two songs -> one has wave, second says 波形没读到
  const twoSongCtx = await openContext({ width: 1594, height: 884 }, 1);
  await routeShow(twoSongCtx.page, makeRichDraftSample({
    music: { title: '夏夜公路' },
    musicSongs: [
      { title: '夏夜公路', start: 0.0, end: 26.0, offset: 0.0, duration: 52.0, peaks: DRAFT_PEAKS },
      { title: '山间晚风', start: 26.0, end: 52.0, offset: 0.0, duration: 40.0, peaks: null },
    ],
  }));
  await twoSongCtx.page.goto(`${ORIGIN}/#view=edit&projectId=${encodeURIComponent(PID)}`, { waitUntil: 'domcontentloaded' });
  await waitEditReady(twoSongCtx.page);
  const twoSongCheck = await twoSongCtx.page.evaluate(() => {
    const seg0 = document.querySelector('[data-ed-mus-seg="0"]');
    const seg1 = document.querySelector('[data-ed-mus-seg="1"]');
    return {
      seg0Bars: seg0 ? seg0.querySelectorAll('svg rect').length : 0,
      seg0NoWave: seg0 ? seg0.textContent.includes('波形没读到') : true,
      seg1Bars: seg1 ? seg1.querySelectorAll('svg rect').length : -1,
      seg1NoWave: seg1 ? seg1.textContent.includes('波形没读到') : false,
    };
  });
  assert.ok(twoSongCheck.seg0Bars > 20 && !twoSongCheck.seg0NoWave, JSON.stringify(twoSongCheck));
  assert.ok(twoSongCheck.seg1Bars === 0 && twoSongCheck.seg1NoWave, JSON.stringify(twoSongCheck));
  await twoSongCtx.ctx.close();

  // Item 6: spec null -> empty right side of transport
  const noSpecCtx = await openContext({ width: 1594, height: 884 }, 1);
  await routeShow(noSpecCtx.page, makeRichDraftSample({ spec: null }));
  await noSpecCtx.page.goto(`${ORIGIN}/#view=edit&projectId=${encodeURIComponent(PID)}`, { waitUntil: 'domcontentloaded' });
  await waitEditReady(noSpecCtx.page);
  assert.equal((await noSpecCtx.page.locator('[data-ed-meta]').innerText()).trim(), '');
  await noSpecCtx.ctx.close();

  // Item 7a: duration missing / null / 0 -> 时长没读到, no ruler, playhead hidden, equal-width clips
  for (const durVariant of ['missing', null, 0]) {
    const dCtx = await openContext({ width: 1594, height: 884 }, 1);
    const payload = makeRichDraftSample({ preview: null });
    if (durVariant === 'missing') delete payload.duration;
    else payload.duration = durVariant;
    await routeShow(dCtx.page, payload);
    await dCtx.page.goto(`${ORIGIN}/#view=edit&projectId=${encodeURIComponent(PID)}`, { waitUntil: 'domcontentloaded' });
    await waitEditReady(dCtx.page);
    const dc = await dCtx.page.evaluate(() => {
      const clips = [...document.querySelectorAll('[data-ed-tl-clip]')].map(b => b.getBoundingClientRect().width);
      const maxW = Math.max(...clips), minW = Math.min(...clips);
      return {
        timeText: document.querySelector('[data-ed-time]')?.textContent.trim() || '',
        ticks: document.querySelectorAll('[data-ed-rul] > *').length,
        phHidden: document.querySelector('[data-ed-ph]')?.hidden === true,
        clipCount: clips.length,
        spread: maxW - minW,
      };
    });
    assert.equal(dc.timeText, '时长没读到', `dur=${durVariant}: ${JSON.stringify(dc)}`);
    assert.equal(dc.ticks, 0, `dur=${durVariant}: ruler should be empty`);
    assert.equal(dc.phHidden, true, `dur=${durVariant}: playhead should be hidden`);
    assert.ok(dc.clipCount === 18 && dc.spread <= 2, `dur=${durVariant}: clips should be equal width: ${JSON.stringify(dc)}`);
    await dCtx.ctx.close();
  }

  // Item 7b: portrait preview uses object-fit:contain so all four corner colors remain visible
  const portCtx = await openContext({ width: 1594, height: 884 }, 1);
  const portClips = [{ id: 'p1', name: '竖屏镜头', frame: '/__fixture__/portrait.png', start: 0.0, end: 5.0, scene: null, speed: null, gainDb: null }];
  await routeShow(portCtx.page, makeRichDraftSample({ clips: portClips, subtitles: [], ambience: [], duration: 5.0, preview: null }));
  await portCtx.page.goto(`${ORIGIN}/#view=edit&projectId=${encodeURIComponent(PID)}`, { waitUntil: 'domcontentloaded' });
  await waitEditReady(portCtx.page);
  await portCtx.page.waitForFunction(() => {
    const img = document.querySelector('[data-ed-poster]');
    return img && !img.hidden && img.complete && img.naturalWidth > 0;
  }, { timeout: 10000 });
  const portCheck = await portCtx.page.evaluate(() => {
    const img = document.querySelector('[data-ed-poster]');
    const fit = getComputedStyle(img).objectFit;
    const c = document.createElement('canvas');
    c.width = img.naturalWidth;
    c.height = img.naturalHeight;
    const g = c.getContext('2d');
    g.drawImage(img, 0, 0);
    const pt = (x, y) => Array.from(g.getImageData(x, y, 1, 1).data.slice(0, 3));
    const frameR = document.querySelector('.ed-mon-frame').getBoundingClientRect();
    const imgR = img.getBoundingClientRect();
    return {
      fit,
      inside: imgR.left >= frameR.left - 1 && imgR.right <= frameR.right + 1 && imgR.top >= frameR.top - 1 && imgR.bottom <= frameR.bottom + 1,
      tl: pt(1, 1),
      tr: pt(c.width - 2, 1),
      bl: pt(1, c.height - 2),
      br: pt(c.width - 2, c.height - 2),
    };
  });
  assert.equal(portCheck.fit, 'contain');
  assert.equal(portCheck.inside, true);
  assert.ok(portCheck.tl[0] > 200 && portCheck.tr[1] > 180 && portCheck.bl[2] > 200 && portCheck.br[0] > 200 && portCheck.br[1] > 180, JSON.stringify(portCheck));
  await portCtx.ctx.close();

  // Item 7c: paused/ended/visibility/2s poll keeps time static; playing video survives 2s poll as same DOM element
  const playCtx = await openContext({ width: 1594, height: 884 }, 1);
  const pollSample = makeRichDraftSample({ exporting: { exportId: 'exp-p', startedAt: new Date(Date.now() - 10000).toISOString() } });
  let pollHits = 0;
  await routeShow(playCtx.page, () => {
    pollHits += 1;
    return pollSample;
  });
  await playCtx.page.goto(`${ORIGIN}/#view=edit&projectId=${encodeURIComponent(PID)}`, { waitUntil: 'domcontentloaded' });
  await waitEditReady(playCtx.page);
  await playCtx.page.waitForSelector('[data-ed-video]');
  // Paused: time & playhead stay put across 2s poll + focus
  const hitsBefore = pollHits;
  const pausedBefore = await playCtx.page.evaluate(() => ({
    cur: document.querySelector('[data-ed-cur]')?.textContent,
    ph: document.querySelector('[data-ed-ph]')?.style.left,
  }));
  await playCtx.page.evaluate(() => { window.dispatchEvent(new Event('focus')); });
  await playCtx.page.waitForTimeout(2300);
  const pausedAfter = await playCtx.page.evaluate(() => ({
    cur: document.querySelector('[data-ed-cur]')?.textContent,
    ph: document.querySelector('[data-ed-ph]')?.style.left,
  }));
  assert.ok(pollHits > hitsBefore, 'expected 2s polling while exporting');
  assert.deepEqual(pausedAfter, pausedBefore, 'paused video must not move time or playhead');
  // Ended: time & playhead stay put after video ended
  await playCtx.page.evaluate(() => {
    const v = document.querySelector('[data-ed-video]');
    v.dispatchEvent(new Event('ended'));
  });
  const endedBefore = await playCtx.page.evaluate(() => ({
    cur: document.querySelector('[data-ed-cur]')?.textContent,
    ph: document.querySelector('[data-ed-ph]')?.style.left,
  }));
  await playCtx.page.waitForTimeout(300);
  const endedAfter = await playCtx.page.evaluate(() => ({
    cur: document.querySelector('[data-ed-cur]')?.textContent,
    ph: document.querySelector('[data-ed-ph]')?.style.left,
  }));
  assert.deepEqual(endedAfter, endedBefore, 'ended video must not move time or playhead');
  // Playing: same <video> element survives 2s poll without interruption
  await playCtx.page.evaluate(async () => {
    const v = document.querySelector('[data-ed-video]');
    v.muted = true;
    window.__edVideoRef = v;
    await v.play();
  });
  const hitsPlay = pollHits;
  await playCtx.page.waitForTimeout(2300);
  const playCheck = await playCtx.page.evaluate(() => {
    const v = document.querySelector('[data-ed-video]');
    return {
      sameEl: v === window.__edVideoRef,
      paused: v.paused,
      cur: v.currentTime,
    };
  });
  assert.ok(pollHits > hitsPlay, 'expected poll during playback');
  assert.equal(playCheck.sameEl, true, '2s refresh must not replace playing video element');
  assert.equal(playCheck.paused, false, '2s refresh must not pause playing video');
  assert.ok(playCheck.cur > 0.5, `expected video to keep advancing, got ${playCheck.cur}`);
  await playCtx.ctx.close();

  // Item 5b: edit.waves making -> ready swaps ONLY ambience track (video keeps playing as same DOM element, scroll stays put);
  // peaks=null draws 4px bar with title 波形没读到; leaving page stops polling; loud half taller than silent half.
  const waveCtx = await openContext({ width: 1594, height: 884 }, 1);
  const callOrder = [];
  let waveCallCount = 0;
  let waveReady = false;
  await waveCtx.page.route('**/api/desk/run/edit.show', async route => {
    callOrder.push('show');
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ ok: true, data: rich }) });
  });
  await waveCtx.page.route('**/api/desk/run/edit.waves', async route => {
    callOrder.push('waves');
    waveCallCount += 1;
    if (!waveReady) {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          ok: true,
          data: { status: 'making', waves: rich.ambience.map(a => ({ start: a.start, end: a.end, peaks: null })) },
        }),
      });
    } else {
      const halfSilentLoud = [...Array(20).fill(0.0), ...Array(20).fill(0.85)];
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          ok: true,
          data: {
            status: 'ready',
            waves: [
              { start: rich.ambience[0].start, end: rich.ambience[0].end, peaks: halfSilentLoud },
              { start: rich.ambience[1].start, end: rich.ambience[1].end, peaks: null },
              { start: rich.ambience[2].start, end: rich.ambience[2].end, peaks: makeAmbPeaks(28, 3) },
              { start: rich.ambience[3].start, end: rich.ambience[3].end, peaks: makeAmbPeaks(20, 4) },
            ],
          },
        }),
      });
    }
  });
  await waveCtx.page.goto(`${ORIGIN}/#view=edit&projectId=${encodeURIComponent(PID)}`, { waitUntil: 'domcontentloaded' });
  await waitEditReady(waveCtx.page);
  await waveCtx.page.waitForFunction(() => document.querySelectorAll('[data-ed-tl-amb]').length === 4);
  await waveCtx.page.waitForTimeout(200);
  assert.equal(callOrder[0], 'show', `edit.show must precede edit.waves: ${JSON.stringify(callOrder)}`);
  assert.ok(waveCallCount >= 1, 'expected initial edit.waves request');
  await waveCtx.page.evaluate(async () => {
    const v = document.querySelector('[data-ed-video]');
    v.muted = true;
    window.__edWaveVideoRef = v;
    await v.play();
  });
  waveReady = true;
  await waveCtx.page.waitForSelector('[data-ed-tl-amb="0"] .ed-amb-wave rect', { timeout: 6000 });
  const swapCheck = await waveCtx.page.evaluate(() => {
    const v = document.querySelector('[data-ed-video]');
    const seg0Rects = [...document.querySelectorAll('[data-ed-tl-amb="0"] .ed-amb-wave rect')];
    const hFirst = seg0Rects.slice(0, 10).map(r => parseFloat(r.getAttribute('height')));
    const hLast = seg0Rects.slice(-10).map(r => parseFloat(r.getAttribute('height')));
    const seg1 = document.querySelector('[data-ed-tl-amb="1"]');
    const seg1Bar = seg1?.querySelector('.ed-amb-bar');
    return {
      sameEl: v === window.__edWaveVideoRef,
      paused: v.paused,
      cur: v.currentTime,
      firstMaxH: Math.max(...hFirst),
      lastMinH: Math.min(...hLast),
      seg1Title: seg1?.getAttribute('title') || '',
      seg1BarH: seg1Bar ? Math.round(seg1Bar.getBoundingClientRect().height) : 0,
      seg1HasSvg: Boolean(seg1?.querySelector('svg')),
      seg2Bars: document.querySelectorAll('[data-ed-tl-amb="2"] .ed-amb-wave rect').length,
    };
  });
  assert.equal(swapCheck.sameEl, true, 'wave swap must keep the same video element');
  assert.equal(swapCheck.paused, false, 'wave swap must not pause playing video');
  assert.ok(swapCheck.cur > 0.2, `video should still advance: ${JSON.stringify(swapCheck)}`);
  assert.ok(swapCheck.lastMinH > swapCheck.firstMaxH * 4, `loud half bars must be taller than silent half: ${JSON.stringify(swapCheck)}`);
  assert.equal(swapCheck.seg1Title, '波形没读到');
  assert.equal(swapCheck.seg1BarH, 4);
  assert.equal(swapCheck.seg1HasSvg, false);
  assert.ok(swapCheck.seg2Bars >= 10);
  await waveCtx.ctx.close();

  // Leaving page while edit.waves is still making stops further polling.
  const leaveCtx = await openContext({ width: 1594, height: 884 }, 1);
  let leaveWaveHits = 0;
  await routeShow(leaveCtx.page, rich);
  await leaveCtx.page.route('**/api/desk/run/edit.waves', async route => {
    leaveWaveHits += 1;
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        data: { status: 'making', waves: rich.ambience.map(a => ({ start: a.start, end: a.end, peaks: null })) },
      }),
    });
  });
  await leaveCtx.page.goto(`${ORIGIN}/#view=edit&projectId=${encodeURIComponent(PID)}`, { waitUntil: 'domcontentloaded' });
  await waitEditReady(leaveCtx.page);
  await leaveCtx.page.waitForTimeout(300);
  assert.ok(leaveWaveHits >= 1);
  await leaveCtx.page.click('[data-ed-back]');
  await leaveCtx.page.waitForTimeout(200);
  const hitsAfterLeave = leaveWaveHits;
  await leaveCtx.page.waitForTimeout(2400);
  assert.equal(leaveWaveHits, hitsAfterLeave, 'leaving edit page must stop edit.waves polling');
  await leaveCtx.ctx.close();

  // Item 10: while edit.show is in-flight, title is NOT 没读到
  const loadCtx = await openContext({ width: 1594, height: 884 }, 1);
  await loadCtx.page.route('**/api/desk/run/edit.show', async route => {
    await new Promise(r => setTimeout(r, 800));
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ ok: true, data: rich }) });
  });
  await loadCtx.page.goto(`${ORIGIN}/#view=edit&projectId=${encodeURIComponent(PID)}`, { waitUntil: 'domcontentloaded' });
  await loadCtx.page.waitForSelector('[data-ed-title]');
  const loadingSnap = await loadCtx.page.evaluate(() => ({
    title: document.querySelector('[data-ed-title]')?.textContent || '',
    sub: document.querySelector('[data-ed-sub]')?.textContent || '',
  }));
  assert.equal(loadingSnap.sub, '读取中');
  assert.notEqual(loadingSnap.title, '没读到', 'loading title must not say 没读到 while sub says 读取中');
  await waitEditReady(loadCtx.page);
  assert.equal(await loadCtx.page.locator('[data-ed-title]').innerText(), '两天一夜 · 进山');
  await loadCtx.ctx.close();

  // 3. Unpictured states (desktop 1594x884 + mobile 390x844)
  const states = [
    ['embedded', makeRichDraftSample({ window: 'embedded', open: true })],
    ['missing', makeRichDraftSample({ stage: 'missing_media', missing: ['clip_a.mp4', 'lake.mp4'], mediaChecked: true, reason: { code: 'missing_media', message: '找不到素材：clip_a.mp4、lake.mp4' } })],
    ['unavail', makeRichDraftSample({ stage: 'editor_unavailable', editor: { id: 'concat', name: 'Concat', available: false, reason: '没装 Concat' }, reason: { code: 'editor_unavailable', message: '没装 Concat' } })],
    ['waiting', makeRichDraftSample({ open: true, exports: [{ exportId: 'exp-1', state: 'issued', issuedAt: new Date().toISOString() }] })],
    ['exporting', makeRichDraftSample({ exporting: { exportId: 'exp-2', startedAt: new Date(Date.now() - 40000).toISOString() } })],
    ['exporterr', makeRichDraftSample({ exportError: { exportId: 'exp-2', message: '没导出来，原来的草稿没有动，再试一次', at: new Date().toISOString() } })],
    ['opening', makeRichDraftSample({ opening: { startedAt: new Date().toISOString() } })],
    ['nodraft', makeRichDraftSample({ stage: 'no_draft', draft: null, clips: [], subtitles: [], ambience: [], preview: null })],
  ];

  for (const [slug, payload] of states) {
    const du = await openContext({ width: 1594, height: 884 }, 1);
    await routeShow(du.page, payload);
    await du.page.goto(`${ORIGIN}/#view=edit&projectId=${encodeURIComponent(PID)}`, { waitUntil: 'domcontentloaded' });
    await waitEditReady(du.page);
    if (slug === 'embedded') {
      const hole = await du.page.evaluate(() => {
        const r = document.querySelector('[data-ed-embed-hole]')?.getBoundingClientRect();
        return r ? { left: Math.round(r.left), top: Math.round(r.top) } : null;
      });
      assert.deepEqual(hole, { left: 60, top: 56 });
      metrics.embeddedHole = hole;
    }
    if (slug === 'exporting') {
      assert.match(await du.page.locator('[data-ed-primary]').innerText(), /正在导出，已经 \d+ 秒/);
      assert.equal(await du.page.locator('[data-ed-primary]').isDisabled(), true);
      assert.equal(await du.page.locator('[data-ed-open-btn]').isDisabled(), true);
      assert.ok((await du.page.locator('[data-ed-open-hint]').innerText()).includes('导完才能打开'));
    }
    if (slug === 'exporterr') {
      assert.ok((await du.page.locator('[data-ed-banners]').innerText()).includes('再导一次'));
    }
    if (slug === 'opening') {
      assert.ok((await du.page.locator('[data-ed-banners]').innerText()).includes('正在打开 Concat'));
    }
    if (slug === 'missing') {
      const bText = await du.page.locator('[data-ed-banners]').innerText();
      assert.ok(bText.includes('clip_a.mp4') && bText.includes('重新找'));
    }
    if (slug === 'nodraft') {
      const txt = await du.page.locator('[data-design-id="edit-area"]').innerText();
      assert.ok(txt.includes('还没有草稿') && txt.includes('出草稿'));
      const ndCheck = await du.page.evaluate(() => {
        const hdrPri = document.querySelector('[data-ed-primary]');
        const midBtn = document.querySelector('[data-design-id="edit-area"] [data-state-action]');
        const cs = midBtn ? getComputedStyle(midBtn) : null;
        return {
          hdrHidden: hdrPri ? hdrPri.hidden : true,
          midHasPri: midBtn ? midBtn.classList.contains('pri') : false,
          midPadL: cs ? parseFloat(cs.paddingLeft) : 0,
          midBw: cs ? parseFloat(cs.borderTopWidth) : 0,
          midBg: cs ? cs.backgroundColor : '',
        };
      });
      assert.equal(ndCheck.hdrHidden, true, 'no_draft must hide header 出草稿 button');
      assert.equal(ndCheck.midHasPri, true, 'no_draft center button must be primary');
      assert.ok(ndCheck.midPadL >= 10 && ndCheck.midBw >= 1, JSON.stringify(ndCheck));
    }
    await hydrateDraftShell(du.page);
    await du.page.screenshot({ path: path.join(EVIDENCE_DIR, `edit-${slug}-u.png`), fullPage: false, animations: 'disabled' });
    await du.ctx.close();

    const dm = await openContext({ width: 390, height: 844 }, 1);
    await routeShow(dm.page, payload);
    await dm.page.goto(`${ORIGIN}/#view=edit&projectId=${encodeURIComponent(PID)}`, { waitUntil: 'domcontentloaded' });
    await waitEditReady(dm.page);
    await hydrateDraftShell(dm.page);
    await dm.page.screenshot({ path: path.join(EVIDENCE_DIR, `edit-${slug}-m.png`), fullPage: false, animations: 'disabled' });
    await dm.ctx.close();
  }

  fs.writeFileSync(METRICS_PATH, JSON.stringify(metrics, null, 2));
  console.log('E09B2_METRICS=' + JSON.stringify(metrics));
} finally {
  await browser.close();
}
"""
        env_vars = {
            **os.environ,
            "PW_MODULE": module,
            "BROWSER_EXE": executable,
            "STUDIO_ORIGIN": origin,
            "PROJECT_ID": env.project_id,
            "COOKIE_NAME": cookie_name,
            "COOKIE_VALUE": cookie_value,
            "SAMPLE_PATH": str(sample_path),
            "FIXTURE_DIR": str(fixture_dir),
            "EVIDENCE_DIR": str(evidence_dir),
            "METRICS_PATH": str(metrics_path),
        }
        proc = subprocess.run([node, "--input-type=module", "-e", script.replace("__SHORT_TAPS_JS__", SHORT_TAPS_JS)], env=env_vars, capture_output=True, text=True, timeout=180)
        assert proc.returncode == 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"

        # 4. Real server missing_media -> restore -> ready
        clip_a = env.workspace / "clip_a.mp4"
        backup = tmp_path / "clip_a.mp4.bak"
        os.replace(clip_a, backup)
        try:
            st_m, body_m = post("edit.show", projectId=env.project_id)
            assert st_m == 200 and body_m["data"]["stage"] == "missing_media"
            assert "clip_a.mp4" in body_m["data"]["missing"]
        finally:
            os.replace(backup, clip_a)
        st_r, body_r = post("edit.show", projectId=env.project_id)
        assert st_r == 200 and body_r["data"]["stage"] == "ready"
        assert body_r["data"]["missing"] == []


def test_edit_real_server_left_library_shots_four_states(tmp_path, monkeypatch):
    """Item 1 real-server walkthrough: used+unused, unreadable+recovery, used-only, plus async fill without jump/selection loss or stale overwrite."""
    node, module, executable = _resolve_playwright()
    env = _build_env(tmp_path, monkeypatch, concat_ready=True, include_draft=True, include_sources=True)
    _enrich_edl(env)
    monkeypatch.setattr(cli, "_state", lambda: env.store.state_dir)

    extra_video = env.workspace / "20250515_山路_草地歇脚_01.mp4"
    unused_video = env.workspace / "20250515_山路_不要画面_01.mp4"
    _make_video(extra_video, duration=1.0, color="green")
    _make_video(unused_video, duration=1.0, color="red")

    shots_dir = env.workspace / "ai-analysis" / "shots"
    shots_path = shots_dir / "shots.json"
    decisions_path = shots_dir / "decisions.json"

    def _write_shots_doc(shots_list: list[dict]) -> None:
        doc = {"run_status": "complete", "hook_candidates": [], "shots": shots_list}
        write_json_atomic(shots_path, doc, ensure_ascii=False, indent=2, cleanup="error")
        dec = {
            "version": 1,
            "shots": {s["id"]: {"status": s["status"], "decided_at": "2026-12-25T00:00:00Z"} for s in shots_list},
            "confirmation": None,
        }
        write_json_atomic(decisions_path, dec, ensure_ascii=False, indent=2, cleanup="error")

    used_shot = {
        "id": "s1",
        "media_id": "m1",
        "kind": "video",
        "scene": "山路",
        "source_relative_path": "clip_a.mp4",
        "start_sec": 0.0,
        "end_sec": 1.0,
        "duration_sec": 1.0,
        "status": "selected",
        "frames": [],
        "has_audio": True,
    }
    usable_extra = {
        "id": "s2-unused-in-tl",
        "media_id": "m2",
        "kind": "video",
        "scene": "山路",
        "source_relative_path": extra_video.name,
        "start_sec": 0.0,
        "end_sec": 1.0,
        "duration_sec": 1.0,
        "status": "usable",
        "frames": [],
        "has_audio": True,
    }
    unused_status = {
        "id": "s3-status-unused",
        "media_id": "m3",
        "kind": "video",
        "scene": "山路",
        "source_relative_path": unused_video.name,
        "start_sec": 0.0,
        "end_sec": 1.0,
        "duration_sec": 1.0,
        "status": "unused",
        "frames": [],
        "has_audio": True,
    }

    with _studio_server(env.store.state_dir, concat_ready=True) as (app, origin, cookie_name, cookie_value, csrf, post):
        env_vars = {
            **os.environ,
            "PW_MODULE": module,
            "BROWSER_EXE": executable,
            "STUDIO_ORIGIN": origin,
            "PROJECT_ID": env.project_id,
            "COOKIE_NAME": cookie_name,
            "COOKIE_VALUE": cookie_value,
        }

        # State 1 & 2 (real server, no page.route): used + unused-in-timeline (usable), excluding status=unused
        _write_shots_doc([used_shot, usable_extra, unused_status])
        st_s, body_s = post("shots.show", projectId=env.project_id)
        assert st_s == 200 and len(body_s["data"]["review"]["shots"]) == 3, body_s

        script_mixed = r"""
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PW_MODULE);
const opts = { headless: true };
if (process.env.BROWSER_EXE) opts.executablePath = process.env.BROWSER_EXE;
const browser = await chromium.launch(opts);
try {
  const ctx = await browser.newContext({ viewport: { width: 1594, height: 884 }, reducedMotion: 'reduce' });
  await ctx.addCookies([{ name: process.env.COOKIE_NAME, value: process.env.COOKIE_VALUE, url: process.env.STUDIO_ORIGIN }]);
  const page = await ctx.newPage();
  const errors = [];
  page.on('pageerror', e => errors.push(String(e)));
  await page.goto(`${process.env.STUDIO_ORIGIN}/#view=edit&projectId=${encodeURIComponent(process.env.PROJECT_ID)}`, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('[data-ed-lib-unused="s2-unused-in-tl"]', { timeout: 15000 });
  const cells = await page.evaluate(() => [...document.querySelectorAll('.ed-cells li button')].map(b => ({
    name: b.querySelector('.ty-body')?.textContent?.trim() || '',
    checked: Boolean(b.querySelector('.ed-ic-check')),
    clip: b.dataset.edLibClip ?? '',
    unused: b.dataset.edLibUnused || '',
  })));
  assert.equal(cells.length, 2, `must include selected+usable and exclude unused: ${JSON.stringify(cells)}`);
  assert.equal(cells[0].checked, true);
  assert.equal(cells[0].clip, '0');
  assert.equal(cells[1].name, '草地歇脚 01');
  assert.equal(cells[1].checked, false);
  assert.equal(cells[1].unused, 's2-unused-in-tl');
  assert.equal(await page.locator('[data-ed-lib-note]').count(), 0);
  const curBefore = await page.locator('[data-ed-cur]').innerText();
  const nameBefore = await page.locator('[data-ed-clipname]').innerText();
  await page.click('[data-ed-lib-unused="s2-unused-in-tl"]');
  assert.equal(await page.locator('[data-ed-cur]').innerText(), curBefore);
  assert.equal(await page.locator('[data-ed-clipname]').innerText(), nameBefore);
  assert.ok((await page.locator('[data-ed-banners]').innerText()).includes('这个镜头没用进来，在 Concat 里加'));
  assert.deepEqual(errors, []);
  await ctx.close();
} finally {
  await browser.close();
}
"""
        proc = subprocess.run([node, "--input-type=module", "-e", script_mixed], env=env_vars, capture_output=True, text=True, timeout=60)
        assert proc.returncode == 0, f"{proc.stdout}\n{proc.stderr}"

        # State 3 (real server): shots.json corrupted -> shots.show fails -> fallback to used clips + note, then recover on focus
        atomic_write_text(shots_path, "{broken json", encoding="utf-8")
        script_unreadable = r"""
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PW_MODULE);
const opts = { headless: true };
if (process.env.BROWSER_EXE) opts.executablePath = process.env.BROWSER_EXE;
const browser = await chromium.launch(opts);
try {
  const ctx = await browser.newContext({ viewport: { width: 1594, height: 884 }, reducedMotion: 'reduce' });
  await ctx.addCookies([{ name: process.env.COOKIE_NAME, value: process.env.COOKIE_VALUE, url: process.env.STUDIO_ORIGIN }]);
  const page = await ctx.newPage();
  await page.goto(`${process.env.STUDIO_ORIGIN}/#view=edit&projectId=${encodeURIComponent(process.env.PROJECT_ID)}`, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('[data-ed-lib-note]', { timeout: 15000 });
  assert.equal((await page.locator('[data-ed-lib-note]').innerText()).trim(), '没读到全部镜头，先列用上的');
  assert.equal(await page.locator('[data-ed-lib-clip="0"]').count(), 1);
  assert.equal(await page.locator('[data-ed-lib-clip="0"] .ed-ic-check').count(), 1);
  await ctx.close();
} finally {
  await browser.close();
}
"""
        proc = subprocess.run([node, "--input-type=module", "-e", script_unreadable], env=env_vars, capture_output=True, text=True, timeout=60)
        assert proc.returncode == 0, f"{proc.stdout}\n{proc.stderr}"

        # State 4 (real server): used-only shots -> all checked, 0 unused, no fallback note
        _write_shots_doc([used_shot])
        script_used_only = r"""
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PW_MODULE);
const opts = { headless: true };
if (process.env.BROWSER_EXE) opts.executablePath = process.env.BROWSER_EXE;
const browser = await chromium.launch(opts);
try {
  const ctx = await browser.newContext({ viewport: { width: 1594, height: 884 }, reducedMotion: 'reduce' });
  await ctx.addCookies([{ name: process.env.COOKIE_NAME, value: process.env.COOKIE_VALUE, url: process.env.STUDIO_ORIGIN }]);
  const page = await ctx.newPage();
  await page.goto(`${process.env.STUDIO_ORIGIN}/#view=edit&projectId=${encodeURIComponent(process.env.PROJECT_ID)}`, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('[data-ed-lib-clip="0"]', { timeout: 15000 });
  await page.waitForTimeout(400);
  assert.equal(await page.locator('[data-ed-lib-note]').count(), 0);
  assert.equal(await page.locator('[data-ed-lib-unused]').count(), 0);
  assert.equal(await page.locator('.ed-cells .ed-ic-check').count(), 1);
  await ctx.close();
} finally {
  await browser.close();
}
"""
        proc = subprocess.run([node, "--input-type=module", "-e", script_used_only], env=env_vars, capture_output=True, text=True, timeout=60)
        assert proc.returncode == 0, f"{proc.stdout}\n{proc.stderr}"

        # Async fill without losing scroll/selection + retry recovery + late stale shots.show response ignored
        st_b, body_b = post("edit.show", projectId=env.project_id)
        assert st_b == 200, body_b
        env_async = {**env_vars, "BASE_SHOW_JSON": json.dumps(body_b["data"], ensure_ascii=False)}
        script_async = r"""
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PW_MODULE);
const opts = { headless: true };
if (process.env.BROWSER_EXE) opts.executablePath = process.env.BROWSER_EXE;
const browser = await chromium.launch(opts);
try {
  const ctx = await browser.newContext({ viewport: { width: 1594, height: 884 }, reducedMotion: 'reduce' });
  await ctx.addCookies([{ name: process.env.COOKIE_NAME, value: process.env.COOKIE_VALUE, url: process.env.STUDIO_ORIGIN }]);
  const page = await ctx.newPage();
  const baseShow = JSON.parse(process.env.BASE_SHOW_JSON);
  const manyClips = Array.from({ length: 16 }, (_, i) => ({
    id: `c${i + 1}`,
    name: `镜头 ${String(i + 1).padStart(2, '0')}`,
    frame: null,
    start: i * 2,
    end: (i + 1) * 2,
    scene: '山路',
    speed: 1.0,
    gainDb: -6.0,
  }));
  const showData = { ...baseShow, clips: manyClips, duration: 32 };
  await page.route('**/api/desk/run/edit.show', async route => {
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ ok: true, data: showData }) });
  });

  let releaseFirst;
  const firstHold = new Promise(r => { releaseFirst = r; });
  let releaseStale;
  const staleHold = new Promise(r => { releaseStale = r; });
  let shotReqCount = 0;
  await page.route('**/api/desk/run/shots.show', async route => {
    shotReqCount += 1;
    if (shotReqCount === 1) {
      await firstHold;
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          ok: true,
          data: {
            stage: 'review',
            review: {
              shots: [
                ...manyClips.map(c => ({ id: c.id, name: `${c.name}`, title: c.name, scene: '山路', scene_name: '山路', status: 'selected', frames: [] })),
                { id: 'extra-1', name: '草地歇脚 01', title: '草地歇脚', scene: '山路', scene_name: '山路', status: 'usable', frames: [] },
              ],
            },
          },
        }),
      });
      return;
    }
    if (shotReqCount === 2) {
      await route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ ok: false, error: { code: 'shots_unreadable', message: '没读到' } }) });
      return;
    }
    if (shotReqCount === 3) {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          ok: true,
          data: {
            stage: 'review',
            review: {
              shots: [
                ...manyClips.map(c => ({ id: c.id, name: `${c.name}`, title: c.name, scene: '山路', scene_name: '山路', status: 'selected', frames: [] })),
                { id: 'extra-recovered', name: '恢复镜头 01', title: '恢复镜头', scene: '山路', scene_name: '山路', status: 'usable', frames: [] },
              ],
            },
          },
        }),
      });
      return;
    }
    if (shotReqCount === 4) {
      await staleHold;
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          ok: true,
          data: {
            stage: 'review',
            review: {
              shots: [
                ...manyClips.map(c => ({ id: c.id, name: `${c.name}`, title: c.name, scene: '山路', scene_name: '山路', status: 'selected', frames: [] })),
                { id: 'extra-stale', name: '旧请求镜头 01', title: '旧请求镜头', scene: '山路', scene_name: '山路', status: 'usable', frames: [] },
              ],
            },
          },
        }),
      });
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        data: {
          stage: 'review',
          review: {
            shots: [
              ...manyClips.map(c => ({ id: c.id, name: `${c.name}`, title: c.name, scene: '山路', scene_name: '山路', status: 'selected', frames: [] })),
              { id: 'extra-fresh', name: '新请求镜头 01', title: '新请求镜头', scene: '山路', scene_name: '山路', status: 'usable', frames: [] },
            ],
          },
        },
      }),
    });
  });

  // Page paints immediately from edit.show before shots.show resolves
  await page.goto(`${process.env.STUDIO_ORIGIN}/#view=edit&projectId=${encodeURIComponent(process.env.PROJECT_ID)}`, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('[data-ed-lib-clip="5"]', { timeout: 10000 });
  await page.click('[data-ed-lib-clip="5"]');
  const savedScroll = await page.evaluate(() => {
    const c = document.querySelector('.ed-cells');
    c.scrollTop = 120;
    return c.scrollTop;
  });
  assert.ok(savedScroll > 50, `expected scrollable left cells, got scrollTop=${savedScroll}`);
  const curBefore = await page.locator('[data-ed-cur]').innerText();
  const clipBefore = await page.locator('[data-ed-clipname]').innerText();

  // Now resolve shots.show -> extra-1 appends without losing selection or scrollTop
  releaseFirst();
  await page.waitForSelector('[data-ed-lib-unused="extra-1"]', { timeout: 10000 });
  const afterFill = await page.evaluate(() => ({
    scrollTop: document.querySelector('.ed-cells')?.scrollTop ?? -1,
    cur: document.querySelector('[data-ed-cur]')?.textContent || '',
    clip: document.querySelector('[data-ed-clipname]')?.textContent || '',
    c5Current: document.querySelector('[data-ed-lib-clip="5"]')?.getAttribute('aria-current'),
  }));
  assert.equal(afterFill.cur, curBefore);
  assert.equal(afterFill.clip, clipBefore);
  assert.equal(afterFill.c5Current, 'true');
  assert.ok(Math.abs(afterFill.scrollTop - savedScroll) <= 2, `scroll jumped on shots.show fill: ${savedScroll} -> ${afterFill.scrollTop}`);

  // Fresh mount: 2nd request fails -> shows fallback note; focus retries -> 3rd succeeds and clears note
  await page.goto(`${process.env.STUDIO_ORIGIN}/#view=projects`, { waitUntil: 'domcontentloaded' });
  await page.goto(`${process.env.STUDIO_ORIGIN}/#view=edit&projectId=${encodeURIComponent(process.env.PROJECT_ID)}`, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('[data-ed-lib-note]', { timeout: 10000 });
  assert.equal((await page.locator('[data-ed-lib-note]').innerText()).trim(), '没读到全部镜头，先列用上的');
  await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  await page.waitForSelector('[data-ed-lib-unused="extra-recovered"]', { timeout: 10000 });
  assert.equal(await page.locator('[data-ed-lib-note]').count(), 0);

  // Navigate away while 4th shots.show is in-flight, re-enter so 5th resolves, then release 4th late -> must not overwrite
  await page.goto(`${process.env.STUDIO_ORIGIN}/#view=projects`, { waitUntil: 'domcontentloaded' });
  await page.goto(`${process.env.STUDIO_ORIGIN}/#view=edit&projectId=${encodeURIComponent(process.env.PROJECT_ID)}`, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('[data-ed-lib-clip="0"]', { timeout: 10000 });
  await page.goto(`${process.env.STUDIO_ORIGIN}/#view=projects`, { waitUntil: 'domcontentloaded' });
  await page.goto(`${process.env.STUDIO_ORIGIN}/#view=edit&projectId=${encodeURIComponent(process.env.PROJECT_ID)}`, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('[data-ed-lib-unused="extra-fresh"]', { timeout: 10000 });
  releaseStale();
  await page.waitForTimeout(250);
  assert.equal(await page.locator('[data-ed-lib-unused="extra-fresh"]').count(), 1);
  assert.equal(await page.locator('[data-ed-lib-unused="extra-stale"]').count(), 0);
  await ctx.close();
} finally {
  await browser.close();
}
"""
        proc = subprocess.run([node, "--input-type=module", "-e", script_async], env=env_async, capture_output=True, text=True, timeout=60)
        assert proc.returncode == 0, f"{proc.stdout}\n{proc.stderr}"

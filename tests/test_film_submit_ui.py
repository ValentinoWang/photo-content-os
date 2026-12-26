"""E10b tests for film-submit.js bottom bar, film.js shared step bar, and film.list desk projection."""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import subprocess
import threading
from datetime import datetime
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import pytest

from _support import SHORT_TAPS_JS, TAP_HEIGHT_JS
from scripts.atomic_write import write_bytes_atomic, write_json_atomic, write_text_atomic
from studio.desk.sessions import issue_session
from studio.project_store import ProjectStore
from studio.roughcut import film_store
from studio.routes import RequestContext, edit as edit_routes
from studio.server import StudioApplication

ROOT = Path(__file__).resolve().parents[1]
FILM_SUBMIT_JS = ROOT / "studio" / "static" / "pages" / "film-submit.js"
FILM_JS = ROOT / "studio" / "static" / "pages" / "film.js"
EDIT_PY = ROOT / "studio" / "routes" / "edit.py"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _make_mp4(path: Path, *, duration: float = 2.0, freq: int = 520, color: str = "0x25516b") -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-i", f"color=c={color}:s=320x180:r=30:d={duration}",
            "-f", "lavfi", "-i", f"sine=frequency={freq}:duration={duration}",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
            str(path),
        ],
        check=True,
    )
    return path.read_bytes()


def _make_checker(duration: float, checks: list[dict]):
    def _check(_video, **_kwargs):
        return {
            "state": "failed" if any(c["status"] == "fail" for c in checks) else "ready",
            "checks": checks,
            "summary": {},
            "meta": {"durationSeconds": duration, "width": 320, "height": 180, "fps": 30.0},
            "errorCodes": [],
        }
    return _check


def _seed_workspace(media_root: Path, title: str = "海边散步") -> Path:
    ws = media_root / "projects" / "work-e10b"
    (ws / "source").mkdir(parents=True, exist_ok=True)
    (ws / "outputs").mkdir(parents=True, exist_ok=True)
    src_video = ws / "source" / "clip01.mp4"
    _make_mp4(src_video, duration=1.5, freq=440, color="0x336655")
    write_json_atomic(
        ws / "project-manifest.json",
        {"title": title, "id": "work-e10b"},
        fsync=True,
        cleanup="always",
    )
    (ws / "ai-analysis" / "shots" / "frames").mkdir(parents=True, exist_ok=True)
    write_json_atomic(
        ws / "ai-analysis" / "media-manifest.json",
        {"items": [{"type": "video"}, {"type": "video"}, {"type": "image"}]},
        fsync=True,
        cleanup="always",
    )
    frame_rel = "ai-analysis/shots/frames/S0001.jpg"
    write_bytes_atomic(ws / frame_rel, b"\xff\xd8\xff\xd9")
    write_json_atomic(
        ws / "ai-analysis" / "shots" / "shots.json",
        {
            "run_status": "complete",
            "hook_candidates": [],
            "shots": [
                {
                    "id": "S0001",
                    "kind": "video",
                    "scene": "travel",
                    "source_relative_path": "source/clip01.mp4",
                    "start_sec": 0.0,
                    "end_sec": 1.5,
                    "duration_sec": 1.5,
                    "frames": [frame_rel],
                    "status": "usable",
                    "model_decision": None,
                    "rejection_reasons": [],
                    "model_reason": "画面清楚",
                }
            ],
        },
        fsync=True,
        cleanup="always",
    )
    return ws


def _seed_two_films(app: StudioApplication, project: dict, ws: Path) -> tuple[dict, dict]:
    v1_path = ws / "outputs" / "v1.mp4"
    v2_path = ws / "outputs" / "v2.mp4"
    v1_bytes = _make_mp4(v1_path, duration=3.0, freq=440, color="0x2f5d62")
    v2_bytes = _make_mp4(v2_path, duration=8.0, freq=660, color="0x3c415c")

    v1 = film_store.receive_film(
        app.store.state_dir,
        project_id=project["id"],
        revision=project["revision"],
        source_kind="manual",
        export_id="exp-v1",
        local_ref=v1_path,
        sha256=_sha256_bytes(v1_bytes),
        check_runner=_make_checker(
            3.0,
            [
                {"id": "sound", "title": "声音", "status": "pass", "detail": "音画同步", "errorCodes": []},
                {"id": "picture", "title": "画面", "status": "pass", "detail": "清晰", "errorCodes": []},
            ],
        ),
    )
    v2 = film_store.receive_film(
        app.store.state_dir,
        project_id=project["id"],
        revision=project["revision"],
        source_kind="manual",
        export_id="exp-v2",
        local_ref=v2_path,
        sha256=_sha256_bytes(v2_bytes),
        check_runner=_make_checker(
            8.0,
            [
                {"id": "sound", "title": "声音", "status": "warn", "detail": "第 4 秒偏轻", "atSeconds": 4.0, "errorCodes": []},
                {"id": "picture", "title": "画面", "status": "pass", "detail": "正常", "errorCodes": []},
            ],
        ),
    )
    return v1, v2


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


def test_film_submit_static_contracts_and_no_hardcoded_steps():
    assert FILM_SUBMIT_JS.is_file(), "missing studio/static/pages/film-submit.js"
    sub = FILM_SUBMIT_JS.read_text(encoding="utf-8")
    film = FILM_JS.read_text(encoding="utf-8")
    edit_src = EDIT_PY.read_text(encoding="utf-8")

    # Module structure & shared UI imports
    assert "export function mount(" in sub
    assert "openDialog" in sub and "from '/ui/desk.js'" in sub
    assert 'data-design-id="film-bar"' in sub
    assert "fb-" in sub
    assert "data-select" in sub
    assert "ctx.draft" in sub
    assert "adoptedStyleSheets" in sub

    # Required copy per TASK-E10b
    for phrase in (
        "定下来以后，随时能找回这一版",
        "回去再改",
        "就用这一版",
        "这一版已经定了",
        "交回策划台",
        "只发 480 的小样",
        "原片不出这台电脑",
        "先不",
        "交回",
        "断网了，连上会接着传",
        "再试一次",
        "小样太大",
        "已交回",
        "新的一版先存在这台电脑",
        "检查都过了",
        "没听",
        "先改好",
    ):
        assert phrase in sub, f"missing required copy in film-submit.js: {phrase}"

    assert "error?.told" in sub
    assert "async function executeDeliver(" in sub

    # CSS hygiene: no hardcoded colors, no raw px font-size, hover inside @media (hover:hover), no inline style=
    css_match = re.search(r"const STYLES = `(.*?)`;", sub, re.S)
    assert css_match, "missing STYLES block in film-submit.js"
    css = css_match.group(1)
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", css), "hardcoded hex color in film-submit.js CSS"
    assert not re.search(r"\brgba?\(", css), "hardcoded rgb/rgba in film-submit.js CSS"
    assert not re.search(r"font-size\s*:\s*\d", css), "hardcoded font-size in film-submit.js CSS"
    without_hover_media = re.sub(r"@media\s*\(hover:\s*hover\)\s*\{(?:[^{}]|\{[^{}]*\})*\}", "", css)
    assert ":hover" not in without_hover_media, "found :hover outside @media (hover:hover)"
    assert not re.search(r"""(?<![A-Za-z0-9_-])style\s*=\s*(?:"[^"]*"|'[^']*')""", sub)

    # film.js switched to shared workSteps; hardcoded step copy deleted
    assert "from '/ui/workframe.js'" in film
    assert "workSteps(" in film
    assert 'data-design-id="film-steps"' in film
    assert "function paintSteps" not in film
    assert "配乐已定" not in film
    assert "已连好素材" not in film
    assert 'data-design-id="film-bar"' not in film

    # edit.py exposes desk on film.list
    assert "desk_steps" in edit_src
    assert 'data["desk"]' in edit_src

    # Whole repo must not contain "配乐已定" (scan directly since dev-box snapshots omit .git/)
    leftover = []
    for folder in ("studio", "scripts", "design"):
        base = ROOT / folder
        if not base.exists():
            continue
        for path in base.rglob("*"):
            if not path.is_file() or path.suffix not in {".py", ".js", ".html", ".css", ".json", ".md", ".txt"}:
                continue
            try:
                content = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            if "配乐已定" in content:
                leftover.append(str(path.relative_to(ROOT)))
    assert not leftover, f"found leftover 配乐已定: {leftover}"


def test_film_list_desk_steps_and_corrupt_shots(tmp_path, monkeypatch):
    media_root = tmp_path / "media"
    state_dir = tmp_path / "state"
    ws = _seed_workspace(media_root)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))

    app = StudioApplication(ProjectStore(state_dir))
    project = app.store.create_project(title="海边散步", local_workspace=str(ws))
    v1, v2 = _seed_two_films(app, project, ws)

    def _call_list():
        ctx = RequestContext(
            app=app,
            headers={},
            method="POST",
            path="/api/desk/run/film.list",
            params={},
            query="",
        )
        status, body = app.registry.dispatch(ctx, "film.list", {"projectId": project["id"]})
        assert status == 200, body
        return body["data"]

    data = _call_list()
    assert set(data["desk"].keys()) == {"projectId", "title", "workspaceLabel", "sourceMode", "filmLabel", "steps"}
    steps = {s["id"]: s for s in data["desk"]["steps"]}
    assert list(steps.keys()) == ["assets", "shots", "cut", "edit", "film"]
    assert "已确认" not in steps["shots"]["note"]
    assert "配乐已定" not in steps["cut"]["note"]
    assert set(data["deliver"].keys()) == {"available", "reread", "rehandoff", "state", "versionId", "at", "message"}
    assert "finalVersionId" in data
    assert {v["versionId"] for v in data["versions"]} == {v1["versionId"], v2["versionId"]}

    # Corrupt shots.json: ONLY shots step may report unreadable
    write_bytes_atomic(ws / "ai-analysis" / "shots" / "shots.json", b"{broken json", fsync=True)
    bad = _call_list()
    bad_steps = {s["id"]: s for s in bad["desk"]["steps"]}
    assert bad_steps["shots"]["state"] == "unreadable"
    assert bad_steps["shots"]["note"] == "没读到"
    for sid in ("assets", "cut", "edit", "film"):
        assert bad_steps[sid]["state"] != "unreadable", f"{sid} falsely marked unreadable: {bad_steps[sid]}"
        assert bad_steps[sid]["note"] != "没读到", f"{sid} falsely says 没读到: {bad_steps[sid]}"


def test_film_submit_real_e2e_and_ui_interactions(tmp_path, monkeypatch):
    node, module, executable = _resolve_playwright()
    media_root = tmp_path / "media"
    state_dir = tmp_path / "state"
    ws = _seed_workspace(media_root)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))

    app = StudioApplication(ProjectStore(state_dir))
    project = app.store.create_project(title="海边散步", local_workspace=str(ws))
    v1, v2 = _seed_two_films(app, project, ws)
    ledger_path = film_store._safe_project_dir(state_dir, project["id"]) / "films.json"

    server = ThreadingHTTPServer(("127.0.0.1", 0), app.handler())
    port = server.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    app.server = server
    server.desk_sessions = issue_session(state_dir, base_url + "/")
    cookie_pair = server.desk_sessions.exchange(server.desk_sessions.link.split("#")[1]).split(";")[0]
    cookie_name, cookie_value = cookie_pair.split("=", 1)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    script = r"""
import assert from 'node:assert/strict';
const [modulePath, executable, baseUrl, cookieName, cookieValue, projectId, v1Id, v2Id, v1Label, v2Label] = process.argv.slice(1);
const {chromium} = await import(modulePath);
const browser = await chromium.launch({executablePath: executable || undefined});
const errors = [];
const unexpected404s = [];

try {
  const ctx = await browser.newContext({
    viewport: {width: 1440, height: 900},
    reducedMotion: 'reduce',
  });
  await ctx.addCookies([{name: cookieName, value: cookieValue, url: baseUrl}]);
  const page = await ctx.newPage();
  page.on('pageerror', e => errors.push(e.message));
  page.on('response', r => {
    if (r.status() === 404) unexpected404s.push(new URL(r.url()).pathname);
  });

  // Navigate through real shell from /#view=projects
  await page.goto(`${baseUrl}/#view=projects`, {waitUntil: 'domcontentloaded'});
  await page.waitForSelector('button, [data-go="film"], [data-project-id]', {timeout: 15000});
  await page.goto(`${baseUrl}/#view=film&projectId=${encodeURIComponent(projectId)}`, {waitUntil: 'domcontentloaded'});
  await page.waitForSelector('[data-design-id="film-bar"]', {timeout: 15000});
  await page.waitForSelector('[data-design-id="film-steps"] .wf-steps, ol[data-design-id="film-steps"] li', {timeout: 15000});

  // Wait for real stepbar data (not skeleton)
  await page.waitForFunction(() => {
    const s = document.querySelector('[data-design-id="film-steps"]');
    return s && !s.querySelector('.wf-skel') && s.querySelectorAll('li').length === 5;
  }, undefined, {timeout: 10000});

  // No-task project: zero mention of 策划台 inside #desk-page (sidebar nav footer has fixed 策划台 entry)
  const pageText = await page.evaluate(() => document.querySelector('#desk-page').innerText);
  assert.ok(!pageText.includes('策划台'), `no-task project leaked 策划台: ${pageText.slice(0, 400)}`);
  assert.ok(!pageText.includes('不能交'), `no-task project leaked 不能交`);

  // Step bar tells the truth (unconfirmed shots != 已确认, no 配乐已定)
  const stepsText = await page.locator('[data-design-id="film-steps"]').innerText();
  assert.ok(!stepsText.includes('已确认'), `unconfirmed shots showed 已确认: ${stepsText}`);
  assert.ok(!stepsText.includes('配乐已定'), `steps showed 配乐已定: ${stepsText}`);

  // Switch back and forth 10 times: bottom bar tracks selected version & duration cleanly
  const ids = [v1Id, v2Id];
  const labels = {[v1Id]: v1Label, [v2Id]: v2Label};
  const clocks = {[v1Id]: '0:03', [v2Id]: '0:08'};
  for (let i = 0; i < 10; i++) {
    const id = ids[i % 2];
    await page.locator(`[data-select="${id}"]`).click();
    await page.waitForFunction(
      ([expectedLabel, expectedClock]) => {
        const bar = document.querySelector('[data-design-id="film-bar"]');
        if (!bar) return false;
        const text = bar.querySelector('.fb-head')?.textContent || '';
        return text.includes(expectedLabel) && text.includes(expectedClock);
      },
      [labels[id], clocks[id]],
      {timeout: 5000}
    );
  }

  // Finalize v1
  await page.locator(`[data-select="${v1Id}"]`).click();
  await page.waitForFunction(lbl => document.querySelector('[data-design-id="film-bar"] .fb-head')?.textContent?.includes(lbl), v1Label);
  await page.locator('[data-design-id="film-bar"] [data-fb-finalize]').click();
  await page.waitForFunction(() => {
    const bar = document.querySelector('[data-design-id="film-bar"]');
    return bar && bar.innerText.includes('这一版已经定了') && !bar.querySelector('[data-fb-finalize]');
  }, undefined, {timeout: 10000});

  // Reload page: v1 remains finalized
  await page.reload({waitUntil: 'domcontentloaded'});
  await page.waitForSelector('[data-design-id="film-bar"]', {timeout: 15000});
  await page.waitForFunction(lbl => {
    const bar = document.querySelector('[data-design-id="film-bar"]');
    return bar && bar.innerText.includes(lbl) && bar.innerText.includes('这一版已经定了');
  }, v1Label, {timeout: 10000});

  // Switch to v2 and finalize v2
  await page.locator(`[data-select="${v2Id}"]`).click();
  await page.waitForFunction(lbl => {
    const bar = document.querySelector('[data-design-id="film-bar"]');
    return bar && bar.innerText.includes(lbl) && !!bar.querySelector('[data-fb-finalize]');
  }, v2Label, {timeout: 5000});
  await page.locator('[data-design-id="film-bar"] [data-fb-finalize]').click();
  await page.waitForFunction(lbl => {
    const bar = document.querySelector('[data-design-id="film-bar"]');
    return bar && bar.innerText.includes(lbl) && bar.innerText.includes('这一版已经定了');
  }, v2Label, {timeout: 10000});

  // 390px mobile layout: sticky bottom bar does not cover the last version row or overflow horizontally
  await page.setViewportSize({width: 390, height: 844});
  await page.waitForTimeout(150);
  const mobile = await page.evaluate(() => {
    window.scrollTo(0, document.documentElement.scrollHeight);
    const bar = document.querySelector('[data-design-id="film-bar"]');
    const rows = [...document.querySelectorAll('.ver')];
    const lastRow = rows[rows.length - 1];
    const nav = document.querySelector('.side');
    const br = bar.getBoundingClientRect();
    const lr = lastRow.getBoundingClientRect();
    const nr = nav ? nav.getBoundingClientRect() : {top: window.innerHeight};
    return {
      overflow: document.documentElement.scrollWidth > window.innerWidth + 1,
      barTop: br.top,
      barBottom: br.bottom,
      lastRowBottom: lr.bottom,
      navTop: nr.top,
      tyBody: getComputedStyle(document.documentElement).getPropertyValue('--ty-body-size').trim(),
    };
  });
  assert.ok(mobile.tyBody.length > 0, 'missing --ty-body-size');
  assert.equal(mobile.overflow, false, `horizontal overflow at 390: ${JSON.stringify(mobile)}`);
  assert.ok(mobile.barTop >= mobile.lastRowBottom - 1, `bar covers last row: ${JSON.stringify(mobile)}`);
  assert.ok(mobile.barBottom <= mobile.navTop + 2, `bar overlaps mobile nav: ${JSON.stringify(mobile)}`);

  assert.deepEqual(unexpected404s, [], `unexpected 404s: ${JSON.stringify(unexpected404s)}`);
  assert.deepEqual(errors, [], `browser errors: ${JSON.stringify(errors)}`);
  console.log('E2E_OK');
} finally {
  await browser.close();
}
"""
    try:
        proc = subprocess.run(
            [
                node, "--input-type=module", "-e", script.replace("__TAP_HEIGHT_JS__", TAP_HEIGHT_JS),
                module, executable, base_url, cookie_name, cookie_value,
                project["id"], v1["versionId"], v2["versionId"], v1["label"], v2["label"],
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=90,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert "E2E_OK" in proc.stdout

        ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
        assert ledger["finalVersionId"] == v2["versionId"]
    finally:
        server.shutdown()
        server.server_close()


def test_film_submit_states_errors_and_captures(tmp_path, monkeypatch):
    node, module, executable = _resolve_playwright()
    media_root = tmp_path / "media"
    state_dir = tmp_path / "state"
    ws = _seed_workspace(media_root)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))

    # Build real sample payload straight from the real backend (no hand-crafted sample shapes!)
    app = StudioApplication(ProjectStore(state_dir))
    project = app.store.create_project(title="夏夜骑行", local_workspace=str(ws))
    v1, v2 = _seed_two_films(app, project, ws)
    ctx = RequestContext(app=app, headers={}, method="POST", path="/api/desk/run/film.list", params={}, query="")
    status, sample_resp = app.registry.dispatch(ctx, "film.list", {"projectId": project["id"]})
    assert status == 200
    real_sample = sample_resp["data"]

    evidence_dir = Path.home() / ".photo-content-os" / "evidence" / "film-submit-ui"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    s06c3_dir = Path.home() / ".photo-content-os" / "evidence" / "pdesk-s06c3"
    if s06c3_dir.exists():
        import shutil
        shutil.rmtree(s06c3_dir)
    s06c3_dir.mkdir(parents=True, exist_ok=True)

    script = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';

const [modulePath, executable, sampleJson, evidenceDir, s06c3Dir, v1Id, v2Id, v1Label, v2Label] = process.argv.slice(1);
const sample = JSON.parse(sampleJson);
const {chromium} = await import(modulePath);
const browser = await chromium.launch({executablePath: executable || undefined});
const root = process.cwd();
const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.svg': 'image/svg+xml; charset=utf-8',
  '.jpg': 'image/jpeg',
  '.png': 'image/png',
};

const indexHtml = fs.readFileSync(path.join(root, 'studio/static/index.html'), 'utf-8')
  .replace(/<script\s+type="module"\s+src="\/app\.js"><\/script>\s*/i, '');

function clone(x) { return JSON.parse(JSON.stringify(x)); }

const catalog = [
  {op: 'film.list', slots: [{screen: 'film', name: 'bar', module: 'film-submit'}]},
  {op: 'film.show', slots: []},
  {op: 'film.add', slots: []},
  {op: 'film.submit', slots: []},
  {op: 'shell.context', slots: []},
];

async function makePage(state, {width = 1440, height = 900, deviceScaleFactor = 1} = {}) {
  const ctx = await browser.newContext({viewport: {width, height}, deviceScaleFactor, reducedMotion: 'reduce'});
  const page = await ctx.newPage();
  const errors = [];
  const bad404s = [];
  page.on('pageerror', e => errors.push(e.message));
  page.on('response', r => {
    if (r.status() === 404 && !state.allow404?.(new URL(r.url()).pathname)) {
      bad404s.push(new URL(r.url()).pathname);
    }
  });
  await page.route('**/*', async route => {
    const req = route.request();
    const url = new URL(req.url());
    const p = url.pathname;
    if (p === '/') {
      return route.fulfill({contentType: MIME['.html'], body: indexHtml});
    }
    if (p === '/typography-tokens.css') {
      return route.fulfill({contentType: MIME['.css'], body: fs.readFileSync(path.join(root, 'design/generated/typography-tokens.css'))});
    }
    if (p === '/api/desk/run/shell.context') {
      return route.fulfill({
        contentType: 'application/json',
        body: JSON.stringify({ok: true, data: {projectId: sample.projectId, revision: 1}}),
      });
    }
    if (p === '/api/desk/run/film.list') {
      const payload = typeof state.filmList === 'function' ? state.filmList() : state.filmList;
      return route.fulfill({
        contentType: 'application/json',
        body: JSON.stringify({ok: true, data: payload}),
      });
    }
    if (p === '/api/desk/run/film.show') {
      const body = JSON.parse(req.postData() || '{}');
      const found = sample.versions.find(v => v.versionId === body.versionId) || sample.versions[0];
      return route.fulfill({contentType: 'application/json', body: JSON.stringify({ok: true, data: found})});
    }
    if (p === '/api/desk/run/film.submit') {
      const body = JSON.parse(req.postData() || '{}');
      state.submitCalls.push(body);
      const res = state.onSubmit(body, state.submitCalls.length);
      return route.fulfill({
        status: res.status || 200,
        contentType: 'application/json',
        body: JSON.stringify(res.body),
      });
    }
    if (p.startsWith('/api/review/pieces/') && p.includes('/media/film')) {
      return route.fulfill({status: 204, body: ''});
    }
    const f = path.join(root, 'studio/static', p);
    if (fs.existsSync(f) && fs.statSync(f).isFile()) {
      return route.fulfill({contentType: MIME[path.extname(f)] || 'application/octet-stream', body: fs.readFileSync(f)});
    }
    return route.fulfill({status: 404, body: 'not found'});
  });

  await page.goto('http://127.0.0.1:8765/', {waitUntil: 'domcontentloaded'});
  await page.evaluate(async ({catalog, pid}) => {
    const desk = await import('/ui/desk.js');
    desk.configureDesk('csrf-test', catalog);
    document.querySelector('.topbar').hidden = true;
    document.querySelector('#review-screen').hidden = true;
    const host = document.querySelector('#desk-page');
    host.hidden = false;
    window.__handle = desk.mountPage('film', {
      root: host,
      status: document.querySelector('#desk-status'),
      projectId: pid,
      revision: 1,
      activate: () => true,
      fallback: () => {},
      onFailure: err => { throw err; },
    });
    await window.__handle.ready;
  }, {catalog, pid: sample.projectId});
  await page.waitForSelector('[data-design-id="film-bar"]', {timeout: 10000});
  const ty = await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--ty-body-size').trim());
  assert.ok(ty.length > 0, 'missing --ty-body-size');
  return {ctx, page, errors, bad404s};
}

async function checkShot(page, name) {
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
  assert.equal(overflow, false, `horizontal overflow in ${name}`);
  await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
  await page.screenshot({path: path.join(evidenceDir, `${name}.png`), fullPage: false, animations: 'disabled'});
}

async function capturePair(page, baseName) {
  await page.setViewportSize({width: 1440, height: 900});
  await page.waitForTimeout(80);
  await checkShot(page, `${baseName}-1440`);
  await page.setViewportSize({width: 390, height: 844});
  await page.waitForTimeout(80);
  await checkShot(page, `${baseName}-390`);
  await page.setViewportSize({width: 1440, height: 900});
}

try {
  // 0. Default pick state (no task) + finalized local-only state (both 1440 and 390)
  const s0Data = clone(sample);
  s0Data.finalVersionId = null;
  s0Data.deliver = {available: false, state: 'none', versionId: null, at: null, message: '没有策划台任务，定版只存在这台电脑'};
  const p0 = await makePage({
    filmList: () => s0Data,
    submitCalls: [],
    onSubmit: body => {
      s0Data.finalVersionId = body.versionId;
      return {status: 200, body: {ok: true, data: {finalVersionId: body.versionId, deliver: s0Data.deliver}}};
    },
  });
  await capturePair(p0.page, 'bar-pick');
  await p0.page.locator('[data-fb-finalize]').click();
  await p0.page.waitForFunction(() => document.querySelector('[data-design-id="film-bar"]')?.innerText?.includes('这一版已经定了'), undefined, {timeout: 5000});
  await capturePair(p0.page, 'bar-finalized');
  assert.ok(!(await p0.page.locator('#desk-page').innerText()).includes('策划台'));
  assert.deepEqual(p0.errors, []); assert.deepEqual(p0.bad404s, []);
  await p0.ctx.close();

  // 1. Has task: cancel sends 0 requests; confirm sends exact selected versionId; save failure keeps selection & retries
  const s1Data = clone(sample);
  s1Data.finalVersionId = null;
  s1Data.deliver = {available: true, state: 'ready', versionId: null, at: null, message: '可以交回策划台'};
  const s1 = {
    filmList: () => s1Data,
    submitCalls: [],
    onSubmit: (body, n) => {
      if (body.deliver === false && n === 1) {
        return {status: 500, body: {ok: false, error: {code: 'save_failed', message: '暂存失败'}}};
      }
      if (body.deliver === false) {
        s1Data.finalVersionId = body.versionId;
        return {status: 200, body: {ok: true, data: {finalVersionId: body.versionId, deliver: s1Data.deliver}}};
      }
      s1Data.deliver = {available: false, state: 'sending', versionId: body.versionId, at: '2026-12-25T13:40:00Z', message: '正在压小样'};
      return {status: 200, body: {ok: true, data: {finalVersionId: body.versionId, deliver: s1Data.deliver}}};
    },
  };
  const p1 = await makePage(s1);
  await p1.page.locator(`[data-select="${v1Id}"]`).click();
  await p1.page.waitForFunction(lbl => document.querySelector('[data-design-id="film-bar"] .fb-head')?.textContent?.includes(lbl), v1Label);
  // Fail finalize once: selection stays, error shown, retry works
  await p1.page.locator('[data-fb-finalize]').click();
  await p1.page.waitForSelector('[data-design-id="film-bar"] [role="alert"]', {timeout: 5000});
  assert.ok((await p1.page.locator('[data-design-id="film-bar"] .fb-head').innerText()).includes(v1Label));
  await p1.page.locator('[data-fb-finalize]').click();
  await p1.page.waitForSelector('[data-fb-open-deliver]', {timeout: 5000});
  await checkShot(p1.page, 'finalized-ready-1440');

  // Click 交回策划台 -> dialog opens -> click 先不 -> 0 deliver requests
  await p1.page.locator('[data-fb-open-deliver]').click();
  await p1.page.waitForSelector('dialog.fb-dialog[open]');
  const dlgText = await p1.page.locator('dialog.fb-dialog').innerText();
  assert.ok(dlgText.includes(v1Label) && dlgText.includes('0:03') && dlgText.includes('只发 480 的小样') && dlgText.includes('原片不出这台电脑'), dlgText);
  const callsBeforeCancel = s1.submitCalls.filter(c => c.deliver === true).length;
  await p1.page.locator('[data-fb-cancel]').click();
  assert.equal(s1.submitCalls.filter(c => c.deliver === true).length, callsBeforeCancel, '先不 must not send request');

  // Open dialog again -> click 交回 -> server receives exact selected v1Id
  await p1.page.locator('[data-fb-open-deliver]').click();
  await p1.page.waitForSelector('dialog.fb-dialog[open]');
  await p1.page.locator('[data-fb-confirm]').click();
  await p1.page.waitForFunction(() => document.querySelector('[data-design-id="film-bar"]')?.innerText?.includes('正在压小样'));
  assert.equal(s1.submitCalls.filter(c => c.deliver === true)[0].versionId, v1Id);
  await capturePair(p1.page, 'bar-sending');

  // Poll transitions sending -> waiting -> delivered without replacing the video/player node
  await p1.page.evaluate(() => { window.__playerNode = document.querySelector('[data-design-id="film-player"]'); });
  s1Data.deliver = {available: false, state: 'waiting', versionId: v1Id, at: '2026-12-25T13:40:00Z', message: '断网了，连上会接着传'};
  await p1.page.waitForFunction(() => document.querySelector('[data-design-id="film-bar"]')?.innerText?.includes('断网了，连上会接着传'), undefined, {timeout: 5000});
  await capturePair(p1.page, 'bar-waiting');
  s1Data.deliver = {available: false, state: 'delivered', versionId: v1Id, at: '2026-12-25T13:40:00Z', message: '已交回'};
  await p1.page.waitForFunction(() => document.querySelector('[data-design-id="film-bar"]')?.innerText?.includes('已交回'), undefined, {timeout: 5000});
  const sameNode = await p1.page.evaluate(() => window.__playerNode === document.querySelector('[data-design-id="film-player"]'));
  assert.equal(sameNode, true, '2s polling must not remount player');
  await checkShot(p1.page, 'delivered-1440');
  assert.deepEqual(p1.errors, []); assert.deepEqual(p1.bad404s, []);
  await p1.ctx.close();

  // 2. Error codes keep dialog open and keep selected version: already_delivered, version_failed, 413
  const s2Data = clone(sample);
  s2Data.finalVersionId = v2Id;
  s2Data.currentVersionId = v2Id;
  const s2V2 = s2Data.versions.find(v => v.versionId === v2Id);
  s2V2.checks = [{id: 'sound', title: '声音', status: 'fail', detail: '音画差太大', errorCodes: ['av_duration_mismatch']}];
  s2Data.deliver = {available: true, state: 'ready', versionId: null, at: null, message: '可以交回策划台'};
  const s2 = {
    filmList: () => s2Data,
    submitCalls: [],
    onSubmit: (_b, n) => {
      if (n === 1) {
        s2Data.deliver = {available: true, state: 'ready', versionId: v1Id, at: null, message: ''};
        return {status: 409, body: {ok: false, error: {code: 'already_delivered', message: '已交过'}}};
      }
      if (n === 2) {
        return {status: 409, body: {ok: false, error: {code: 'version_failed', message: '声音没过'}}};
      }
      return {status: 413, body: {ok: false, error: {code: 'preview_too_large', message: '超过 20 MB'}}};
    },
  };
  const p2 = await makePage(s2);
  await p2.page.locator('[data-fb-open-deliver]').click();
  await p2.page.waitForSelector('dialog.fb-dialog[open]');
  // already_delivered
  await p2.page.locator('[data-fb-confirm]').click();
  await p2.page.waitForFunction(() => document.querySelector('[data-fb-dlg-err]')?.textContent?.includes('已经交过'));
  assert.equal(await p2.page.locator('dialog.fb-dialog[open]').count(), 1);
  assert.ok((await p2.page.locator('[data-fb-dlg-err]').innerText()).includes(v1Label));
  assert.ok((await p2.page.locator('[data-design-id="film-bar"] .fb-head').innerText()).includes(v2Label));
  await checkShot(p2.page, 'error-already-delivered-1440');
  // version_failed
  await p2.page.locator('[data-fb-confirm]').click();
  await p2.page.waitForFunction(() => document.querySelector('[data-fb-dlg-err]')?.textContent?.includes('声音'));
  assert.equal(await p2.page.locator('dialog.fb-dialog[open]').count(), 1);
  // 413 preview_too_large
  await p2.page.locator('[data-fb-confirm]').click();
  await p2.page.waitForFunction(() => document.querySelector('[data-fb-dlg-err]')?.textContent?.includes('小样太大'));
  assert.equal(await p2.page.locator('dialog.fb-dialog[open]').count(), 1);
  assert.deepEqual(p2.errors, []); assert.deepEqual(p2.bad404s, []);
  await p2.ctx.close();

  // 3. BE-11 unreadable deliver + failed retryable + 1710, 1440 & 390 captures
  const s3Data = clone(sample);
  s3Data.finalVersionId = v2Id;
  s3Data.currentVersionId = v2Id;
  s3Data.deliver = {available: false, reread: true, state: 'failed', versionId: null, at: null, message: '交回出错，重新读一下'};
  const p3 = await makePage({filmList: () => s3Data, submitCalls: [], onSubmit: () => ({status: 200, body: {ok: true, data: {}}})}, {width: 1710, height: 1069});
  assert.ok((await p3.page.locator('[data-design-id="film-bar"]').innerText()).includes('交回出错'));
  assert.equal(await p3.page.locator('.fb-btn.pri').count(), 1);
  assert.equal(await p3.page.locator('[data-fb-retry-read]').innerText(), '再试一次');
  s3Data.deliver = {available: true, reread: false, state: 'failed', versionId: v2Id, at: '2026-12-25T13:40:00Z', message: '传到一半断开了'};
  await p3.page.locator('[data-fb-retry-read]').click();
  await p3.page.waitForFunction(() => document.querySelector('[data-design-id="film-bar"]')?.innerText?.includes('传到一半断开了'));
  await checkShot(p3.page, 'failed-1710');
  await capturePair(p3.page, 'bar-failed');
  assert.deepEqual(p3.errors, []); assert.deepEqual(p3.bad404s, []);
  await p3.ctx.close();

  // 4. Already delivered other version + finalized + steps unreadable (both 1440 and 390)
  const s4Data = clone(sample);
  s4Data.finalVersionId = v2Id;
  s4Data.currentVersionId = v2Id;
  s4Data.deliver = {available: false, state: 'delivered', versionId: v1Id, at: '2026-12-25T13:40:00Z', message: '已交回'};
  s4Data.desk.steps[1] = {id: 'shots', title: '挑镜头', note: '没读到', state: 'unreadable'};
  const p4 = await makePage({filmList: () => s4Data, submitCalls: [], onSubmit: () => ({status: 200, body: {ok: true, data: {}}})}, {width: 390, height: 844});
  const bar4 = await p4.page.locator('[data-design-id="film-bar"]').innerText();
  assert.ok(bar4.includes('已经交过') && bar4.includes(v1Label), bar4);
  await capturePair(p4.page, 'bar-already-delivered');
  assert.deepEqual(p4.errors, []); assert.deepEqual(p4.bad404s, []);
  await p4.ctx.close();

  // 5. FE-01: deliver missing (null) still renders bar immediately; empty versions hides bar
  const s5Data = clone(sample);
  s5Data.deliver = null;
  s5Data.finalVersionId = null;
  const p5 = await makePage({filmList: () => s5Data, submitCalls: [], onSubmit: () => ({status: 200, body: {ok: true, data: {}}})});
  assert.equal(await p5.page.locator('[data-design-id="film-bar"]').count(), 1);
  assert.ok(!(await p5.page.locator('[data-design-id="film-bar"]').innerText()).includes('策划台'));
  await p5.ctx.close();

  const sEmpty = clone(sample);
  sEmpty.versions = [];
  sEmpty.currentVersionId = null;
  const ctxE = await browser.newContext({viewport: {width: 1440, height: 900}, reducedMotion: 'reduce'});
  const pageE = await ctxE.newPage();
  await pageE.route('**/*', async route => {
    const p = new URL(route.request().url()).pathname;
    if (p === '/') return route.fulfill({contentType: MIME['.html'], body: indexHtml});
    if (p === '/typography-tokens.css') return route.fulfill({contentType: MIME['.css'], body: fs.readFileSync(path.join(root, 'design/generated/typography-tokens.css'))});
    if (p === '/api/desk/run/shell.context') return route.fulfill({contentType: 'application/json', body: JSON.stringify({ok: true, data: {projectId: sEmpty.projectId, revision: 1}})});
    if (p === '/api/desk/run/film.list') return route.fulfill({contentType: 'application/json', body: JSON.stringify({ok: true, data: sEmpty})});
    const f = path.join(root, 'studio/static', p);
    if (fs.existsSync(f) && fs.statSync(f).isFile()) return route.fulfill({contentType: MIME[path.extname(f)] || 'application/octet-stream', body: fs.readFileSync(f)});
    return route.fulfill({status: 404, body: 'not found'});
  });
  await pageE.goto('http://127.0.0.1:8765/', {waitUntil: 'domcontentloaded'});
  await pageE.evaluate(async ({catalog, pid}) => {
    const desk = await import('/ui/desk.js');
    desk.configureDesk('csrf-test', catalog);
    document.querySelector('.topbar').hidden = true;
    document.querySelector('#review-screen').hidden = true;
    const host = document.querySelector('#desk-page');
    host.hidden = false;
    await desk.mountPage('film', {
      root: host, status: document.querySelector('#desk-status'), projectId: pid, revision: 1,
      activate: () => true, fallback: () => {}, onFailure: err => { throw err; },
    }).ready;
  }, {catalog, pid: sEmpty.projectId});
  await pageE.waitForTimeout(150);
  assert.equal(await pageE.locator('[data-design-id="film-bar"]').count(), 0, 'empty films must not render film-bar');
  await ctxE.close();

  // 6. S06c3 round 3: rehandoff=true vs reread=true (stale) vs neither (preview_too_large / source_changed).
  const s6Data = clone(sample);
  s6Data.finalVersionId = v2Id;
  s6Data.currentVersionId = v2Id;
  // Message intentionally contains "没读到" to prove UI checks deliver.rehandoff/reread, not Chinese text.
  s6Data.deliver = {
    available: false,
    reread: false,
    rehandoff: true,
    state: 'failed',
    versionId: v2Id,
    at: '2026-12-25T13:40:00Z',
    message: '没交成：成片没交上去（旧记录没读到）。到策划台把这件任务重新交过来，这里就能再交',
  };
  let s6ListCalls = 0;
  const p6 = await makePage({
    filmList: () => { s6ListCalls += 1; return s6Data; },
    submitCalls: [],
    onSubmit: body => ({status: 200, body: {ok: true, data: {finalVersionId: body.versionId, deliver: s6Data.deliver}}}),
  }, {width: 1594, height: 884, deviceScaleFactor: 2});
  assert.equal(await p6.page.locator('[data-design-id="film-bar"] .fb-btn.pri').count(), 0, 'terminal failure must have no primary button');
  assert.deepEqual(await p6.page.locator('[data-design-id="film-bar"] .fb-acts button').allInnerTexts(), ['回去再改', '看看交过来没有']);
  assert.ok(!(await p6.page.locator('[data-design-id="film-bar"]').innerText()).includes('再试一次'));

  // Unfinalized version during rehandoff failure keeps 就用这一版 primary and 回去再改 secondary.
  await p6.page.locator(`[data-select="${v1Id}"]`).click();
  await p6.page.waitForFunction(lbl => document.querySelector('[data-design-id="film-bar"] .fb-head')?.textContent?.includes(lbl), v1Label);
  assert.deepEqual(await p6.page.locator('[data-design-id="film-bar"] .fb-acts button').allInnerTexts(), ['回去再改', '就用这一版']);
  assert.equal(await p6.page.locator('[data-design-id="film-bar"] .fb-btn.pri').count(), 1);
  // Switch back to finalized v2 -> 看看交过来没有; click it after planner re-hands off -> 交回策划台 immediately.
  await p6.page.locator(`[data-select="${v2Id}"]`).click();
  await p6.page.waitForFunction(lbl => document.querySelector('[data-design-id="film-bar"] .fb-head')?.textContent?.includes(lbl), v2Label);
  const callsBeforeCheck = s6ListCalls;
  s6Data.deliver = {available: true, reread: false, rehandoff: false, state: 'ready', versionId: null, at: null, message: '可以交回策划台'};
  await p6.page.locator('[data-fb-retry-read]').click();
  await p6.page.waitForSelector('[data-fb-open-deliver]', {timeout: 5000});
  assert.equal(s6ListCalls, callsBeforeCheck + 1);
  assert.equal(await p6.page.locator('[data-fb-open-deliver]').innerText(), '交回策划台');
  assert.deepEqual(p6.errors, []); assert.deepEqual(p6.bad404s, []);
  await p6.ctx.close();

  // Stale handoff (reread=true, rehandoff=false) shows primary 再试一次; re-read recovers to 交回策划台.
  const sStale = clone(sample);
  sStale.finalVersionId = v2Id;
  sStale.currentVersionId = v2Id;
  sStale.deliver = {available: false, reread: true, rehandoff: false, state: 'failed', versionId: null, at: null, message: '作品交接已变化，请重新打开作品'};
  const pStale = await makePage({
    filmList: () => sStale,
    submitCalls: [],
    onSubmit: () => ({status: 200, body: {ok: true, data: {}}}),
  });
  assert.equal(await pStale.page.locator('[data-design-id="film-bar"] .fb-btn.pri').count(), 1);
  assert.deepEqual(await pStale.page.locator('[data-design-id="film-bar"] .fb-acts button').allInnerTexts(), ['回去再改', '再试一次']);
  sStale.deliver = {available: true, reread: false, rehandoff: false, state: 'ready', versionId: null, at: null, message: '可以交回策划台'};
  await pStale.page.locator('[data-fb-retry-read]').click();
  await pStale.page.waitForSelector('[data-fb-open-deliver]', {timeout: 5000});
  assert.deepEqual(pStale.errors, []); assert.deepEqual(pStale.bad404s, []);
  await pStale.ctx.close();

  // preview_too_large on v1 (reread=false, rehandoff=false) -> ONLY 回去再改 on v1; switching to v2 unlocks 交回策划台.
  const s7Data = clone(sample);
  s7Data.finalVersionId = v1Id;
  s7Data.currentVersionId = v1Id;
  s7Data.deliver = {
    available: false,
    reread: false,
    rehandoff: false,
    state: 'failed',
    versionId: v1Id,
    at: '2026-12-25T13:45:00Z',
    message: '交回的小样超过 20 MB，请缩短时长或压小一点',
  };
  const s7 = {
    filmList: () => s7Data,
    submitCalls: [],
    onSubmit: body => {
      if (body.deliver === false) {
        s7Data.finalVersionId = body.versionId;
        if (body.versionId !== v1Id) {
          s7Data.deliver = {available: true, reread: false, rehandoff: false, state: 'ready', versionId: null, at: null, message: '可以交回策划台'};
        }
        return {status: 200, body: {ok: true, data: {finalVersionId: body.versionId, deliver: s7Data.deliver}}};
      }
      s7Data.deliver = {available: false, reread: false, rehandoff: false, state: 'sending', versionId: body.versionId, at: '2026-12-25T13:46:00Z', message: '正在压小样'};
      return {status: 200, body: {ok: true, data: {finalVersionId: body.versionId, deliver: s7Data.deliver}}};
    },
  };
  const p7 = await makePage(s7);
  assert.ok((await p7.page.locator('[data-design-id="film-bar"]').innerText()).includes('20 MB'));
  assert.equal(await p7.page.locator('[data-design-id="film-bar"] .fb-btn.pri').count(), 0);
  assert.deepEqual(await p7.page.locator('[data-design-id="film-bar"] .fb-acts button').allInnerTexts(), ['回去再改']);
  assert.equal(await p7.page.locator('[data-fb-retry-read]').count(), 0);
  await p7.page.locator(`[data-select="${v2Id}"]`).click();
  await p7.page.waitForFunction(lbl => document.querySelector('[data-design-id="film-bar"] .fb-head')?.textContent?.includes(lbl), v2Label);
  await p7.page.locator('[data-fb-finalize]').click();
  await p7.page.waitForSelector('[data-fb-open-deliver]', {timeout: 5000});
  await p7.page.locator('[data-fb-open-deliver]').click();
  await p7.page.waitForSelector('dialog.fb-dialog[open]');
  await p7.page.locator('[data-fb-confirm]').click();
  await p7.page.waitForFunction(() => document.querySelector('[data-design-id="film-bar"]')?.innerText?.includes('正在压小样'));
  assert.equal(s7.submitCalls.filter(c => c.deliver === true)[0].versionId, v2Id);
  assert.deepEqual(p7.errors, []); assert.deepEqual(p7.bad404s, []);
  await p7.ctx.close();

  // source_changed (成片换过了, reread=false, rehandoff=false) -> ONLY 回去再改 on finalized.
  const sSrc = clone(sample);
  sSrc.finalVersionId = v2Id;
  sSrc.currentVersionId = v2Id;
  sSrc.deliver = {available: false, reread: false, rehandoff: false, state: 'failed', versionId: v2Id, at: '2026-12-25T13:45:00Z', message: '成片换过了'};
  const pSrc = await makePage({filmList: () => sSrc, submitCalls: [], onSubmit: () => ({status: 200, body: {ok: true, data: {}}})});
  assert.equal(await pSrc.page.locator('[data-design-id="film-bar"] .fb-btn.pri').count(), 0);
  assert.deepEqual(await pSrc.page.locator('[data-design-id="film-bar"] .fb-acts button').allInnerTexts(), ['回去再改']);
  assert.deepEqual(pSrc.errors, []); assert.deepEqual(pSrc.bad404s, []);
  await pSrc.ctx.close();

  console.log('STATES_OK');
} finally {
  await browser.close();
}
"""
    proc = subprocess.run(
        [
            node, "--input-type=module", "-e", script,
            module, executable, json.dumps(real_sample, ensure_ascii=False),
            str(evidence_dir), str(s06c3_dir), v1["versionId"], v2["versionId"], v1["label"], v2["label"],
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "STATES_OK" in proc.stdout


def _make_tri_mp4(path: Path) -> bytes:
    """Synthesize a 6s landscape 640x360 mp4 with 3 distinct 2s colored segments and audio."""
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-i", "color=c=0xb5412f:s=640x360:r=25:d=2",
            "-f", "lavfi", "-i", "color=c=0x2e7d4b:s=640x360:r=25:d=2",
            "-f", "lavfi", "-i", "color=c=0x1f8d96:s=640x360:r=25:d=2",
            "-f", "lavfi", "-i", "sine=frequency=520:duration=6",
            "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0[v]",
            "-map", "[v]", "-map", "3:a",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
            str(path),
        ],
        check=True,
    )
    return path.read_bytes()


def _make_tall_mp4(path: Path) -> bytes:
    """Synthesize a 3s portrait 360x640 mp4 with distinct top/middle/bottom color bands and audio."""
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-i", "color=c=0x2e7d4b:s=360x640:r=25:d=3",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
            "-vf", "drawbox=x=0:y=0:w=360:h=160:color=0xb5412f:t=fill,drawbox=x=0:y=480:w=360:h=160:color=0x1f8d96:t=fill",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
            str(path),
        ],
        check=True,
    )
    return path.read_bytes()


def test_shot_starts_extracted_and_returned(tmp_path, monkeypatch):
    from studio.roughcut import film_checks

    media_root = tmp_path / "media"
    state_dir = tmp_path / "state"
    ws = _seed_workspace(media_root)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))

    video = ws / "outputs" / "seg.mp4"
    video_bytes = _make_mp4(video, duration=6.0, freq=520, color="0x2f5d62")

    def _inspector(_video, **_kwargs):
        return {"status": "passed", "checks": []}

    def _probe(_video):
        return {
            "streams": [{"codec_type": "video", "width": 640, "height": 360, "duration": "6.0", "r_frame_rate": "25/1"}],
            "format": {"duration": "6.0"},
        }

    # time_map yields output_start values
    checked_tm = film_checks.run_film_checks(
        video,
        source_kind="native",
        plan={
            "time_map": [
                {"source_start": 0.0, "source_end": 2.0, "output_start": 0.0},
                {"source_start": 5.0, "source_end": 7.0, "output_start": 2.0},
                {"source_start": 10.0, "source_end": 12.0, "output_start": 4.0},
            ],
        },
        inspector=_inspector,
        probe=_probe,
    )
    assert checked_tm.get("shotStarts") == [0.0, 2.0, 4.0]

    # clips with timeline_start_sec / start
    checked_clips = film_checks.run_film_checks(
        video,
        source_kind="native",
        plan={
            "clips": [
                {"shot_id": "s1", "timeline_start_sec": 0.0, "timeline_end_sec": 1.5},
                {"shot_id": "s2", "timeline_start_sec": 1.5, "timeline_end_sec": 4.0},
            ],
        },
        inspector=_inspector,
        probe=_probe,
    )
    assert checked_clips.get("shotStarts") == [0.0, 1.5]

    checked_clips_start = film_checks.run_film_checks(
        video,
        source_kind="native",
        plan={
            "clips": [
                {"shot_id": "s1", "start": 0.0, "end": 2.5},
                {"shot_id": "s2", "start": 2.5, "end": 6.0},
            ],
        },
        inspector=_inspector,
        probe=_probe,
    )
    assert checked_clips_start.get("shotStarts") == [0.0, 2.5]

    # executed_cuts only records source-time removals -> must NOT produce shotStarts
    checked_cuts = film_checks.run_film_checks(
        video,
        source_kind="native",
        plan={"executed_cuts": [{"kind": "silence", "startSeconds": 2.0, "endSeconds": 3.0}]},
        inspector=_inspector,
        probe=_probe,
    )
    assert "shotStarts" not in checked_cuts

    checked_none = film_checks.run_film_checks(
        video, source_kind="native", plan=None, inspector=_inspector, probe=_probe,
    )
    assert "shotStarts" not in checked_none

    # receive_film + film.list + film.show return shotStarts when present and omit when absent
    app = StudioApplication(ProjectStore(state_dir))
    project = app.store.create_project(title="段落测试", local_workspace=str(ws))

    def _runner_with_tm(_v, **kw):
        return film_checks.run_film_checks(_v, inspector=_inspector, probe=_probe, **kw)

    rec_with = film_store.receive_film(
        state_dir,
        project_id=project["id"],
        revision=project["revision"],
        source_kind="native",
        export_id="exp-tm",
        local_ref=video,
        sha256=_sha256_bytes(video_bytes),
        plan={"time_map": [
            {"source_start": 0.0, "source_end": 2.0, "output_start": 0.0},
            {"source_start": 4.0, "source_end": 6.0, "output_start": 2.0},
            {"source_start": 8.0, "source_end": 10.0, "output_start": 4.0},
        ]},
        check_runner=_runner_with_tm,
    )
    video2 = ws / "outputs" / "seg2.mp4"
    video2_bytes = _make_mp4(video2, duration=3.0, freq=660, color="0x3c415c")
    rec_without = film_store.receive_film(
        state_dir,
        project_id=project["id"],
        revision=project["revision"],
        source_kind="manual",
        export_id="exp-no-tm",
        local_ref=video2,
        sha256=_sha256_bytes(video2_bytes),
        plan=None,
        check_runner=_runner_with_tm,
    )

    ctx = RequestContext(app=app, headers={}, method="POST", path="/api/desk/run/film.list", params={}, query="")
    status, list_body = app.registry.dispatch(ctx, "film.list", {"projectId": project["id"]})
    assert status == 200
    by_id = {row["versionId"]: row for row in list_body["data"]["versions"]}
    assert by_id[rec_with["versionId"]].get("shotStarts") == [0.0, 2.0, 4.0]
    assert "shotStarts" not in by_id[rec_without["versionId"]]

    status, show_with = app.registry.dispatch(ctx, "film.show", {"projectId": project["id"], "versionId": rec_with["versionId"]})
    assert status == 200
    assert show_with["data"].get("shotStarts") == [0.0, 2.0, 4.0]

    status, show_without = app.registry.dispatch(ctx, "film.show", {"projectId": project["id"], "versionId": rec_without["versionId"]})
    assert status == 200
    assert "shotStarts" not in show_without["data"]


def _make_valid_jpeg(color: tuple[int, int, int] = (72, 108, 134), size: tuple[int, int] = (320, 200)) -> bytes:
    from PIL import Image

    img = Image.new("RGB", size, color)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _seed_draft_film_project(app: StudioApplication, media_root: Path) -> tuple[dict, dict]:
    """Seed a real backend project matching the approved film draft (4 versions, 0:54, 18 segments, 55v/6p, 18 confirmed shots)."""
    parent_dir = media_root / "projects" / "trip-draft"
    ws = parent_dir / "work-draft"
    (ws / "source").mkdir(parents=True, exist_ok=True)
    (ws / "outputs").mkdir(parents=True, exist_ok=True)
    (ws / "ai-analysis" / "shots" / "frames").mkdir(parents=True, exist_ok=True)

    write_json_atomic(parent_dir / "project-manifest.json", {"title": "周末去山里"}, fsync=True, cleanup="always")
    write_json_atomic(ws / "project-manifest.json", {"title": "两天一夜 · 进山"}, fsync=True, cleanup="always")

    manifest_items = (
        [{"media_id": f"v{i:02d}", "relative_path": f"source/v{i:02d}.mp4", "media_type": "video"} for i in range(1, 56)]
        + [{"media_id": f"p{i:02d}", "relative_path": f"source/p{i:02d}.jpg", "media_type": "image"} for i in range(1, 7)]
    )
    write_json_atomic(ws / "ai-analysis" / "media-manifest.json", {"items": manifest_items}, fsync=True, cleanup="always")

    shot_rows = []
    for i in range(1, 19):
        frame_rel = f"ai-analysis/shots/frames/S{i:04d}.jpg"
        write_bytes_atomic(ws / frame_rel, _make_valid_jpeg((68 + i * 3, 102 + i * 2, 128 - i * 2)))
        shot_rows.append({
            "id": f"S{i:04d}",
            "kind": "video",
            "scene": "travel",
            "source_relative_path": f"source/v{i:02d}.mp4",
            "start_sec": 0.0,
            "end_sec": 3.0,
            "duration_sec": 3.0,
            "frames": [frame_rel],
            "status": "selected",
            "model_decision": "精选",
            "rejection_reasons": [],
            "model_reason": "画面清楚",
        })
    write_json_atomic(
        ws / "ai-analysis" / "shots" / "shots.json",
        {"run_status": "complete", "hook_candidates": [{"id": "S0001"}], "shots": shot_rows},
        fsync=True,
        cleanup="always",
    )

    project = app.store.create_project(title="两天一夜 · 进山", local_workspace=str(ws))
    view = app.media_review.shots(project["id"])
    write_json_atomic(
        ws / "ai-analysis" / "shots" / "decisions.json",
        {
            "version": 1,
            "shots": {},
            "confirmation": {
                "confirmed_at": "2026-12-20T10:00:00Z",
                "selection_digest": view["selection_digest"],
                "evidence_digest": view["evidence_digest"],
            },
        },
        fsync=True,
        cleanup="always",
    )

    def _checker(meta, checks, shot_starts=None):
        def _run(_v, **_kw):
            out = {"state": "ready", "checks": checks, "summary": {}, "meta": meta, "errorCodes": []}
            if shot_starts is not None:
                out["shotStarts"] = shot_starts
            return out
        return _run

    v1_path = ws / "outputs" / "draft-v1.mp4"
    v2_path = ws / "outputs" / "draft-v2.mp4"
    v3_path = ws / "outputs" / "draft-v3.mp4"
    v4_path = ws / "outputs" / "draft-v4.mp4"
    v1_bytes = _make_mp4(v1_path, duration=2.0, freq=420, color="0x2f5d62")
    v2_bytes = _make_mp4(v2_path, duration=2.0, freq=480, color="0x3b6978")
    v3_bytes = _make_mp4(v3_path, duration=2.0, freq=520, color="0x4a7c59")
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-i", "color=c=0x1f8d96:s=320x180:r=5:d=54",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000:duration=54",
            "-shortest", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "36", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-ac", "1", "-ar", "16000",
            str(v4_path),
        ],
        check=True,
    )
    v4_bytes = v4_path.read_bytes()

    pass_checks = [
        {"id": "sound", "title": "声音", "status": "pass", "detail": "音画同步", "errorCodes": []},
        {"id": "picture", "title": "画面", "status": "pass", "detail": "横屏 1920 × 1080，60 帧，和原片一致", "errorCodes": []},
    ]
    v1 = film_store.receive_film(
        app.store.state_dir,
        project_id=project["id"],
        revision=project["revision"],
        source_kind="native",
        export_id="exp-draft-v1",
        local_ref=v1_path,
        sha256=_sha256_bytes(v1_bytes),
        check_runner=_checker({"durationSeconds": 50.0, "width": 1920, "height": 1080, "fps": 60.0}, pass_checks),
    )
    v2 = film_store.receive_film(
        app.store.state_dir,
        project_id=project["id"],
        revision=project["revision"],
        source_kind="native",
        export_id="exp-draft-v2",
        local_ref=v2_path,
        sha256=_sha256_bytes(v2_bytes),
        check_runner=_checker({"durationSeconds": 52.0, "width": 1920, "height": 1080, "fps": 60.0}, pass_checks),
    )
    v3 = film_store.receive_film(
        app.store.state_dir,
        project_id=project["id"],
        revision=project["revision"],
        source_kind="manual",
        export_id="exp-draft-v3",
        local_ref=v3_path,
        sha256=_sha256_bytes(v3_bytes),
        check_runner=_checker({"durationSeconds": 53.0, "width": 1920, "height": 1080, "fps": 60.0}, pass_checks),
    )
    # 18 segments scaled proportionally to 54.0s from the exact draft weights (sum 52.0).
    draft_weights = [3.2, 2.8, 4.1, 2.6, 3.4, 2.9, 2.4, 3.0, 2.7, 3.3, 2.2, 2.6, 3.6, 2.5, 3.1, 2.8, 2.4, 2.4]
    scale = 54.0 / sum(draft_weights)
    seg_durations = [w * scale for w in draft_weights]
    shot_starts = []
    acc = 0.0
    for d in seg_durations:
        shot_starts.append(round(acc, 3))
        acc += d
    v4 = film_store.receive_film(
        app.store.state_dir,
        project_id=project["id"],
        revision=project["revision"],
        source_kind="native",
        export_id="exp-draft-v4",
        local_ref=v4_path,
        sha256=_sha256_bytes(v4_bytes),
        check_runner=_checker(
            {"durationSeconds": 54.0, "width": 1920, "height": 1080, "fps": 60.0},
            [
                {"id": "sound", "title": "声音", "status": "warn", "detail": "0:31 音乐盖过了说话声", "atSeconds": 31.0, "actionLabel": "听这里", "errorCodes": []},
                {"id": "picture", "title": "画面", "status": "pass", "detail": "横屏 1920 × 1080，60 帧，和原片一致", "errorCodes": []},
                {"id": "duration", "title": "时长", "status": "pass", "detail": "比粗剪多 2 秒，是你加的结尾", "errorCodes": []},
                {"id": "cuts", "title": "剪点", "status": "pass", "detail": "17 处，没有切断的话", "errorCodes": []},
                {"id": "subtitles", "title": "字幕", "status": "pass", "detail": "8 句，和说的一致", "errorCodes": []},
            ],
            shot_starts=shot_starts,
        ),
    )

    # Set realistic historical dates (Dec 9, Dec 12, Dec 20) and today 21:36 in local timezone.
    now_local = datetime.now().astimezone()
    prev_year = now_local.year - 1 if (now_local.month == 12 and now_local.day in (9, 12, 20)) else now_local.year
    ts_by_id = {
        v1["versionId"]: now_local.replace(year=prev_year, month=12, day=9, hour=14, minute=0, second=0, microsecond=0).isoformat(),
        v2["versionId"]: now_local.replace(year=prev_year, month=12, day=12, hour=16, minute=0, second=0, microsecond=0).isoformat(),
        v3["versionId"]: now_local.replace(year=prev_year, month=12, day=20, hour=18, minute=0, second=0, microsecond=0).isoformat(),
        v4["versionId"]: now_local.replace(hour=21, minute=36, second=0, microsecond=0).isoformat(),
    }
    ledger_path = film_store._safe_project_dir(app.store.state_dir, project["id"]) / "films.json"
    ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    for row in ledger["versions"]:
        ts = ts_by_id.get(row["versionId"])
        if ts:
            row["createdAt"] = ts
            row["importedAt"] = ts
            if isinstance(row.get("origin"), dict):
                row["origin"]["importedAt"] = ts
    write_json_atomic(ledger_path, ledger, fsync=True, cleanup="always")

    return project, {"v1": v1["versionId"], "v2": v2["versionId"], "v3": v3["versionId"], "v4": v4["versionId"]}


def test_film_l25_player_and_captures(tmp_path, monkeypatch):
    node, module, executable = _resolve_playwright()
    media_root = tmp_path / "media"
    state_dir = tmp_path / "state"
    ws = _seed_workspace(media_root, title="两天一夜 · 进山")
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))

    tri_path = ws / "outputs" / "tri.mp4"
    tri_bytes = _make_tri_mp4(tri_path)
    tri_no_starts_path = ws / "outputs" / "tri_plain.mp4"
    tri_no_starts_bytes = _make_mp4(tri_no_starts_path, duration=6.0, freq=480, color="0x2f5d62")
    tall_path = ws / "outputs" / "tall.mp4"
    tall_bytes = _make_tall_mp4(tall_path)
    bad_path = ws / "outputs" / "bad.mp4"
    bad_bytes = b"not-a-valid-mp4-stream-l25"
    write_bytes_atomic(bad_path, bad_bytes, fsync=True)

    drive_cmd = tmp_path / "phone-drive-stub.sh"
    write_text_atomic(drive_cmd, "#!/bin/sh\nexit 1\n", mode=0o755, fsync=True)
    write_json_atomic(
        state_dir / "phone-drive.json",
        {"command": [str(drive_cmd.resolve())]},
        fsync=True,
    )

    app = StudioApplication(ProjectStore(state_dir))
    project = app.store.create_project(title="两天一夜 · 进山", local_workspace=str(ws))
    draft_project, draft_vids = _seed_draft_film_project(app, media_root)

    class _DraftAwareRoughcut:
        def state(self, project_id: str) -> dict:
            if project_id == draft_project["id"]:
                return {
                    "status": "ready",
                    "plan_revision": draft_project["revision"],
                    "plan": {"songs": [{"title": "夏夜公路"}]},
                    "draft": {"status": "ready"},
                }
            return {"status": "none", "plan_revision": None, "plan": None, "draft": {"status": "none"}}

    app.roughcut = _DraftAwareRoughcut()

    def _checker_no_dur(_v, **_kw):
        return {
            "state": "ready",
            "checks": [
                {"id": "sound", "title": "声音", "status": "warn", "detail": "有一处杂音", "errorCodes": []},
                {"id": "picture", "title": "画面", "status": "pass", "detail": "清晰", "errorCodes": []},
            ],
            "summary": {},
            "meta": {},
            "errorCodes": [],
        }

    def _checker_with_plan(meta, checks, shot_starts=None):
        def _run(_v, **_kw):
            out = {
                "state": "ready",
                "checks": checks,
                "summary": {},
                "meta": meta,
                "errorCodes": [],
            }
            if shot_starts is not None:
                out["shotStarts"] = shot_starts
            return out
        return _run

    v_plain = film_store.receive_film(
        app.store.state_dir,
        project_id=project["id"],
        revision=project["revision"],
        source_kind="manual",
        export_id="exp-l25-plain",
        local_ref=tri_no_starts_path,
        sha256=_sha256_bytes(tri_no_starts_bytes),
        check_runner=_checker_no_dur,
    )
    v_tall = film_store.receive_film(
        app.store.state_dir,
        project_id=project["id"],
        revision=project["revision"],
        source_kind="manual",
        export_id="exp-l25-tall",
        local_ref=tall_path,
        sha256=_sha256_bytes(tall_bytes),
        check_runner=_checker_with_plan(
            {"durationSeconds": 3.0, "width": 360, "height": 640, "fps": 25.0},
            [
                {"id": "sound", "title": "声音", "status": "pass", "detail": "音画同步", "errorCodes": []},
                {"id": "picture", "title": "画面", "status": "pass", "detail": "竖屏 360 × 640", "errorCodes": []},
            ],
        ),
    )
    v_bad = film_store.receive_film(
        app.store.state_dir,
        project_id=project["id"],
        revision=project["revision"],
        source_kind="manual",
        export_id="exp-l25-bad",
        local_ref=bad_path,
        sha256=_sha256_bytes(bad_bytes),
        check_runner=_checker_no_dur,
    )
    v_tri = film_store.receive_film(
        app.store.state_dir,
        project_id=project["id"],
        revision=project["revision"],
        source_kind="native",
        export_id="exp-l25-tri",
        local_ref=tri_path,
        sha256=_sha256_bytes(tri_bytes),
        plan={"time_map": [
            {"source_start": 0.0, "source_end": 2.0, "output_start": 0.0},
            {"source_start": 2.0, "source_end": 4.0, "output_start": 2.0},
            {"source_start": 4.0, "source_end": 6.0, "output_start": 4.0},
        ]},
        check_runner=_checker_with_plan(
            {"durationSeconds": 6.0, "width": 640, "height": 360, "fps": 25.0},
            [
                {"id": "sound", "title": "声音", "status": "warn", "detail": "0:04 音乐盖过了说话声", "atSeconds": 4.0, "errorCodes": []},
                {"id": "picture", "title": "画面", "status": "pass", "detail": "横屏 640 × 360，25 帧", "errorCodes": []},
                {"id": "duration", "title": "时长", "status": "pass", "detail": "共 6.0 秒", "errorCodes": []},
                {"id": "cuts", "title": "剪点", "status": "pass", "detail": "3 段", "errorCodes": []},
                {"id": "subtitles", "title": "字幕", "status": "pass", "detail": "没有字幕句", "errorCodes": []},
            ],
            shot_starts=[0.0, 2.0, 4.0],
        ),
    )

    out_dir = Path.home() / ".photo-content-os" / "evidence" / "pdesk-l25"
    out_dir.mkdir(parents=True, exist_ok=True)

    server = ThreadingHTTPServer(("127.0.0.1", 0), app.handler())
    port = server.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    app.server = server
    server.desk_sessions = issue_session(state_dir, base_url + "/")
    cookie_pair = server.desk_sessions.exchange(server.desk_sessions.link.split("#")[1]).split(";")[0]
    cookie_name, cookie_value = cookie_pair.split("=", 1)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    script = r"""
import assert from 'node:assert/strict';
import path from 'node:path';

const [modulePath, executable, baseUrl, cookieName, cookieValue, projectId, draftProjectId, outDir, idsJson] = process.argv.slice(1);
const ids = JSON.parse(idsJson);
const {chromium} = await import(modulePath);
const browser = await chromium.launch({executablePath: executable || undefined});
const errors = [];

async function waitFullHeightAndShot(page, width, height, deviceScaleFactor, filename) {
  await page.setViewportSize({width, height});
  await page.waitForTimeout(150);
  const fullH = await page.evaluate(() => Math.max(document.documentElement.scrollHeight, document.body.scrollHeight));
  await page.setViewportSize({width, height: Math.max(height, fullH)});
  await page.waitForTimeout(150);
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
  assert.equal(overflow, false, `horizontal overflow in ${filename}`);
  await page.screenshot({path: path.join(outDir, filename), fullPage: false, animations: 'disabled'});
}

try {
  const ctx = await browser.newContext({viewport: {width: 1594, height: 884}, deviceScaleFactor: 2, reducedMotion: 'reduce'});
  await ctx.addCookies([{name: cookieName, value: cookieValue, url: baseUrl}]);
  const page = await ctx.newPage();
  page.on('pageerror', e => errors.push(e.message));

  await page.goto(`${baseUrl}/#view=film&projectId=${encodeURIComponent(projectId)}`, {waitUntil: 'domcontentloaded'});
  await page.waitForSelector('[data-design-id="film-player"]', {timeout: 15000});
  await page.waitForFunction(() => {
    const s = document.querySelector('[data-design-id="film-steps"]');
    return s && !s.querySelector('.wf-skel') && s.querySelectorAll('li').length === 5;
  }, undefined, {timeout: 10000});

  // Ensure v_tri (with shotStarts [0,2,4]) is loaded and capture metadata
  await page.locator(`[data-select="${ids.tri}"]`).click();
  await page.waitForFunction(() => {
    const v = document.querySelector('[data-design-id="film-player"] video');
    return v && v.readyState >= 1;
  }, undefined, {timeout: 10000});

  // Layout assertions: step bar padding, .ver padding, sidebar badge circle & capsule
  const layout = await page.evaluate(() => {
    const steps = getComputedStyle(document.querySelector('[data-design-id="film-steps"]'));
    const ver = getComputedStyle(document.querySelector('.desk-film .ver'));
    const verCv = document.querySelector('.desk-film .ver .cv');
    const verCvCs = getComputedStyle(verCv);
    const verCvAfterCs = getComputedStyle(verCv, '::after');
    const verTitle = document.querySelector('.desk-film .ver .meta b');
    const verNote = document.querySelector('.desk-film .ver .meta .ty-note');
    const verNoteMt = getComputedStyle(verNote).marginTop;
    const verMetaGap = verNote.getBoundingClientRect().top - verTitle.getBoundingClientRect().bottom;
    const badge = document.querySelector('#home-count');
    const prevHidden = badge.hidden;
    const prevText = badge.textContent;
    badge.hidden = false;
    badge.textContent = '3';
    const b1 = badge.getBoundingClientRect();
    const bs1 = getComputedStyle(badge);
    badge.textContent = '12';
    const b2 = badge.getBoundingClientRect();
    badge.textContent = prevText;
    badge.hidden = prevHidden;
    const scrub = document.querySelector('[data-design-id="film-player"] .scrub');
    const scrubInner = scrub.querySelector('.scrub-inner');
    const segs = scrub.querySelectorAll('[data-seg-start], .film-seg');
    const lit = scrub.querySelectorAll('.on');
    return {
      stepsPadL: steps.paddingLeft,
      verPad: `${ver.paddingTop} ${ver.paddingRight} ${ver.paddingBottom} ${ver.paddingLeft}`,
      verCvRadius: verCvCs.borderTopLeftRadius,
      verCvAfterContent: verCvAfterCs.content,
      verCvAfterShadow: verCvAfterCs.boxShadow,
      verNoteMt,
      verMetaGap,
      badge1: {w: b1.width, h: b1.height, border: bs1.borderTopWidth},
      badge2: {w: b2.width, h: b2.height},
      segCount: segs.length,
      litCount: lit.length,
      scrubColumnGap: getComputedStyle(scrubInner).columnGap,
      videoFitIdle: getComputedStyle(document.querySelector('[data-design-id="film-player"] video')).objectFit,
      hasSeekBtn: document.querySelectorAll('[data-film-checks] [data-seek]').length,
      tcText: document.querySelector('[data-tc]').textContent,
    };
  });
  assert.equal(layout.stepsPadL, '6px', `wf-steps paddingLeft mismatch: ${layout.stepsPadL}`);
  assert.equal(layout.verPad, '10px 14px 10px 10px', `.ver padding mismatch: ${layout.verPad}`);
  assert.equal(layout.verCvRadius, '5px', `.ver .cv border-radius mismatch: ${layout.verCvRadius}`);
  assert.ok(layout.verCvAfterContent && layout.verCvAfterContent !== 'none', `.ver .cv::after must exist: ${layout.verCvAfterContent}`);
  assert.ok(layout.verCvAfterShadow.includes('inset') && layout.verCvAfterShadow.includes('0px 0px 0px 1px'), `.ver .cv::after must draw 1px inset ring: ${layout.verCvAfterShadow}`);
  assert.equal(layout.verNoteMt, '0px', `.ver .meta .ty-note margin-top mismatch: ${layout.verNoteMt}`);
  assert.ok(Math.abs(layout.verMetaGap) <= 0.5, `.ver .meta title->date gap expected 0px, got ${layout.verMetaGap}`);
  assert.ok(layout.badge1.w >= 20 && layout.badge1.w <= 25 && layout.badge1.h >= 19 && layout.badge1.h <= 25, `badge 1-digit not circle: ${JSON.stringify(layout.badge1)}`);
  assert.ok(layout.badge2.w > layout.badge1.w + 3, `badge 2-digit did not expand: ${JSON.stringify(layout)}`);
  assert.equal(layout.badge1.border, '0px', `badge must have no border: ${layout.badge1.border}`);
  assert.equal(layout.segCount, 3, `expected 3 real segments for shotStarts [0,2,4], got ${layout.segCount}`);
  assert.equal(layout.litCount, 0, `no segments should be lit before play, got ${layout.litCount}`);
  assert.equal(layout.scrubColumnGap, '2px', `.scrub-inner columnGap must be 2px, got ${layout.scrubColumnGap}`);
  assert.equal(layout.videoFitIdle, 'cover', `idle landscape video should cover: ${layout.videoFitIdle}`);
  assert.equal(layout.hasSeekBtn, 1, `warn check with atSeconds must show 听这里 button`);
  assert.ok(layout.tcText.includes('0:06'), `expected 0:06 timecode, got ${layout.tcText}`);

  // Step 1 (never played): click middle of scrub bar -> jumps within 0.3s of 3.0s, keeps cover & total-only tc
  const scrubBox = await page.locator('[data-design-id="film-player"] .scrub .scrub-inner, [data-design-id="film-player"] .scrub').first().boundingBox();
  await page.mouse.click(scrubBox.x + scrubBox.width / 2, scrubBox.y + scrubBox.height / 2);
  await page.waitForTimeout(150);
  const afterSeekOnly = await page.evaluate(() => {
    const v = document.querySelector('[data-design-id="film-player"] video');
    return {
      t: v.currentTime,
      paused: v.paused,
      fit: getComputedStyle(v).objectFit,
      tc: document.querySelector('[data-tc]').textContent,
    };
  });
  assert.ok(Math.abs(afterSeekOnly.t - 3.0) <= 0.3, `scrub midpoint seek expected ~3.0s, got ${afterSeekOnly.t}`);
  assert.equal(afterSeekOnly.paused, true, 'seeking without play must remain paused');
  assert.equal(afterSeekOnly.fit, 'cover', `seeking before ever playing must stay cover: ${afterSeekOnly.fit}`);
  assert.ok(!afterSeekOnly.tc.includes('/') && afterSeekOnly.tc.includes('0:06'), `seeking before play must keep total-only tc, got ${afterSeekOnly.tc}`);

  // Step 2 (play): click play -> switches to contain & shows current / total
  await page.locator('[data-play]').click();
  await page.waitForFunction(() => {
    const v = document.querySelector('[data-design-id="film-player"] video');
    return v && !v.paused && getComputedStyle(v).objectFit === 'contain';
  }, undefined, {timeout: 10000});
  const afterPlay = await page.evaluate(() => {
    const v = document.querySelector('[data-design-id="film-player"] video');
    return {paused: v.paused, fit: getComputedStyle(v).objectFit, tc: document.querySelector('[data-tc]').textContent};
  });
  assert.equal(afterPlay.paused, false);
  assert.equal(afterPlay.fit, 'contain');
  assert.ok(afterPlay.tc.includes('/') && afterPlay.tc.includes('0:06'), `playing must show current / total tc, got ${afterPlay.tc}`);

  // Step 3 (pause): click pause -> keeps contain & keeps current / total
  await page.locator('[data-play]').click();
  await page.waitForFunction(() => document.querySelector('[data-design-id="film-player"] video')?.paused === true, undefined, {timeout: 5000});
  const afterPause = await page.evaluate(() => {
    const v = document.querySelector('[data-design-id="film-player"] video');
    return {paused: v.paused, fit: getComputedStyle(v).objectFit, tc: document.querySelector('[data-tc]').textContent};
  });
  assert.equal(afterPause.paused, true);
  assert.equal(afterPause.fit, 'contain', `paused after playing must stay contain, got ${afterPause.fit}`);
  assert.ok(afterPause.tc.includes('/') && afterPause.tc.includes('0:06'), `paused after playing must keep current / total tc, got ${afterPause.tc}`);

  // Capture desktop/u/m on the draft-aligned 4-version project (0:54, 18 segs, 55v/6p, 18 confirmed, 夏夜公路, 21:36)
  await page.goto(`${baseUrl}/#view=film&projectId=${encodeURIComponent(draftProjectId)}`, {waitUntil: 'domcontentloaded'});
  await page.waitForSelector('[data-design-id="film-player"]', {timeout: 15000});
  await page.waitForFunction(() => {
    const s = document.querySelector('[data-design-id="film-steps"]');
    const v = document.querySelector('[data-design-id="film-player"] video');
    const bar = document.querySelector('[data-design-id="film-bar"]');
    return s && !s.querySelector('.wf-skel') && s.querySelectorAll('li').length === 5
      && v && v.readyState >= 1 && bar;
  }, undefined, {timeout: 15000});
  await page.evaluate(() => { const b = document.querySelector('#home-count'); b.hidden = false; b.textContent = '3'; });

  // Wait for step bar & all 4 version poster thumbnails to finish decoding.
  const fullDraftH = await page.evaluate(() => Math.max(document.documentElement.scrollHeight, document.body.scrollHeight));
  await page.setViewportSize({width: 1594, height: Math.max(884, fullDraftH)});
  await page.waitForFunction(() => {
    const imgs = [...document.querySelectorAll('[data-design-id="film-steps"] img, .ver .cv img')];
    return imgs.length >= 6 && imgs.every(img => img.complete && img.naturalWidth > 0);
  }, undefined, {timeout: 15000});

  // 5 desktop drift-guard assertions matching the approved film draft.
  const desktopDraft = await page.evaluate(() => {
    const probe = document.createElement('span');
    probe.style.color = 'var(--ink-2)';
    const probeOk = document.createElement('span');
    probeOk.style.color = 'var(--ok-ink)';
    document.body.append(probe, probeOk);
    const ink2 = getComputedStyle(probe).color;
    const okInk = getComputedStyle(probeOk).color;
    probe.remove();
    probeOk.remove();
    const listenBtn = document.querySelector('[data-film-checks] [data-seek]');
    const okTag = document.querySelector('[data-film-checks] .film-tag.ok');
    const playBtn = document.querySelector('[data-design-id="film-player"] [data-play]');
    const playCs = playBtn ? getComputedStyle(playBtn) : null;
    const playIcCs = playBtn?.querySelector('.ic') ? getComputedStyle(playBtn.querySelector('.ic')) : null;
    const picBg = getComputedStyle(document.querySelector('[data-design-id="film-player"] .pic')).backgroundColor;
    const wsText = document.querySelector('[data-workspace]')?.textContent?.trim() || '';
    const stepNotes = [...document.querySelectorAll('[data-design-id="film-steps"] .wf-tx .ty-note')].map(e => e.textContent.trim());
    const verNotes = [...document.querySelectorAll('.ver .meta .ty-note')].map(e => e.textContent.trim());
    const segCount = document.querySelectorAll('[data-design-id="film-player"] .scrub .film-seg').length;
    const tcEl = document.querySelector('[data-tc]');
    const tcCs = tcEl ? getComputedStyle(tcEl) : null;
    const tcPad = tcCs ? `${tcCs.paddingTop} ${tcCs.paddingRight} ${tcCs.paddingBottom} ${tcCs.paddingLeft}` : '';
    return {
      ink2,
      okInk,
      wsText,
      stepNotes,
      verNotes,
      segCount,
      tc: tcEl?.textContent?.trim() || '',
      tcPad,
      listenColor: listenBtn ? getComputedStyle(listenBtn).color : '',
      listenW: listenBtn ? Math.round(listenBtn.getBoundingClientRect().width) : 0,
      okColor: okTag ? getComputedStyle(okTag).color : '',
      playBg: playCs?.backgroundColor || '',
      playShadow: playCs?.boxShadow || '',
      playStrokeW: playIcCs?.strokeWidth || '',
      playMarginL: playIcCs?.marginLeft || '',
      picBg,
      barNote: document.querySelector('[data-design-id="film-bar"] .fb-note')?.textContent?.trim() || '',
    };
  });
  assert.equal(desktopDraft.wsText, '周末去山里', `breadcrumb must show project name 周末去山里, got ${desktopDraft.wsText}`);
  assert.equal(desktopDraft.barNote, '还有 1 处没听。定下来以后能存到手机云盘', `unexpected draft bottom bar note: ${desktopDraft.barNote}`);
  assert.deepEqual(desktopDraft.stepNotes, ['55 段视频，6 张照片', '18 个，已确认', '夏夜公路', '21:36 导出', '第 4 版等你看']);
  assert.deepEqual(desktopDraft.verNotes, ['今天 21:36 导出', '12 月 20 日，你自己放进来的', '12 月 12 日导出', '12 月 9 日导出']);
  assert.equal(desktopDraft.segCount, 18, `expected 18 segments, got ${desktopDraft.segCount}`);
  assert.equal(desktopDraft.tc, '第 4 版，0:54', `unexpected draft timecode: ${desktopDraft.tc}`);
  assert.equal(desktopDraft.tcPad, '3px 7px 3px 7px', `unexpected .tc padding: ${desktopDraft.tcPad}`);
  assert.equal(desktopDraft.listenColor, desktopDraft.ink2, `听这里 color must be --ink-2: ${desktopDraft.listenColor} vs ${desktopDraft.ink2}`);
  assert.ok(Math.abs(desktopDraft.listenW - 63) <= 1, `听这里 width must be 63px, got ${desktopDraft.listenW}`);
  assert.equal(desktopDraft.okColor, desktopDraft.okInk, `通过 color must be --ok-ink: ${desktopDraft.okColor} vs ${desktopDraft.okInk}`);
  assert.match(desktopDraft.playBg, /0\.94|rgba\(255,\s*255,\s*255,\s*0\.94\)/, `play button bg must be 94% white, got ${desktopDraft.playBg}`);
  assert.equal(desktopDraft.playShadow, 'none', `play button must have no shadow, got ${desktopDraft.playShadow}`);
  assert.equal(desktopDraft.playStrokeW, '1.75px', `play icon strokeWidth must be 1.75px, got ${desktopDraft.playStrokeW}`);
  assert.equal(desktopDraft.playMarginL, '4px', `play icon marginLeft must be 4px, got ${desktopDraft.playMarginL}`);
  assert.equal(desktopDraft.picBg, 'rgba(0, 0, 0, 0)', `idle .pic bg must be transparent to avoid corner fringe, got ${desktopDraft.picBg}`);

  // Set real video currentTime to end of segment 5 without pressing play: first 5 segments light up, video stays cover, tc stays 第 4 版，0:54.
  await page.evaluate(() => {
    const v = document.querySelector('[data-design-id="film-player"] video');
    const seg5 = document.querySelectorAll('[data-design-id="film-player"] .scrub .film-seg')[4];
    v.currentTime = Number(seg5.dataset.segEnd);
  });
  await page.waitForFunction(() => {
    const segs = [...document.querySelectorAll('[data-design-id="film-player"] .scrub .film-seg')];
    return segs.length === 18 && segs.filter(s => s.classList.contains('on')).length === 5;
  }, undefined, {timeout: 5000});
  const scrubCheck = await page.evaluate(() => {
    const v = document.querySelector('[data-design-id="film-player"] video');
    const segs = [...document.querySelectorAll('[data-design-id="film-player"] .scrub .film-seg')];
    const litIdx = segs.map((s, i) => s.classList.contains('on') ? i : -1).filter(i => i >= 0);
    const fill5 = parseFloat(segs[4]?.querySelector('.film-fill')?.style.getPropertyValue('--fill') || '0');
    const fill6 = parseFloat(segs[5]?.querySelector('.film-fill')?.style.getPropertyValue('--fill') || '0');
    const widths = segs.map(s => s.getBoundingClientRect().width);
    return {
      paused: Boolean(v?.paused),
      fit: v ? getComputedStyle(v).objectFit : '',
      tc: document.querySelector('[data-tc]')?.textContent?.trim() || '',
      litIdx, fill5, fill6, w17: widths[16], w18: widths[17],
    };
  });
  assert.equal(scrubCheck.paused, true, 'video must remain paused after setting currentTime to end of segment 5');
  assert.equal(scrubCheck.fit, 'cover', `video must stay cover when never played, got ${scrubCheck.fit}`);
  assert.equal(scrubCheck.tc, '第 4 版，0:54', `tc must stay 第 4 版，0:54 when never played, got ${scrubCheck.tc}`);
  assert.deepEqual(scrubCheck.litIdx, [0, 1, 2, 3, 4], `expected first 5 segments lit, got ${JSON.stringify(scrubCheck)}`);
  assert.ok(scrubCheck.fill5 >= 95 && scrubCheck.fill6 === 0, `unexpected segment fill: ${JSON.stringify(scrubCheck)}`);
  assert.ok(Math.abs(scrubCheck.w18 - scrubCheck.w17) <= 2, `segment 18 width must match draft proportion (same as seg 17): ${JSON.stringify(scrubCheck)}`);

  await page.mouse.move(0, 0);
  await waitFullHeightAndShot(page, 1594, 884, 2, 'film-u-full.png');
  await waitFullHeightAndShot(page, 1920, 1080, 1, 'film-d-full.png');
  await waitFullHeightAndShot(page, 390, 844, 2, 'film-m-full.png');

  // 5 mobile drift-guard assertions: drawn 32px height + tapHeight >= 40px, 21/10 player ratio, .ver x=136, step bar pad 5px, shortTaps empty.
  const mobDraft = await page.evaluate(() => {
    __SHORT_TAPS_JS__
    const measureTouch = el => {
      const r = el.getBoundingClientRect();
      return {
        text: (el.textContent || '').trim(),
        w: Math.round(r.width),
        h: Math.round(r.height * 10) / 10,
        hitH: tapHeight(el),
      };
    };
    return {
      mobStepsPad: getComputedStyle(document.querySelector('[data-design-id="film-steps"]')).paddingLeft,
      picH: Math.round(document.querySelector('[data-design-id="film-player"] .pic').getBoundingClientRect().height * 10) / 10,
      verMetaX: Math.round(document.querySelector('.ver .meta b').getBoundingClientRect().left),
      smallBtns: [...document.querySelectorAll('.desk-film .btn.sm')].map(measureTouch),
      segBtns: [...document.querySelectorAll('.desk-film .seg3 button')].map(measureTouch),
      crumbBtns: [...document.querySelectorAll('.desk-film .crumb button')].map(measureTouch),
      barBtns: [...document.querySelectorAll('.fb-bar .fb-btn')].map(measureTouch),
      shorts: shortTaps(),
    };
  });
  assert.equal(mobDraft.mobStepsPad, '5px', `mobile wf-steps paddingLeft mismatch: ${mobDraft.mobStepsPad}`);
  assert.ok(Math.abs(mobDraft.picH - 170.5) <= 1.5, `mobile player .pic height must match 21/10 (~170.5px), got ${mobDraft.picH}`);
  assert.ok(Math.abs(mobDraft.verMetaX - 136) <= 1, `mobile .ver meta x must be 136px, got ${mobDraft.verMetaX}`);
  for (const b of [...mobDraft.smallBtns, ...mobDraft.segBtns]) {
    assert.ok(Math.abs(b.h - 32) <= 1, `mobile button drawn height must be 32px: ${JSON.stringify(b)}`);
    assert.ok(b.hitH >= 40, `mobile button hit height must be >= 40px: ${JSON.stringify(b)}`);
  }
  for (const b of mobDraft.crumbBtns) {
    assert.ok(b.hitH >= 40, `mobile crumb button hit height must be >= 40px: ${JSON.stringify(b)}`);
  }
  for (const b of mobDraft.barBtns) {
    assert.ok(Math.abs(b.h - 42) <= 1, `mobile film-bar button height must be 42px: ${JSON.stringify(b)}`);
    assert.ok(b.hitH >= 40, `mobile film-bar button hit height must be >= 40px: ${JSON.stringify(b)}`);
  }
  assert.deepEqual(mobDraft.shorts, [], `mobile film shortTaps non-empty: ${JSON.stringify(mobDraft.shorts)}`);

  // Return to test project for playback/compare/plain/bad/tall behavioral assertions.
  await page.setViewportSize({width: 1594, height: 884});
  await page.evaluate(() => { const b = document.querySelector('#home-count'); b.hidden = true; b.textContent = ''; });
  await page.goto(`${baseUrl}/#view=film&projectId=${encodeURIComponent(projectId)}`, {waitUntil: 'domcontentloaded'});
  await page.waitForSelector('[data-design-id="film-player"]', {timeout: 15000});
  await page.locator(`[data-select="${ids.tri}"]`).click();
  await page.waitForFunction(() => {
    const v = document.querySelector('[data-design-id="film-player"] video');
    return v && v.readyState >= 1;
  }, undefined, {timeout: 10000});

  // Play v_tri -> object-fit switches to contain, then pause when opening compare dialog
  await page.locator('[data-play]').click();
  await page.waitForFunction(() => {
    const v = document.querySelector('[data-design-id="film-player"] video');
    return v && !v.paused && getComputedStyle(v).objectFit === 'contain';
  }, undefined, {timeout: 10000});
  await page.locator(`[data-compare="${ids.plain}"]`).click();
  await page.waitForSelector('dialog.film-compare-dialog[open]', {timeout: 5000});
  const cmpCheck = await page.evaluate(() => {
    const mainPaused = document.querySelector('[data-design-id="film-player"] video').paused;
    const fits = [...document.querySelectorAll('dialog.film-compare-dialog video')].map(v => getComputedStyle(v).objectFit);
    return {mainPaused, fits};
  });
  assert.equal(cmpCheck.mainPaused, true, 'opening compare dialog must pause main player');
  assert.ok(cmpCheck.fits.length === 2 && cmpCheck.fits.every(f => f === 'contain'), `compare panes must contain: ${JSON.stringify(cmpCheck.fits)}`);
  await page.locator('dialog.film-compare-dialog button[aria-label="关闭"]').click();
  await page.waitForFunction(() => !document.querySelector('dialog.film-compare-dialog'), undefined, {timeout: 5000});

  // v_plain: no backend duration -> falls back to loadedmetadata (0:06); no shotStarts -> continuous bar; warn without atSeconds -> no 听这里 button
  await page.locator(`[data-select="${ids.plain}"]`).click();
  await page.waitForFunction(() => {
    const v = document.querySelector('[data-design-id="film-player"] video');
    const tc = document.querySelector('[data-tc]');
    return v && v.readyState >= 1 && tc && tc.textContent.includes('0:06');
  }, undefined, {timeout: 10000});
  const plainCheck = await page.evaluate(() => ({
    tc: document.querySelector('[data-tc]').textContent,
    segCount: document.querySelectorAll('[data-design-id="film-player"] .scrub .film-seg').length,
    isContinuous: document.querySelectorAll('[data-design-id="film-player"] .scrub .film-track').length === 1,
    seekBtns: document.querySelectorAll('[data-film-checks] [data-seek]').length,
  }));
  assert.ok(!plainCheck.tc.includes('0:54'), `fake 0:54 leaked: ${plainCheck.tc}`);
  assert.equal(plainCheck.segCount, 0, `no shotStarts must not render segments`);
  assert.equal(plainCheck.isContinuous, true, `no shotStarts must render continuous track`);
  assert.equal(plainCheck.seekBtns, 0, `warn without atSeconds must not render 听这里 button`);

  // Click midpoint of continuous scrub bar -> ~3.0s, ArrowRight moves forward
  const plainBox = await page.locator('[data-design-id="film-player"] .scrub .scrub-inner, [data-design-id="film-player"] .scrub').first().boundingBox();
  await page.mouse.click(plainBox.x + plainBox.width / 2, plainBox.y + plainBox.height / 2);
  await page.waitForTimeout(150);
  const plainMid = await page.evaluate(() => document.querySelector('[data-design-id="film-player"] video').currentTime);
  assert.ok(Math.abs(plainMid - 3.0) <= 0.3, `continuous scrub midpoint expected ~3.0s, got ${plainMid}`);
  await page.locator('[data-design-id="film-player"] .scrub').press('ArrowRight');
  await page.waitForTimeout(120);
  const afterArrow = await page.evaluate(() => document.querySelector('[data-design-id="film-player"] video').currentTime);
  assert.ok(afterArrow > plainMid, `ArrowRight must advance time: ${plainMid} -> ${afterArrow}`);

  // v_bad: corrupt mp4, no backend duration -> no 0:54, no clock, play fails & shows error + retry, time stays 0
  await page.locator(`[data-select="${ids.bad}"]`).click();
  await page.waitForFunction(() => document.querySelector('[data-tc]')?.textContent?.includes('第 3 版'), undefined, {timeout: 5000});
  const badTc = await page.locator('[data-tc]').innerText();
  assert.ok(!badTc.includes('0:54') && !badTc.includes(':'), `unreadable duration must not show clock: ${badTc}`);
  await page.waitForSelector('[data-retry-play], [data-play]:not([hidden])', {timeout: 5000});
  await page.evaluate(() => {
    const retry = document.querySelector('[data-retry-play]');
    const play = document.querySelector('[data-play]');
    if (retry) retry.click();
    else if (play && !play.hidden) play.click();
  });
  await page.waitForSelector('[data-retry-play]', {timeout: 5000});
  await page.waitForTimeout(700);
  const badState = await page.evaluate(() => ({
    text: document.querySelector('[data-design-id="film-player"]').innerText,
    tc: document.querySelector('[data-tc]').textContent,
    retryBtn: !!document.querySelector('[data-retry-play]'),
    videoTime: document.querySelector('[data-design-id="film-player"] video')?.currentTime ?? 0,
  }));
  assert.ok(badState.text.includes('这一版放不出来，再试一次'), `missing playback error text: ${badState.text}`);
  assert.equal(badState.retryBtn, true, 'missing retry button after playback failure');
  assert.equal(badState.videoTime, 0, `corrupt video time must stay 0, got ${badState.videoTime}`);

  // v_tall: portrait 360x640 -> object-fit contain even before playing, capture u & m
  await page.locator(`[data-select="${ids.tall}"]`).click();
  await page.waitForFunction(() => {
    const v = document.querySelector('[data-design-id="film-player"] video');
    return v && v.readyState >= 1 && v.videoHeight > v.videoWidth;
  }, undefined, {timeout: 10000});
  const tallRect = await page.evaluate(() => {
    const pic = document.querySelector('[data-design-id="film-player"] .pic').getBoundingClientRect();
    const vid = document.querySelector('[data-design-id="film-player"] video').getBoundingClientRect();
    const fit = getComputedStyle(document.querySelector('[data-design-id="film-player"] video')).objectFit;
    return {fit, picH: pic.height, vidH: vid.height, picBottom: pic.bottom, vidBottom: vid.bottom};
  });
  assert.equal(tallRect.fit, 'contain', `portrait video must use object-fit contain: ${tallRect.fit}`);
  assert.ok(tallRect.vidH <= tallRect.picH + 1, `portrait video overflowed player box: ${JSON.stringify(tallRect)}`);
  await waitFullHeightAndShot(page, 1594, 884, 2, 'film-tall-u-full.png');
  await waitFullHeightAndShot(page, 390, 844, 2, 'film-tall-m-full.png');

  // Navigating away pauses active playback
  await page.setViewportSize({width: 1594, height: 884});
  await page.locator(`[data-select="${ids.tri}"]`).click();
  await page.waitForFunction(() => document.querySelector('[data-design-id="film-player"] video')?.readyState >= 1, undefined, {timeout: 10000});
  await page.locator('[data-play]').click();
  await page.waitForTimeout(250);
  await page.locator('[data-nav="projects"]').click();
  await page.waitForTimeout(150);
  const leftoverVideos = await page.evaluate(() => [...document.querySelectorAll('video')].some(v => !v.paused));
  assert.equal(leftoverVideos, false, 'switching pages must stop playing videos');

  // Poster-only (no mediaSrc, only posterSrc) -> no play button, shows 暂时没有预览画面
  await page.route('**/api/desk/run/film.list', async route => {
    const resp = await route.fetch();
    const json = await resp.json();
    const first = json.data.versions[0];
    first.mediaSrc = null;
    first.posterSrc = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==';
    await route.fulfill({response: resp, json});
  });
  await page.goto(`${baseUrl}/#view=film&projectId=${encodeURIComponent(projectId)}`, {waitUntil: 'domcontentloaded'});
  await page.waitForSelector('[data-design-id="film-player"]', {timeout: 15000});
  const posterOnly = await page.evaluate(() => ({
    playBtns: document.querySelectorAll('[data-design-id="film-player"] [data-play]').length,
    text: document.querySelector('[data-design-id="film-player"]').innerText,
  }));
  assert.equal(posterOnly.playBtns, 0, 'poster-only version must not render play button');
  assert.ok(posterOnly.text.includes('暂时没有预览画面'), `poster-only missing notice: ${posterOnly.text}`);

  assert.deepEqual(errors, [], `browser errors: ${JSON.stringify(errors)}`);
  console.log('L25_E2E_OK');
} finally {
  await browser.close();
}
"""
    try:
        proc = subprocess.run(
            [
                node, "--input-type=module", "-e", script.replace("__SHORT_TAPS_JS__", SHORT_TAPS_JS),
                module, executable, base_url, cookie_name, cookie_value,
                project["id"], draft_project["id"], str(out_dir),
                json.dumps({"plain": v_plain["versionId"], "tall": v_tall["versionId"], "bad": v_bad["versionId"], "tri": v_tri["versionId"]}),
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert "L25_E2E_OK" in proc.stdout
        for name in ("film-u-full.png", "film-d-full.png", "film-m-full.png", "film-tall-u-full.png", "film-tall-m-full.png"):
            assert (out_dir / name).is_file(), f"missing capture {name}"
    finally:
        server.shutdown()
        server.server_close()


def test_film_l27_multi_round_bar_and_captures(tmp_path, monkeypatch):
    """L27: capture can-redeliver, need-update, and v2-sending bottom bar states at 1594x884@2x and 390x844@2x."""
    node, module, executable = _resolve_playwright()
    media_root = tmp_path / "media"
    state_dir = tmp_path / "state"
    ws = _seed_workspace(media_root)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))

    app = StudioApplication(ProjectStore(state_dir))
    project = app.store.create_project(title="午后咖啡", local_workspace=str(ws))
    v1, v2 = _seed_two_films(app, project, ws)
    ctx = RequestContext(app=app, headers={}, method="POST", path="/api/desk/run/film.list", params={}, query="")
    status, sample_resp = app.registry.dispatch(ctx, "film.list", {"projectId": project["id"]})
    assert status == 200
    real_sample = sample_resp["data"]

    out_dir = Path.home() / ".photo-content-os" / "evidence" / "pdesk-l27"
    if out_dir.exists():
        import shutil
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    script = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';

const [modulePath, executable, sampleJson, outDir, v1Id, v2Id, v1Label, v2Label] = process.argv.slice(1);
const sample = JSON.parse(sampleJson);
const {chromium} = await import(modulePath);
const browser = await chromium.launch({executablePath: executable || undefined});
const root = process.cwd();
const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.svg': 'image/svg+xml; charset=utf-8',
  '.jpg': 'image/jpeg',
  '.png': 'image/png',
};

const indexHtml = fs.readFileSync(path.join(root, 'studio/static/index.html'), 'utf-8')
  .replace(/<script\s+type="module"\s+src="\/app\.js"><\/script>\s*/i, '');
const catalog = [
  {op: 'film.list', slots: [{screen: 'film', name: 'bar', module: 'film-submit'}]},
  {op: 'film.show', slots: []},
  {op: 'film.add', slots: []},
  {op: 'film.submit', slots: []},
  {op: 'shell.context', slots: []},
];
function clone(x) { return JSON.parse(JSON.stringify(x)); }

async function makePage(state, {width = 1594, height = 884, deviceScaleFactor = 2} = {}) {
  const ctx = await browser.newContext({viewport: {width, height}, deviceScaleFactor, reducedMotion: 'reduce'});
  const page = await ctx.newPage();
  const errors = [];
  const bad404s = [];
  page.on('pageerror', err => errors.push(String(err)));
  await page.route('**/*', async route => {
    const reqUrl = new URL(route.request().url());
    const p = reqUrl.pathname;
    if (p === '/') return route.fulfill({contentType: MIME['.html'], body: indexHtml});
    if (p === '/typography-tokens.css') {
      return route.fulfill({contentType: MIME['.css'], body: fs.readFileSync(path.join(root, 'design/generated/typography-tokens.css'))});
    }
    if (p === '/api/desk/run/shell.context') {
      return route.fulfill({contentType: 'application/json', body: JSON.stringify({ok: true, data: {projectId: sample.projectId, revision: 1}})});
    }
    if (p === '/api/desk/run/film.list') {
      return route.fulfill({contentType: 'application/json', body: JSON.stringify({ok: true, data: state.filmList()})});
    }
    if (p === '/api/desk/run/film.show') {
      const body = JSON.parse(route.request().postData() || '{}');
      const found = sample.versions.find(v => v.versionId === body.versionId) || sample.versions[0];
      return route.fulfill({contentType: 'application/json', body: JSON.stringify({ok: true, data: found})});
    }
    if (p === '/api/desk/run/film.submit') {
      const body = JSON.parse(route.request().postData() || '{}');
      state.submitCalls.push(body);
      const res = state.onSubmit(body, state.submitCalls.length);
      return route.fulfill({status: res.status, contentType: 'application/json', body: JSON.stringify(res.body)});
    }
    if (p.startsWith('/api/review/pieces/') && p.includes('/media/film')) {
      return route.fulfill({status: 204, body: ''});
    }
    if (p.includes('/media/')) {
      return route.fulfill({status: 200, contentType: 'image/png', body: Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==', 'base64')});
    }
    const f = path.join(root, 'studio/static', p);
    if (fs.existsSync(f) && fs.statSync(f).isFile()) {
      return route.fulfill({contentType: MIME[path.extname(f)] || 'application/octet-stream', body: fs.readFileSync(f)});
    }
    bad404s.push(p);
    return route.fulfill({status: 404, body: 'not found'});
  });
  await page.goto('http://127.0.0.1:8765/', {waitUntil: 'domcontentloaded'});
  await page.evaluate(async ({catalog, pid}) => {
    const desk = await import('/ui/desk.js');
    desk.configureDesk('csrf-test', catalog);
    document.querySelector('.topbar').hidden = true;
    document.querySelector('#review-screen').hidden = true;
    const host = document.querySelector('#desk-page');
    host.hidden = false;
    window.__handle = desk.mountPage('film', {
      root: host,
      status: document.querySelector('#desk-status'),
      projectId: pid,
      revision: 1,
      activate: () => true,
      fallback: () => {},
      onFailure: err => { throw err; },
    });
    await window.__handle.ready;
  }, {catalog, pid: sample.projectId});
  await page.waitForSelector('[data-design-id="film-bar"]', {timeout: 10000});
  return {ctx, page, errors, bad404s};
}

async function captureBoth(page, baseName) {
  await page.setViewportSize({width: 1594, height: 884});
  await page.waitForTimeout(80);
  const ov1 = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
  assert.equal(ov1, false, `horizontal overflow in ${baseName}-1594`);
  await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
  await page.screenshot({path: path.join(outDir, `${baseName}-1594.png`), fullPage: false, animations: 'disabled'});

  await page.setViewportSize({width: 390, height: 844});
  await page.waitForTimeout(80);
  const ov2 = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
  assert.equal(ov2, false, `horizontal overflow in ${baseName}-390`);
  await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
  await page.screenshot({path: path.join(outDir, `${baseName}-390.png`), fullPage: false, animations: 'disabled'});
}

try {
  // 1. Can redeliver v2 after v1 completed (new agent)
  const s1Data = clone(sample);
  s1Data.finalVersionId = v2Id;
  s1Data.currentVersionId = v2Id;
  s1Data.deliver = {available: true, reread: false, rehandoff: false, state: 'delivered', versionId: v1Id, at: '2026-12-25T13:40:00Z', message: '已交回策划台'};
  const s1 = {
    filmList: () => s1Data,
    submitCalls: [],
    onSubmit: body => {
      s1Data.deliver = {available: false, reread: false, rehandoff: false, state: 'sending', versionId: body.versionId, at: '2026-12-25T13:45:00Z', message: '正在交回策划台'};
      return {status: 200, body: {ok: true, data: {finalVersionId: body.versionId, deliver: s1Data.deliver}}};
    },
  };
  const p1 = await makePage(s1);
  const bar1 = await p1.page.locator('[data-design-id="film-bar"]').innerText();
  assert.ok(bar1.includes(`${v1Label}已交回。这一版也能交过去，前一版留着`), bar1);
  assert.equal(await p1.page.locator('[data-fb-open-deliver]').innerText(), '交回策划台');
  await captureBoth(p1.page, 'l27-can-redeliver');

  // Clicking 交回策划台 opens dialog, confirming submits v2 and transitions to v2 sending.
  await p1.page.setViewportSize({width: 1594, height: 884});
  await p1.page.locator('[data-fb-open-deliver]').click();
  await p1.page.waitForSelector('dialog.fb-dialog[open]');
  await p1.page.locator('[data-fb-confirm]').click();
  await p1.page.waitForFunction(() => document.querySelector('[data-design-id="film-bar"]')?.innerText?.includes('正在交回策划台'), undefined, {timeout: 5000});
  assert.equal(s1.submitCalls.length, 1);
  assert.equal(s1.submitCalls[0].versionId, v2Id);
  assert.equal(s1.submitCalls[0].deliver, true);
  assert.equal(await p1.page.locator('[data-design-id="film-bar"] .fb-btn.pri').count(), 0);
  await captureBoth(p1.page, 'l27-v2-sending');
  assert.deepEqual(p1.errors, []);
  assert.deepEqual(p1.bad404s, []);
  await p1.ctx.close();

  // 2. Old agent unsupported -> no primary button, update prompt
  const s2Data = clone(sample);
  s2Data.finalVersionId = v2Id;
  s2Data.currentVersionId = v2Id;
  s2Data.deliver = {available: false, reread: false, rehandoff: false, state: 'delivered', versionId: v1Id, at: '2026-12-25T13:40:00Z', message: '要先更新电脑上的策划台助手，才能再交一版'};
  const p2 = await makePage({filmList: () => s2Data, submitCalls: [], onSubmit: () => ({status: 200, body: {ok: true, data: {}}})});
  const bar2 = await p2.page.locator('[data-design-id="film-bar"]').innerText();
  assert.ok(bar2.includes('要先更新电脑上的策划台助手，才能再交一版'), bar2);
  assert.equal(await p2.page.locator('[data-design-id="film-bar"] .fb-btn.pri').count(), 0);
  await captureBoth(p2.page, 'l27-need-update');
  // Switching back to v1 still shows v1 已交回.
  await p2.page.locator(`[data-select="${v1Id}"]`).click();
  await p2.page.waitForFunction(lbl => document.querySelector('[data-design-id="film-bar"] .fb-head')?.textContent?.includes(lbl), v1Label);
  const bar2V1 = await p2.page.locator('[data-design-id="film-bar"]').innerText();
  assert.ok(bar2V1.includes(`${v1Label}已交回`) && !bar2V1.includes('更新电脑上的策划台助手'), bar2V1);
  assert.deepEqual(p2.errors, []);
  assert.deepEqual(p2.bad404s, []);
  await p2.ctx.close();

  // 3. Unknown agent version -> no primary button, unknown message
  const s3Data = clone(sample);
  s3Data.finalVersionId = v2Id;
  s3Data.currentVersionId = v2Id;
  s3Data.deliver = {available: false, reread: false, rehandoff: false, state: 'delivered', versionId: v1Id, at: '2026-12-25T13:40:00Z', message: '不知道助手是哪个版本，等它连上再交'};
  const p3 = await makePage({filmList: () => s3Data, submitCalls: [], onSubmit: () => ({status: 200, body: {ok: true, data: {}}})});
  const bar3 = await p3.page.locator('[data-design-id="film-bar"]').innerText();
  assert.ok(bar3.includes('不知道助手是哪个版本，等它连上再交'), bar3);
  assert.equal(await p3.page.locator('[data-design-id="film-bar"] .fb-btn.pri').count(), 0);
  assert.deepEqual(p3.errors, []);
  assert.deepEqual(p3.bad404s, []);
  await p3.ctx.close();

  // 4. Server returns already_delivered with update / unknown / in-flight reason in dialog
  const s4Data = clone(sample);
  s4Data.finalVersionId = v2Id;
  s4Data.currentVersionId = v2Id;
  s4Data.deliver = {available: true, reread: false, rehandoff: false, state: 'delivered', versionId: v1Id, at: '2026-12-25T13:40:00Z', message: '已交回策划台'};
  const p4 = await makePage({
    filmList: () => s4Data,
    submitCalls: [],
    onSubmit: () => ({status: 409, body: {ok: false, error: {code: 'already_delivered', message: '要先更新电脑上的策划台助手，才能再交一版'}}}),
  });
  await p4.page.locator('[data-fb-open-deliver]').click();
  await p4.page.waitForSelector('dialog.fb-dialog[open]');
  await p4.page.locator('[data-fb-confirm]').click();
  await p4.page.waitForFunction(() => document.querySelector('[data-fb-dlg-err]')?.textContent?.includes('要先更新电脑上的策划台助手，才能再交一版'));
  assert.deepEqual(p4.errors, []);
  assert.deepEqual(p4.bad404s, []);
  await p4.ctx.close();

  console.log('L27_UI_OK');
} finally {
  await browser.close();
}
"""
    proc = subprocess.run(
        [
            node, "--input-type=module", "-e", script,
            module, executable, json.dumps(real_sample, ensure_ascii=False),
            str(out_dir), v1["versionId"], v2["versionId"], v1["label"], v2["label"],
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "L27_UI_OK" in proc.stdout
    for name in (
        "l27-can-redeliver-1594.png",
        "l27-can-redeliver-390.png",
        "l27-need-update-1594.png",
        "l27-need-update-390.png",
        "l27-v2-sending-1594.png",
        "l27-v2-sending-390.png",
    ):
        assert (out_dir / name).is_file(), f"missing capture {name}"


def test_film_page_real_desk_folder_denied(tmp_path, monkeypatch):
    """Real desk.js maps 403 folder_denied on film.list to denied state, never session expired."""
    node, module, executable = _resolve_playwright()
    script = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';

const [modulePath, executable] = process.argv.slice(1);
const {chromium} = await import(modulePath);
const browser = await chromium.launch({executablePath: executable || undefined});
const root = process.cwd();
const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.svg': 'image/svg+xml; charset=utf-8',
};
const indexHtml = fs.readFileSync(path.join(root, 'studio/static/index.html'), 'utf-8')
  .replace(/<script\s+type="module"\s+src="\/app\.js"><\/script>\s*/i, '');
const catalog = [
  {op: 'film.list', slots: [{screen: 'film', name: 'bar', module: 'film-submit'}]},
  {op: 'shell.context', slots: []},
];
try {
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}, reducedMotion: 'reduce'});
  const page = await ctx.newPage();
  const errors = [];
  let failureCalled = null;
  page.on('pageerror', e => errors.push(e.message));
  await page.route('**/*', async route => {
    const p = new URL(route.request().url()).pathname;
    if (p === '/') return route.fulfill({contentType: MIME['.html'], body: indexHtml});
    if (p === '/typography-tokens.css') {
      return route.fulfill({contentType: MIME['.css'], body: fs.readFileSync(path.join(root, 'design/generated/typography-tokens.css'))});
    }
    if (p === '/api/desk/run/shell.context') {
      return route.fulfill({contentType: 'application/json', body: JSON.stringify({ok: true, data: {projectId: 'p1', revision: 1}})});
    }
    if (p === '/api/desk/run/film.list') {
      return route.fulfill({
        status: 403,
        contentType: 'application/json',
        body: JSON.stringify({ok: false, error: {code: 'folder_denied', message: '成片目录不让读，请检查文件夹权限'}}),
      });
    }
    const f = path.join(root, 'studio/static', p);
    if (fs.existsSync(f) && fs.statSync(f).isFile()) {
      return route.fulfill({contentType: MIME[path.extname(f)] || 'application/octet-stream', body: fs.readFileSync(f)});
    }
    return route.fulfill({status: 404, body: 'not found'});
  });
  await page.goto('http://127.0.0.1:8765/', {waitUntil: 'domcontentloaded'});
  await page.evaluate(async ({catalog}) => {
    const desk = await import('/ui/desk.js');
    desk.configureDesk('csrf-test', catalog);
    document.querySelector('.topbar').hidden = true;
    document.querySelector('#review-screen').hidden = true;
    const host = document.querySelector('#desk-page');
    host.hidden = false;
    window.__expiredErr = null;
    await desk.mountPage('film', {
      root: host,
      status: document.querySelector('#desk-status'),
      projectId: 'p1',
      revision: 1,
      activate: () => true,
      fallback: () => {},
      onFailure: err => { window.__expiredErr = err?.state || 'error'; },
    }).ready;
  }, {catalog});
  await page.locator('[data-design-state="denied"]').waitFor({timeout: 10000});
  failureCalled = await page.evaluate(() => window.__expiredErr);
  const txt = await page.locator('#desk-page').innerText();
  assert.equal(failureCalled, null, `folder_denied must not trigger onFailure/expired: ${failureCalled}`);
  assert.ok(txt.includes('请先在这台电脑上允许访问'), txt);
  assert.ok(!txt.includes('这一页放太久了'), txt);
  assert.deepEqual(errors, []);
  await ctx.close();
  console.log('FILM_FOLDER_DENIED_UI_OK');
} finally {
  await browser.close();
}
"""
    proc = subprocess.run(
        [node, "--input-type=module", "-e", script, module, executable],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "FILM_FOLDER_DENIED_UI_OK" in proc.stdout

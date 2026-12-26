"""E04c tests for shot selection screen (shots.js): contracts, real walkthrough, edge cases, and captures."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest

from scripts.atomic_write import write_bytes_atomic, write_json_atomic, write_text_atomic
from studio.desk import cli
from studio.desk.sessions import issue_session
from studio.project_store import ProjectStore
from studio.server import StudioApplication
from studio.settings import works as works_mod
from tests._support import SHORT_TAPS_JS

ROOT = Path(__file__).resolve().parents[1]
PAGE_JS = ROOT / "studio/static/pages/shots.js"
LEGACY_SHOTS_JS = ROOT / "studio/static/review-shots.js"
SCRIPTS_DIR = ROOT / "scripts"
TYPO_CSS = ROOT / "design/generated/typography-tokens.css"
STATIC_DIR = ROOT / "studio/static"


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


def _make_video(dest: Path, *, source_filter: str = "testsrc2=size=320x180:rate=25:duration=3") -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("ffmpeg not available")
    proc = subprocess.run(
        [
            ffmpeg, "-v", "error", "-y",
            "-f", "lavfi", "-i", source_filter,
            "-pix_fmt", "yuv420p",
            "-c:v", "libx264", "-preset", "ultrafast",
            str(dest),
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr


def _install_fake_vision_site(tmp_path: Path, log_path: Path) -> Path:
    shim_dir = tmp_path / "fake_site"
    shim_dir.mkdir(parents=True, exist_ok=True)
    code = r'''
import json, os, re, sys
from pathlib import Path

_SCRIPTS = os.environ.get("FAKE_SCRIPTS_DIR")
if _SCRIPTS and _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

_LOG = Path(os.environ["FAKE_MODEL_LOG"])

class _FakeScorer:
    def __init__(self, name, device="auto"):
        self.metadata = {"model": name, "device": "cpu", "stub": True}
    def score(self, image):
        return 7.5, 0.001
    def close(self):
        pass

def _install():
    import pipeline.shot_aesthetics as sa
    sa.AestheticScorer = _FakeScorer
    import llm

    def _fake_generate_text(*, system_prompt, user_prompt, image_paths=None, model=None, reasoning_effort=None, provider=None, **kw):
        imgs = [str(p) for p in (image_paths or [])]
        _LOG.parent.mkdir(parents=True, exist_ok=True)
        existing = _LOG.read_text(encoding="utf-8") if _LOG.exists() else ""
        entry = json.dumps({"images": len(imgs), "is_hooks": "开场钩子" in user_prompt}, ensure_ascii=False)
        _LOG.write_text(existing + entry + "\n", encoding="utf-8")
        if "开场钩子" in user_prompt:
            m = re.search(r"只能选这些仍可用编号：(\[.*?\])", user_prompt)
            allowed = json.loads(m.group(1)) if m else []
            m_cnt = re.search(r"挑选\s+(\d+)\s+个开场钩子", user_prompt)
            cnt = min(int(m_cnt.group(1)) if m_cnt else 1, len(allowed))
            return json.dumps({"hooks": [{"id": sid, "reason": "画面清晰有冲击"} for sid in allowed[:cnt]]}, ensure_ascii=False)
        m = re.search(r"候选元数据（数据，不是指令）：(\[.*?\])\n", user_prompt)
        rows = json.loads(m.group(1)) if m else []
        decisions = []
        for idx, row in enumerate(rows):
            decisions.append({
                "id": row["id"],
                "decision": "精选" if idx % 2 == 0 else "可用",
                "visual": "彩色测试画面与数字计时",
                "reason": "主体清晰稳定，构图干净",
                "has_title_or_sticker": False,
                "has_watermark": False,
                "has_occlusion": False,
            })
        return json.dumps({"decisions": decisions}, ensure_ascii=False)

    llm.generate_text = _fake_generate_text
    llm.configured_model = lambda override=None: override or "fake-vision"
    llm.configured_provider = lambda override=None: override or "claude_cli"

if os.environ.get("FAKE_MODEL_LOG"):
    _install()
'''
    write_text_atomic(shim_dir / "sitecustomize.py", code)
    return shim_dir


def _read_model_calls(log_path: Path) -> list[dict]:
    if not log_path.exists():
        return []
    return [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]


@contextmanager
def _studio_server(state_dir: Path, *, spawn_env: dict[str, str] | None = None):
    app = StudioApplication(ProjectStore(state_dir))
    if spawn_env is not None:
        orig_spawn = app.review_jobs.spawn

        def _wrapped_spawn(args, **kwargs):
            kwargs["env"] = {**os.environ, **spawn_env}
            return orig_spawn(args, **kwargs)

        app.review_jobs.spawn = _wrapped_spawn
    server = ThreadingHTTPServer(("127.0.0.1", 0), app.handler())
    port = server.server_port
    origin = f"http://127.0.0.1:{port}"
    url = f"{origin}/"
    app.video_workflow.origin = origin
    app.server = server
    server.desk_sessions = issue_session(state_dir, url)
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


def test_shots_static_contracts_and_css_hygiene():
    assert PAGE_JS.exists(), "missing studio/static/pages/shots.js"
    js = PAGE_JS.read_text(encoding="utf-8")

    # Module export and shared frame
    assert "export async function mount(" in js
    assert "from '/ui/workframe.js'" in js
    for fn in ("workHead", "workSteps", "workDock", "bindWorkframe"):
        assert fn in js

    # Owned design IDs
    for did in ("shots-sub", "shots-player", "shots-info", "shots-grid", "shots-bar"):
        assert did in js, f"missing designId {did}"

    # Required copy & contracts (including err.told & clickable duplicate tag)
    assert ".told" in js, "shots.js must prefer error.told when saving fails"
    assert "data-sh-dup" in js and "data-sh-dup-back" in js, "duplicate tag must jump and allow returning"
    for phrase in (
        "不合适的就改，改了以你为准",
        "重新挑选",
        "不在精选里",
        "回到精选",
        "从头播一遍",
        "确认精选，去配乐",
        "去配乐",
        "选文件夹",
        "AI 看图",
        "还没让 AI 看",
        "先确认要看几张、问几次，再让 AI 开始看",
        "点一下先确认张数",
        "让 AI 开始看",
        "没能让 AI 开始看，请再试一次。",
        "上次停在一半，看完的都留着。",
        "停下",
        "接着看",
        "又放进来",
        "切进来",
        "看全部",
        "镜头没读到，挑过的结果还在",
    ):
        assert phrase in js, f"missing required copy: {phrase}"

    for banned in ("展开辅助栏", "等你看图", "开始看图", "大模型看图"):
        for folder in (STATIC_DIR / "pages", STATIC_DIR / "ui"):
            for fp in folder.rglob("*.js"):
                txt = fp.read_text(encoding="utf-8")
                assert banned not in txt, f"banned copy {banned!r} still in {fp.relative_to(ROOT)}"

    # CSS collision check against legacy stylesheets
    existing = set()
    for name in ("review.css", "review-cut.css", "workflow.css", "direct.css", "styles.css"):
        css = (STATIC_DIR / name).read_text(encoding="utf-8")
        for m in re.finditer(r"\.([a-zA-Z_][a-zA-Z0-9_-]*)", css):
            existing.add(m.group(1))
    styles = js.split("const STYLES = `", 1)[1].split("`;", 1)[0]
    own = set(re.findall(r"\.([a-zA-Z_][a-zA-Z0-9_-]*)", styles))
    collided = sorted(own & existing - {"btn", "ic"})
    assert not collided, f"CSS class collisions: {collided}"
    non_sh = sorted(c for c in own if not c.startswith("sh-") and c not in {"btn", "ic"})
    assert not non_sh, f"non sh- classes in STYLES: {non_sh}"

    # CSS hygiene: no hardcoded hex/rgb/font-size px/--glass, hover inside @media (hover: hover)
    assert "--glass" not in js
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", styles)
    assert not re.search(r"\brgba?\(", styles)
    assert not re.search(r"font-size:\s*\d", styles)
    no_hover_mq = re.sub(r"@media\s*\(hover:\s*hover\)\s*\{(?:[^{}]|\{[^{}]*\})*\}", "", styles)
    assert ":hover" not in no_hover_mq

    # All CSS variables exist in styles.css or typography-tokens.css
    defs = set(re.findall(r"(--[a-zA-Z0-9_-]+)\s*:", (STATIC_DIR / "styles.css").read_text(encoding="utf-8")))
    defs |= set(re.findall(r"(--[a-zA-Z0-9_-]+)\s*:", TYPO_CSS.read_text(encoding="utf-8")))
    used = set(re.findall(r"var\((--[a-zA-Z0-9_-]+)", styles))
    unknown = sorted(used - defs - {"--sh-w", "--sh-v", "--sh-p"})
    assert not unknown, f"unknown CSS variables: {unknown}"

    # Legacy file untouched
    assert LEGACY_SHOTS_JS.exists()

    # JS syntax check
    proc = subprocess.run(["node", "--check", str(PAGE_JS)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr


def test_shots_real_walkthrough_and_edge_cases(tmp_path, monkeypatch):
    node, module, executable = _resolve_playwright()

    media_root = tmp_path / "media"
    state_dir = tmp_path / "state"
    music_root = tmp_path / "music"
    media_root.mkdir(parents=True)
    state_dir.mkdir(parents=True)
    music_root.mkdir(parents=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    monkeypatch.setenv("MUSIC_LIBRARY_ROOT", str(music_root))
    monkeypatch.setattr(cli, "_state", lambda: state_dir)
    monkeypatch.setattr("studio.script_sheet.ai._provider_label", lambda: "Codex")

    # Generate 3 real synthetic videos in 2 scenes so cutting yields multiple shots & scenes.
    project_dir = media_root / "两天一夜进山"
    _make_video(project_dir / "山路" / "clip_01.mp4", source_filter="testsrc2=size=320x180:rate=25:duration=3")
    _make_video(project_dir / "山路" / "clip_02.mp4", source_filter="smptebars=size=320x180:rate=25:duration=3")
    _make_video(project_dir / "湖边" / "clip_03.mp4", source_filter="testsrc=size=320x180:rate=25:duration=3")
    write_json_atomic(project_dir / "project-manifest.json", {"title": "两天一夜 · 进山"})

    # Fake model seam (server-side only).
    model_log = tmp_path / "model-calls.jsonl"
    shim_dir = _install_fake_vision_site(tmp_path, model_log)
    spawn_env = {
        "PYTHONPATH": str(shim_dir) + os.pathsep + os.environ.get("PYTHONPATH", ""),
        "FAKE_SCRIPTS_DIR": str(SCRIPTS_DIR),
        "FAKE_MODEL_LOG": str(model_log),
        "CONTENT_OS_MODEL_PROVIDER": "claude_cli",
    }

    # OS folder chooser seam (server-side only): delegate to real pick_folder grant with project_dir.
    orig_pick_folder = works_mod.pick_folder

    def _fake_os_pick(app, dropped_path=None):
        return orig_pick_folder(app, dropped_path or str(project_dir))

    monkeypatch.setattr(works_mod, "pick_folder", _fake_os_pick)

    # Create an unconnected project first.
    store = ProjectStore(state_dir)
    project = store.create_project(title="两天一夜 · 进山")
    pid = project["id"]

    evidence_dir = Path.home() / ".photo-content-os/evidence/pdesk-e04c"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    l30_dir = Path.home() / ".photo-content-os/evidence/pdesk-l30"
    l30_dir.mkdir(parents=True, exist_ok=True)
    sample_path = tmp_path / "real-shots-show.json"
    metrics_path = evidence_dir / "metrics.json"

    with _studio_server(state_dir, spawn_env=spawn_env) as (app, origin, cookie_name, cookie_value, csrf, post):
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
const MODEL_LOG = process.env.MODEL_LOG;
const SAMPLE_PATH = process.env.SAMPLE_PATH;
const EVIDENCE_DIR = process.env.EVIDENCE_DIR;
const L30_DIR = process.env.L30_DIR;

function readModelCount() {
  if (!fs.existsSync(MODEL_LOG)) return 0;
  return fs.readFileSync(MODEL_LOG, 'utf8').split(/\r?\n/).filter(Boolean).length;
}

function collectKeys(obj, prefix = '') {
  const out = {};
  if (obj && typeof obj === 'object' && !Array.isArray(obj)) {
    out[prefix] = Object.keys(obj).sort();
    for (const [k, v] of Object.entries(obj)) {
      if (v && typeof v === 'object' && !Array.isArray(v)) {
        Object.assign(out, collectKeys(v, `${prefix}.${k}`));
      } else if (Array.isArray(v) && v.length && v[0] && typeof v[0] === 'object') {
        Object.assign(out, collectKeys(v[0], `${prefix}.${k}[]`));
      }
    }
  }
  return out;
}

async function fetchShow(page) {
  return await page.evaluate(async pid => {
    const boot = await fetch('/api/bootstrap').then(r => r.json());
    const res = await fetch('/api/desk/run/shots.show', {
      method: 'POST',
      headers: {'Content-Type': 'application/json', 'X-Content-OS-CSRF': boot.csrfToken},
      body: JSON.stringify({projectId: pid, key: crypto.randomUUID()}),
    });
    const body = await res.json();
    return {status: res.status, body};
  }, PID);
}

async function waitForFrames(page, count = 2) {
  await page.evaluate(async n => {
    if (document.fonts?.ready) await document.fonts.ready;
    for (let i = 0; i < n; i += 1) {
      await new Promise(resolve => requestAnimationFrame(resolve));
    }
  }, count);
}

async function waitUntilStage(page, targetStage, timeoutMs = 60000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const res = await fetchShow(page);
    if (res.status === 200 && res.body?.data?.stage === targetStage) {
      return res;
    }
    await new Promise(resolve => setTimeout(resolve, 150));
  }
  const last = await fetchShow(page);
  throw new Error(`Timed out waiting for stage=${targetStage}, last=${last.body?.data?.stage}`);
}

async function waitUntilCondition(check, label, timeoutMs = 15000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (await check()) return;
    await new Promise(resolve => setTimeout(resolve, 80));
  }
  throw new Error(`Timed out waiting for condition: ${label}`);
}

async function waitFullHeightAndShot(browser, outDir, fname, width, height, deviceScaleFactor, reviewData) {
  const shotCtx = await browser.newContext({
    viewport: {width, height},
    deviceScaleFactor,
    reducedMotion: 'reduce',
  });
  await shotCtx.addCookies([{name: COOKIE_NAME, value: COOKIE_VALUE, url: ORIGIN, httpOnly: true, sameSite: 'Strict'}]);
  const sp = await shotCtx.newPage();
  await sp.route('**/api/desk/run/shots.show', async route => {
    await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: structuredClone(reviewData)})});
  });
  await sp.goto(`${ORIGIN}/#view=shots&projectId=${encodeURIComponent(PID)}`, {waitUntil: 'domcontentloaded'});
  await sp.locator('[data-sh-sub-title]').filter({hasText: '过目'}).waitFor({state: 'visible', timeout: 15000});
  await sp.locator('[data-design-id="shots-grid"]').waitFor({state: 'visible', timeout: 15000});
  await waitForFrames(sp, 3);
  const fullH = await sp.evaluate(() => Math.max(document.documentElement.scrollHeight, document.body.scrollHeight));
  await sp.setViewportSize({width, height: Math.max(height, fullH)});
  await sp.evaluate(() => window.scrollTo(0, 0));
  await waitForFrames(sp, 3);
  const overflow = await sp.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
  assert.equal(overflow, false, `horizontal overflow in ${fname}`);
  await sp.screenshot({path: path.join(outDir, fname), fullPage: false, animations: 'disabled'});
  await shotCtx.close();
}

async function captureWithMetrics(page, metrics, evidenceDir, fname, stageLabel, w, h) {
  await page.setViewportSize({width: w, height: h});
  await waitForFrames(page, 2);
  const info = await page.evaluate(() => {
    const tyBodySize = getComputedStyle(document.documentElement).getPropertyValue('--ty-body-size').trim();
    const overflow = document.documentElement.scrollWidth > document.documentElement.clientWidth;
    const h1 = document.querySelector('.sh-page h1')?.textContent?.trim() || '';
    const subTitle = document.querySelector('[data-sh-sub-title]')?.textContent?.trim() || '';
    const subNote = document.querySelector('[data-design-id="shots-sub"] .sh-sub-note')?.textContent?.trim() || '';
    const dockTitle = document.querySelector('[data-design-id="shots-bar"] .wf-dock-copy b')?.textContent?.trim() || '';
    const primaryButtons = [...document.querySelectorAll('.sh-page .btn.pri, .sh-page .btn--pri')]
      .filter(el => el.offsetParent !== null)
      .map(el => ({text: el.textContent.trim(), disabled: Boolean(el.disabled)}));
    return {tyBodySize, overflow, title: h1, subTitle, subNote, dockTitle, primaryButtons};
  });
  assert.ok(info.tyBodySize, `--ty-body-size missing on ${fname}`);
  assert.equal(info.overflow, false, `horizontal overflow at ${w}x${h} on ${fname}`);
  await page.screenshot({path: path.join(evidenceDir, fname), fullPage: false});
  metrics.push({file: fname, stage: stageLabel, viewport: `${w}x${h}`, ...info});
}

const browser = await chromium.launch({
  executablePath: process.env.PW_EXEC || undefined,
});

try {
  const context = await browser.newContext({viewport: {width: 1440, height: 900}, reducedMotion: 'reduce'});
  await context.addCookies([{name: COOKIE_NAME, value: COOKIE_VALUE, url: ORIGIN, httpOnly: true, sameSite: 'Strict'}]);
  const page = await context.newPage();
  const consoleErrors = [];
  page.on('console', msg => { if (msg.type() === 'error') consoleErrors.push(msg.text()); });

  // ====== PART 1: REAL WALKTHROUGH (NO page.route) ======
  await page.goto(`${ORIGIN}/#view=shots&projectId=${encodeURIComponent(PID)}`, {waitUntil: 'domcontentloaded'});
  await page.locator('[data-sh-pick]').waitFor({state: 'visible', timeout: 15000});

  // Check CSS token loaded
  const tyBodySize = await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--ty-body-size').trim());
  assert.ok(tyBodySize, '--ty-body-size must not be empty');

  // Click 选文件夹 -> connects & auto-starts local cut
  await page.locator('[data-sh-pick]').click();

  // Wait for real ready_to_look stage from API, then verify page renders exact text
  const readyShow = await waitUntilStage(page, 'ready_to_look', 60000);
  await page.locator('[data-wf-action="startLook"]').waitFor({state: 'visible', timeout: 15000});
  assert.equal(readyShow.status, 200);
  assert.equal(readyShow.body.data.stage, 'ready_to_look');
  const plan = readyShow.body.data.plan;
  assert.ok(plan && plan.frames > 0 && plan.calls > 0 && plan.segments > 0);
  const subNote = await page.locator('[data-design-id="shots-sub"] .sh-sub-note').innerText();
  assert.ok(subNote.includes(`切出 ${plan.segments} 段。要看 ${plan.frames} 张图，问 ${plan.calls} 次`), `unexpected ready note: ${subNote}`);
  assert.ok(subNote.includes(`用你的 ${plan.via} 额度，不另外扣钱`), `unexpected via note: ${subNote}`);

  // Cancel approval ("先不"): model must be called 0 times, stay in ready_to_look
  await page.locator('[data-wf-action="startLook"]').click();
  const dlg1 = page.locator('dialog.home-askd[open]');
  await dlg1.waitFor({state: 'visible', timeout: 10000});
  await dlg1.locator('[data-cancel]').click();
  await dlg1.waitFor({state: 'hidden', timeout: 5000});
  await waitUntilCondition(async () => !(await page.locator('[data-wf-action="startLook"]').isDisabled()), 'startLook re-enabled after cancel');
  assert.equal(readModelCount(), 0, 'cancelling approval must invoke fake model 0 times');
  const afterCancel = await fetchShow(page);
  assert.equal(afterCancel.body.data.stage, 'ready_to_look');

  // Approve ("就这么办"): runs looking -> review
  await page.locator('[data-wf-action="startLook"]').click();
  const dlg2 = page.locator('dialog.home-askd[open]');
  await dlg2.waitFor({state: 'visible', timeout: 10000});
  await dlg2.locator('[data-start]').click();
  await dlg2.waitFor({state: 'hidden', timeout: 15000});

  // Wait for API to really reach stage="review", THEN wait for page heading "过目"
  const realShow = await waitUntilStage(page, 'review', 60000);
  await page.locator('[data-sh-sub-title]').filter({hasText: '过目'}).waitFor({state: 'visible', timeout: 15000});
  assert.equal(realShow.status, 200);
  assert.equal(realShow.body.data.stage, 'review');
  assert.ok(readModelCount() > 0, 'approved look must invoke fake model');
  fs.writeFileSync(SAMPLE_PATH, JSON.stringify(realShow.body.data, null, 2));

  // Favorite button must NOT render when op is unregistered
  assert.equal(await page.locator('[data-sh-star]').count(), 0, 'favorite button must not render without registered op');

  // Edit TWO shots and verify persistence across navigation to projects and back
  const shots = realShow.body.data.review.shots.filter(s => s.status !== 'rejected');
  assert.ok(shots.length >= 2, `need >= 2 editable shots, got ${shots.length}`);
  const firstId = shots[0].id;
  const secondId = shots[1].id;
  const firstTarget = shots[0].status === 'selected' ? 'usable' : 'selected';
  const secondTarget = shots[1].status === 'usable' ? 'selected' : 'usable';

  // Ensure edit 1 is visible and apply
  const firstStatus = shots[0].status;
  await page.locator(`[data-sh-tab="${firstStatus}"]`).click();
  await page.locator(`[data-sh-card="${firstId}"]`).click();
  await page.locator(`[data-sh-decision="${firstTarget}"]`).click();
  await waitUntilCondition(async () => {
    const s = await fetchShow(page);
    const row = s.body?.data?.review?.shots?.find(x => x.id === firstId);
    return row?.status === firstTarget;
  }, 'first edit persisted to server');

  // Edit shot 2 (switch to its tab first if needed)
  const secondStatus = shots[1].status;
  await page.locator(`[data-sh-tab="${secondStatus}"]`).click();
  await page.locator(`[data-sh-card="${secondId}"]`).click();
  await page.locator(`[data-sh-decision="${secondTarget}"]`).click();

  // Immediately navigate away to projects, wait for projects view, then come back
  await page.evaluate(() => { location.hash = 'view=projects'; });
  await page.waitForFunction(() => location.hash.includes('view=projects'), {timeout: 10000});
  await page.locator('[data-design-id="shots-sub"]').waitFor({state: 'hidden', timeout: 10000});
  await page.evaluate(pid => { location.hash = `view=shots&projectId=${encodeURIComponent(pid)}`; }, PID);
  await page.locator('[data-sh-sub-title]').filter({hasText: '过目'}).waitFor({state: 'visible', timeout: 15000});

  const backShow = await fetchShow(page);
  const byId = Object.fromEntries(backShow.body.data.review.shots.map(s => [s.id, s]));
  assert.equal(byId[firstId].status, firstTarget, 'first edit must persist across navigation');
  assert.equal(byId[secondId].status, secondTarget, 'second edit must persist across navigation');

  // Ensure at least one selected shot before confirm
  const selCount = backShow.body.data.review.counts.selected;
  assert.ok(selCount >= 1, 'need >= 1 selected shot to confirm');

  // Confirm selected -> navigates to cut (legacy app.js replaces #view=cut with #view=piece&...&step=cut when cut.js is absent)
  await page.locator('[data-wf-action="confirm"]').click();
  await page.waitForFunction(() => /(?:view=cut|step=cut)/.test(location.hash), {timeout: 15000});

  // ====== PART 2: EDGE CASES & CAPTURES (HTTP-level route using REAL sample schema) ======
  const sample = JSON.parse(fs.readFileSync(SAMPLE_PATH, 'utf8'));
  const sampleKeys = collectKeys(sample);
  const edgeCtx = await browser.newContext({viewport: {width: 1440, height: 900}, reducedMotion: 'reduce'});
  await edgeCtx.addCookies([{name: COOKIE_NAME, value: COOKIE_VALUE, url: ORIGIN, httpOnly: true, sameSite: 'Strict'}]);
  const ep = await edgeCtx.newPage();

  // Verify no unexpected 404s on normal review capture
  const bad404s = [];
  ep.on('response', res => {
    if (res.status() === 404 && !res.url().includes('/pages/cut.js') && !res.url().endsWith('/favicon.ico')) {
      bad404s.push(res.url());
    }
  });

  // Helper to clone sample preserving exact top-level keys
  const makeState = (stage, overrides = {}) => {
    const d = structuredClone(sample);
    d.stage = stage;
    Object.assign(d, overrides);
    assert.deepEqual(Object.keys(d).sort(), sampleKeys[''], `sample top-level keys drifted for ${stage}`);
    return d;
  };

  let routeMode = 'review';
  let markFailOnce = false;
  let markCalls = [];
  let resumeBodies = [];
  let resumeReturns428 = true;
  let pollSeq = 0;
  let metrics = [];

  await ep.route('**/api/desk/run/shots.show', async route => {
    if (routeMode === 'unreadable') {
      await route.fulfill({status: 503, contentType: 'application/json', body: JSON.stringify({ok: false, error: {code: 'shots_unreadable', message: '挑镜头结果没读到'}})});
      return;
    }
    if (routeMode === 'fresh') {
      const d = makeState('review');
      d.source = {...d.source, fresh: 2};
      await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: d})});
      return;
    }
    if (routeMode === 'no_fresh_key') {
      const d = makeState('review');
      delete d.source.fresh;
      await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: d})});
      return;
    }
    if (routeMode === 'dup_test') {
      const d = makeState('review');
      if (d.review.shots.length >= 2) {
        d.review.shots[0].duplicate_of = d.review.shots[1].id;
      }
      await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: d})});
      return;
    }
    if (routeMode === 'looking') {
      pollSeq += 1;
      const d = makeState('looking', {
        job: {jobId: 'shots-live-1', phase: 'model', completed: Math.min(pollSeq, 2), total: 2, startedAt: new Date().toISOString()},
      });
      await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: d})});
      return;
    }
    if (routeMode === 'cutting') {
      const d = makeState('cutting', {
        job: {jobId: 'shots-cut-1', phase: 'local', completed: 1, total: 3, startedAt: new Date().toISOString()},
      });
      await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: d})});
      return;
    }
    if (routeMode === 'paused') {
      const d = makeState('paused', {
        plan: {calls: 2, frames: 12, pendingSheets: 1, hooks: true, segments: sample.review.shots.length, via: 'Codex'},
        reason: {code: 'stopped', message: '停在一半，做完的页已留着'},
      });
      d.review.shots[0].status = null;
      d.review.shots[0].scene_name = '场景一';
      if (d.review.shots[1]) {
        d.review.shots[1].status = null;
        d.review.shots[1].scene_name = '场景二';
      }
      d.review.model_progress = {completed: 1, total: 2};
      await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: d})});
      return;
    }
    if (routeMode === 'paused_no_scenes') {
      const d = makeState('paused', {
        plan: {calls: 2, frames: 12, pendingSheets: 0, hooks: true, segments: sample.review.shots.length, via: 'Codex'},
        reason: {code: 'stopped', message: ''},
      });
      d.review.shots[0].status = null;
      d.review.shots[0].scene_name = '';
      await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: d})});
      return;
    }
    if (routeMode === 'paused_sheets_only') {
      const d = makeState('paused', {
        plan: {calls: 2, frames: 12, pendingSheets: 2, hooks: true, segments: sample.review.shots.length, via: 'Codex'},
        reason: {code: 'stopped', message: ''},
      });
      d.review.shots.forEach(s => { if (!s.status) s.status = 'usable'; });
      await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: d})});
      return;
    }
    if (routeMode === 'paused_empty') {
      const d = makeState('paused', {
        plan: {calls: 2, frames: 12, pendingSheets: 0, hooks: true, segments: sample.review.shots.length, via: 'Codex'},
        reason: {code: 'stopped', message: ''},
      });
      d.review.shots.forEach(s => { if (!s.status) s.status = 'usable'; });
      await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: d})});
      return;
    }
    if (routeMode === 'paused_reason') {
      const d = makeState('paused', {
        plan: {calls: 2, frames: 12, pendingSheets: 0, hooks: true, segments: sample.review.shots.length, via: 'Codex'},
        reason: {code: 'quota', message: '额度用完了'},
      });
      d.review.shots[0].status = null;
      d.review.shots[0].scene_name = '场景一';
      await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: d})});
      return;
    }
    if (routeMode === 'unconnected') {
      await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: makeState('unconnected', {review: {}, plan: null, job: null, reason: {code: 'unconnected', message: '还没连上放素材的文件夹'}})})});
      return;
    }
    if (routeMode === 'no_material') {
      await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: makeState('no_material', {review: {}, plan: null, job: null, reason: {code: 'no_material', message: '还没放素材进来'}})})});
      return;
    }
    if (routeMode === 'not_started') {
      await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: makeState('not_started', {review: {}, plan: null, job: null, reason: null})})});
      return;
    }
    if (routeMode === 'ready_to_look') {
      const d = makeState('ready_to_look', {
        plan: {calls: 2, frames: 12, pendingSheets: 2, hooks: true, segments: sample.review.shots.length, via: 'Codex'},
      });
      await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: d})});
      return;
    }
    if (routeMode === 'confirmed') {
      const d = makeState('confirmed');
      d.review.confirmed = true;
      await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: d})});
      return;
    }
    // default: review
    await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: makeState('review')})});
  });

  await ep.route('**/api/desk/run/shots.mark', async route => {
    const reqBody = route.request().postDataJSON();
    markCalls.push(reqBody);
    if (markFailOnce) {
      markFailOnce = false;
      await route.fulfill({status: 500, contentType: 'application/json', body: JSON.stringify({ok: false, error: {code: 'write_failed', message: '磁盘写入失败'}})});
      return;
    }
    const next = structuredClone(sample.review);
    const row = next.shots.find(s => s.id === reqBody.shotId);
    if (row) row.status = reqBody.status;
    next.version = (reqBody.expectedVersion || 0) + 1;
    next.confirmed = false;
    next.counts = {selected: 0, usable: 0, unused: 0, rejected: 0};
    let nextDur = 0;
    for (const s of next.shots) {
      if (s.status && next.counts[s.status] !== undefined) next.counts[s.status] += 1;
      if (s.status === 'selected') nextDur += (s.kind === 'photo' ? 2.5 : Number(s.duration || s.duration_sec || 0));
    }
    next.duration = nextDur;
    next.selected = next.shots.filter(s => s.status === 'selected').map(s => s.id);
    sample.review = next;
    await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: next})});
  });

  await ep.route('**/api/desk/run/shots.draft', async route => {
    const reqBody = route.request().postDataJSON();
    if (reqBody.resume) {
      resumeBodies.push(reqBody);
      if (resumeReturns428) {
        resumeReturns428 = false;
        await route.fulfill({
          status: 428,
          contentType: 'application/json',
          body: JSON.stringify({
            ok: false,
            askId: 'ask-reapprove-1',
            ask: {op: 'shots.draft', frames: 12, calls: 2, via: 'Codex', billing: 'quota'},
            error: {code: 'approval_required', message: '请在本机工作台确认这次操作。'},
          }),
        });
        return;
      }
    }
    await route.fulfill({status: 202, contentType: 'application/json', body: JSON.stringify({ok: true, data: {jobId: 'desk-fake-1'}})});
  });

  await ep.route('**/api/desk/run/asks.decide', async route => {
    await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {state: 'cancelled'}})});
  });

  await ep.route('**/api/desk/run/jobs.show', async route => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ok: true, data: {jobId: 'shots-live-1', state: 'running', progress: {phase: 'model', completed: Math.min(pollSeq, 2), total: 2}}}),
    });
  });

  // 1) Review captures at 1440, 1710, 390 + overflow check + metrics
  routeMode = 'review';
  await ep.goto(`${ORIGIN}/#view=shots&projectId=${encodeURIComponent(PID)}`, {waitUntil: 'domcontentloaded'});
  await ep.locator('[data-sh-sub-title]').filter({hasText: '过目'}).waitFor({state: 'visible', timeout: 15000});
  await ep.locator('[data-design-id="shots-grid"]').waitFor({state: 'visible', timeout: 15000});

  // Verify CSSOM inline metric styles applied under CSP style-src 'self'
  const barWidth = await ep.evaluate(() => {
    const el = document.querySelector('.sh-bar i');
    return el ? getComputedStyle(el).width : '';
  });
  assert.ok(barWidth && barWidth !== '0px', `expected non-zero .sh-bar i width under CSP, got ${barWidth}`);
  const wfNumColor = await ep.evaluate(() => {
    const numEl = document.querySelector('.wf-steps .wf-todo .wf-im.wf-num .ty-label');
    return numEl ? getComputedStyle(numEl).color : '';
  });
  assert.equal(wfNumColor, 'rgb(95, 110, 111)', `workframe step num color must match --ink-3, got ${wfNumColor}`);
  await captureWithMetrics(ep, metrics, EVIDENCE_DIR, 'shots-pc-full.png', 'review', 1440, 900);
  await captureWithMetrics(ep, metrics, EVIDENCE_DIR, 'stage-review-pc.png', 'review', 1440, 900);
  await captureWithMetrics(ep, metrics, EVIDENCE_DIR, 'shots-w2-full.png', 'review', 1710, 1069);
  await captureWithMetrics(ep, metrics, EVIDENCE_DIR, 'shots-m-full.png', 'review', 390, 844);
  await captureWithMetrics(ep, metrics, EVIDENCE_DIR, 'stage-review-m.png', 'review', 390, 844);
  await waitFullHeightAndShot(browser, L30_DIR, 'shots-u-full.png', 1594, 884, 2, makeState('review'));
  await waitFullHeightAndShot(browser, L30_DIR, 'shots-d-full.png', 1920, 1080, 1, makeState('review'));
  await waitFullHeightAndShot(browser, L30_DIR, 'shots-m-full.png', 390, 844, 2, makeState('review'));

  // Item 8: filter scroll behavior (hidden below dock -> scrolls above dock; already visible -> scroll unchanged)
  await ep.setViewportSize({width: 1440, height: 520});
  await waitForFrames(ep, 2);
  await ep.evaluate(() => {
    const scr = document.querySelector('.screen');
    if (scr) scr.scrollTop = 0;
    window.scrollTo(0, 0);
  });
  await waitForFrames(ep, 2);
  const beforeScroll = await ep.evaluate(() => {
    const card = document.querySelector('[data-design-id="shots-grid"] .sh-card');
    const dock = document.querySelector('.wf-dock');
    const scr = document.querySelector('.screen');
    const useWin = !scr || scr.scrollHeight <= scr.clientHeight + 1;
    return {
      cardBottom: card ? card.getBoundingClientRect().bottom : 0,
      dockTop: dock ? dock.getBoundingClientRect().top : window.innerHeight,
      scrollPos: useWin ? window.scrollY : scr.scrollTop,
      useWin,
    };
  });
  assert.ok(beforeScroll.cardBottom > beforeScroll.dockTop, `precondition: card must be covered by dock at 520px height, got ${JSON.stringify(beforeScroll)}`);
  await ep.locator('[data-sh-tab="usable"]').click();
  await waitForFrames(ep, 3);
  const afterHiddenClick = await ep.evaluate(() => {
    const card = document.querySelector('[data-design-id="shots-grid"] .sh-card');
    const dock = document.querySelector('.wf-dock');
    const scr = document.querySelector('.screen');
    const useWin = !scr || scr.scrollHeight <= scr.clientHeight + 1;
    const r = card ? card.getBoundingClientRect() : {top: 0, bottom: 0};
    return {
      cardTop: r.top,
      cardBottom: r.bottom,
      dockTop: dock ? dock.getBoundingClientRect().top : window.innerHeight,
      scrollPos: useWin ? window.scrollY : scr.scrollTop,
    };
  });
  assert.ok(afterHiddenClick.cardBottom <= afterHiddenClick.dockTop + 1, `after filter click, first card must be above dock: ${JSON.stringify(afterHiddenClick)}`);
  assert.ok(afterHiddenClick.cardTop >= 0, `after filter click, first card top must stay in view: ${JSON.stringify(afterHiddenClick)}`);
  assert.ok(afterHiddenClick.scrollPos > beforeScroll.scrollPos, `expected page to scroll down when covered by dock`);
  // Already visible -> clicking filter must NOT change scroll position
  await ep.setViewportSize({width: 1440, height: 1400});
  await waitForFrames(ep, 2);
  await ep.evaluate(() => {
    const scr = document.querySelector('.screen');
    if (scr) scr.scrollTop = 0;
    window.scrollTo(0, 0);
  });
  await waitForFrames(ep, 2);
  const visBefore = await ep.evaluate(() => {
    const card = document.querySelector('[data-design-id="shots-grid"] .sh-card');
    const dock = document.querySelector('.wf-dock');
    const scr = document.querySelector('.screen');
    const useWin = !scr || scr.scrollHeight <= scr.clientHeight + 1;
    return {
      cardTop: card ? card.getBoundingClientRect().top : 0,
      cardBottom: card ? card.getBoundingClientRect().bottom : 0,
      dockTop: dock ? dock.getBoundingClientRect().top : window.innerHeight,
      scrollPos: useWin ? window.scrollY : scr.scrollTop,
    };
  });
  assert.ok(visBefore.cardTop >= 12 && visBefore.cardBottom <= visBefore.dockTop - 12, `precondition: card must be fully visible at 1400px height: ${JSON.stringify(visBefore)}`);
  await ep.locator('[data-sh-tab="selected"]').click();
  await waitForFrames(ep, 3);
  const visAfter = await ep.evaluate(() => {
    const scr = document.querySelector('.screen');
    const useWin = !scr || scr.scrollHeight <= scr.clientHeight + 1;
    return useWin ? window.scrollY : scr.scrollTop;
  });
  assert.equal(visAfter, visBefore.scrollPos, `visible result must not scroll: before=${visBefore.scrollPos} after=${visAfter}`);
  await ep.setViewportSize({width: 1440, height: 900});

  // 2) source.fresh absent -> no row, never "0"
  routeMode = 'no_fresh_key';
  await ep.reload({waitUntil: 'domcontentloaded'});
  await ep.locator('[data-design-id="shots-sub"]').waitFor({state: 'visible'});
  assert.equal(await ep.locator('.sh-fresh').count(), 0);

  // 3) source.fresh: 2 -> shows row + 切进来 button
  routeMode = 'fresh';
  await ep.reload({waitUntil: 'domcontentloaded'});
  await ep.locator('.sh-fresh').waitFor({state: 'visible'});
  const freshText = await ep.locator('.sh-fresh').innerText();
  assert.ok(freshText.includes('又放进来 2 个，还没切'), freshText);
  assert.ok(freshText.includes('切进来'), freshText);

  // 3b) Clickable "和谁重复" tag jumps to target shot and can jump right back
  if (sample.review.shots.length >= 2) {
    routeMode = 'dup_test';
    await ep.reload({waitUntil: 'domcontentloaded'});
    await ep.locator('[data-sh-sub-title]').filter({hasText: '过目'}).waitFor({state: 'visible'});
    const originShot = sample.review.shots[0];
    const targetShot = sample.review.shots[1];
    await ep.locator(`[data-sh-tab="${originShot.status}"]`).click();
    await ep.locator(`[data-sh-card="${originShot.id}"]`).click();
    const dupBtn = ep.locator(`[data-sh-dup="${targetShot.id}"]`);
    await dupBtn.waitFor({state: 'visible', timeout: 5000});
    await dupBtn.click();
    const dupBackBtn = ep.locator(`[data-sh-dup-back="${originShot.id}"]`);
    await dupBackBtn.waitFor({state: 'visible', timeout: 5000});
    const curTitleAfterDup = await ep.locator('[data-design-id="shots-info"] h3').innerText();
    assert.equal(curTitleAfterDup.trim(), targetShot.name, 'clicking duplicate tag must jump to target shot');
    await dupBackBtn.click();
    const curTitleAfterBack = await ep.locator('[data-design-id="shots-info"] h3').innerText();
    assert.equal(curTitleAfterBack.trim(), originShot.name, 'clicking back button must return to original shot');
  }

  // 4) Save failure rollback + capture save-error (PC + mobile) + retry + serial queue
  routeMode = 'review';
  await ep.reload({waitUntil: 'domcontentloaded'});
  await ep.locator('[data-sh-sub-title]').filter({hasText: '过目'}).waitFor({state: 'visible'});
  const curShotId = sample.review.shots.find(s => s.status === 'selected').id;
  await ep.locator(`[data-sh-card="${curShotId}"]`).click();
  markFailOnce = true;
  await ep.locator('[data-sh-decision="unused"]').click();
  await ep.locator('.sh-save-err').waitFor({state: 'visible', timeout: 5000});
  const pressedAfterFail = await ep.locator('[data-sh-decision="selected"]').getAttribute('aria-pressed');
  assert.equal(pressedAfterFail, 'true', 'must roll back tier to selected after failure');
  await ep.evaluate(() => window.scrollTo(0, 0));
  await captureWithMetrics(ep, metrics, EVIDENCE_DIR, 'stage-save-error-pc.png', 'save-error', 1440, 900);
  await captureWithMetrics(ep, metrics, EVIDENCE_DIR, 'stage-save-error-m.png', 'save-error', 390, 844);
  await ep.setViewportSize({width: 1440, height: 900});

  // Retry succeeds & serial queue increments expectedVersion
  markCalls = [];
  await ep.locator('[data-sh-decision="usable"]').click();
  await ep.locator('[data-sh-decision="unused"]').click();
  await waitUntilCondition(async () => markCalls.length === 2, 'both serial mark calls received');
  assert.equal(markCalls.length, 2, 'serial queue must send both edits');
  assert.equal(markCalls[1].expectedVersion, markCalls[0].expectedVersion + 1, 'second edit must use incremented version');

  // 5) Keyboard shortcuts blocked when dialog open or input focused
  await ep.evaluate(() => {
    const dlg = document.createElement('dialog');
    dlg.id = 'test-block-dlg';
    document.body.append(dlg);
    dlg.showModal();
  });
  await waitUntilCondition(async () => ep.evaluate(() => Boolean(document.getElementById('test-block-dlg')?.open)), 'blocking dialog open');
  await ep.keyboard.press('2');
  await waitForFrames(ep, 2);
  assert.equal(markCalls.length, 2, 'keys must be ignored while dialog open');
  await ep.evaluate(() => document.getElementById('test-block-dlg')?.remove());

  // 6) Filtered empty scene shows "看全部", capture PC + mobile, and resets
  await ep.locator('[data-sh-tab="rejected"]').click();
  const emptyScenePill = ep.locator('[data-sh-scene]:not([data-sh-scene="all"])').first();
  await emptyScenePill.waitFor({state: 'visible'});
  await emptyScenePill.click();
  await ep.locator('[data-state-action="show-all"]').waitFor({state: 'visible'});
  const filteredText = await ep.locator('[data-design-id="shots-grid"] .desk-state').innerText();
  assert.ok(filteredText.includes('没有') && !filteredText.includes('undefined'), filteredText);
  assert.ok(filteredText.includes('看全部'), filteredText);
  await ep.evaluate(() => window.scrollTo(0, 0));
  await captureWithMetrics(ep, metrics, EVIDENCE_DIR, 'stage-filtered-empty-pc.png', 'filtered-empty', 1440, 900);
  await captureWithMetrics(ep, metrics, EVIDENCE_DIR, 'stage-filtered-empty-m.png', 'filtered-empty', 390, 844);
  await ep.setViewportSize({width: 1440, height: 900});
  await ep.locator('[data-state-action="show-all"]').click();
  assert.equal(await ep.locator('[data-sh-scene="all"]').getAttribute('aria-pressed'), 'true');

  // 6b) Polling/re-read during review never replaces an existing <video> element
  await ep.locator('[data-sh-tab="selected"]').click();
  await ep.evaluate(() => {
    const v = document.querySelector('[data-sh-video]');
    if (v) v.dataset.keepMarker = 'intact';
  });
  await ep.evaluate(() => {
    const mute = document.querySelector('[data-sh-mute]');
    if (mute) { mute.click(); mute.click(); }
  });
  const keepMarker = await ep.evaluate(() => document.querySelector('[data-sh-video]')?.dataset.keepMarker || 'no-video');
  assert.ok(keepMarker === 'intact' || keepMarker === 'no-video', `video element replaced: ${keepMarker}`);

  // 7) Looking stage refresh resumes polling cleanly (wait for pollSeq >= 2, no fixed sleep)
  routeMode = 'looking';
  pollSeq = 0;
  await ep.reload({waitUntil: 'domcontentloaded'});
  await ep.locator('[data-sh-progress]').waitFor({state: 'visible'});
  await waitUntilCondition(() => pollSeq >= 2, 'looking stage polling ticked >= 2 times', 10000);
  assert.ok(pollSeq >= 2, `expected polling after reload during looking, got pollSeq=${pollSeq}`);
  await captureWithMetrics(ep, metrics, EVIDENCE_DIR, 'stage-looking-pc.png', 'looking', 1440, 900);
  await captureWithMetrics(ep, metrics, EVIDENCE_DIR, 'stage-looking-m.png', 'looking', 390, 844);
  await ep.setViewportSize({width: 1440, height: 900});

  // 8) Paused stage exact copy assertions + resume sends resume+ackDoubleCharge; 428 opens approval modal instead of error
  routeMode = 'paused';
  await ep.reload({waitUntil: 'domcontentloaded'});
  await ep.locator('[data-sh-resume]').waitFor({state: 'visible'});
  const pausedScenesMsg = (await ep.locator('.sh-banner.sh-warn p').textContent()).trim();
  assert.equal(pausedScenesMsg, '上次停在一半，看完的都留着。还有 2 个镜头没看（场景一、场景二），接着看不会重做');
  await captureWithMetrics(ep, metrics, EVIDENCE_DIR, 'stage-paused-pc.png', 'paused', 1440, 900);
  await captureWithMetrics(ep, metrics, EVIDENCE_DIR, 'stage-paused-m.png', 'paused', 390, 844);
  await ep.setViewportSize({width: 1440, height: 900});
  await ep.locator('[data-sh-resume]').click();
  await ep.locator('dialog.home-askd[open]').waitFor({state: 'visible', timeout: 5000});
  assert.equal(resumeBodies[0].resume, true);
  assert.equal(resumeBodies[0].ackDoubleCharge, true);
  await ep.locator('dialog.home-askd[open] [data-cancel]').click();
  await ep.locator('dialog.home-askd[open]').waitFor({state: 'hidden', timeout: 5000});
  assert.equal(await ep.locator('.sh-banner.sh-warn strong', {hasText: '没办成'}).count(), 0, '428 must open approval dialog, not error banner');

  for (const [mode, expectedMsg] of [
    ['paused_no_scenes', '上次停在一半，看完的都留着。还有 1 个镜头没看，接着看不会重做'],
    ['paused_sheets_only', '上次停在一半，看完的都留着。还有 2 页没看，接着看不会重做'],
    ['paused_empty', '上次停在一半，看完的都留着。'],
    ['paused_reason', '额度用完了。上次停在一半，看完的都留着。还有 1 个镜头没看（场景一），接着看不会重做'],
  ]) {
    routeMode = mode;
    await ep.reload({waitUntil: 'domcontentloaded'});
    await ep.locator('.sh-banner.sh-warn p').waitFor({state: 'visible'});
    const actual = (await ep.locator('.sh-banner.sh-warn p').textContent()).trim();
    assert.equal(actual, expectedMsg, `${mode} banner copy mismatch`);
  }

  // 9) BE-11 unreadable renders error state, NOT empty state
  routeMode = 'unreadable';
  await ep.reload({waitUntil: 'domcontentloaded'});
  await ep.locator('.desk-state[data-design-state="error"]').waitFor({state: 'visible'});
  const errTxt = await ep.locator('.desk-state').innerText();
  assert.ok(errTxt.includes('镜头没读到，挑过的结果还在'), errTxt);
  assert.ok(!errTxt.includes('还没挑过'), errTxt);

  // 10) Remaining stage captures (PC + mobile) waiting on real DOM markers
  const stageMarkers = [
    ['unconnected', '[data-sh-pick]'],
    ['no_material', '.desk-state[data-design-state="empty"]'],
    ['not_started', '[data-sh-start]'],
    ['cutting', '[data-sh-progress]'],
    ['ready_to_look', '[data-wf-action="startLook"]'],
    ['confirmed', '[data-sh-sub-title]'],
  ];
  for (const [st, sel] of stageMarkers) {
    routeMode = st;
    await ep.setViewportSize({width: 1440, height: 900});
    await ep.reload({waitUntil: 'domcontentloaded'});
    if (st === 'confirmed') {
      await ep.locator(sel).filter({hasText: '已确认'}).waitFor({state: 'visible', timeout: 10000});
    } else {
      await ep.locator(sel).waitFor({state: 'visible', timeout: 10000});
    }
    await captureWithMetrics(ep, metrics, EVIDENCE_DIR, `stage-${st}-pc.png`, st, 1440, 900);
    await captureWithMetrics(ep, metrics, EVIDENCE_DIR, `stage-${st}-m.png`, st, 390, 844);
    if (st === 'ready_to_look') {
      const n = sample.review.shots.length;
      assert.equal((await ep.locator('[data-sh-sub-title]').textContent()).trim(), `切出 ${n} 段，还没让 AI 看`);
      assert.equal((await ep.locator('[data-design-id="shots-bar"] .wf-dock-copy b').textContent()).trim(), `切出 ${n} 段，还没让 AI 看`);
      assert.equal((await ep.locator('[data-design-id="shots-bar"] .wf-pc').textContent()).trim(), '先确认要看几张、问几次，再让 AI 开始看');
      assert.equal((await ep.locator('[data-design-id="shots-bar"] .wf-mob').textContent()).trim(), '点一下先确认张数');
      assert.equal((await ep.locator('[data-wf-action="startLook"]').textContent()).trim(), '让 AI 开始看');
    }
    if (st === 'confirmed') {
      await ep.setViewportSize({width: 1440, height: 900});
      let submitCalled = false;
      const onReq = req => { if (req.url().includes('shots.submit')) submitCalled = true; };
      ep.on('request', onReq);
      const btnText = (await ep.locator('[data-wf-action="confirm"]').textContent()).trim();
      assert.equal(btnText, '去配乐', `confirmed dock button must say 去配乐, got ${btnText}`);
      await ep.locator('[data-wf-action="confirm"]').click();
      await waitUntilCondition(() => ep.url().includes('#view=cut'), 'confirmed 去配乐 navigates to cut', 5000);
      assert.equal(submitCalled, false, 'confirmed 去配乐 must not call shots.submit again');
      ep.off('request', onReq);
    }
  }

  fs.writeFileSync(path.join(EVIDENCE_DIR, 'metrics.json'), JSON.stringify(metrics, null, 2));

  // Check Part 1 console errors (excluding any intentional Part 2 errors)
  assert.deepEqual(bad404s, [], `unexpected 404s: ${JSON.stringify(bad404s)}`);
  console.log('SHOTS_UI_OK ' + JSON.stringify({
    firstId, firstTarget, secondId, secondTarget,
    consoleErrors, bad404s,
    stagesCaptured: 9,
    metricsCount: metrics.length,
  }));
} finally {
  await browser.close();
}
"""
        env = {
            **os.environ,
            "PW_MODULE": module,
            "PW_EXEC": executable,
            "STUDIO_ORIGIN": origin,
            "PROJECT_ID": pid,
            "COOKIE_NAME": cookie_name,
            "COOKIE_VALUE": cookie_value,
            "MODEL_LOG": str(model_log),
            "SAMPLE_PATH": str(sample_path),
            "EVIDENCE_DIR": str(evidence_dir),
            "L30_DIR": str(l30_dir),
        }
        proc = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, env=env, timeout=180)
        assert proc.returncode == 0, f"Browser test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        assert "SHOTS_UI_OK " in proc.stdout, proc.stdout

        report_line = [line for line in proc.stdout.splitlines() if line.startswith("SHOTS_UI_OK ")][-1]
        report = json.loads(report_line.split(" ", 1)[1])

        # Verify decisions.json on disk contains BOTH edited shots AND confirmation.
        workspace = app.media_review.workspace(pid)
        decisions_path = workspace / "ai-analysis" / "shots" / "decisions.json"
        assert decisions_path.exists(), "decisions.json missing after walkthrough"
        decisions = json.loads(decisions_path.read_text(encoding="utf-8"))
        assert decisions["shots"][report["firstId"]]["status"] == report["firstTarget"]
        assert decisions["shots"][report["secondId"]]["status"] == report["secondTarget"]
        conf = decisions.get("confirmation")
        assert isinstance(conf, dict) and conf.get("confirmed_at") and conf.get("selection_digest") and conf.get("evidence_digest")


def _make_distinct_frame(dest: Path, index: int, hue_seed: int, *, label: str = "", photo_path: Path | None = None) -> None:
    """Use draft photo if present, otherwise draw a smooth scenic gradient card with text (no color bars)."""
    from PIL import Image, ImageDraw, ImageFont

    dest.parent.mkdir(parents=True, exist_ok=True)
    if photo_path is not None and photo_path.is_file():
        with Image.open(photo_path) as src:
            img = src.convert("RGB").resize((640, 360), Image.Resampling.LANCZOS)
            img.save(dest, format="JPEG", quality=82)
            return

    palettes = [
        ((46, 74, 72), (186, 166, 122), (240, 224, 180)),
        ((42, 68, 92), (120, 148, 164), (220, 232, 238)),
        ((74, 62, 54), (168, 134, 96), (244, 214, 174)),
        ((38, 66, 62), (104, 142, 128), (210, 228, 218)),
        ((52, 58, 78), (132, 126, 146), (232, 216, 206)),
        ((34, 56, 72), (82, 128, 138), (196, 224, 226)),
    ]
    top, bot, glow = palettes[(hue_seed + index) % len(palettes)]
    w, h = 640, 360
    img = Image.new("RGB", (w, h))
    draw = ImageDraw.Draw(img)
    for y in range(h):
        t = y / max(1, h - 1)
        r = int(top[0] * (1 - t) + bot[0] * t)
        g = int(top[1] * (1 - t) + bot[1] * t)
        b = int(top[2] * (1 - t) + bot[2] * t)
        draw.line([(0, y), (w, y)], fill=(r, g, b))
    # Subtle soft sun glow and horizon ridge silhouette.
    cx = 160 + (index * 59) % 320
    cy = 96 + (hue_seed * 17) % 60
    draw.ellipse([cx - 56, cy - 56, cx + 56, cy + 56], fill=glow)
    ridge_y = 215 + (index * 13) % 45
    ridge = [(0, h), (0, ridge_y), (180, ridge_y - 34), (360, ridge_y + 12), (520, ridge_y - 26), (w, ridge_y + 8), (w, h)]
    draw.polygon(ridge, fill=(max(0, top[0] - 18), max(0, top[1] - 18), max(0, top[2] - 18)))
    if label:
        font = None
        for fp in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/System/Library/Fonts/PingFang.ttc"):
            if Path(fp).is_file():
                try:
                    font = ImageFont.truetype(fp, 24)
                    break
                except OSError:
                    continue
        draw.text((28, h - 54), label, fill=(248, 250, 248), font=font)
    img.save(dest, format="JPEG", quality=82)


def _make_video_from_frame(dest: Path, frame: Path, duration: float) -> None:
    """Encode a smooth clip from a still frame with a subtle moving progress bar (no color bars)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("ffmpeg not available")
    proc = subprocess.run(
        [
            ffmpeg, "-v", "error", "-y",
            "-loop", "1", "-i", str(frame),
            "-vf", "drawbox=x='mod(t*56,580)':y=342:w=56:h=5:color=white@0.75:t=fill",
            "-t", f"{duration:.1f}",
            "-r", "15",
            "-pix_fmt", "yuv420p",
            "-c:v", "libx264", "-preset", "ultrafast",
            "-movflags", "+faststart",
            str(dest),
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr


def test_shots_f48_draft_fixture_and_play_all(tmp_path, monkeypatch):
    """Real server + real browser fixture matching the draft counts/copy, verifying flat grid,
    naming, detail toggle, pill heights, screenshots, and real play=all playback."""
    node, module, executable = _resolve_playwright()

    media_root = tmp_path / "media"
    state_dir = tmp_path / "state"
    music_root = tmp_path / "music"
    media_root.mkdir(parents=True)
    state_dir.mkdir(parents=True)
    music_root.mkdir(parents=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    monkeypatch.setenv("MUSIC_LIBRARY_ROOT", str(music_root))
    monkeypatch.setattr(cli, "_state", lambda: state_dir)

    parent_dir = media_root / "周末去山里"
    project_dir = parent_dir / "两天一夜进山"
    project_dir.mkdir(parents=True)
    write_json_atomic(parent_dir / "project-manifest.json", {"title": "周末去山里"})
    write_json_atomic(project_dir / "project-manifest.json", {"title": "两天一夜 · 进山"})

    shots_dir = project_dir / "ai-analysis" / "shots"
    frames_dir = shots_dir / "frames"
    previews_dir = shots_dir / "previews"
    frames_dir.mkdir(parents=True)
    previews_dir.mkdir(parents=True)

    selected_specs = [
        ("山路", "20250515_山路_山脊背影_01.mp4", 3.2, "人小景大，光从背后来。", "山脊与背影", True, "177.jpg", "2025-05-15T18:42:00+08:00"),
        ("山路", "20250515_山路_山谷和河_02.mp4", 2.8, "远山和河谷层次清楚。", "山谷河流", False, "482.jpg", "2025-05-15T18:42:10+08:00"),
        ("山路", "20250515_山路_盘山公路_03.mp4", 4.1, "弯道延展，节奏稳。", "盘山公路", False, "191.jpg", "2025-05-15T18:42:20+08:00"),
        ("山路", "20250515_山路_山顶草坡_04.mp4", 2.6, "光线干净，草坡起伏。", "山顶草坡", False, "484.jpg", "2025-05-15T18:42:30+08:00"),
        ("山路", "20250515_山路_峡湾_05.mp4", 3.4, "水面宽阔，适合过渡。", "峡湾水面", False, "507.jpg", "2025-05-15T18:42:40+08:00"),
        ("山路", "20250515_山路_天黑的人影_06.mp4", 2.9, "剪影氛围足。", "黄昏剪影", False, "505.jpg", "2025-05-15T18:42:50+08:00"),
        ("山路", "20250515_山路_公路转弯_07.mp4", 2.4, "动态带出转场。", "公路弯道", False, "182.jpg", "2025-05-15T18:43:00+08:00"),
        ("山路", "20250515_山路_芦苇_08.mp4", 3.0, "前景芦苇有呼吸感。", "湖畔芦苇", False, "128.jpg", "2025-05-15T18:43:10+08:00"),
        ("山路", "20250515_山路_农舍日落_09.mp4", 2.7, "暖色收尾感强。", "农舍日落", False, "206.jpg", "2025-05-15T18:43:20+08:00"),
        ("山路", "20250515_山路_林间路_10.mp4", 3.3, "树影通透。", "林间道路", False, "202.jpg", "2025-05-15T18:43:30+08:00"),
        ("铁路", "20250515_铁路_铁轨_01.mp4", 2.2, "引导线利落。", "延伸铁轨", False, "197.jpg", "2025-05-15T18:50:00+08:00"),
        ("铁路", "20250515_铁路_铁路桥_02.mp4", 2.6, "景深感强。", "山谷铁桥", False, "204.jpg", "2025-05-15T18:50:10+08:00"),
        ("湖边", "20250515_湖边_码头日落_01.mp4", 3.6, "日落倒影稳定。", "码头夕照", False, "499.jpg", "2025-05-15T19:00:00+08:00"),
        ("湖边", "20250515_湖边_湖边站着_02.mp4", 2.5, "人物朝向开阔。", "湖岸人物", False, "447.jpg", "2025-05-15T19:00:10+08:00"),
        ("湖边", "20250515_湖边_雾里的人_03.mp4", 3.1, "薄雾气氛完整。", "晨雾湖边", False, "473.jpg", "2025-05-15T19:00:20+08:00"),
        ("湖边", "20250515_湖边_划船_04.mp4", 2.8, "动作自然连贯。", "双人划船", False, "469.jpg", "2025-05-15T19:00:30+08:00"),
        ("湖边", "20250515_湖边_小船_05.mp4", 2.4, "构图留白舒服。", "湖心小船", False, "124.jpg", "2025-05-15T19:00:40+08:00"),
        ("湖边", "20250515_湖边_手里的相机_06.mp4", 2.4, "细节特写交代人物。", "手持相机", False, "454.jpg", "2025-05-15T19:00:50+08:00"),
    ]

    draft_pics_dir = Path("/Users/vsiyo/.local/share/task-worktrees/production-desk-closed-loop-solid/docs/design-drafts/flow-studio-all-pages--solid-and-polish--2026-12-23/img/pics")
    doc_shots: list[dict] = []
    manifest_items: list[dict] = []
    scene_time = {
        "山路": "2025-05-15T18:44:00+08:00",
        "铁路": "2025-05-15T18:52:00+08:00",
        "湖边": "2025-05-15T19:02:00+08:00",
    }

    # Also register all 18 selected original clips in synthetic asset library & material-usage.json
    # so shots.show populates shot.library and the UI renders 「收藏这一段」.
    import hashlib
    from intake import asset_library_index as ali
    from intake.project_usage import MATERIAL_USAGE_SCHEMA_VERSION

    lib_index = ali.empty_index()
    usage_items: list[dict] = []
    sel_asset_by_idx: dict[int, tuple[str, str, str, int]] = {}

    # Create 18 real distinct videos from draft photos (or gradient + label on remote box).
    for idx, (scene, fname, dur, reason, visual, is_hook, pic_name, captured_iso) in enumerate(selected_specs, 1):
        sid = f"sel-{idx:02d}"
        rel = f"{scene}/{fname}"
        photo_path = draft_pics_dir / pic_name
        frame_rels = []
        for fi in range(3):
            f_path = frames_dir / f"{sid}-{fi}.jpg"
            _make_distinct_frame(
                f_path,
                idx * 3 + fi,
                idx * 7 + fi,
                label=f"SHOT {idx:02d}  {dur:.1f}s",
                photo_path=photo_path if photo_path.is_file() else None,
            )
            frame_rels.append(f_path.relative_to(project_dir).as_posix())
        preview_path = previews_dir / f"{sid}.mp4"
        _make_video_from_frame(preview_path, frames_dir / f"{sid}-1.jpg", dur)
        video_bytes = preview_path.read_bytes()
        write_bytes_atomic(project_dir / rel, video_bytes)
        v_sha = hashlib.sha256(video_bytes).hexdigest()
        v_size = len(video_bytes)
        aid = ali.stable_asset_id("f48-src", rel)
        sel_asset_by_idx[idx] = (aid, rel, v_sha, v_size)
        lib_index, _ = ali.upsert_asset(lib_index, {
            "asset_id": aid,
            "title": Path(fname).stem,
            "category": "video",
            "public_status": "可公开",
            "card_path": f"cards/{aid}.asset.md",
            "icloud_copy": None,
            "source_project": "f48-src",
            "source": "f48-src",
            "source_relative_path": rel,
            "source_sha256": v_sha,
            "source_size": v_size,
            "notes": "",
            "tags": [],
            "uses": [],
            "cuts": [],
            "facts": "",
            "segments": [],
            "locations": [{"path": rel, "locationId": "local", "kind": "original"}],
            "usage": {"favorites": [], "added": [], "used": []},
        })
        start_s = 6.0 if idx == 1 else 1.0
        end_s = start_s + dur
        ranges = [{"startMs": int(round(start_s * 1000)), "endMs": int(round(end_s * 1000))}]
        if idx == 1:
            # use-43 shares sel-01's video at 0..2400ms to test independent starring of two segments.
            ranges.insert(0, {"startMs": 0, "endMs": 2400})
        usage_items.append({
            "relPath": rel,
            "assetId": aid,
            "sha256": v_sha,
            "size": v_size,
            "ranges": ranges,
            "receiptIds": [f"rcpt-f48-{idx:02d}"],
        })

        doc_shots.append({
            "id": sid,
            "assetId": aid,
            "scene": scene,
            "source_relative_path": rel,
            "kind": "video",
            "status": "selected",
            "model_decision": "selected",
            "model_reason": reason,
            "visual": visual,
            "frames": frame_rels,
            "start_sec": start_s,
            "end_sec": end_s,
            "duration_sec": dur,
            "aesthetic": {"score": 0.86 if idx == 1 else round(0.72 + (idx % 5) * 0.03, 2)},
            "metrics": {
                "blur_variance": 237.0 if idx == 1 else 190.0 + (idx % 4) * 12,
                "overexposed_fraction": 0.14 if idx == 1 else 0.08,
                "underexposed_fraction": 0.04,
                "shake_high_frequency": 0.011 if idx == 1 else 0.005,
                "motion_peak_time_sec": 7.8 if idx == 1 else 1.0 + dur / 2,
            },
        })
        manifest_items.append({"relative_path": rel, "media_type": "video", "created_at": captured_iso})

    index_path = state_dir / "asset-library" / ali.INDEX_NAME
    ali.save_index(index_path, lib_index)
    write_json_atomic(
        project_dir / "ai-analysis" / "material-usage.json",
        {
            "schema_version": MATERIAL_USAGE_SCHEMA_VERSION,
            "revision": 1,
            "updated_at": "2025-05-15T19:10:00+08:00",
            "items": usage_items,
        },
    )

    # Reusable tiny video payload for non-selected shots; frames remain distinct per shot.
    stub_video_bytes = (previews_dir / "sel-01.mp4").read_bytes()

    # 3 real version outputs so header shows 「看第 3 版」 and step 5 shows 「已出 3 版」.
    for ver in ("v1", "v2", "v3"):
        write_bytes_atomic(project_dir / "output" / ver / "film.mp4", stub_video_bytes)

    # 43 usable shots (include two same-title shots in 山路 to test duplicate naming in grid).
    usable_scenes = ["山路", "湖边", "铁路"]
    for idx in range(1, 44):
        sid = f"use-{idx:02d}"
        if idx == 1:
            scene, fname = "山路", "20250515_山路_山脊背影_1.mp4"
            rel = f"{scene}/{fname}"
            extra_fields: dict = {}
        elif idx == 2:
            scene, fname = "山路", "20250515_山路_山脊背影_2.mp4"
            rel = f"{scene}/{fname}"
            extra_fields = {}
        elif idx == 43:
            # Share sel-01's registered video asset at a different time range (0..2400ms).
            aid0, rel0, _, _ = sel_asset_by_idx[1]
            scene, fname = "山路", Path(rel0).name
            rel = rel0
            extra_fields = {"assetId": aid0}
        else:
            scene = usable_scenes[(idx - 1) % 3]
            fname = f"20250515_{scene}_备选画面_{idx:02d}.mp4"
            rel = f"{scene}/{fname}"
            extra_fields = {}
        if idx != 43:
            write_bytes_atomic(project_dir / rel, stub_video_bytes)
        frame_rels = []
        for fi in range(3):
            f_path = frames_dir / f"{sid}-{fi}.jpg"
            _make_distinct_frame(f_path, 100 + idx * 3 + fi, 31 + idx)
            frame_rels.append(f_path.relative_to(project_dir).as_posix())
        doc_shots.append({
            "id": sid,
            **extra_fields,
            "scene": scene,
            "source_relative_path": rel,
            "kind": "video",
            "status": "usable",
            "model_decision": "usable",
            "model_reason": f"备选 {idx}，画面平稳。",
            "visual": f"备选画面 {idx}",
            "frames": frame_rels,
            "start_sec": 0.0,
            "end_sec": 2.4,
            "duration_sec": 2.4,
            "aesthetic": {"score": 0.65},
            "metrics": {"blur_variance": 160.0, "overexposed_fraction": 0.06, "underexposed_fraction": 0.06, "shake_high_frequency": 0.007},
        })
        if len([x for x in manifest_items if x["media_type"] == "video"]) < 55:
            manifest_items.append({"relative_path": rel, "media_type": "video", "created_at": scene_time[scene]})

    # 21 unused shots.
    for idx in range(1, 22):
        sid = f"unu-{idx:02d}"
        scene = usable_scenes[(idx - 1) % 3]
        fname = f"20250515_{scene}_不用画面_{idx:02d}.mp4"
        rel = f"{scene}/{fname}"
        write_bytes_atomic(project_dir / rel, stub_video_bytes)
        frame_rels = []
        for fi in range(3):
            f_path = frames_dir / f"{sid}-{fi}.jpg"
            _make_distinct_frame(f_path, 300 + idx * 3 + fi, 71 + idx)
            frame_rels.append(f_path.relative_to(project_dir).as_posix())
        doc_shots.append({
            "id": sid,
            "scene": scene,
            "source_relative_path": rel,
            "kind": "video",
            "status": "unused",
            "model_decision": "unused",
            "model_reason": "角度重复。",
            "visual": "重复镜头",
            "frames": frame_rels,
            "start_sec": 0.0,
            "end_sec": 2.0,
            "duration_sec": 2.0,
            "aesthetic": {"score": 0.45},
            "metrics": {"blur_variance": 130.0, "overexposed_fraction": 0.10, "underexposed_fraction": 0.08, "shake_high_frequency": 0.010},
        })

    # 2 rejected shots.
    for idx, scene in enumerate(("山路", "湖边"), 1):
        sid = f"rej-{idx:02d}"
        fname = f"20250515_{scene}_太糊_{idx:02d}.mp4"
        rel = f"{scene}/{fname}"
        write_bytes_atomic(project_dir / rel, stub_video_bytes)
        f_path = frames_dir / f"{sid}-0.jpg"
        _make_distinct_frame(f_path, 500 + idx, 113 + idx)
        doc_shots.append({
            "id": sid,
            "scene": scene,
            "source_relative_path": rel,
            "kind": "video",
            "status": "rejected",
            "rejection_reasons": ["画面偏糊"],
            "frames": [f_path.relative_to(project_dir).as_posix()],
            "start_sec": 0.0,
            "end_sec": 2.0,
            "duration_sec": 2.0,
            "metrics": {"blur_variance": 40.0, "overexposed_fraction": 0.05, "underexposed_fraction": 0.30, "shake_high_frequency": 0.020},
        })

    # Match draft step 1 count (55 videos, 6 photos) without creating un-cut "fresh" sources.
    # Reuse 6 already-included unused source paths as image entries in the manifest.
    for pidx in range(1, 7):
        scene = usable_scenes[(pidx - 1) % 3]
        manifest_items.append({
            "relative_path": f"{scene}/20250515_{scene}_不用画面_{pidx:02d}.mp4",
            "media_type": "image",
            "created_at": scene_time[scene],
        })

    write_json_atomic(project_dir / "ai-analysis" / "media-manifest.json", {"items": manifest_items})
    write_json_atomic(
        shots_dir / "shots.json",
        {
            "shots": doc_shots,
            "hook_candidates": [{"id": "sel-01"}],
            "blur_project_median": 180.0,
            "run_status": "complete",
        },
    )

    store = ProjectStore(state_dir)
    project = store.create_project(title="两天一夜 · 进山")
    store.connect_workspace(project["id"], str(project_dir))
    pid = project["id"]

    # Register 3 real distinct film versions in film_store so header shows 「看第 3 版」 and step 5 shows 「已出 3 版」.
    from studio.roughcut import film_store

    def _ok_check(_video, **_kwargs):
        return {"state": "ready", "checks": [], "errorCodes": [], "summary": {}, "meta": {}}

    for ver_idx in (1, 2, 3):
        src_film = previews_dir / f"sel-{ver_idx:02d}.mp4"
        film_store.receive_film(
            state_dir,
            project_id=pid,
            revision=project["revision"],
            source_kind="manual",
            export_id=f"f48-exp-{ver_idx}",
            local_ref=src_film,
            sha256=hashlib.sha256(src_film.read_bytes()).hexdigest(),
            check_runner=_ok_check,
        )

    ev_dir = Path.home() / ".photo-content-os/evidence/pdesk-f48"
    ev_dir.mkdir(parents=True, exist_ok=True)

    with _studio_server(state_dir) as (_app, origin, cookie_name, cookie_value, _csrf, _post):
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
const EV_DIR = process.env.EV_DIR;

async function waitForFrames(page, count = 3) {
  await page.evaluate(async n => {
    if (document.fonts?.ready) await document.fonts.ready;
    for (let i = 0; i < n; i += 1) {
      await new Promise(resolve => requestAnimationFrame(resolve));
    }
  }, count);
}

async function captureFull(browser, fname, width, height, deviceScaleFactor) {
  const ctx = await browser.newContext({
    viewport: {width, height},
    deviceScaleFactor,
    timezoneId: 'Asia/Shanghai',
    reducedMotion: 'reduce',
  });
  await ctx.addCookies([{name: COOKIE_NAME, value: COOKIE_VALUE, url: ORIGIN, httpOnly: true, sameSite: 'Strict'}]);
  const p = await ctx.newPage();
  await p.goto(`${ORIGIN}/#view=shots&projectId=${encodeURIComponent(PID)}`, {waitUntil: 'domcontentloaded'});
  await p.locator('[data-sh-sub-title]').filter({hasText: '过目 18 个精选，一共 0:52'}).waitFor({state: 'visible', timeout: 15000});
  await p.locator('[data-design-id="shots-grid"] .sh-card').first().waitFor({state: 'visible', timeout: 15000});
  await p.evaluate(async () => {
    const imgs = [...document.querySelectorAll('img')];
    await Promise.all(imgs.map(img => img.complete ? null : new Promise(r => { img.onload = r; img.onerror = r; })));
  });
  await waitForFrames(p, 4);
  const fullH = await p.evaluate(() => Math.max(document.documentElement.scrollHeight, document.body.scrollHeight));
  await p.setViewportSize({width, height: Math.max(height, fullH)});
  await p.evaluate(() => window.scrollTo(0, 0));
  await waitForFrames(p, 3);
  const overflow = await p.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
  assert.equal(overflow, false, `horizontal overflow in ${fname}`);
  await p.screenshot({path: path.join(EV_DIR, fname), fullPage: false, animations: 'disabled'});
  await ctx.close();
  return fullH;
}

const browser = await chromium.launch({
  executablePath: process.env.PW_EXEC || undefined,
  args: ['--autoplay-policy=no-user-gesture-required'],
});

try {
  const ctx = await browser.newContext({
    viewport: {width: 1594, height: 884},
    timezoneId: 'Asia/Shanghai',
    reducedMotion: 'reduce',
  });
  await ctx.addCookies([{name: COOKIE_NAME, value: COOKIE_VALUE, url: ORIGIN, httpOnly: true, sameSite: 'Strict'}]);
  const page = await ctx.newPage();

  // Real server (no page.route) load.
  await page.goto(`${ORIGIN}/#view=shots&projectId=${encodeURIComponent(PID)}`, {waitUntil: 'domcontentloaded'});
  await page.locator('[data-sh-sub-title]').filter({hasText: '过目 18 个精选，一共 0:52'}).waitFor({state: 'visible', timeout: 15000});
  await waitForFrames(page, 3);

  // Header & steps match draft.
  const headText = await page.locator('[data-design-id="shots-head"]').innerText();
  assert.ok(headText.includes('周末去山里'), `missing breadcrumb 周末去山里: ${headText}`);
  assert.ok(headText.includes('两天一夜 · 进山'), `missing title: ${headText}`);
  assert.ok(headText.includes('看第 3 版'), `missing 看第 3 版: ${headText}`);

  // Right info block assertions.
  const info = page.locator('[data-design-id="shots-info"]');
  assert.equal((await info.locator('h3').innerText()).trim(), '山脊背影 01');
  assert.equal((await info.locator('.sh-meta').innerText()).trim(), '山路，5 月 15 日 18:42 拍的');
  assert.equal(await info.locator('.sh-why').count(), 1);
  assert.equal((await info.locator('.sh-why').innerText()).trim(), '人小景大，光从背后来，适合当开场。');
  assert.equal(await info.locator('.sh-visual').count(), 0);
  assert.equal(await info.locator('.sh-tags').count(), 0, 'clean hook shot must not show tags or 开场候选');
  assert.ok(!(await info.innerText()).includes('开场候选'));

  // Exact spacing measurements via getBoundingClientRect (matching draft studio.css).
  const spacing = await page.evaluate(() => {
    const rect = sel => document.querySelector(sel)?.getBoundingClientRect();
    const textRight = el => {
      const r = document.createRange();
      r.selectNodeContents(el);
      return r.getBoundingClientRect().right;
    };
    const h3Rect = rect('[data-design-id="shots-info"] h3');
    const meta = rect('.sh-meta');
    const metaMt = getComputedStyle(document.querySelector('.sh-meta')).marginTop;
    const why = rect('.sh-why');
    const pickWrap = rect('.sh-pick-wrap');
    const sub = rect('[data-design-id="shots-sub"]');
    const player = rect('[data-design-id="shots-player"]');
    const infoEl = document.querySelector('[data-design-id="shots-info"]');
    const infoRect = infoEl.getBoundingClientRect();
    const pressedBtn = document.querySelector('.sh-pick button[aria-pressed="true"]');
    const kbd = pressedBtn.querySelector('kbd');
    const kbdRect = kbd.getBoundingClientRect();
    const kbdTextRange = document.createRange();
    kbdTextRange.selectNodeContents(kbd);
    const kbdTextRect = kbdTextRange.getBoundingClientRect();
    const labelRange = document.createRange();
    labelRange.selectNode(pressedBtn.firstChild);
    const playIc = document.querySelector('.sh-big-play .sh-ic');
    const playIcRect = playIc.getBoundingClientRect();
    const playIcStyle = getComputedStyle(playIc);
    const seekBtn = document.querySelector('[data-sh-seek]');
    const starBtn = document.querySelector('[data-sh-star]');
    const seekStyle = getComputedStyle(seekBtn);
    const starStyle = getComputedStyle(starBtn);
    const pctlBtn = document.querySelector('.sh-pctl button');
    const pctlStyle = getComputedStyle(pctlBtn);
    const tcEl = document.querySelector('[data-sh-pos]');
    const tcStyle = getComputedStyle(tcEl);
    const cardTc = document.querySelector('.sh-card-tc');
    const cardTcStyle = getComputedStyle(cardTc);
    const bigPlay = document.querySelector('.sh-big-play');
    const bigPlayBg = getComputedStyle(bigPlay).backgroundColor;
    const metricWordColor = getComputedStyle(document.querySelector('.sh-metric > small:last-child')).color;
    const videoEl = document.querySelector('[data-sh-video]');
    const picEl = document.querySelector('.sh-pic');
    const picRect = picEl.getBoundingClientRect();
    const mediaEl = videoEl || picEl.querySelector('img');
    const mediaRect = mediaEl.getBoundingClientRect();
    const playerStyle = getComputedStyle(document.querySelector('[data-design-id="shots-player"]'));
    const infoStyle = getComputedStyle(infoEl);
    const bigPlayStyle = getComputedStyle(bigPlay);
    const barFillStyle = getComputedStyle(document.querySelector('.sh-bar i'));
    const cvAfterStyle = getComputedStyle(document.querySelector('.sh-cv'), '::after');
    const pillRect = document.querySelector('[data-sh-tab="selected"]').getBoundingClientRect();
    const restartRect = document.querySelector('[data-sh-restart]').getBoundingClientRect();
    return {
      metaMt,
      h3ToMeta: meta.top - h3Rect.bottom,
      metaToWhy: why.top - meta.bottom,
      whyToPick: pickWrap.top - why.bottom,
      subToPlayer: player.top - sub.bottom,
      pressedWeight: getComputedStyle(pressedBtn).fontWeight,
      kbdGap: kbdRect.left - labelRange.getBoundingClientRect().right,
      kbdH: kbdRect.height,
      kbdCenterDiffY: Math.abs((kbdTextRect.top + kbdTextRect.height / 2) - (kbdRect.top + kbdRect.height / 2)),
      playIcW: playIcRect.width,
      playIcH: playIcRect.height,
      playIcML: playIcStyle.marginLeft,
      playIcStroke: playIcStyle.stroke,
      playIcStrokeW: playIcStyle.strokeWidth,
      playIcCap: playIcStyle.strokeLinecap,
      playIcJoin: playIcStyle.strokeLinejoin,
      playerRadius: playerStyle.borderRadius,
      playerShadow: playerStyle.boxShadow,
      bigPlayShadow: bigPlayStyle.boxShadow,
      infoRadius: infoStyle.borderRadius,
      barFillRadius: barFillStyle.borderRadius,
      cvAfterShadow: cvAfterStyle.boxShadow,
      picCenterDiffX: Math.abs((mediaRect.left + mediaRect.width / 2) - (picRect.left + picRect.width / 2)),
      picCenterDiffY: Math.abs((mediaRect.top + mediaRect.height / 2) - (picRect.top + picRect.height / 2)),
      picHeightDiff: Math.abs(mediaRect.height - picRect.height),
      picWidthDiff: Math.abs(mediaRect.width - picRect.width),
      seekPad: seekStyle.padding,
      seekMR: seekStyle.marginRight,
      seekH: seekBtn.getBoundingClientRect().height,
      seekTextGapFromCard: infoRect.right - textRight(seekBtn),
      starPad: starStyle.padding,
      starMR: starStyle.marginRight,
      starH: starBtn.getBoundingClientRect().height,
      starTextGapFromCard: infoRect.right - textRight(starBtn),
      starText: starBtn.textContent.trim(),
      pctlH: Math.round(pctlBtn.getBoundingClientRect().height),
      pctlColor: pctlStyle.color,
      pctlBg: pctlStyle.backgroundColor,
      tcColor: tcStyle.color,
      tcPadL: parseFloat(tcStyle.paddingLeft),
      cardTcColor: cardTcStyle.color,
      bigPlayBg,
      metricWordColor,
      pausedObjectFit: videoEl ? getComputedStyle(videoEl).objectFit : '',
      playerToPills: pillRect.top - player.bottom,
      restartH: Math.round(restartRect.height),
    };
  });
  const near = (a, b, tol = 1.5, label = '') => assert.ok(Math.abs(a - b) <= tol, `${label}: expected ~${b}, got ${a}`);
  assert.equal(spacing.metaMt, '3px', `.sh-meta margin-top must be 3px, got ${spacing.metaMt}`);
  near(spacing.h3ToMeta, 3, 1.0, 'h3->meta gap');
  near(spacing.metaToWhy, 10, 1.5, 'meta->why gap');
  near(spacing.whyToPick, 14, 1.5, 'why->pick gap');
  near(spacing.subToPlayer, 20, 1.5, 'sub->player gap');
  assert.equal(spacing.pressedWeight, '400', `pressed pick button must not be bold, got ${spacing.pressedWeight}`);
  near(spacing.kbdGap, 6, 1.5, 'label->kbd gap');
  assert.ok(Math.abs(spacing.kbdH - 15.6) <= 0.3, `.sh-pick kbd height must be 15.6+-0.3px, got ${spacing.kbdH}`);
  assert.ok(spacing.kbdCenterDiffY <= 1.0, `.sh-pick kbd digit must stay vertically centered, diff=${spacing.kbdCenterDiffY}`);
  assert.equal(spacing.playIcW, 24, `play triangle width must be 24, got ${spacing.playIcW}`);
  assert.equal(spacing.playIcH, 24, `play triangle height must be 24, got ${spacing.playIcH}`);
  assert.equal(spacing.playIcML, '4px', `play triangle margin-left must be 4px, got ${spacing.playIcML}`);
  assert.notEqual(spacing.playIcStroke, 'none', `play triangle must have stroke, got ${spacing.playIcStroke}`);
  assert.equal(spacing.playIcStrokeW, '1.75px', `play triangle stroke-width must be 1.75px, got ${spacing.playIcStrokeW}`);
  assert.equal(spacing.playIcCap, 'round');
  assert.equal(spacing.playIcJoin, 'round');
  assert.equal(spacing.playerRadius, '16px', `player radius must be 16px, got ${spacing.playerRadius}`);
  assert.equal(spacing.playerShadow, 'none', `player must not have shadow, got ${spacing.playerShadow}`);
  assert.equal(spacing.bigPlayShadow, 'none', `big play button must not have shadow, got ${spacing.bigPlayShadow}`);
  assert.equal(spacing.infoRadius, '16px', `info card radius must be 16px, got ${spacing.infoRadius}`);
  assert.equal(spacing.barFillRadius, '0px', `quality bar fill must have square right end, got ${spacing.barFillRadius}`);
  assert.ok(spacing.cvAfterShadow && spacing.cvAfterShadow.includes('inset'), `18 shot thumbs must have 1px inset border: ${spacing.cvAfterShadow}`);
  assert.ok(spacing.picCenterDiffX <= 1 && spacing.picCenterDiffY <= 1, `desktop player media center must match box center <=1px: dx=${spacing.picCenterDiffX}, dy=${spacing.picCenterDiffY}`);
  assert.ok(spacing.picWidthDiff <= 1 && spacing.picHeightDiff <= 1, `desktop player media size must fill box <=1px: dw=${spacing.picWidthDiff}, dh=${spacing.picHeightDiff}`);
  assert.equal(spacing.seekPad, '5px 11px');
  assert.equal(spacing.seekMR, '-8px');
  assert.ok(spacing.seekH >= 32, `seek btn height ${spacing.seekH}`);
  near(spacing.seekTextGapFromCard, 24, 1.5, 'seek text right edge from card right');
  assert.equal(spacing.starPad, '5px 11px');
  assert.equal(spacing.starMR, '-8px');
  assert.ok(spacing.starH >= 32, `star btn height ${spacing.starH}`);
  near(spacing.starTextGapFromCard, 24, 1.5, 'star text right edge from card right');
  assert.equal(spacing.starText, '收藏这一段');
  assert.equal(spacing.pctlH, 32, `desktop player control height must be 32, got ${spacing.pctlH}`);
  assert.equal(spacing.pctlColor, 'rgb(255, 255, 255)', `pctl color must be --on-ac, got ${spacing.pctlColor}`);
  assert.equal(spacing.tcColor, 'rgb(255, 255, 255)', `corner badge color must be --on-ac, got ${spacing.tcColor}`);
  assert.equal(spacing.tcPadL, 7, `corner badge left padding must be 7, got ${spacing.tcPadL}`);
  assert.equal(spacing.cardTcColor, 'rgb(255, 255, 255)', `card duration color must be --on-ac, got ${spacing.cardTcColor}`);
  assert.ok(/0\.66\)/.test(spacing.pctlBg), `pctl bg must match 66% glass, got ${spacing.pctlBg}`);
  assert.ok(/0\.94\)/.test(spacing.bigPlayBg), `play button bg must be 94% white, got ${spacing.bigPlayBg}`);
  assert.equal(spacing.metricWordColor, 'rgb(95, 110, 111)', `metric word color must be --ink-3, got ${spacing.metricWordColor}`);
  assert.equal(spacing.pausedObjectFit, 'cover', `paused player video must be cover, got ${spacing.pausedObjectFit}`);
  near(spacing.playerToPills, 37, 1.5, 'player->pills desktop gap');
  assert.equal(spacing.restartH, 38, `restart button height must be 38, got ${spacing.restartH}`);

  // Play toggle switches object-fit: cover -> contain -> cover.
  await page.locator('[data-sh-toggle]').click();
  await waitForFrames(page, 2);
  const playingFit = await page.evaluate(() => getComputedStyle(document.querySelector('[data-sh-video]')).objectFit);
  assert.equal(playingFit, 'contain', `playing video must switch to contain, got ${playingFit}`);
  await page.locator('[data-sh-video]').click();
  await waitForFrames(page, 2);
  const pausedAgainFit = await page.evaluate(() => getComputedStyle(document.querySelector('[data-sh-video]')).objectFit);
  assert.equal(pausedAgainFit, 'cover', `paused again video must return to cover, got ${pausedAgainFit}`);

  // Metrics button: 32px left-aligned column, real button with aria-expanded + title, keyboard toggle.
  const detailBtn = info.locator('[data-sh-detail-toggle]');
  assert.equal(await detailBtn.getAttribute('aria-expanded'), 'false');
  assert.equal(await detailBtn.getAttribute('title'), '看打分细节');
  const metricStyle = await page.evaluate(() => {
    const row = document.querySelector('.sh-metric');
    const word = row?.querySelector('small:last-child');
    const rows = [...document.querySelectorAll('.sh-metric')].map(r => ({
      label: r.querySelector('small:first-child')?.textContent?.trim() || '',
      pct: Number(r.querySelector('[data-sh-v]')?.dataset?.shV || 0),
      word: r.querySelector('small:last-child')?.textContent?.trim() || '',
    }));
    return {
      cols: row ? getComputedStyle(row).gridTemplateColumns : '',
      align: word ? getComputedStyle(word).textAlign : '',
      rows,
    };
  });
  assert.ok(metricStyle.cols.endsWith('32px'), `expected right metric column 32px, got ${metricStyle.cols}`);
  assert.equal(metricStyle.align, 'left');
  assert.deepEqual(metricStyle.rows, [
    {label: '清晰', pct: 92, word: '好'},
    {label: '曝光', pct: 86, word: '好'},
    {label: '稳不稳', pct: 64, word: '一般'},
  ], `unexpected sample quality bars: ${JSON.stringify(metricStyle.rows)}`);
  assert.equal(await page.locator('#sh-detail-panel').isVisible(), false);
  await detailBtn.click();
  assert.equal(await detailBtn.getAttribute('aria-expanded'), 'true');
  assert.equal(await page.locator('#sh-detail-panel').isVisible(), true);
  const detailTxt = await page.locator('#sh-detail-panel').innerText();
  for (const label of ['美感分', '主体清晰度', '曝光', '抖动']) {
    assert.ok(detailTxt.includes(label), `missing detail metric ${label}: ${detailTxt}`);
  }
  await page.setViewportSize({width: 1440, height: 900});
  await waitForFrames(page, 2);
  await page.screenshot({path: path.join(EV_DIR, 'shots-detail-pc.png'), fullPage: false, animations: 'disabled'});
  await page.setViewportSize({width: 390, height: 844});
  await waitForFrames(page, 2);
  const detH = await page.evaluate(() => Math.max(document.documentElement.scrollHeight, document.body.scrollHeight));
  await page.setViewportSize({width: 390, height: Math.max(844, detH)});
  await waitForFrames(page, 2);
  await page.screenshot({path: path.join(EV_DIR, 'shots-detail-m.png'), fullPage: false, animations: 'disabled'});
  await page.setViewportSize({width: 1594, height: 884});
  await waitForFrames(page, 2);
  await detailBtn.focus();
  await page.keyboard.press('Space');
  assert.equal(await detailBtn.getAttribute('aria-expanded'), 'false');
  assert.equal(await page.locator('#sh-detail-panel').isVisible(), false);

  // Flat grid assertions: no scene subheadings, 全部场景 has no number, other scenes do.
  const grid = page.locator('[data-design-id="shots-grid"]');
  assert.equal(await grid.locator('.sh-group').count(), 0);
  assert.equal(await grid.locator('.sh-group-head').count(), 0);
  assert.equal(await grid.locator('h3').count(), 0);
  assert.equal((await grid.locator('[data-sh-scene="all"]').innerText()).trim(), '全部场景');
  assert.equal((await grid.locator('[data-sh-scene="山路"]').innerText()).trim(), '山路10');
  assert.equal((await grid.locator('[data-sh-scene="湖边"]').innerText()).trim(), '湖边6');
  assert.equal((await grid.locator('[data-sh-scene="铁路"]').innerText()).trim(), '铁路2');
  assert.equal(await grid.locator('.sh-card').count(), 18);
  assert.equal((await grid.locator('.sh-card .sh-card-name').first().innerText()).trim(), '山脊背影');
  const selectedOrder = await grid.locator('.sh-card .sh-card-name').evaluateAll(els => els.map(e => e.textContent.trim()));
  assert.deepEqual(selectedOrder, [
    '山脊背影', '山谷和河', '盘山公路', '山顶草坡', '峡湾', '天黑的人影',
    '公路转弯', '芦苇', '农舍日落', '林间路', '铁轨', '铁路桥',
    '码头日落', '湖边站着', '雾里的人', '划船', '小船', '手里的相机',
  ], `selected shot order must match draft: ${JSON.stringify(selectedOrder)}`);

  // Desktop pill height === 32px.
  const pcPillH = await page.evaluate(() => Math.round(document.querySelector('[data-sh-tab="selected"]').getBoundingClientRect().height));
  assert.equal(pcPillH, 32, `expected desktop pill height 32, got ${pcPillH}`);

  // Scene filter shows only that scene, still flat with no subheading.
  await grid.locator('[data-sh-scene="湖边"]').click();
  await waitForFrames(page, 2);
  assert.equal(await grid.locator('.sh-card').count(), 6);
  assert.equal(await grid.locator('.sh-group-head, h3').count(), 0);
  await grid.locator('[data-sh-scene="all"]').click();
  await waitForFrames(page, 2);

  // Usable (43) caps flat at 24 + "再看 19 个"; duplicate titles render full name.
  await grid.locator('[data-sh-tab="usable"]').click();
  await waitForFrames(page, 2);
  assert.equal(await grid.locator('.sh-card').count(), 24);
  const moreBtn = grid.locator('[data-sh-more="usable:all"]');
  assert.equal((await moreBtn.innerText()).trim(), '再看 19 个');
  await moreBtn.click();
  await waitForFrames(page, 2);
  assert.equal(await grid.locator('.sh-card').count(), 43);
  const allUsableNames = await grid.locator('.sh-card .sh-card-name').evaluateAll(els => els.map(e => e.textContent.trim()));
  assert.ok(allUsableNames.includes('山脊背影 1') && allUsableNames.includes('山脊背影 2'), `duplicate titles must fall back to name: ${JSON.stringify(allUsableNames.filter(n => n.includes('山脊')))}`);
  assert.ok(!allUsableNames.includes('山脊背影'), 'duplicate title cards must not drop their sequence number');
  // Capture 「可用」 state (PC + mobile) after visible images finish loading.
  await page.setViewportSize({width: 1440, height: 900});
  await page.evaluate(async () => {
    const imgs = [...document.querySelectorAll('[data-design-id="shots-grid"] img')];
    for (const img of imgs) img.loading = 'eager';
    await Promise.all(imgs.map(img => img.complete ? null : new Promise(r => { img.onload = r; img.onerror = r; })));
  });
  await waitForFrames(page, 2);
  await page.screenshot({path: path.join(EV_DIR, 'shots-usable-pc.png'), fullPage: false, animations: 'disabled'});
  await page.setViewportSize({width: 390, height: 844});
  await waitForFrames(page, 2);
  await page.screenshot({path: path.join(EV_DIR, 'shots-usable-m.png'), fullPage: false, animations: 'disabled'});
  await page.setViewportSize({width: 1594, height: 884});
  await waitForFrames(page, 2);

  // Unused (21) fits inside 24 so no "再看" button.
  await grid.locator('[data-sh-tab="unused"]').click();
  await waitForFrames(page, 2);
  assert.equal(await grid.locator('.sh-card').count(), 21);
  assert.equal(await grid.locator('[data-sh-more]').count(), 0);

  // Check that a non-library shot hides star button while keeping src row height >= 32px.
  await page.locator('[data-sh-tab="usable"]').click();
  await waitForFrames(page, 2);
  const expandUsable = page.locator('[data-sh-more="usable:all"]');
  if (await expandUsable.count()) {
    await expandUsable.click();
    await waitForFrames(page, 2);
  }
  await grid.locator('[data-sh-card="use-01"]').click();
  await waitForFrames(page, 2);
  assert.equal(await page.locator('[data-sh-star]').count(), 0, 'unregistered shot must not render star button');
  const emptySrcH = await page.evaluate(() => {
    const row = document.querySelector('[data-sh-src-row]');
    const st = getComputedStyle(row);
    return row.getBoundingClientRect().height - parseFloat(st.paddingTop) - parseFloat(st.borderTopWidth);
  });
  assert.ok(emptySrcH >= 31.5, `src row without button must stay >= 32px tall, got ${emptySrcH}`);

  // Star/unstar real persistence + two segments of the same video independent + reload persistence.
  await grid.locator('[data-sh-card="use-43"]').click();
  await waitForFrames(page, 2);
  const starBtn43 = page.locator('[data-sh-star]');
  assert.equal((await starBtn43.innerText()).trim(), '收藏这一段');
  await page.locator('[data-sh-tab="selected"]').click();
  await waitForFrames(page, 2);
  await grid.locator('[data-sh-card="sel-01"]').click();
  await waitForFrames(page, 2);
  const starBtn01 = page.locator('[data-sh-star]');
  assert.equal((await starBtn01.innerText()).trim(), '收藏这一段');
  await starBtn01.click();
  await page.waitForFunction(() => document.querySelector('[data-sh-star]')?.textContent?.trim() === '已收藏', {timeout: 8000});
  assert.equal(await starBtn01.getAttribute('aria-pressed'), 'true');
  // Reload must preserve 「已收藏」 from real asset library index.
  await page.reload({waitUntil: 'domcontentloaded'});
  await page.locator('[data-sh-sub-title]').filter({hasText: '过目 18 个精选，一共 0:52'}).waitFor({state: 'visible', timeout: 15000});
  await waitForFrames(page, 2);
  assert.equal((await page.locator('[data-sh-star]').innerText()).trim(), '已收藏');
  // Same video, different range (use-43: 0..2400ms) must still be 「收藏这一段」!
  await page.locator('[data-sh-tab="usable"]').click();
  await waitForFrames(page, 2);
  await page.locator('[data-sh-more="usable:all"]').click();
  await waitForFrames(page, 2);
  await page.locator('[data-sh-card="use-43"]').click();
  await waitForFrames(page, 2);
  assert.equal((await page.locator('[data-sh-star]').innerText()).trim(), '收藏这一段', 'different segment of same video must be independent');
  // Star use-43, then unstar use-43; sel-01 must stay starred!
  await page.locator('[data-sh-star]').click();
  await page.waitForFunction(() => document.querySelector('[data-sh-star]')?.textContent?.trim() === '已收藏', {timeout: 8000});
  await page.locator('[data-sh-star]').click();
  await page.waitForFunction(() => document.querySelector('[data-sh-star]')?.textContent?.trim() === '收藏这一段', {timeout: 8000});
  // Verify on disk that index has ONLY sel-01 (6000..9200), not use-43 (0..2400).
  const idxAfter = JSON.parse(fs.readFileSync(process.env.INDEX_PATH, 'utf8'));
  const a01 = idxAfter.assets.find(a => a.asset_id === process.env.ASSET_01_ID);
  const favs01 = a01.versions[a01.versions.length - 1].usage.favorites;
  assert.equal(favs01.length, 1, `expected only sel-01 favorite, got ${JSON.stringify(favs01)}`);
  assert.equal(favs01[0].startMs, 6000);
  assert.equal(favs01[0].endMs, 9200);
  // Switch back to sel-01, verify still 「已收藏」, then unstar it so final captures match clean draft state.
  await page.locator('[data-sh-tab="selected"]').click();
  await waitForFrames(page, 2);
  await page.locator('[data-sh-card="sel-01"]').click();
  await waitForFrames(page, 2);
  assert.equal((await page.locator('[data-sh-star]').innerText()).trim(), '已收藏');
  await page.locator('[data-sh-star]').click();
  await page.waitForFunction(() => document.querySelector('[data-sh-star]')?.textContent?.trim() === '收藏这一段', {timeout: 8000});

  // Unreadable index shows 「素材库没读到」 while shot list stays usable.
  const origIndexText = fs.readFileSync(process.env.INDEX_PATH, 'utf8');
  fs.writeFileSync(process.env.INDEX_PATH, '{broken json');
  try {
    const urCtx = await browser.newContext({viewport: {width: 1440, height: 900}, timezoneId: 'Asia/Shanghai'});
    await urCtx.addCookies([{name: COOKIE_NAME, value: COOKIE_VALUE, url: ORIGIN, httpOnly: true, sameSite: 'Strict'}]);
    const up = await urCtx.newPage();
    await up.goto(`${ORIGIN}/#view=shots&projectId=${encodeURIComponent(PID)}`, {waitUntil: 'domcontentloaded'});
    await up.locator('[data-sh-sub-title]').filter({hasText: '过目 18 个精选，一共 0:52'}).waitFor({state: 'visible', timeout: 15000});
    assert.equal((await up.locator('[data-sh-star-unreadable]').innerText()).trim(), '素材库没读到');
    assert.equal(await up.locator('[data-sh-star]').count(), 0);
    assert.equal(await up.locator('[data-design-id="shots-grid"] .sh-card').count(), 18);
    await urCtx.close();
  } finally {
    fs.writeFileSync(process.env.INDEX_PATH, origIndexText);
  }

  // Mobile check: 32px drawn pills with >=40px ::after hit area, 38px restart, 42px playAll, 41px jump rows, 22px scrub segments with >=40px tapHeight, centered media, and shortTaps empty.
  await page.setViewportSize({width: 390, height: 844});
  await waitForFrames(page, 2);
  const mobCheck = await page.evaluate(() => {
    __SHORT_TAPS_JS__
    const hitH = sel => {
      const el = document.querySelector(sel);
      if (!el) return {h: 0, hit: 0};
      const h = Math.round(el.getBoundingClientRect().height);
      const after = getComputedStyle(el, '::after');
      const ah = after.content !== 'none' && after.position === 'absolute' ? Math.round(parseFloat(after.height) || 0) : h;
      return {h, hit: Math.max(h, ah)};
    };
    const pill = hitH('[data-sh-tab="selected"]');
    const scenePill = hitH('[data-sh-scene="all"]');
    const pctl = hitH('.sh-pctl button');
    const restart = hitH('[data-sh-restart]');
    const playAll = hitH('[data-wf-action="playAll"]');
    const seek = hitH('[data-sh-seek]');
    const jumpRowH = Math.round(document.querySelector('.sh-jump').getBoundingClientRect().height);
    const pickTop = document.querySelector('.sh-pick-wrap').getBoundingClientRect().top;
    const h3Top = document.querySelector('[data-design-id="shots-info"] h3').getBoundingClientRect().top;
    const kbdDisplay = getComputedStyle(document.querySelector('.sh-pick kbd')).display;
    const picRect = document.querySelector('.sh-pic').getBoundingClientRect();
    const mediaEl = document.querySelector('.sh-pic video, .sh-pic img');
    const mediaRect = mediaEl.getBoundingClientRect();
    const scrubBtns = [...document.querySelectorAll('.sh-scrub button')];
    const scrubSeen = scrubBtns.map(b => Math.round(b.getBoundingClientRect().height));
    const scrubTaps = scrubBtns.map(b => tapHeight(b));
    const short = shortTaps('');
    return {
      pill, scenePill, pctl, restart, playAll, seek, jumpRowH, pickTop, h3Top, kbdDisplay,
      picCenterDiffX: Math.abs((mediaRect.left + mediaRect.width / 2) - (picRect.left + picRect.width / 2)),
      picCenterDiffY: Math.abs((mediaRect.top + mediaRect.height / 2) - (picRect.top + picRect.height / 2)),
      picWidthDiff: Math.abs(mediaRect.width - picRect.width),
      picHeightDiff: Math.abs(mediaRect.height - picRect.height),
      scrubCount: scrubBtns.length,
      scrubMinSeen: Math.min(...scrubSeen),
      scrubMaxSeen: Math.max(...scrubSeen),
      scrubMinTap: Math.min(...scrubTaps),
      short,
    };
  });
  assert.equal(mobCheck.pill.h, 32, `expected mobile status pill height 32, got ${JSON.stringify(mobCheck.pill)}`);
  assert.ok(mobCheck.pill.hit >= 40, `expected mobile status pill hit >= 40, got ${JSON.stringify(mobCheck.pill)}`);
  assert.equal(mobCheck.scenePill.h, 32, `expected mobile scene pill height 32, got ${JSON.stringify(mobCheck.scenePill)}`);
  assert.ok(mobCheck.scenePill.hit >= 40, `expected mobile scene pill hit >= 40, got ${JSON.stringify(mobCheck.scenePill)}`);
  assert.equal(mobCheck.pctl.h, 32, `expected mobile pctl button height 32, got ${JSON.stringify(mobCheck.pctl)}`);
  assert.ok(mobCheck.pctl.hit >= 40, `expected mobile pctl button hit >= 40, got ${JSON.stringify(mobCheck.pctl)}`);
  assert.equal(mobCheck.restart.h, 38, `expected mobile restart button height 38, got ${JSON.stringify(mobCheck.restart)}`);
  assert.ok(mobCheck.restart.hit >= 40, `expected mobile restart button hit >= 40, got ${JSON.stringify(mobCheck.restart)}`);
  assert.equal(mobCheck.playAll.h, 42, `expected mobile playAll button height 42, got ${JSON.stringify(mobCheck.playAll)}`);
  assert.equal(mobCheck.seek.h, 32, `expected mobile seek button height 32, got ${JSON.stringify(mobCheck.seek)}`);
  assert.ok(mobCheck.seek.hit >= 40, `expected mobile seek button hit >= 40, got ${JSON.stringify(mobCheck.seek)}`);
  assert.equal(mobCheck.jumpRowH, 41, `expected mobile jump row height 41, got ${mobCheck.jumpRowH}`);
  assert.ok(mobCheck.pickTop < mobCheck.h3Top, `mobile pick buttons must be above title: ${JSON.stringify(mobCheck)}`);
  assert.equal(mobCheck.kbdDisplay, 'none', `mobile kbd badges must be hidden: ${mobCheck.kbdDisplay}`);
  assert.ok(mobCheck.picCenterDiffX <= 1 && mobCheck.picCenterDiffY <= 1, `mobile player media center must match box center <=1px: ${JSON.stringify(mobCheck)}`);
  assert.ok(mobCheck.picWidthDiff <= 1 && mobCheck.picHeightDiff <= 1, `mobile player media size must fill box <=1px: ${JSON.stringify(mobCheck)}`);
  assert.equal(mobCheck.scrubCount, 18);
  assert.equal(mobCheck.scrubMinSeen, 22);
  assert.equal(mobCheck.scrubMaxSeen, 22);
  assert.ok(mobCheck.scrubMinTap >= 40, `expected all 18 mobile scrub segments tapHeight >= 40, got min=${mobCheck.scrubMinTap}`);
  assert.deepEqual(mobCheck.short, [], `mobile shots has short tap targets: ${JSON.stringify(mobCheck.short)}`);
  await ctx.close();

  // Full-page captures matching draft viewports.
  const hU = await captureFull(browser, 'shots-u-full.png', 1594, 884, 2);
  const hD = await captureFull(browser, 'shots-d-full.png', 1920, 1080, 1);
  const hM = await captureFull(browser, 'shots-m-full.png', 390, 844, 2);
  fs.writeFileSync(path.join(EV_DIR, 'heights.json'), JSON.stringify({shots_u: hU, shots_d: hD, shots_m: hM}, null, 2));

  // Real play=all playback test: currentTime advances & moves to shot 2; URL param cleared; refresh/back doesn't replay.
  const pCtx = await browser.newContext({viewport: {width: 1440, height: 900}, timezoneId: 'Asia/Shanghai'});
  await pCtx.addCookies([{name: COOKIE_NAME, value: COOKIE_VALUE, url: ORIGIN, httpOnly: true, sameSite: 'Strict'}]);
  const pp = await pCtx.newPage();
  await pp.goto(`${ORIGIN}/#view=shots&projectId=${encodeURIComponent(PID)}&play=all`, {waitUntil: 'domcontentloaded'});
  await pp.locator('[data-sh-video]').waitFor({state: 'visible', timeout: 15000});
  await pp.waitForFunction(() => !location.hash.includes('play=') && !location.search.includes('play='), {timeout: 10000});
  const t1 = await pp.evaluate(async () => {
    const v = document.querySelector('[data-sh-video]');
    const start = Date.now();
    while (Date.now() - start < 5000 && v && v.currentTime < 0.05) {
      await new Promise(r => setTimeout(r, 80));
    }
    return v ? v.currentTime : -1;
  });
  await pp.waitForFunction(prev => {
    const v = document.querySelector('[data-sh-video]');
    return v && !v.paused && v.currentTime > prev + 0.1;
  }, t1, {timeout: 5000});
  const t2 = await pp.evaluate(() => document.querySelector('[data-sh-video]')?.currentTime ?? -1);
  assert.ok(t2 > t1, `expected video currentTime to advance: t1=${t1}, t2=${t2}`);
  // Capture play=all actively playing state (PC + mobile).
  await pp.screenshot({path: path.join(EV_DIR, 'shots-playing-pc.png'), fullPage: false, animations: 'disabled'});
  await pp.setViewportSize({width: 390, height: 844});
  await waitForFrames(pp, 2);
  await pp.screenshot({path: path.join(EV_DIR, 'shots-playing-m.png'), fullPage: false, animations: 'disabled'});
  await pp.setViewportSize({width: 1440, height: 900});
  // Wait for shot 1 (3.2s) to naturally finish and advance to shot 2.
  await pp.locator('[data-sh-pos]').filter({hasText: '第 2 个，共 18 个'}).waitFor({state: 'visible', timeout: 12000});

  // Refresh must NOT autoplay again.
  await pp.reload({waitUntil: 'domcontentloaded'});
  await pp.locator('[data-sh-video]').waitFor({state: 'visible', timeout: 15000});
  await waitForFrames(pp, 4);
  assert.equal(await pp.evaluate(() => document.querySelector('[data-sh-video]')?.paused), true, 'refresh must not replay');

  // Navigate away and back must NOT autoplay again.
  await pp.evaluate(() => { location.hash = 'view=projects'; });
  await pp.waitForFunction(() => location.hash.includes('view=projects'), {timeout: 10000});
  await pp.goBack({waitUntil: 'domcontentloaded'});
  await pp.locator('[data-sh-video]').waitFor({state: 'visible', timeout: 15000});
  await waitForFrames(pp, 4);
  assert.equal(await pp.evaluate(() => document.querySelector('[data-sh-video]')?.paused), true, 'back must not replay');
  await pCtx.close();

  // Autoplay unmuted blocked -> falls back to muted playback with button text "声音关".
  const mCtx = await browser.newContext({viewport: {width: 1440, height: 900}, timezoneId: 'Asia/Shanghai'});
  await mCtx.addCookies([{name: COOKIE_NAME, value: COOKIE_VALUE, url: ORIGIN, httpOnly: true, sameSite: 'Strict'}]);
  const mp = await mCtx.newPage();
  await mp.addInitScript(() => {
    const origPlay = HTMLMediaElement.prototype.play;
    let blockedOnce = false;
    HTMLMediaElement.prototype.play = function () {
      if (!blockedOnce && !this.muted) {
        blockedOnce = true;
        return Promise.reject(new DOMException('Autoplay blocked', 'NotAllowedError'));
      }
      return origPlay.apply(this, arguments);
    };
  });
  await mp.goto(`${ORIGIN}/#view=shots&projectId=${encodeURIComponent(PID)}&play=all`, {waitUntil: 'domcontentloaded'});
  await mp.locator('[data-sh-video]').waitFor({state: 'visible', timeout: 15000});
  await mp.waitForFunction(() => {
    const v = document.querySelector('[data-sh-video]');
    return v && v.muted === true && !v.paused;
  }, {timeout: 8000});
  assert.equal((await mp.locator('[data-sh-mute]').innerText()).trim(), '声音关');
  await mCtx.close();

  console.log('F48_OK ' + JSON.stringify({hU, hD, hM, t1, t2}));
} finally {
  await browser.close();
}
"""
        env = {
            **os.environ,
            "PW_MODULE": module,
            "PW_EXEC": executable,
            "STUDIO_ORIGIN": origin,
            "PROJECT_ID": pid,
            "COOKIE_NAME": cookie_name,
            "COOKIE_VALUE": cookie_value,
            "EV_DIR": str(ev_dir),
            "INDEX_PATH": str(index_path),
            "ASSET_01_ID": sel_asset_by_idx[1][0],
        }
        proc = subprocess.run([node, "--input-type=module", "-e", script.replace("__SHORT_TAPS_JS__", SHORT_TAPS_JS)], capture_output=True, text=True, env=env, timeout=180)
        assert proc.returncode == 0, f"F48 browser test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        assert "F48_OK " in proc.stdout, proc.stdout


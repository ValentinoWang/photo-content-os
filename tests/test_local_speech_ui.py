"""Static, real-server walkthrough, and Playwright UI + screenshot tests for F18 (library-said & settings-speech)."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

SYSTEM = Path(__file__).resolve().parents[1]
SCRIPTS = SYSTEM / "scripts"
if str(SYSTEM) not in sys.path:
    sys.path.insert(0, str(SYSTEM))
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def _make_8s_mp4_with_audio(path: Path) -> bool:
    if not shutil.which("ffmpeg"):
        return False
    proc = subprocess.run(
        [
            "ffmpeg", "-y", "-nostdin", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=#2a2433:s=360x640:d=8:r=15",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=8",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
            "-movflags", "+faststart", str(path),
        ],
        capture_output=True,
        timeout=30,
    )
    return proc.returncode == 0 and path.exists()


class LocalSpeechStaticTests(unittest.TestCase):
    def test_slot_contracts_and_no_class_collisions(self):
        said_js = (SYSTEM / "studio/static/pages/library-said.js").read_text(encoding="utf-8")
        set_js = (SYSTEM / "studio/static/pages/settings-speech.js").read_text(encoding="utf-8")
        self.assertIn("export function mount", said_js)
        self.assertIn("export function mount", set_js)
        self.assertIn(":has(.lsd-root)", said_js)
        self.assertIn("fill=\"none\"", said_js)
        self.assertIn("574 MB", set_js)
        self.assertNotIn("1.6 GB", set_js)
        self.assertIn("@media (hover:hover)", said_js)
        self.assertIn("@media (hover:hover)", set_js)
        self.assertNotIn("font-size:", said_js)
        self.assertNotIn("font-size:", set_js)

        # Ensure lsd-/ssp- prefixes never collide with existing CSS files.
        for css_name in ("styles.css", "review.css", "review-cut.css", "workflow.css", "direct.css"):
            css_path = SYSTEM / "studio/static" / css_name
            if css_path.is_file():
                css_text = css_path.read_text(encoding="utf-8")
                self.assertNotIn(".lsd-", css_text, css_name)
                self.assertNotIn(".ssp-", css_text, css_name)

        desk_js = (SYSTEM / "studio/static/ui/desk.js").read_text(encoding="utf-8")
        self.assertIn("library-said", desk_js)
        self.assertIn("settings-speech", desk_js)


class LocalSpeechBrowserTests(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("PLAYWRIGHT_MODULE"), "需要开发机浏览器")
    def test_real_walkthrough_video_seek(self):
        from http.server import BaseHTTPRequestHandler
        from scripts.intake import asset_library_index, local_speech
        from studio.desk.sessions import issue_session
        from studio.server import serve

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            media_root = root / "media"
            models_dir = root / "models"
            media_root.mkdir()
            models_dir.mkdir()
            rel = "2026/20260509_老街/20260509_老街_灯串_01.mp4"
            clip_path = media_root / rel
            clip_path.parent.mkdir(parents=True)
            self.assertTrue(_make_8s_mp4_with_audio(clip_path), "ffmpeg required for video seek test")
            sha = hashlib.sha256(clip_path.read_bytes()).hexdigest()

            fake_cli = root / "fake-whisper"
            fake_cli.write_text(
                "#!/usr/bin/env python3\n"
                "import json, sys\n"
                "from pathlib import Path\n"
                "of = sys.argv[sys.argv.index('-of') + 1]\n"
                "Path(of + '.json').write_text(json.dumps({'transcription': [{'offsets': {'from': 5000, 'to': 7000}, 'text': '这条街的灯要到九点才全亮'}]}, ensure_ascii=False), encoding='utf-8')\n",
                encoding="utf-8",
            )
            fake_cli.chmod(0o755)

            asr_bytes = b"FAKE-ASR-MODEL-" * 100
            vad_bytes = b"FAKE-VAD-MODEL-" * 40
            payloads = {"asr.bin": asr_bytes, "vad.bin": vad_bytes}

            class ModelHandler(BaseHTTPRequestHandler):
                def do_GET(self):
                    name = self.path.lstrip("/")
                    if name not in payloads:
                        self.send_response(404)
                        self.end_headers()
                        return
                    data = payloads[name]
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                def log_message(self, format, *args):
                    return

            model_srv = ThreadingHTTPServer(("127.0.0.1", 0), ModelHandler)
            model_thread = threading.Thread(target=model_srv.serve_forever, args=(0.02,), daemon=True)
            model_thread.start()
            model_base = f"http://127.0.0.1:{model_srv.server_port}"

            with mock.patch.dict(os.environ, {"LOCAL_MEDIA_ROOT": str(media_root), "PHOTO_WHISPER_CLI": str(fake_cli), "PHOTO_MODELS_DIR": str(models_dir)}):
                server = serve(state_dir=state_dir, port=0)
                worker = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
                worker.start()
                port = server.server_port
                base = f"http://127.0.0.1:{port}"
                server.desk_sessions = issue_session(state_dir, base + "/")
                app = next(
                    cell.cell_contents
                    for cell in server.RequestHandlerClass._write_request.__closure__
                    if hasattr(cell.cell_contents, "direct_video")
                )
                app.speech_models_dir = models_dir
                app.speech_models = [
                    {
                        "key": "asr", "filename": "ggml-large-v3-turbo-q5_0.bin",
                        "url": f"{model_base}/asr.bin", "size": len(asr_bytes),
                        "sha256": hashlib.sha256(asr_bytes).hexdigest(),
                    },
                    {
                        "key": "vad", "filename": "ggml-silero-v6.2.0.bin",
                        "url": f"{model_base}/vad.bin", "size": len(vad_bytes),
                        "sha256": hashlib.sha256(vad_bytes).hexdigest(),
                    },
                ]
                try:
                    # Seed talking clip already transcribed (speech row at 0:05).
                    index = asset_library_index.load_index(app.asset_index_path)
                    payload = {
                        "asset_id": "a-tall",
                        "title": "灯串 01",
                        "category": "video",
                        "public_status": "可以",
                        "card_path": "assets/a-tall.asset.md",
                        "icloud_copy": None,
                        "source_relative_path": rel,
                        "source_project": "p1",
                        "source": "p1",
                        "source_sha256": sha,
                        "source_size": clip_path.stat().st_size,
                        "notes": "",
                        "tags": [{"category": "free", "value": "夜景", "source": "ai"}],
                        "uses": [],
                        "cuts": [],
                        "durationMs": 8000,
                        "orientation": "portrait",
                        "locations": [{"path": rel, "locationId": "local", "kind": "original", "verified": True, "sha256": sha}],
                        "speech": [
                            {"startMs": 5000, "endMs": 7000, "text": "这条街的灯要到九点才全亮", "source": "local", "by": None},
                            {"startMs": 7000, "endMs": 8000, "text": "再往前走就是老桥", "source": "local", "by": None},
                        ],
                        "hasVoice": True,
                        "speechState": {"sha256": sha, "state": "done", "at": "2026-12-25T10:00:00Z"},
                    }
                    updated, _ = asset_library_index.upsert_asset(index, payload)
                    asset_library_index.save_index(app.asset_index_path, updated)

                    sessions = server.desk_sessions
                    cookie_pair = sessions.exchange(sessions.link.split("#")[1]).split(";")[0]
                    cookie_name, cookie_value = cookie_pair.split("=", 1)
                    cfg = {
                        "baseUrl": base,
                        "cookieName": cookie_name,
                        "cookieValue": cookie_value,
                        "assetId": "a-tall",
                        "expectedText": "这条街的灯要到九点才全亮",
                    }
                    result = subprocess.run(
                        ["node", "--input-type=module"],
                        cwd=SYSTEM / "studio/static",
                        input=f"const CFG = {json.dumps(cfg)};\n" + REAL_WALKTHROUGH_JS,
                        text=True,
                        capture_output=True,
                        timeout=90,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr[-2500:] + "\n" + result.stdout[-1000:])
                finally:
                    server.shutdown()
                    worker.join(timeout=5)
                    server.server_close()
                    model_srv.shutdown()
                    model_thread.join(timeout=5)
                    model_srv.server_close()

    @unittest.skipUnless(os.environ.get("PLAYWRIGHT_MODULE"), "需要开发机浏览器")
    def test_states_races_and_screenshots(self):
        result = subprocess.run(
            ["node", "--input-type=module"],
            cwd=SYSTEM / "studio/static",
            input=STATES_AND_SHOTS_JS,
            text=True,
            capture_output=True,
            timeout=150,
        )
        self.assertEqual(result.returncode, 0, result.stderr[-2500:] + "\n" + result.stdout[-1000:])


REAL_WALKTHROUGH_JS = r"""
const {chromium} = await import(process.env.PLAYWRIGHT_MODULE.replace(/index\.js$/, 'index.mjs'));
import assert from 'node:assert/strict';

const browser = await chromium.launch({headless: true, executablePath: process.env.VIDEO_RENDER_BROWSER || undefined});
try {
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}, reducedMotion: 'reduce'});
  await ctx.addCookies([{
    name: CFG.cookieName,
    value: CFG.cookieValue,
    url: CFG.baseUrl,
  }]);
  const page = await ctx.newPage();
  const errors = [];
  const notFound = [];
  page.on('pageerror', e => errors.push(e.message));
  page.on('response', r => {
    if (
      r.status() === 404 &&
      !r.url().includes('/api/footage/frame/') &&
      !r.url().includes('/api/desk/run/footage.desk')
    ) {
      notFound.push(r.url());
    }
  });

  await page.goto(`${CFG.baseUrl}/`, {waitUntil: 'domcontentloaded'});
  await page.waitForFunction(() => {
    const link = document.querySelector('link[href="/typography-tokens.css"]');
    if (!link || !link.sheet) return false;
    return Boolean(getComputedStyle(document.documentElement).getPropertyValue('--ty-body-size').trim());
  }, {timeout: 15000});

  // 1. Navigate to settings and open 素材存放 sheet -> click 装上 -> wait until ready!
  await page.locator('[data-nav="settings"]').waitFor();
  await page.locator('[data-nav="settings"]').click();
  await page.waitForSelector('[data-sheetopen="places"]');
  await page.locator('[data-sheetopen="places"]').click();
  await page.waitForSelector('[data-slot="speech"] [data-design-id="set-asr"]');
  const asrText = await page.locator('[data-slot="speech"]').innerText();
  assert.match(asrText, /把说的话转成文字/);
  assert.doesNotMatch(asrText, /1\.6 GB/);
  assert.match(asrText, /装上/);
  await page.locator('[data-ssp-install]').click();
  await page.locator('[data-ssp-state="ready"]').waitFor({timeout: 20000});
  assert.match(await page.locator('[data-slot="speech"]').innerText(), /装好了/);
  await page.locator('[data-sheet="places"] [data-sheetshut]').click();
  await page.waitForSelector('[data-sheet-scrim]', {state: 'hidden'});

  // 2. Navigate to library -> open clip -> check single 说的话 row, cyan hollow triangle, expand, video seek to ~5s!
  await page.locator('[data-nav="library"]').click();
  await page.waitForSelector('[data-asset="0"]');
  await page.locator('[data-asset="0"]').click();
  const dlg = page.locator('body > dialog.clipd[open]');
  await dlg.waitFor();
  await dlg.locator('.lsd-root[data-lsd-state="done"]').waitFor();

  // Only one 说的话 row visible (clipview fallback hidden).
  const fallbackHidden = await dlg.evaluate(el => {
    const w = el.querySelector('[data-spoken-wrap]');
    return !w || getComputedStyle(w).display === 'none';
  });
  assert.equal(fallbackHidden, true, 'clipview fallback spoken row must be hidden when lsd-root is mounted');
  const saidText = await dlg.locator('.lsd-root').innerText();
  assert.match(saidText, new RegExp(CFG.expectedText));
  assert.match(saidText, /展开其余 1 句/);

  // Computed style check: cyan text, no border, hollow outline SVG.
  const playStyle = await dlg.locator('.lsd-play').first().evaluate(btn => {
    const cs = getComputedStyle(btn);
    const svg = btn.querySelector('svg');
    return {color: cs.color, borderTopWidth: cs.borderTopWidth, svgFill: svg ? svg.getAttribute('fill') : null};
  });
  assert.equal(playStyle.color, 'rgb(24, 114, 122)', `play button must be cyan --ac-soft, got ${JSON.stringify(playStyle)}`);
  assert.equal(playStyle.borderTopWidth, '0px', `play button must have no border, got ${JSON.stringify(playStyle)}`);
  assert.equal(playStyle.svgFill, 'none', `play triangle must be hollow outline, got ${JSON.stringify(playStyle)}`);

  // Expand second sentence & collapse back.
  await dlg.locator('[data-lsd-toggle]').click();
  assert.match(await dlg.locator('.lsd-root').innerText(), /再往前走就是老桥/);
  await dlg.locator('[data-lsd-toggle]').click();
  assert.doesNotMatch(await dlg.locator('.lsd-root').innerText(), /再往前走就是老桥/);

  // Click 从 0:05 放 -> video element must appear and seek near 5s.
  await dlg.locator('[data-lsd-play]').first().click();
  await page.waitForSelector('dialog.clipd[open] video', {timeout: 10000});
  await page.waitForFunction(() => {
    const v = document.querySelector('dialog.clipd[open] video');
    return v && v.readyState >= 1 && Math.abs(v.currentTime - 5) < 1.5;
  }, {timeout: 10000});
  const currentTime = await dlg.locator('video').evaluate(v => v.currentTime);
  assert.ok(currentTime >= 4.0 && currentTime <= 6.5, `expected video currentTime near 5s, got ${currentTime}`);

  assert.deepEqual(notFound, [], `unexpected 404s: ${notFound.join(', ')}`);
  assert.deepEqual(errors, [], `page errors: ${errors.join(' | ')}`);
} finally {
  await browser.close();
}
"""


STATES_AND_SHOTS_JS = r"""
const {chromium} = await import(process.env.PLAYWRIGHT_MODULE.replace(/index\.js$/, 'index.mjs'));
import {createServer} from 'node:http';
import {readFile, mkdir} from 'node:fs/promises';
import {homedir} from 'node:os';
import {join, extname} from 'node:path';
import assert from 'node:assert/strict';

const outDir = join(homedir(), '.photo-content-os/evidence/pdesk-f18');
await mkdir(outDir, {recursive: true});

const staticRoot = process.cwd();
const designRoot = join(staticRoot, '..', '..', 'design', 'generated');
const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.json': 'application/json',
  '.woff2': 'font/woff2',
};

const realIndex = (await readFile(join(staticRoot, 'index.html'), 'utf-8'))
  .replace('<script type="module" src="/app.js"></script>', '');

const server = createServer(async (req, res) => {
  const url = new URL(req.url, 'http://127.0.0.1');
  if (url.pathname === '/' || url.pathname === '/index.html') {
    res.writeHead(200, {'Content-Type': 'text/html; charset=utf-8'});
    res.end(realIndex);
    return;
  }
  if (url.pathname === '/typography-tokens.css') {
    const data = await readFile(join(designRoot, 'typography-tokens.css'));
    res.writeHead(200, {'Content-Type': 'text/css; charset=utf-8'});
    res.end(data);
    return;
  }
  const rel = url.pathname.replace(/^\/+/, '');
  try {
    const data = await readFile(join(staticRoot, rel));
    res.writeHead(200, {'Content-Type': MIME[extname(rel)] || 'application/octet-stream'});
    res.end(data);
  } catch {
    res.writeHead(404);
    res.end('not found');
  }
});

await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
const port = server.address().port;
const baseUrl = `http://127.0.0.1:${port}`;

function svgPic(w, h, bg, ac, label) {
  return Buffer.from(`<svg xmlns="http://www.w3.org/2000/svg" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}">
    <defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="${bg}"/><stop offset="100%" stop-color="${ac}"/></linearGradient></defs>
    <rect width="${w}" height="${h}" fill="url(#g)"/>
    <circle cx="${Math.round(w*0.5)}" cy="${Math.round(h*0.35)}" r="${Math.round(Math.min(w,h)*0.12)}" fill="rgba(255,255,255,0.28)"/>
    <text x="${Math.round(w*0.5)}" y="${Math.round(h*0.86)}" font-family="sans-serif" font-size="${Math.round(Math.min(w,h)*0.07)}" fill="rgba(255,255,255,0.85)" text-anchor="middle">${label}</text>
  </svg>`);
}

const PIC_TALL = svgPic(720, 1280, '#231f2e', '#d99a6c', '灯串 9:16');
const PIC_WIDE = svgPic(1280, 720, '#3e5c56', '#d8b47c', '老街 16:9');

const HIT_TALL = {
  assetId: 'a-tall', version: 1, title: '灯串 01', kind: 'video',
  fileName: '20260509_老街_灯串_01.mov', facts: '老街上方挂满灯串，路面反着光。',
  capturedAt: '2026-05-09T19:48:00', place: '2026 / 20260509_老街',
  orientation: 'portrait', durationMs: 11000, projectId: 'p1', projectName: '夜景通勤',
  starred: true, best: false, useCount: 1, used: '夜景通勤，第 1 版', publicStatus: '可以',
  tags: ['夜景', '空镜', '街道', '灯'],
  places: {pc: true, disk: false},
  frame: '/api/footage/frame/s1/a-tall?v=1',
  clipUrl: '/api/footage/clip/s1/a-tall',
  bestSegment: 0,
  segments: [
    {startMs: 2000, endMs: 7000, visual: '灯串亮着，路面反光', stable: true},
    {startMs: 8000, endMs: 10000, visual: '有人从镜头前走过', stable: true},
  ],
};
const HIT_WIDE = {
  ...HIT_TALL, assetId: 'a-wide', title: '山脊 02', orientation: 'landscape',
  fileName: '20260515_山脊_02.mov', facts: '风吹过山脊，云慢慢走。',
  frame: '/api/footage/frame/s1/a-wide?v=1',
  clipUrl: '/api/footage/clip/s1/a-wide',
  speech: {startMs: 1000, endMs: 3000, text: '风很大'},
};

const CATALOG = [
  {op: 'assets.list', slots: [{screen: 'library', name: 'said', module: 'library-said'}]},
  {op: 'assets.show', slots: []},
  {op: 'works.list', slots: []},
  {op: 'footage.speech.show', slots: [{screen: 'settings', name: 'speech', module: 'settings-speech'}]},
  {op: 'footage.speech.of', slots: []},
  {op: 'footage.speech.run', slots: []},
  {op: 'footage.speech.install', slots: []},
  {op: 'footage.speech.stop', slots: []},
];

async function prepareShell(page, nav) {
  await page.goto(`${baseUrl}/`, {waitUntil: 'domcontentloaded'});
  await page.waitForFunction(() => {
    const link = document.querySelector('link[href="/typography-tokens.css"]');
    if (!link || !link.sheet) return false;
    return Boolean(getComputedStyle(document.documentElement).getPropertyValue('--ty-body-size').trim());
  }, {timeout: 15000});
  await page.evaluate(n => {
    const top = document.querySelector('.topbar');
    const rev = document.querySelector('#review-screen');
    if (top) top.hidden = true;
    if (rev) rev.hidden = true;
    const desk = document.querySelector('#desk-page');
    desk.hidden = false;
    document.querySelectorAll('[data-nav]').forEach(btn => {
      btn.setAttribute('aria-current', btn.dataset.nav === n ? 'page' : 'false');
    });
  }, nav);
}

async function mountLibraryWithModal(page) {
  await page.evaluate(async catalog => {
    document.querySelector('dialog.clipd')?.remove();
    const desk = await import('/ui/desk.js');
    desk.configureDesk('tok-test', catalog);
    const {mount} = await import('/pages/library.js');
    const root = document.querySelector('#desk-page');
    root.replaceChildren();
    const ctx = {
      root, screen: 'library', draft: {}, signal: new AbortController().signal,
      run: desk.run, go() {}, onDispose() {}, stateBlock: desk.stateBlock,
    };
    window.__libHandle?.dispose?.();
    window.__saidHandle?.dispose?.();
    window.__libHandle = await mount(ctx);
    const saidSlot = root.querySelector('[data-slot="said"]');
    const saidMod = await import('/pages/library-said.js');
    window.__saidHandle = await saidMod.mount({...ctx, root: saidSlot, slot: 'said'});
  }, CATALOG);
  await page.waitForSelector('[data-asset="0"]');
  await page.locator('[data-asset="0"]').click();
  await page.locator('body > dialog.clipd[open]').waitFor();
}

async function mountSettingsSpeech(page) {
  await page.evaluate(async catalog => {
    document.querySelector('dialog.clipd')?.remove();
    const desk = await import('/ui/desk.js');
    desk.configureDesk('tok-test', catalog);
    const {mount} = await import('/pages/settings.js');
    const root = document.querySelector('#desk-page');
    root.replaceChildren();
    const ctx = {
      root, screen: 'settings', draft: {}, signal: new AbortController().signal,
      run: desk.run, go() {}, onDispose() {}, stateBlock: desk.stateBlock,
    };
    window.__setHandle?.dispose?.();
    window.__plcHandle?.dispose?.();
    window.__sspHandle?.dispose?.();
    window.__setHandle = await mount(ctx);
    const plcSlot = root.querySelector('[data-slot="places"]');
    const plcMod = await import('/pages/settings-places.js');
    window.__plcHandle = await plcMod.mount({...ctx, root: plcSlot, slot: 'places'});
    const slot = root.querySelector('[data-slot="speech"]');
    const mod = await import('/pages/settings-speech.js');
    window.__sspHandle = await mod.mount({...ctx, root: slot, slot: 'speech'});
  }, CATALOG);
  await page.waitForSelector('[data-sheetopen="places"]');
  await page.locator('[data-sheetopen="places"]').click();
  await page.waitForSelector('[data-slot="places"] [data-setplc-state="ready"]');
  await page.waitForSelector('[data-slot="speech"] [data-design-id="set-asr"]');
  await page.waitForFunction(() => {
    const host = document.querySelector('[data-cards-host]');
    return host && !host.innerText.includes('读取中');
  });
}

async function assertNoOverflow(page, label) {
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  assert.ok(overflow <= 2, `${label}: horizontal overflow ${overflow}px`);
}

const browser = await chromium.launch({headless: true, executablePath: process.env.VIDEO_RENDER_BROWSER || undefined});
try {
  for (const vp of [{name: 'pc', width: 1440, height: 900, scale: 1}, {name: 'm', width: 390, height: 844, scale: 2}]) {
    const ctx = await browser.newContext({
      viewport: {width: vp.width, height: vp.height},
      deviceScaleFactor: vp.scale,
      reducedMotion: 'reduce',
    });
    const page = await ctx.newPage();
    let speechOfBehavior = async body => ({
      status: 200,
      body: {ok: true, data: {state: 'done', rows: [{startMs: 5000, endMs: 8000, text: '这条街的灯要到九点才全亮', by: null}]}},
    });
    let speechShowBehavior = async () => ({
      status: 200,
      body: {ok: true, data: {
        state: 'ready', modelBytes: 574041195, freeBytes: 510000000000,
        downloadedBytes: 574041195, done: 186, pending: 26, noVoice: 12, failed: 0, current: null, shortBytes: 0,
      }},
    });
    let speechRunCalls = [];
    let speechOfCalls = 0;

    const notFound = [];
    page.on('response', r => {
      if (r.status() === 404) notFound.push(r.url());
    });

    await page.route('**/api/footage/frame/**', async route => {
      const buf = route.request().url().includes('a-wide') ? PIC_WIDE : PIC_TALL;
      await route.fulfill({status: 200, contentType: 'image/svg+xml', body: buf});
    });
    await page.route('**/api/settings**', async route => {
      const p = new URL(route.request().url()).pathname;
      if (p.includes('/second-copy')) {
        await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({
          ok: true, state: 'ready', counted: true, totalCount: 481, missingSecondCopyCount: 42,
          primaryExternal: {id: 'd1', label: '素材一号', online: false, storedCount: 3189, availableBytes: 510000000000},
          locations: [{id: 'd1', label: '素材一号', online: false, storedCount: 3189, availableBytes: 510000000000}],
          local: {online: true, inUseCount: 42, availableBytes: 120000000000},
          autoCopy: {state: 'waiting', label: '素材一号'},
        })});
        return;
      }
      if (p.includes('/analysis-budget')) {
        await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({
          ok: true, analysisBudget: {revision: 1, budget: {max_preview_assets: 60}},
        })});
        return;
      }
      if (p.includes('/active-model')) {
        await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({
          ok: true, activeModel: {id: 'default', label: '默认'}, options: [{id: 'default', label: '默认', ready: true}],
        })});
        return;
      }
      await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({
        ok: true,
        settings: {
          archive: {
            lifecycle: 'active',
            locations: [{id: 'd1', label: '第二份：外接盘「素材一号」', status: '已存 3189 个，还剩 510 GB。现在没插，要取原片时插上', online: false, storedCount: 3189}],
          },
          upstream: {upstream_features_available: true, destination: 'https://mediapilot.cloud', state: 'configured', baseUrl: 'https://mediapilot.cloud', label: 'mediapilot.cloud'},
          chatcut: {can_connect: false},
        },
      })});
    });
    await page.route('**/api/diagnostics**', async route => {
      await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({
        ok: true,
        diagnostics: {
          checked_at: '2026-12-25T12:00:00Z',
          checks: [
            {id: 'concat', status: 'ready', summary: '装好了，能用'},
            {id: 'kdenlive', status: 'ready', summary: '装好了，能用'},
          ],
        },
      })});
    });
    await page.route('**/api/review/music-settings**', async route => {
      await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({
        ok: true, egress: {state: 'missing'}, summary: '还没配好',
      })});
    });
    await page.route('**/api/desk/run/*', async route => {
      const op = route.request().url().split('/api/desk/run/')[1].split('?')[0];
      const post = route.request().postDataJSON() || {};
      if (op === 'assets.list') {
        await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({
          ok: true, data: {hits: [HIT_TALL, HIT_WIDE], total: 2, revision: 1, projects: [{projectId: 'p1', name: '夜景通勤'}], cursor: null},
        })});
        return;
      }
      if (op === 'assets.show') {
        const hit = post.assetId === 'a-wide' ? HIT_WIDE : HIT_TALL;
        await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {asset: hit}})});
        return;
      }
      if (op === 'works.list') {
        await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({
          ok: true, data: {works: [{projectId: 'p1', title: '湖边骑行 · 第一视角', stage: 'editing'}]},
        })});
        return;
      }
      if (op === 'footage.speech.of') {
        speechOfCalls += 1;
        const res = await speechOfBehavior(post);
        await route.fulfill({status: res.status, contentType: 'application/json', body: JSON.stringify(res.body)});
        return;
      }
      if (op === 'footage.speech.run') {
        speechRunCalls.push(post);
        await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {started: true, pending: 1}})});
        return;
      }
      if (op === 'footage.speech.show') {
        const res = await speechShowBehavior(post);
        await route.fulfill({status: res.status, contentType: 'application/json', body: JSON.stringify(res.body)});
        return;
      }
      await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {items: [], checks: [], egress: {state: 'configured'}, account: {state: 'configured'}}})});
    });

    const scrollSaidIfMobile = async () => {
      if (vp.name === 'm') {
        await page.locator('.lsd-root').scrollIntoViewIfNeeded();
      }
    };

    // Main pair: library-said-{pc,m}.jpg
    await prepareShell(page, 'library');
    await mountLibraryWithModal(page);
    await page.locator('.lsd-root[data-lsd-state="done"]').waitFor();
    await scrollSaidIfMobile();
    await assertNoOverflow(page, `library-said-${vp.name}`);

    // Item 11: label column aligns with clipview's 44px + 12px gap on BOTH desktop and mobile,
    // and button height matches clipview.js (28px pc, 24px visual + >=44px hit target mobile).
    const alignMetrics = await page.evaluate(() => {
      const row = document.querySelector('.lsd-row');
      const btn = document.querySelector('.lsd-play');
      const csRow = getComputedStyle(row);
      const csBtn = getComputedStyle(btn);
      const after = getComputedStyle(btn, '::after');
      return {
        col: csRow.gridTemplateColumns.split(' ')[0],
        colGap: csRow.columnGap,
        btnMinH: csBtn.minHeight,
        afterTop: after.top,
        afterBottom: after.bottom,
      };
    });
    assert.equal(alignMetrics.col, '44px', `${vp.name}: label column must be 44px, got ${JSON.stringify(alignMetrics)}`);
    assert.equal(alignMetrics.colGap, '12px', `${vp.name}: column gap must be 12px, got ${JSON.stringify(alignMetrics)}`);
    if (vp.name === 'pc') {
      assert.equal(alignMetrics.btnMinH, '28px', `pc button min-height must be 28px, got ${JSON.stringify(alignMetrics)}`);
    } else {
      assert.equal(alignMetrics.btnMinH, '24px', `mobile button visual min-height must be 24px, got ${JSON.stringify(alignMetrics)}`);
      const hitH = parseFloat(alignMetrics.btnMinH) - parseFloat(alignMetrics.afterTop) - parseFloat(alignMetrics.afterBottom);
      assert.ok(hitH >= 44, `mobile button hit target must be >=44px, got ${hitH}px (${JSON.stringify(alignMetrics)})`);
    }

    // F18c items 5, 6, 7, 9 geometric & style assertions.
    const f18cMetrics = await page.evaluate(() => {
      const dlg = document.querySelector('dialog.clipd[open]');
      const whereRow = dlg.querySelector('[data-where-default] > div');
      const saidRow = dlg.querySelector('.lsd-row');
      const metaMore = dlg.querySelector('[data-meta-more]');
      const tagsSec = dlg.querySelector('[data-tags-section]');
      const playSvg = dlg.querySelector('.lsd-play svg');
      const playPath = playSvg?.querySelector('path')?.getAttribute('d') || '';
      const playRect = playSvg?.getBoundingClientRect();
      const starBtn = dlg.querySelector('[data-star]');
      const starSvg = starBtn?.querySelector('svg');
      const starRect = starBtn?.getBoundingClientRect();
      const fileEl = dlg.querySelector('[data-as="file"]');
      const two2 = dlg.querySelector('.two2');
      const tagrow = dlg.querySelector('.tagrow');
      const csStar = starBtn ? getComputedStyle(starBtn) : null;
      const csStarSvg = starSvg ? getComputedStyle(starSvg) : null;
      const csFile = fileEl ? getComputedStyle(fileEl) : null;
      const csSaid = dlg.querySelector('[data-slot="said"]') ? getComputedStyle(dlg.querySelector('[data-slot="said"]')) : null;
      const csTagsSec = tagsSec ? getComputedStyle(tagsSec) : null;
      return {
        whereToSaidGap: whereRow && saidRow ? Math.round((saidRow.getBoundingClientRect().top - whereRow.getBoundingClientRect().bottom) * 10) / 10 : null,
        moreToTagsGap: metaMore && tagsSec ? Math.round((tagsSec.getBoundingClientRect().top - metaMore.getBoundingClientRect().bottom) * 10) / 10 : null,
        saidSlotMt: csSaid?.marginTop,
        tagsSecMt: csTagsSec?.marginTop,
        playSvgW: playRect ? Math.round(playRect.width * 10) / 10 : null,
        playSvgH: playRect ? Math.round(playRect.height * 10) / 10 : null,
        playPath,
        starH: starRect ? Math.round(starRect.height * 10) / 10 : null,
        starFontSize: csStar?.fontSize,
        starStroke: csStarSvg?.stroke,
        fileMt: csFile?.marginTop,
        two2Gap: two2 ? getComputedStyle(two2).columnGap : null,
        tagrowGap: tagrow ? getComputedStyle(tagrow).columnGap : null,
      };
    });
    assert.ok(Math.abs(f18cMetrics.whereToSaidGap) <= 1, `${vp.name}: where->said gap must be ~0, got ${JSON.stringify(f18cMetrics)}`);
    assert.ok(Math.abs(f18cMetrics.moreToTagsGap) <= 1, `${vp.name}: public->tags gap must be ~0, got ${JSON.stringify(f18cMetrics)}`);
    assert.equal(f18cMetrics.saidSlotMt, '0px', `${vp.name}: said slot margin-top must be 0px`);
    assert.equal(f18cMetrics.tagsSecMt, '0px', `${vp.name}: tags section margin-top must be 0px`);
    assert.ok(Math.abs(f18cMetrics.playSvgW - 16) <= 1 && Math.abs(f18cMetrics.playSvgH - 16) <= 1, `${vp.name}: play svg must be 16x16, got ${JSON.stringify(f18cMetrics)}`);
    assert.equal(f18cMetrics.playPath, 'M6 4v16l14-8z', `${vp.name}: play svg path must match draft`);
    assert.ok(Math.abs(f18cMetrics.starH - 32) <= 1, `${vp.name}: star button height must be 32px, got ${JSON.stringify(f18cMetrics)}`);
    assert.equal(f18cMetrics.starFontSize, '13px', `${vp.name}: star font-size must be 13px`);
    assert.notEqual(f18cMetrics.starStroke, 'none', `${vp.name}: pressed star svg must keep stroke like draft`);
    assert.equal(f18cMetrics.fileMt, '0px', `${vp.name}: filename margin-top must be 0px`);
    assert.equal(f18cMetrics.two2Gap, '4px', `${vp.name}: two2 gap must be 4px`);
    assert.equal(f18cMetrics.tagrowGap, '4px', `${vp.name}: tagrow gap must be 4px`);

    // F18c item 9: mobile sticky close button must not overlap 已收藏 after scrolling.
    if (vp.name === 'm') {
      const overlap = await page.evaluate(async () => {
        const dlg = document.querySelector('dialog.clipd[open]');
        const crh = dlg.querySelector('.crh');
        dlg.scrollTop = Math.max(0, crh.offsetTop - 8);
        await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
        const cx = dlg.querySelector('.cx').getBoundingClientRect();
        const keep = dlg.querySelector('[data-star]').getBoundingClientRect();
        const horizOverlap = cx.left < keep.right && cx.right > keep.left;
        const vertOverlap = cx.top < keep.bottom && cx.bottom > keep.top;
        return {collides: horizOverlap && vertOverlap, cxRight: cx.right, cxLeft: cx.left, keepRight: keep.right};
      });
      assert.equal(overlap.collides, false, `mobile close button overlaps 已收藏 when scrolled: ${JSON.stringify(overlap)}`);
      await scrollSaidIfMobile();
    }

    // F18c item 8: inspect actual platform fonts used on description (.crl) vs .shot1>.ty-body vs .fx dd.
    if (vp.name === 'pc') {
      const cdp = await ctx.newCDPSession(page);
      await cdp.send('DOM.enable');
      await cdp.send('CSS.enable');
      const {root: domRoot} = await cdp.send('DOM.getDocument', {depth: -1});
      const fontReport = {};
      for (const [label, sel] of [['crl', 'dialog.clipd .crl'], ['shotBody', 'dialog.clipd .shot1 > .ty-body'], ['fxDd', 'dialog.clipd .fx dd']]) {
        const {nodeId} = await cdp.send('DOM.querySelector', {nodeId: domRoot.nodeId, selector: sel});
        if (nodeId) {
          const {fonts} = await cdp.send('CSS.getPlatformFontsForNode', {nodeId});
          fontReport[label] = fonts.map(f => ({family: f.familyName, glyphs: f.glyphCount, custom: f.isCustomFont}));
        }
      }
      console.log('F18C-FONTS', JSON.stringify(fontReport));
    }

    await page.screenshot({path: join(outDir, `library-said-${vp.name}.jpg`), type: 'jpeg', quality: 92, animations: 'disabled', fullPage: false});

    // Race test + Item 9 + Item 10 (pc only)
    if (vp.name === 'pc') {
      speechOfBehavior = async body => {
        if (body.assetId === 'a-tall') {
          await new Promise(r => setTimeout(r, 450));
          return {status: 200, body: {ok: true, data: {state: 'done', rows: [{startMs: 5000, endMs: 8000, text: '旧请求晚到的句子', by: null}]}}};
        }
        return {status: 200, body: {ok: true, data: {state: 'done', rows: [{startMs: 1000, endMs: 3000, text: '当前第二条的新句子', by: null}]}}};
      };
      await prepareShell(page, 'library');
      await mountLibraryWithModal(page);
      await page.waitForTimeout(50);
      await page.keyboard.press('ArrowRight');
      await page.locator('.lsd-root[data-lsd-state="done"]').waitFor();
      await page.waitForTimeout(550);
      assert.match(await page.locator('.lsd-root').innerText(), /当前第二条的新句子/);
      assert.doesNotMatch(await page.locator('.lsd-root').innerText(), /旧请求晚到的句子/);

      // Item 9: failed -> retry calls footage.speech.run {assetIds:['a-tall']} and becomes pending!
      speechRunCalls = [];
      speechOfBehavior = async () => ({status: 200, body: {ok: true, data: {state: 'failed', rows: []}}});
      await prepareShell(page, 'library');
      await mountLibraryWithModal(page);
      await page.locator('.lsd-root[data-lsd-state="failed"]').waitFor();
      await page.locator('[data-lsd-rerun]').click();
      await page.locator('.lsd-root[data-lsd-state="pending"]').waitFor();
      assert.equal(speechRunCalls.length, 1);
      assert.deepEqual(speechRunCalls[0].assetIds, ['a-tall']);

      // Item 9: error (read failure) -> retry re-reads footage.speech.of (does NOT call run)!
      speechRunCalls = [];
      speechOfBehavior = async () => ({status: 503, body: {ok: false, error: {code: 'speech_unreadable', message: '说的话没读到'}}});
      await prepareShell(page, 'library');
      await mountLibraryWithModal(page);
      await page.locator('.lsd-root[data-lsd-state="error"]').waitFor();
      const beforeReads = speechOfCalls;
      await page.locator('[data-lsd-retry]').click();
      await page.waitForTimeout(150);
      assert.equal(speechRunCalls.length, 0);
      assert.ok(speechOfCalls > beforeReads, 'error retry must re-read footage.speech.of');

      // Item 10: unchanged refresh/poll does NOT replace DOM node, losing focus or expanded state!
      speechOfBehavior = async () => ({
        status: 200,
        body: {ok: true, data: {state: 'done', rows: [
          {startMs: 5000, endMs: 7000, text: '第一句不变', by: null},
          {startMs: 7000, endMs: 9000, text: '第二句不变', by: null},
        ]}},
      });
      await prepareShell(page, 'library');
      await mountLibraryWithModal(page);
      await page.locator('[data-lsd-toggle]').waitFor();
      await page.locator('[data-lsd-toggle]').click();
      await page.locator('[data-lsd-toggle]').focus();
      await page.evaluate(() => { window.__toggleRef = document.querySelector('[data-lsd-toggle]'); });
      await page.evaluate(async () => { await window.__saidHandle.refresh('a-tall'); });
      const sameNodeAndFocus = await page.evaluate(() => ({
        sameNode: document.querySelector('[data-lsd-toggle]') === window.__toggleRef,
        focused: document.activeElement === window.__toggleRef,
        expanded: document.querySelector('[data-lsd-toggle]')?.getAttribute('aria-expanded'),
      }));
      assert.deepEqual(sameNodeAndFocus, {sameNode: true, focused: true, expanded: 'true'});
    }

    // Extra states for library-said-st-*
    const modalStates = [
      ['off', async () => ({status: 200, body: {ok: true, data: {state: 'off', rows: []}}})],
      ['pending', async () => ({status: 200, body: {ok: true, data: {state: 'pending', rows: []}}})],
      ['novoice', async () => ({status: 200, body: {ok: true, data: {state: 'no_voice', rows: []}}})],
      ['failed', async () => ({status: 200, body: {ok: true, data: {state: 'failed', rows: []}}})],
      ['error', async () => ({status: 503, body: {ok: false, error: {code: 'speech_unreadable', message: '说的话没读到，原片没有动'}}})],
    ];
    for (const [stName, fn] of modalStates) {
      speechOfBehavior = fn;
      await prepareShell(page, 'library');
      await mountLibraryWithModal(page);
      await page.locator('.lsd-root').waitFor();
      await scrollSaidIfMobile();
      await page.screenshot({path: join(outDir, `library-said-st-${stName}-${vp.name}.png`), animations: 'disabled', fullPage: false});
    }

    // Expanded state
    speechOfBehavior = async () => ({
      status: 200,
      body: {ok: true, data: {state: 'done', rows: [
        {startMs: 5000, endMs: 7000, text: '这条街的灯要到九点才全亮', by: null},
        {startMs: 8000, endMs: 10000, text: '再往前走就是老桥', by: null},
        {startMs: 10000, endMs: 11000, text: '风吹过来挺舒服', by: null},
      ]}},
    });
    await prepareShell(page, 'library');
    await mountLibraryWithModal(page);
    await page.locator('[data-lsd-toggle]').waitFor();
    await page.locator('[data-lsd-toggle]').click();
    await scrollSaidIfMobile();
    await page.screenshot({path: join(outDir, `library-said-st-expanded-${vp.name}.png`), animations: 'disabled', fullPage: false});

    // Loading state
    speechOfBehavior = async () => {
      await new Promise(r => setTimeout(r, 2000));
      return {status: 200, body: {ok: true, data: {state: 'off', rows: []}}};
    };
    await prepareShell(page, 'library');
    await mountLibraryWithModal(page);
    await page.locator('.lsd-root[data-lsd-state="loading"]').waitFor();
    await scrollSaidIfMobile();
    await page.screenshot({path: join(outDir, `library-said-st-loading-${vp.name}.png`), animations: 'disabled', fullPage: false});

    // Main pair: settings-asr-{pc,m}.jpg (exact draft counts: 186 done, 26 pending)
    speechShowBehavior = async () => ({
      status: 200,
      body: {ok: true, data: {
        state: 'ready', modelBytes: 574041195, freeBytes: 510000000000,
        downloadedBytes: 574041195, done: 186, pending: 26, noVoice: 12, failed: 0, current: null, shortBytes: 0,
      }},
    });
    await prepareShell(page, 'settings');
    await mountSettingsSpeech(page);
    await assertNoOverflow(page, `settings-asr-${vp.name}`);
    const asrText = await page.locator('[data-slot="speech"]').innerText();
    assert.match(asrText, /把说的话转成文字/);
    assert.match(asrText, /装好了。转了 186 段，还剩 26 段在后台转，没人说话的不转/);
    assert.equal(await page.locator('[data-slot="speech"] button').count(), 0);
    // F18c item 11: exact draft order inside 素材存放 sheet and full background cards.
    const sheetOrder = await page.evaluate(() => {
      const sheet = document.querySelector('[data-sheet="places"]');
      const copy2 = sheet.querySelector('[data-design-id="set-copy2"]').getBoundingClientRect().top;
      const asr = sheet.querySelector('[data-design-id="set-asr"]').getBoundingClientRect().top;
      const missing = sheet.querySelector('[data-setplc-missing]').getBoundingClientRect().top;
      const more = sheet.querySelector('.setplc-more').getBoundingClientRect().top;
      const cardsText = document.querySelector('[data-cards-host]')?.innerText || '';
      return {copy2, asr, missing, more, hasUnreadableCard: cardsText.includes('状态没读到')};
    });
    assert.ok(sheetOrder.copy2 < sheetOrder.asr && sheetOrder.asr < sheetOrder.missing && sheetOrder.missing < sheetOrder.more,
      `${vp.name}: sheet row order mismatch: ${JSON.stringify(sheetOrder)}`);
    assert.equal(sheetOrder.hasUnreadableCard, false, `${vp.name}: settings background cards must not show 状态没读到: ${JSON.stringify(sheetOrder)}`);
    await page.screenshot({path: join(outDir, `settings-asr-${vp.name}.jpg`), type: 'jpeg', quality: 92, animations: 'disabled', fullPage: false});

    // Item 12 (pc only): transient read failure during downloading MUST keep polling and recover!
    if (vp.name === 'pc') {
      let showSeq = 0;
      speechShowBehavior = async () => {
        showSeq += 1;
        if (showSeq === 1) {
          return {status: 200, body: {ok: true, data: {state: 'downloading', modelBytes: 574041195, freeBytes: 5000000000, downloadedBytes: 120000000, done: 0, pending: 0, noVoice: 0, failed: 0, current: null, shortBytes: 0}}};
        }
        if (showSeq === 2) {
          return {status: 503, body: {ok: false, error: {code: 'speech_unreadable', message: '暂没读到'}}};
        }
        return {status: 200, body: {ok: true, data: {state: 'ready', modelBytes: 574041195, freeBytes: 5000000000, downloadedBytes: 574041195, done: 1, pending: 0, noVoice: 0, failed: 0, current: null, shortBytes: 0}}};
      };
      await prepareShell(page, 'settings');
      await mountSettingsSpeech(page);
      await page.locator('[data-ssp-state="ready"]').waitFor({timeout: 10000});
      assert.ok(showSeq >= 3, `expected polling recovery after failure, got ${showSeq} calls`);
    }

    // Settings extra states: settings-asr-st-*
    const setStates = [
      ['not-installed', async () => ({status: 200, body: {ok: true, data: {state: 'not_installed', modelBytes: 574041195, freeBytes: 5000000000, downloadedBytes: 0, done: 0, pending: 0, noVoice: 0, failed: 0, current: null, shortBytes: 0}}})],
      ['downloading', async () => ({status: 200, body: {ok: true, data: {state: 'downloading', modelBytes: 574041195, freeBytes: 5000000000, downloadedBytes: 240000000, done: 0, pending: 0, noVoice: 0, failed: 0, current: null, shortBytes: 0}}})],
      ['stopped', async () => ({status: 200, body: {ok: true, data: {state: 'download_failed', modelBytes: 574041195, freeBytes: 5000000000, downloadedBytes: 190000000, done: 0, pending: 0, noVoice: 0, failed: 0, current: null, shortBytes: 0, message: '已停下，已下 190 MB，点一下接着下'}}})],
      ['nospace', async () => ({status: 200, body: {ok: true, data: {state: 'no_space', modelBytes: 574041195, freeBytes: 800000000, downloadedBytes: 0, done: 0, pending: 0, noVoice: 0, failed: 0, current: null, shortBytes: 348082390}}})],
      ['tool-missing', async () => ({status: 200, body: {ok: true, data: {state: 'tool_missing', modelBytes: 574041195, freeBytes: 5000000000, downloadedBytes: 0, done: 0, pending: 0, noVoice: 0, failed: 0, current: null, shortBytes: 0}}})],
      ['error', async () => ({status: 503, body: {ok: false, error: {code: 'speech_unreadable', message: '这一项没读到，别的设置照常能改'}}})],
    ];
    for (const [stName, fn] of setStates) {
      speechShowBehavior = fn;
      await prepareShell(page, 'settings');
      await mountSettingsSpeech(page);
      await page.screenshot({path: join(outDir, `settings-asr-st-${stName}-${vp.name}.png`), animations: 'disabled', fullPage: false});
    }

    assert.deepEqual(notFound, [], `${vp.name} unexpected 404s: ${notFound.join(', ')}`);
    await ctx.close();
  }
} finally {
  await browser.close();
  server.close();
}
"""


if __name__ == "__main__":
    unittest.main()

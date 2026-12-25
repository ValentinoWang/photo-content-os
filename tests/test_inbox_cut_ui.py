"""Static contract and Playwright UI tests for inbox lane 3 (inbox-cut.js, F33)."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from _support import TAP_HEIGHT_JS

SYSTEM = Path(__file__).resolve().parents[1]
STATIC_DIR = SYSTEM / "studio" / "static"
TYPOGRAPHY_CSS = SYSTEM / "design" / "generated" / "typography-tokens.css"
SCRIPTS = SYSTEM / "scripts"
if str(SYSTEM) not in sys.path:
    sys.path.insert(0, str(SYSTEM))
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


class _StudioShellHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC_DIR), **kwargs)

    def do_GET(self):  # noqa: N802
        path = urlsplit(self.path).path
        if path in ("/", "/index.html"):
            html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
            stripped = html.replace('<script type="module" src="/app.js"></script>', "")
            body = stripped.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/typography-tokens.css":
            body = TYPOGRAPHY_CSS.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/css; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        super().do_GET()

    def log_message(self, format, *args):  # noqa: A002
        return


class InboxCutStaticTests(unittest.TestCase):
    def setUp(self):
        self.js = (STATIC_DIR / "pages" / "inbox-cut.js").read_text(encoding="utf-8")

    def test_contract_design_ids_and_ops(self):
        self.assertIn("export function mount", self.js)
        for design_id in (
            "inbox-title-cut",
            "inbox-cut",
            "inbox-clean",
            "inbox-gone",
            "inbox-bar-cut",
            "inbox-bar-cut-done",
        ):
            self.assertIn(f'data-design-id="{design_id}"', self.js)
        for op in (
            "footage.desk",
            "footage.desk.keep",
            "footage.desk.trash",
            "footage.clean.evict",
            "footage.trash.restore",
        ):
            self.assertIn(op, self.js)

    def test_copy_and_typography_and_css_hygiene(self):
        self.assertIn('h2 class="sec-title ty-section-title"', self.js)
        self.assertIn("这张读不出来", self.js)
        self.assertIn("留下了，跟着入库", self.js)
        self.assertIn("还是删", self.js)
        self.assertIn("卡上的原件不动", self.js)
        self.assertIn("卡上的原件不动", self.js)
        self.assertIn("不要这 ", self.js)
        self.assertIn("个没拷进来", self.js)
        self.assertIn("没有建议删的", self.js)
        self.assertIn("个都能用", self.js)
        self.assertIn("w=320", self.js.replace("frameUrlFor(rawFrame, 320)", "w=320"))
        self.assertIn("canClean", self.js)
        self.assertIn("blockedReason", self.js)
        self.assertNotIn("canEvict", self.js)
        self.assertIn("@media (hover:hover)", self.js)
        self.assertNotRegex(self.js, r"font-size\s*:\s*\d+px")
        for bad_var in ("--glass", "--dark-2"):
            self.assertNotIn(bad_var, self.js)
        for line in self.js.splitlines():
            if ":hover" in line and "@media" not in line:
                self.assertTrue(
                    line.startswith("  ") or "{.inbox-cut" in line,
                    f":hover rule may be outside @media (hover:hover): {line}",
                )

    def test_styles_tokens_exist(self):
        styles = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")
        defined = set(re.findall(r"--[a-z0-9-]+", styles))
        used = set(re.findall(r"var\((--[a-z0-9-]+)", self.js))
        missing = sorted(used - defined)
        self.assertEqual(missing, [], f"Undefined CSS vars in inbox-cut.js: {missing}")

    @unittest.skipUnless(os.environ.get("PLAYWRIGHT_MODULE"), "需要开发机浏览器")
    def test_inbox_cut_playwright_flows_and_shots(self):
        self.assertTrue(TYPOGRAPHY_CSS.is_file(), f"Missing {TYPOGRAPHY_CSS}")
        server = ThreadingHTTPServer(("127.0.0.1", 0), _StudioShellHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_address[1]}/"
            env = {**os.environ, "BASE_URL": url}
            proc = subprocess.run(
                ["node", "--input-type=module"],
                input=BROWSER_SCRIPT.replace("__TAP_HEIGHT_JS__", TAP_HEIGHT_JS),
                env=env,
                capture_output=True,
                text=True,
                timeout=180,
            )
            if proc.returncode != 0:
                self.fail(f"Playwright failed ({proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
            self.assertIn("PASS F33 inbox-cut UI checks", proc.stdout)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


BROWSER_SCRIPT = r"""
const {chromium} = await import(process.env.PLAYWRIGHT_MODULE.replace(/index\.js$/, 'index.mjs'));
import {readFileSync, existsSync} from 'node:fs';
import {mkdir} from 'node:fs/promises';
import {homedir} from 'node:os';
import {join} from 'node:path';
import assert from 'node:assert/strict';

const BASE = process.env.BASE_URL;
const outDir = join(homedir(), '.photo-content-os/evidence/pdesk-r7-f33');
const f44bDir = join(homedir(), '.photo-content-os/evidence/pdesk-solid-f44b');
const DRAFT_PICS = process.env.DRAFT_PICS || '';
const DRAFT_PIC_MAP = {
  c1: '202.jpg',
  c2: '191.jpg',
  c3: '505.jpg',
  c4: '182.jpg',
  c5: '103.jpg',
  c6: '484.jpg',
  c7: '177.jpg',
  c8: '482.jpg',
  g1: '155.jpg',
};
await mkdir(outDir, {recursive: true});
await mkdir(f44bDir, {recursive: true});

// Explicitly enumerate every URL allowed to return 404 (intentional broken-image tests only).
const ALLOWED_404_PATHS = new Set([
  '/api/footage/frame/s1/broken1',
  '/api/footage/frame/s1/broken-clean',
  '/favicon.ico',
]);

function svgThumb(bg, accent, label) {
  return Buffer.from(`<svg xmlns="http://www.w3.org/2000/svg" width="640" height="400" viewBox="0 0 640 400">
    <defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="${bg}"/><stop offset="100%" stop-color="${accent}"/>
    </linearGradient></defs>
    <rect width="640" height="400" fill="url(#g)"/>
    <circle cx="330" cy="160" r="64" fill="rgba(255,255,255,0.22)"/>
    <path d="M0 290 Q 220 200 380 270 T 640 245 V 400 H 0 Z" fill="rgba(13,19,20,0.42)"/>
    <text x="320" y="348" font-family="sans-serif" font-size="24" fill="rgba(255,255,255,0.88)" text-anchor="middle">${label}</text>
  </svg>`, 'utf-8');
}

const PICS = {
  c1: svgThumb('#2d473e', '#d6e3b5', '林间路 03'),
  c2: svgThumb('#4a5f66', '#b8cbd0', '盘山公路 04'),
  c3: svgThumb('#182433', '#f2a44e', '天黑的人影 03'),
  c4: svgThumb('#2d4152', '#9fb6c4', '公路转弯 03'),
  c5: svgThumb('#426b8c', '#c7a96c', '草地歇脚 02'),
  c6: svgThumb('#544028', '#8eb0c7', '山顶草坡 04'),
  c7: svgThumb('#7a7054', '#d8c5a0', '山脊背影 02'),
  c8: svgThumb('#34525c', '#c2b092', '山谷和河 02'),
  g1: svgThumb('#5e6b78', '#e6c8a8', '海边铁轨 03'),
};

function makeFixture({cutMode = 'trash', total = 148, scanId = 's1', planId = 'p1', withCleanFrames = true} = {}) {
  const cutItems = [
    {assetId: 'c1', reasonCode: 'blur', reasonLabel: '糊了', detail: '林间路 03，从头抖到尾', look: 'soft', bytes: 200_000_000, kept: false, frame: `/api/footage/frame/${scanId}/c1?v=11111111`, clipUrl: `/api/footage/clip/${scanId}/c1`, fileName: '20260515_山路_林间路_03.mov'},
    {assetId: 'c2', reasonCode: 'blur', reasonLabel: '糊了', detail: '盘山公路 04，一直没对上焦', look: 'soft', bytes: 180_000_000, kept: false, frame: `/api/footage/frame/${scanId}/c2?v=22222222`, fileName: '20260515_山路_盘山公路_04.mov'},
    {assetId: 'c3', reasonCode: 'dark', reasonLabel: '太黑', detail: '天黑的人影 03，几乎全黑', look: 'dim', bytes: 100_000_000, kept: false, frame: `/api/footage/frame/${scanId}/c3?v=33333333`, fileName: '20260515_山路_天黑的人影_03.mov'},
    {assetId: 'c4', reasonCode: 'dark', reasonLabel: '太黑', detail: '公路转弯 03，暗得看不清路', look: 'dim', bytes: 120_000_000, kept: false, frame: `/api/footage/frame/${scanId}/c4?v=44444444`, fileName: '20260515_山路_公路转弯_03.mov'},
    {assetId: 'c5', reasonCode: 'accidental', reasonLabel: '误触', detail: '草地歇脚 02，0.6 秒，拍到鞋', look: '', bytes: 40_000_000, kept: false, frame: `/api/footage/frame/${scanId}/c5?v=55555555`, fileName: '20260515_山路_草地歇脚_02.mov'},
    {assetId: 'c6', reasonCode: 'accidental', reasonLabel: '误触', detail: '山顶草坡 04，镜头朝着地', look: '', bytes: 60_000_000, kept: false, frame: `/api/footage/frame/${scanId}/c6?v=66666666`, fileName: '20260515_山路_山顶草坡_04.mov'},
    {assetId: 'c7', reasonCode: 'near_dup', reasonLabel: '几乎一样', detail: '和山脊背影 02 几乎一样，留了更清楚的那条', look: '', bytes: 240_000_000, kept: false, frame: `/api/footage/frame/${scanId}/c7?v=77777777`, fileName: '20260515_山路_山脊背影_03.mov'},
    {assetId: 'c8', reasonCode: 'near_dup', reasonLabel: '几乎一样', detail: '和山谷和河 02 几乎一样，留了更稳的那条', look: '', bytes: 260_000_000, kept: false, frame: `/api/footage/frame/${scanId}/c8?v=88888888`, fileName: '20260515_山路_山谷和河_03.mov'},
  ];
  return {
    scanId,
    planId,
    revision: 1,
    cutMode,
    lanes: {ask: 'todo', put: 'todo', cut: 'todo'},
    counts: {
      total,
      ask: 31,
      put: 109,
      cut: 8,
      cutBytes: cutItems.reduce((s, i) => s + i.bytes, 0),
      gone: 1,
      unreadable: 0,
    },
    cutItems,
    cleanBox: {
      canEvict: false, // Deliberately false to verify inbox-clean NEVER disables the whole block!
      totalCount: 6,
      totalBytes: 1_798_420_000,
      groups: [
        {
          key: 'exact_dup',
          title: '和另一张完全相同',
          note: '4 张，38 MB，会留下最早的一张',
          count: 4,
          bytes: 38_000_000,
          cleanableCount: 4,
          items: [
            {assetId: 'dup1', title: 'IMG_101.JPG', bytes: 9_500_000, canClean: true, blockedReason: null, checked: true},
            {assetId: 'dup2', title: 'IMG_102.JPG', bytes: 9_500_000, canClean: true, blockedReason: null, checked: true, ...(withCleanFrames ? {frame: `/api/footage/frame/${scanId}/c7?v=77777777`} : {})},
            {assetId: 'dup3', title: 'IMG_103.JPG', bytes: 9_500_000, canClean: true, blockedReason: null, checked: true},
            {assetId: 'dup4', title: 'IMG_104.JPG', bytes: 9_500_000, canClean: true, blockedReason: null, checked: true},
          ],
        },
        {
          key: 'too_short',
          title: '不到 1 秒',
          note: '1 段，0.6 秒，420 KB，像是误按',
          count: 1,
          bytes: 420_000,
          cleanableCount: 1,
          items: [
            {assetId: 'short1', title: 'CLIP_006.MOV', bytes: 420_000, canClean: true, blockedReason: null, checked: true},
          ],
        },
        {
          key: 'proxy',
          title: '有高清原件的小样',
          note: '1 段，1.76 GB，原件在「典礼」里',
          count: 1,
          bytes: 1_760_000_000,
          cleanableCount: 0,
          items: [
            {assetId: 'proxy1', title: 'PROXY_01.MOV', bytes: 1_760_000_000, canClean: false, blockedReason: '还有作品在用这个素材，不能移走', checked: false, ...(withCleanFrames ? {frame: `/api/footage/frame/${scanId}/c2?v=22222222`} : {})},
          ],
        },
      ],
    },
    goneItems: [
      {receiptId: 'rcpt-g1', assetId: 'g1', title: '海边铁轨 03', note: '昨天 21:08，你移走的', restorable: true, frame: `/api/footage/frame/${scanId}/g1?v=99999999`},
    ],
  };
}

const browser = await chromium.launch({headless: true, executablePath: process.env.VIDEO_RENDER_BROWSER || undefined});
const errors = [];
const unexpected404s = [];
const frameReqs = [];

async function checkViewportFit(page, label) {
  const info = await page.evaluate(() => {
    __TAP_HEIGHT_JS__
    return {
      sw: document.documentElement.scrollWidth,
      cw: document.documentElement.clientWidth,
      btnsTooShort: innerWidth <= 420
        ? [...document.querySelectorAll('.inbox-cut button')]
            .filter(el => el.offsetParent !== null && !el.classList.contains('th') && !el.matches('.tc3 > .btn.sm'))
            .map(el => ({text: el.innerText.trim().slice(0, 16), h: Math.round(el.getBoundingClientRect().height), hitH: tapHeight(el)}))
            .filter(b => b.hitH < 40)
        : [],
      keepBtnsWrongSize: innerWidth <= 420
        ? [...document.querySelectorAll('.inbox-cut .tc3 > .btn.sm')]
            .filter(el => el.offsetParent !== null)
            .map(el => ({text: el.innerText.trim().slice(0, 16), h: Math.round(el.getBoundingClientRect().height)}))
            .filter(b => b.h !== 32)
        : [],
    };
  });
  assert.ok(info.sw <= info.cw + 1, `${label} horizontal overflow: ${JSON.stringify(info)}`);
  assert.deepEqual(info.btnsTooShort, [], `${label} mobile buttons < 40px: ${JSON.stringify(info.btnsTooShort)}`);
  assert.deepEqual(info.keepBtnsWrongSize, [], `${label} mobile keep buttons != 32px: ${JSON.stringify(info.keepBtnsWrongSize)}`);
}

async function waitImages(page) {
  await page.evaluate(() => Promise.all(
    [...document.querySelectorAll('.inbox-cut img')].map(img =>
      img.complete ? null : new Promise(r => { img.onload = r; img.onerror = r; })
    )
  ));
  await page.waitForTimeout(80);
}

async function shot(page, name, extra = {}) {
  await page.screenshot({
    path: join(outDir, name),
    type: 'jpeg',
    quality: 88,
    animations: 'disabled',
    fullPage: false,
    ...extra,
  });
}

async function setupShell(page) {
  await page.goto(BASE, {waitUntil: 'networkidle'});
  await page.evaluate(() => {
    const topbar = document.querySelector('.topbar');
    const review = document.getElementById('review-screen');
    const deskPage = document.getElementById('desk-page');
    if (topbar) topbar.hidden = true;
    if (review) review.hidden = true;
    if (deskPage) deskPage.hidden = false;
    document.querySelectorAll('[data-nav]').forEach(btn => {
      btn.setAttribute('aria-current', btn.dataset.nav === 'inbox' ? 'page' : 'false');
    });
  });
  const typo = await page.evaluate(() => {
    const bodySize = getComputedStyle(document.documentElement).getPropertyValue('--ty-body-size').trim();
    const fontFamily = getComputedStyle(document.documentElement).getPropertyValue('--ty-font-family').trim();
    return {bodySize, fontFamily};
  });
  assert.ok(typo.bodySize.length > 0, `typography-tokens.css not loaded: --ty-body-size is empty (${JSON.stringify(typo)})`);
}

async function mountFresh(page, desk0, opts = {}) {
  await page.evaluate(async ({d0, opts}) => {
    if (window.__handle) {
      window.__handle.dispose();
      window.__handle = null;
    }
    if (window.__errHandle) {
      window.__errHandle.dispose();
      window.__errHandle = null;
    }
    window.scrollTo(0, 0);
    const {mount} = await import('/pages/inbox-cut.js');
    window.__opCalls = [];
    window.__desk = structuredClone(d0);
    window.__allCutItems = structuredClone(d0.cutItems);
    window.__keptSet = new Set();
    window.__trashed = d0.lanes?.cut === 'done';
    window.__switched = null;
    window.__hubClicked = 0;

    function recalc() {
      const d = window.__desk;
      const unkept = window.__allCutItems.filter(it => !window.__keptSet.has(it.assetId));
      d.cutItems = unkept.map(it => ({...it, kept: false}));
      d.counts.cut = unkept.length;
      d.counts.put = 109 + window.__keptSet.size;
      d.counts.cutBytes = unkept.reduce((s, it) => s + it.bytes, 0);
      d.lanes.cut = window.__trashed ? 'done' : 'todo';
      d.revision += 1;
      return structuredClone(d);
    }

    const run = async (op, args) => {
      window.__opCalls.push({op, args: structuredClone(args)});
      if (opts.failLoad && op === 'footage.desk') {
        throw Object.assign(new Error('boom'), {state: 'error'});
      }
      if (op === 'footage.desk') return {data: structuredClone(window.__desk)};
      if (op === 'footage.desk.keep') {
        if (args.kept) window.__keptSet.add(args.assetId);
        else window.__keptSet.delete(args.assetId);
        const next = recalc();
        return {data: {scanId: next.scanId, planId: next.planId, revision: next.revision, counts: next.counts, cutItems: next.cutItems}};
      }
      if (op === 'footage.desk.trash') {
        if (args.action === 'trash') {
          window.__trashed = true;
          const cnt = window.__desk.counts.cut;
          const freed = window.__desk.counts.cutBytes;
          const next = recalc();
          return {data: {receiptId: 'trash-r1', trashedCount: cnt, freedBytes: freed, cutMode: next.cutMode, desk: next}};
        } else {
          window.__trashed = false;
          const next = recalc();
          return {data: {receiptId: 'trash-r1', trashedCount: 0, freedBytes: 0, cutMode: next.cutMode, desk: next}};
        }
      }
      if (op === 'footage.clean.evict') {
        const ids = new Set(args.assetIds || []);
        for (const g of window.__desk.cleanBox.groups) {
          g.items = g.items.filter(it => !ids.has(it.assetId));
        }
        window.__desk.cleanBox.groups = window.__desk.cleanBox.groups.filter(g => g.items.length > 0);
        const left = window.__desk.cleanBox.groups.flatMap(g => g.items);
        window.__desk.cleanBox.totalCount = left.length;
        window.__desk.cleanBox.totalBytes = left.reduce((s, i) => s + (i.bytes || 0), 0);
        return {data: {receiptIds: ['ev1'], receipts: [], blocked: [], status: 'ok'}};
      }
      if (op === 'footage.trash.restore') {
        window.__desk.goneItems = window.__desk.goneItems.filter(it => it.receiptId !== args.receiptId);
        window.__desk.counts.gone = window.__desk.goneItems.length;
        return {data: {receiptId: args.receiptId, restored: true, sha256: 'abc'}};
      }
      throw new Error('unexpected op ' + op);
    };

    window.__handle = mount({
      root: document.getElementById('desk-page'),
      desk: opts.failLoad ? null : structuredClone(d0),
      run,
      scanId: d0.scanId,
      planId: d0.planId,
      onLane: lane => { window.__switched = lane; },
      onHub: () => { window.__hubClicked += 1; },
    });
  }, {d0: desk0, opts});
  await page.waitForTimeout(120);
  await waitImages(page);
  await page.evaluate(() => window.scrollTo(0, 0));
}

try {
  const context = await browser.newContext({viewport: {width: 1440, height: 900}, reducedMotion: 'reduce'});
  const page = await context.newPage();
  page.on('pageerror', e => errors.push(`pageerror: ${e.message}`));
  page.on('response', res => {
    if (res.status() === 404) {
      const p = new URL(res.url()).pathname;
      if (!ALLOWED_404_PATHS.has(p)) unexpected404s.push(p);
    }
  });
  page.on('console', m => {
    if (m.type() === 'error') {
      const loc = m.location()?.url || '';
      let path = '';
      try { path = new URL(loc).pathname; } catch {}
      if (ALLOWED_404_PATHS.has(path) && m.text().includes('404')) return;
      errors.push(`console.error: ${m.text()} (${loc})`);
    }
  });

  await page.route('**/api/footage/frame/**', route => {
    const reqUrl = new URL(route.request().url());
    const parts = reqUrl.pathname.split('/');
    const aid = parts[parts.length - 1];
    frameReqs.push({path: reqUrl.pathname, w: reqUrl.searchParams.get('w')});
    if (ALLOWED_404_PATHS.has(reqUrl.pathname)) {
      return route.fulfill({status: 404, contentType: 'application/json', body: '{"ok":false}'});
    }
    if (DRAFT_PICS && DRAFT_PIC_MAP[aid]) {
      const picPath = join(DRAFT_PICS, DRAFT_PIC_MAP[aid]);
      if (existsSync(picPath)) {
        return route.fulfill({status: 200, contentType: 'image/jpeg', body: readFileSync(picPath)});
      }
    }
    const body = PICS[aid] || PICS.c1;
    return route.fulfill({status: 200, contentType: 'image/svg+xml', body});
  });

  await setupShell(page);

  // 1) Default trash view (1440x900) + verify typography loaded & real sidebar present.
  frameReqs.length = 0;
  await mountFresh(page, makeFixture({cutMode: 'trash'}));
  const shellCheck = await page.evaluate(() => {
    const h1 = document.querySelector('.inbox-cut h1.ty-page-title');
    const hs = getComputedStyle(h1);
    const side = document.querySelector('aside.side');
    return {
      fontFamily: hs.fontFamily,
      fontSize: hs.fontSize,
      fontWeight: Number(hs.fontWeight),
      sideWidth: side ? Math.round(side.getBoundingClientRect().width) : 0,
      cols: getComputedStyle(document.querySelector('.tg3')).gridTemplateColumns.split(' ').length,
    };
  });
  assert.equal(shellCheck.sideWidth, 224, `expected real sidebar 224px, got ${JSON.stringify(shellCheck)}`);
  assert.equal(shellCheck.fontSize, '24px', `expected 24px h1, got ${JSON.stringify(shellCheck)}`);
  assert.ok(shellCheck.fontWeight >= 600, `expected bold h1 >= 600, got ${JSON.stringify(shellCheck)}`);
  assert.match(shellCheck.fontFamily, /PingFang SC|sans-serif/i, `unexpected font stack: ${shellCheck.fontFamily}`);
  assert.doesNotMatch(shellCheck.fontFamily, /(?<!sans-)serif/i, `unexpected serif font: ${shellCheck.fontFamily}`);
  assert.equal(shellCheck.cols, 4, `expected 4 columns at 1440px, got ${shellCheck.cols}`);
  assert.ok(frameReqs.length >= 9 && frameReqs.every(r => r.w === '320'),
    `expected all initial thumbs at w=320, got ${JSON.stringify(frameReqs)}`);

  // Verify cleanBox renders one row per group, copies server note verbatim, uses first item frame or grey file icon.
  assert.equal(await page.locator('[data-clean-group]').count(), 3, 'cleanBox must render 1 row per group');
  assert.match(await page.locator('[data-clean-group="exact_dup"]').innerText(), /和另一张完全相同\n+4 张，38 MB，会留下最早的一张/);
  assert.equal(await page.locator('[data-clean-group="exact_dup"] .th img').count(), 1, 'group row must use first item with frame');
  assert.match(await page.locator('[data-clean-group="exact_dup"] .th img').getAttribute('src'), /\/c7\?v=77777777&w=320$/);
  assert.match(await page.locator('[data-clean-group="too_short"]').innerText(), /不到 1 秒\n+1 段，0\.6 秒，420 KB，像是误按/);
  assert.equal(await page.locator('[data-clean-group="too_short"] .th img').count(), 0, 'no-frame clean group must not render <img>');
  assert.equal(await page.locator('[data-clean-group="too_short"] .th .th-empty svg').count(), 1, 'no-frame clean group must render grey file icon');
  assert.match(await page.locator('[data-clean-group="proxy"]').innerText(), /有高清原件的小样\n+1 段，1\.76 GB，原件在「典礼」里/);
  assert.match(await page.locator('[data-clean-group="proxy"]').innerText(), /还有作品在用这个素材，不能移走/);
  // Real item count: 4 (exact_dup) + 1 (too_short) = 5, NOT 2 groups!
  assert.match(await page.locator('[data-design-id="inbox-clean"] .cf').innerText(), /选了 5 个/);

  await checkViewportFit(page, '1440-trash');
  await shot(page, 'inbox-cut-pc.jpg');
  const gridBox = await page.locator('.tg3').boundingBox();
  await shot(page, 'inbox-cut-pc-cut.jpg', {clip: gridBox});

  // 2) Wide viewport (1710x1050)
  await page.setViewportSize({width: 1710, height: 1050});
  await mountFresh(page, makeFixture({cutMode: 'trash'}));
  await checkViewportFit(page, '1710-trash');
  await shot(page, 'inbox-cut-w2.jpg');

  // 3) Click thumbnail to open F29 clipview modal with w=1280.
  await page.setViewportSize({width: 1440, height: 900});
  await mountFresh(page, makeFixture({cutMode: 'trash'}));
  frameReqs.length = 0;
  await page.locator('[data-peek="c1"]').click();
  const dlg = page.locator('body > dialog.clipd[open]');
  await dlg.waitFor();
  await page.waitForTimeout(200);
  assert.ok(frameReqs.some(r => r.w === '1280'), `expected w=1280 in clipview modal, got ${JSON.stringify(frameReqs)}`);
  await dlg.locator('[data-close]').click();
  await dlg.waitFor({state: 'detached'});

  // 4) Kept state PC + mobile + unkeep roundtrip
  await mountFresh(page, makeFixture({cutMode: 'trash'}));
  await page.locator('[data-keepcut="c3"]').click();
  await page.waitForTimeout(120);
  assert.match(await page.locator('[data-asset-id="c3"]').innerText(), /留下了，跟着入库/);
  assert.equal(await page.locator('[data-keepcut="c3"]').innerText(), '还是删');
  assert.match(await page.locator('[data-design-id="inbox-title-cut"]').innerText(), /7 个建议删/);
  assert.match(await page.locator('[data-design-id="inbox-title-cut"]').innerText(), /入库 110/);
  assert.match(await page.locator('[data-design-id="inbox-bar-cut"]').innerText(), /删掉这 7 个，能腾出 1\.1 GB/);
  await shot(page, 'inbox-cut-kept-pc.jpg');

  await page.setViewportSize({width: 390, height: 844});
  await page.waitForTimeout(120);
  await page.evaluate(() => window.scrollTo(0, 0));
  await checkViewportFit(page, '390-kept');
  await shot(page, 'inbox-cut-kept-m.jpg');

  await page.locator('[data-keepcut="c3"]').click();
  await page.waitForTimeout(120);
  assert.match(await page.locator('[data-design-id="inbox-title-cut"]').innerText(), /8 个建议删/);
  assert.match(await page.locator('[data-design-id="inbox-bar-cut"]').innerText(), /删掉这 8 个，能腾出 1\.2 GB/);
  await checkViewportFit(page, '390-trash');
  const mobileLayout = await page.evaluate(() => {
    const h1 = document.querySelector('.inbox-cut h1.ty-page-title');
    const back = document.querySelector('.inbox-cut .wf-head [data-hub]');
    const h1r = h1.getBoundingClientRect();
    const br = back.getBoundingClientRect();
    const h1Mid = h1r.top + h1r.height / 2;
    const backMid = br.top + br.height / 2;
    const keepBtns = [...document.querySelectorAll('.inbox-cut .tc3 > .btn.sm')].map(el => Math.round(el.getBoundingClientRect().height));
    const navBtns = [...document.querySelectorAll('.side .nav button')].map(el => {
      const s = getComputedStyle(el);
      const r = el.getBoundingClientRect();
      return {
        text: el.innerText.trim(),
        fontSize: s.fontSize,
        fontWeight: s.fontWeight,
        top: Math.round(r.top),
        overflow: el.scrollWidth > el.clientWidth + 1,
        current: el.getAttribute('aria-current'),
      };
    });
    return {midDiff: Math.abs(h1Mid - backMid), h1Mid, backMid, keepBtns, navBtns};
  });
  console.log('MOBILE_LAYOUT_L13', JSON.stringify(mobileLayout));
  assert.ok(mobileLayout.backMid < mobileLayout.h1Mid, `整理台 must sit above h1: ${JSON.stringify(mobileLayout)}`);
  assert.ok(mobileLayout.keepBtns.length > 0 && mobileLayout.keepBtns.every(h => h === 32),
    `keep buttons must be 32px: ${JSON.stringify(mobileLayout.keepBtns)}`);
  assert.equal(mobileLayout.navBtns.length, 6, 'expected 6 bottom nav items');
  for (const nb of mobileLayout.navBtns) {
    assert.equal(nb.fontSize, '14px', `nav font-size must be 14px: ${JSON.stringify(nb)}`);
    assert.equal(nb.fontWeight, '400', `nav font-weight must be 400: ${JSON.stringify(nb)}`);
    assert.equal(nb.overflow, false, `nav item must not overflow: ${JSON.stringify(nb)}`);
  }
  assert.equal(new Set(mobileLayout.navBtns.map(b => b.top)).size, 1,
    `all 6 nav items must share one row: ${JSON.stringify(mobileLayout.navBtns)}`);
  await page.evaluate(() => window.scrollTo(0, 0));
  await shot(page, 'inbox-cut-m.jpg');

  // 5) Done state (trash mode) PC & mobile + undo
  await page.setViewportSize({width: 1440, height: 900});
  await mountFresh(page, makeFixture({cutMode: 'trash'}));
  await page.locator('[data-delgo]').click();
  await page.waitForTimeout(150);
  assert.match(await page.locator('[data-design-id="inbox-bar-cut-done"]').innerText(), /8 个删掉了，腾出 1\.2 GB/);
  await shot(page, 'inbox-cut-done-pc.jpg');

  await page.setViewportSize({width: 390, height: 844});
  await page.waitForTimeout(120);
  await page.evaluate(() => window.scrollTo(0, 0));
  await checkViewportFit(page, '390-done');
  await shot(page, 'inbox-cut-done-m.jpg');

  await page.locator('[data-delundo]').click();
  await page.waitForTimeout(150);
  assert.equal(await page.locator('[data-design-id="inbox-bar-cut"]').isVisible(), true);

  // 6) inbox-clean group semantics: 4 cleanable, 1 cleanable (no frame), all blocked, half blocked, no note
  await page.setViewportSize({width: 1440, height: 900});
  const groupDesk = makeFixture({cutMode: 'trash'});
  groupDesk.cleanBox.groups.push(
    {
      key: 'half_used',
      title: '拍重了的片段',
      note: '4 段，20 MB',
      count: 4,
      bytes: 20_000_000,
      cleanableCount: 2,
      items: [
        {assetId: 'half1', title: 'H1.MOV', bytes: 5_000_000, canClean: true, blockedReason: null, checked: true},
        {assetId: 'half2', title: 'H2.MOV', bytes: 5_000_000, canClean: true, blockedReason: null, checked: true},
        {assetId: 'half3', title: 'H3.MOV', bytes: 5_000_000, canClean: false, blockedReason: '作品在用', checked: false},
        {assetId: 'half4', title: 'H4.MOV', bytes: 5_000_000, canClean: false, blockedReason: '作品在用', checked: false},
      ],
    },
    {
      key: 'no_note_group',
      title: '临时缓存小样',
      count: 3,
      bytes: 12_000_000,
      cleanableCount: 3,
      items: [
        {assetId: 'nn1', title: 'NN1.MOV', bytes: 4_000_000, canClean: true, blockedReason: null, checked: false},
        {assetId: 'nn2', title: 'NN2.MOV', bytes: 4_000_000, canClean: true, blockedReason: null, checked: false},
        {assetId: 'nn3', title: 'NN3.MOV', bytes: 4_000_000, canClean: true, blockedReason: null, checked: false},
      ],
    },
  );
  groupDesk.cleanBox.totalCount = 13;
  groupDesk.cleanBox.totalBytes = 1_830_420_000;
  await mountFresh(page, groupDesk);
  // Half-blocked group copy + enabled checkbox controlling only its 2 cleanable items.
  const halfText = await page.locator('[data-clean-group="half_used"]').innerText();
  assert.match(halfText, /拍重了的片段\n+4 段，20 MB\n+其中 2 个作品在用，先留着/);
  assert.equal(await page.locator('[data-clean-group="half_used"] input[type="checkbox"]').isDisabled(), false);
  // No-note group fallback: "N 项，大小", never fabricates "会留下最早的一张".
  const noNoteText = await page.locator('[data-clean-group="no_note_group"]').innerText();
  assert.match(noNoteText, /临时缓存小样\n+3 项，12 MB/);
  assert.doesNotMatch(noNoteText, /会留下最早的一张/);
  // All-blocked group checkbox disabled + blockedReason shown.
  assert.equal(await page.locator('[data-clean-group="proxy"] input[type="checkbox"]').isDisabled(), true);
  assert.match(await page.locator('[data-clean-group="proxy"]').innerText(), /还有作品在用这个素材，不能移走/);
  // Initial checked items: exact_dup (4) + too_short (1) + half_used cleanable (2) = 7 items.
  assert.match(await page.locator('[data-design-id="inbox-clean"] .cf').innerText(), /选了 7 个/);
  await page.locator('[data-cleanbox]').scrollIntoViewIfNeeded();
  await page.waitForTimeout(80);
  await shot(page, 'inbox-cut-clean-groups-pc.jpg');
  // Toggle half_used off -> count drops by 2 (7 -> 5).
  await page.locator('[data-clean-group="half_used"] input[type="checkbox"]').click();
  await page.waitForTimeout(60);
  assert.match(await page.locator('[data-design-id="inbox-clean"] .cf').innerText(), /选了 5 个/);
  // Toggle half_used back on -> count rises by 2 (5 -> 7).
  await page.locator('[data-clean-group="half_used"] input[type="checkbox"]').click();
  await page.waitForTimeout(60);
  assert.match(await page.locator('[data-design-id="inbox-clean"] .cf').innerText(), /选了 7 个/);
  // Evict sends individual assetIds only (never blocked half3/half4/proxy1).
  await page.locator('[data-cleango]').click();
  await page.waitForTimeout(150);
  const evictCall = await page.evaluate(() => window.__opCalls.find(c => c.op === 'footage.clean.evict'));
  assert.deepEqual(evictCall.args.assetIds, ['dup1', 'dup2', 'dup3', 'dup4', 'short1', 'half1', 'half2']);

  // 6b) cleanBox.error and goneError MUST show error + retry, NEVER empty-state copy.
  const subErrDesk = makeFixture({cutMode: 'trash'});
  subErrDesk.cleanBox = {error: '素材库目录暂时读不到，没有动你的文件', totalCount: 0, totalBytes: 0, groups: []};
  subErrDesk.goneItems = [];
  subErrDesk.goneError = '最近删除记录没读到，原来的文件没有动';
  await mountFresh(page, subErrDesk);
  const cleanErrText = await page.locator('[data-design-id="inbox-clean"]').innerText();
  assert.match(cleanErrText, /素材库目录暂时读不到，没有动你的文件/);
  assert.match(cleanErrText, /再试一次/);
  assert.doesNotMatch(cleanErrText, /现在没有查出多余的文件|库里没有多余的/);
  const goneErrText = await page.locator('[data-design-id="inbox-gone"]').innerText();
  assert.match(goneErrText, /最近删除记录没读到，原来的文件没有动/);
  assert.match(goneErrText, /再试一次/);
  assert.doesNotMatch(goneErrText, /最近 30 天没有移走的/);
  await page.locator('[data-cleanbox]').scrollIntoViewIfNeeded();
  await page.waitForTimeout(80);
  await shot(page, 'inbox-cut-clean-error-pc.jpg');
  await page.locator('[data-design-id="inbox-clean"] [data-state-action="retry"]').click();
  await page.waitForTimeout(100);
  const retryCalled = await page.evaluate(() => window.__opCalls.some(c => c.op === 'footage.desk'));
  assert.equal(retryCalled, true, 'retry button in cleanBox.error must call footage.desk');

  // 7) inbox-gone restore + notice clearing on next action, lane switch, and new desk!
  await mountFresh(page, makeFixture({cutMode: 'trash'}));
  await page.locator('[data-restore="rcpt-g1"]').click();
  await page.waitForTimeout(150);
  const restoreCall = await page.evaluate(() => window.__opCalls.find(c => c.op === 'footage.trash.restore'));
  assert.equal(restoreCall.args.receiptId, 'rcpt-g1');
  assert.match(await page.locator('[data-design-id="inbox-gone"]').innerText(), /最近 30 天没有移走的/);
  assert.match(await page.locator('[data-notice]').innerText(), /已放回原来的位置/);
  // Clear on next action (cleanall)
  await page.locator('[data-cleanall]').click();
  await page.waitForTimeout(80);
  assert.equal(await page.locator('[data-notice]').count(), 0, 'notice must clear on next action');
  // Re-trigger notice via restore on a fresh mount, then clear on lane switch
  await mountFresh(page, makeFixture({cutMode: 'trash'}));
  await page.locator('[data-restore="rcpt-g1"]').click();
  await page.waitForTimeout(150);
  assert.equal(await page.locator('[data-notice]').count(), 1);
  await page.locator('[data-lane="ask"]').click();
  await page.waitForTimeout(60);
  assert.equal(await page.locator('[data-notice]').count(), 0, 'notice must clear on lane switch');
  // Re-trigger notice, then clear on loading a new desk (different scanId)
  await mountFresh(page, makeFixture({cutMode: 'trash'}));
  await page.locator('[data-restore="rcpt-g1"]').click();
  await page.waitForTimeout(150);
  assert.equal(await page.locator('[data-notice]').count(), 1);
  await page.evaluate(d => window.__handle.update(d), makeFixture({cutMode: 'trash', scanId: 's2', planId: 'p2'}));
  await page.waitForTimeout(60);
  assert.equal(await page.locator('[data-notice]').count(), 0, 'notice must clear on new desk');

  // 8) Skip mode (camera card) PC & mobile + exact copy + 1-line mobile title/note + done
  await page.setViewportSize({width: 1440, height: 900});
  await mountFresh(page, makeFixture({cutMode: 'skip'}));
  assert.match(await page.locator('[data-design-id="inbox-title-cut"]').innerText(), /不拷的 8/);
  assert.match(await page.locator('[data-design-id="inbox-bar-cut"]').innerText(), /这 8 个不拷进来，能省 1\.2 GB/);
  assert.match(await page.locator('[data-design-id="inbox-bar-cut"]').innerText(), /卡上的原件不动/);
  assert.equal(await page.locator('[data-delgo]').innerText(), '不要这 8 个');
  await shot(page, 'inbox-cut-card-pc.jpg');

  await page.setViewportSize({width: 390, height: 844});
  await mountFresh(page, makeFixture({cutMode: 'skip'}));
  await checkViewportFit(page, '390-skip');
  const cardMobileLines = await page.evaluate(() => {
    const h1 = document.querySelector('.inbox-cut h1.ty-page-title');
    const lineCount = el => {
      const range = document.createRange();
      range.selectNodeContents(el);
      const rects = [...range.getClientRects()].filter(r => r.width > 0 && r.height > 0);
      return new Set(rects.map(r => Math.round(r.top))).size;
    };
    return {
      h1Text: h1.innerText,
      h1Lines: lineCount(h1),
    };
  });
  await shot(page, 'inbox-cut-card-m.jpg');
  console.log('CARD_MOBILE_LINES', JSON.stringify(cardMobileLines));
  assert.equal(cardMobileLines.h1Lines, 1, `skip mobile title must fit on 1 line: ${JSON.stringify(cardMobileLines)}`);

  await page.locator('[data-delgo]').click();
  await page.waitForTimeout(150);
  assert.match(await page.locator('[data-design-id="inbox-bar-cut-done"]').innerText(), /8 个没拷进来，省了 1\.2 GB/);

  // 9) Broken 404 image fallback (grid + cleanBox) + unreadable card banner
  await page.setViewportSize({width: 1440, height: 900});
  const badDesk = makeFixture({cutMode: 'trash'});
  badDesk.counts.unreadable = 3;
  badDesk.cutItems[0].frame = '/api/footage/frame/s1/broken1';
  badDesk.cleanBox.groups[0].items[0].frame = '/api/footage/frame/s1/broken-clean';
  await mountFresh(page, badDesk);
  assert.match(await page.locator('[data-asset-id="c1"]').innerText(), /这张读不出来/);
  assert.match(await page.locator('[data-clean-group="exact_dup"]').innerText(), /这张读不出来/);
  assert.match(await page.locator('.inbox-cut').innerText(), /这张卡有 3 个文件读不出来/);
  await shot(page, 'inbox-cut-badimg-pc.jpg');

  // 10) Empty state
  const emptyDesk = makeFixture({cutMode: 'trash', total: 148});
  emptyDesk.cutItems = [];
  emptyDesk.counts.cut = 0;
  emptyDesk.counts.cutBytes = 0;
  await mountFresh(page, emptyDesk);
  const emptyText = await page.locator('[data-design-id="inbox-cut"]').innerText();
  assert.match(emptyText, /没有建议删的/);
  assert.match(emptyText, /148 个都能用/);
  assert.equal(await page.locator('[data-delgo]').isDisabled(), true);
  await shot(page, 'inbox-cut-empty-pc.jpg');

  // 11) Error state MUST NOT render as empty!
  await mountFresh(page, makeFixture({cutMode: 'trash'}), {failLoad: true});
  const errText = await page.locator('.inbox-cut').innerText();
  assert.doesNotMatch(errText, /没有建议删的/);
  assert.match(errText, /没读到/);
  await shot(page, 'inbox-cut-error-pc.jpg');

  // 11b) Full-page captures in 3 required windows (F44b)
  async function captureCutFull(name, width, height, scale) {
    const ctx2 = await browser.newContext({viewport: {width, height}, deviceScaleFactor: scale, reducedMotion: 'reduce'});
    const p2 = await ctx2.newPage();
    await p2.route('**/api/footage/frame/**', route => {
      const reqUrl = new URL(route.request().url());
      const aid = reqUrl.pathname.split('/').pop();
      if (DRAFT_PICS && DRAFT_PIC_MAP[aid]) {
        const picPath = join(DRAFT_PICS, DRAFT_PIC_MAP[aid]);
        if (existsSync(picPath)) {
          return route.fulfill({status: 200, contentType: 'image/jpeg', body: readFileSync(picPath)});
        }
      }
      return route.fulfill({status: 200, contentType: 'image/svg+xml', body: PICS[aid] || PICS.c1});
    });
    try {
      await setupShell(p2);
      await mountFresh(p2, makeFixture({cutMode: 'trash'}));
      await p2.evaluate(async () => {
        await document.fonts?.ready;
        await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
      });
      const geom = await p2.evaluate(() => {
        const pick = sel => {
          const el = document.querySelector(sel);
          if (!el) return null;
          const r = el.getBoundingClientRect();
          const cs = getComputedStyle(el);
          return {
            left: Math.round(r.left * 10) / 10,
            top: Math.round(r.top * 10) / 10,
            right: Math.round(r.right * 10) / 10,
            width: Math.round(r.width * 10) / 10,
            height: Math.round(r.height * 10) / 10,
            fontSize: cs.fontSize,
            lineHeight: cs.lineHeight,
          };
        };
        return {
          head: pick('[data-design-id="inbox-title-cut"]'),
          grid: pick('[data-design-id="inbox-cut"]'),
          clean: pick('[data-design-id="inbox-clean"]'),
          gone: pick('[data-design-id="inbox-gone"]'),
          dock: pick('[data-design-id="inbox-bar-cut"]'),
          cols: document.querySelector('.tg3') ? getComputedStyle(document.querySelector('.tg3')).gridTemplateColumns.split(' ').filter(Boolean).length : 0,
          scrollH: Math.ceil(document.documentElement.scrollHeight),
          overflow: document.documentElement.scrollWidth > window.innerWidth,
        };
      });
      if (width > 760) {
        await p2.evaluate(h => {
          const sc = document.querySelector('.side-content');
          if (sc) {
            sc.style.minHeight = `${h}px`;
            sc.style.height = `${h}px`;
          }
        }, height);
      }
      const fullH = Math.max(height, geom.scrollH);
      if (fullH > height) {
        await p2.setViewportSize({width, height: fullH});
        await p2.evaluate(() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))));
      }
      let lastErr = null;
      let ok = false;
      for (let attempt = 0; attempt < 2; attempt++) {
        try {
          await p2.screenshot({path: join(f44bDir, `${name}.png`), type: 'png', animations: 'disabled', fullPage: true});
          ok = true;
          break;
        } catch (err) {
          lastErr = err;
        }
      }
      if (!ok) throw lastErr;
      return geom;
    } finally {
      await ctx2.close();
    }
  }
  const cutGeomU = await captureCutFull('inbox-cut-u-full', 1594, 884, 2);
  const cutGeomD = await captureCutFull('inbox-cut-d-full', 1920, 1080, 1);
  const cutGeomM = await captureCutFull('inbox-cut-m-full', 390, 844, 2);
  console.log('CUT_GEOM ' + JSON.stringify({u: cutGeomU, d: cutGeomD, m: cutGeomM}));

  // 12) Offline state
  await page.evaluate(() => window.__handle.setState('offline'));
  await page.waitForTimeout(80);
  assert.match(await page.locator('.inbox-cut').innerText(), /制作台停了/);

  assert.deepEqual(unexpected404s, [], `Unexpected 404 responses: ${JSON.stringify(unexpected404s)}`);
  assert.deepEqual(errors, [], `Browser errors: ${JSON.stringify(errors)}`);
  console.log('PASS F33 inbox-cut UI checks');
} finally {
  await browser.close();
}
"""


def test_restore_tier_trashed_item_interrupted_recovery():
    """F44 #3: crash between moving file back and writing receipt recovers cleanly."""
    import shutil
    import tempfile
    from types import SimpleNamespace
    from scripts.atomic_write import write_bytes_atomic
    from scripts.intake import footage_tiers
    from scripts.media import file_sha256
    from tests.test_inbox_walkthrough import _TempTrashBackend

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        work_root = root / "work"
        state_dir = root / "state"
        trash_dir = root / "trash"
        work_root.mkdir()
        state_dir.mkdir()
        target = work_root / "clip.mp4"
        write_bytes_atomic(target, b"synthetic-video-payload")
        orig_sha = file_sha256(target)

        trash = _TempTrashBackend(trash_dir)
        app = SimpleNamespace(
            store=SimpleNamespace(state_dir=state_dir),
            trash_backend=trash,
            media_root=work_root,
        )
        res = footage_tiers.apply_tiers(
            "plan-f44-r2",
            [{"assetId": "a1", "tier": footage_tiers.TIER_CUT, "action": "cut", "reasonCode": "black"}],
            items=[{"assetId": "a1", "path": str(target), "sha256": orig_sha, "bytes": target.stat().st_size}],
            work_root=work_root,
            media_root=work_root,
            cut_mode="trash",
            app=app,
            key="k-f44-r2",
        )
        assert not target.exists()
        recent = footage_tiers.list_recent_tier_trashed(app)
        assert len(recent["items"]) == 1
        rid = recent["items"][0]["receiptId"]

        # Simulate crash between moving file back to original path and writing receipt.
        trashed_files = trash.remaining_files()
        assert len(trashed_files) == 1
        shutil.copy2(trashed_files[0], target)

        out = footage_tiers.restore_tier_trashed_item(rid, app=app)
        assert out["restored"] is True
        assert out["restoredFrom"] == "already_restored"
        assert out["sha256"] == orig_sha
        assert target.is_file() and file_sha256(target) == orig_sha
        assert footage_tiers.list_recent_tier_trashed(app)["items"] == []

        # Different file at target must fail with 「原来的位置已经有别的文件」.
        target2 = work_root / "other.mp4"
        write_bytes_atomic(target2, b"original-other-payload")
        orig_sha2 = file_sha256(target2)
        footage_tiers.apply_tiers(
            "plan-f44-r2-b",
            [{"assetId": "a2", "tier": footage_tiers.TIER_CUT, "action": "cut", "reasonCode": "black"}],
            items=[{"assetId": "a2", "path": str(target2), "sha256": orig_sha2, "bytes": target2.stat().st_size}],
            work_root=work_root,
            media_root=work_root,
            cut_mode="trash",
            app=app,
            key="k-f44-r2-b",
        )
        rid2 = footage_tiers.list_recent_tier_trashed(app)["items"][0]["receiptId"]
        write_bytes_atomic(target2, b"different-file-content")
        try:
            footage_tiers.restore_tier_trashed_item(rid2, app=app)
            raise AssertionError("expected FootageTiersError when different file exists at target")
        except footage_tiers.FootageTiersError as exc:
            assert exc.status == 409
            assert "原来的位置已经有别的文件" in exc.message


if __name__ == "__main__":
    unittest.main()

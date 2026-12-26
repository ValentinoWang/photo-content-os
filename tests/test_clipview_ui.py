"""Unit, real-server, and Playwright UI tests for shared clipview modal and library integration (F29)."""
from __future__ import annotations

import hashlib
import io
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


def _make_1s_mp4(path: Path, color: str = "#3e5c56", size: str = "320x180") -> bool:
    if not shutil.which("ffmpeg"):
        return False
    proc = subprocess.run(
        [
            "ffmpeg", "-y", "-nostdin", "-loglevel", "error",
            "-f", "lavfi", "-i", f"color=c={color}:s={size}:d=1:r=24",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            "-an", str(path),
        ],
        capture_output=True,
        timeout=30,
    )
    return proc.returncode == 0 and path.exists()


class ClipViewStaticTests(unittest.TestCase):
    def test_clipview_contract_and_styles(self):
        js = (SYSTEM / "studio/static/ui/clipview.js").read_text(encoding="utf-8")
        self.assertIn("export function openClipView", js)
        self.assertIn("document.body.append(dialog)", js)
        self.assertIn("这张读不出来", js)
        self.assertIn("@media (hover:hover)", js)
        self.assertIn("flex:none", js)
        self.assertIn("border-radius:12px", js)
        self.assertIn("border-radius:6px", js)
        self.assertIn("data-design-id", js)
        self.assertIn("library-shots", js)
        self.assertIn("library-orig", js)
        self.assertIn("library-detail", js)
        self.assertIn('h2 class="sec-title', js)
        self.assertIn("data-range-badge", js)
        self.assertIn("clipview-stage-state", js)
        self.assertIn("clipview-retry", js)
        for bad_var in ("--glass", "--ok-ink", "--warn-ink"):
            self.assertNotIn(bad_var, js)

    def test_library_removes_aside_and_hides_fine_when_empty(self):
        lib = (SYSTEM / "studio/static/pages/library.js").read_text(encoding="utf-8")
        self.assertIn("from '/ui/clipview.js'", lib)
        self.assertNotIn('<aside class="lib-side"', lib)
        self.assertIn('data-slot="where"', lib)
        self.assertIn('data-slot="said"', lib)
        self.assertIn('data-slot="tags"', lib)
        self.assertIn("fineForm.hidden = !isSearching || data.hits.length === 0", lib)

    @unittest.skipUnless(os.environ.get("PLAYWRIGHT_MODULE"), "需要开发机浏览器")
    def test_clipview_real_studio_routes(self):
        """Open clipview against a real StudioApplication serving /api/footage/frame and /api/footage/clip."""
        from PIL import Image
        from scripts.atomic_write import write_bytes_atomic, write_json_atomic
        from studio.desk.sessions import issue_session
        from studio.project_store import ProjectStore
        from studio.server import StudioApplication

        with tempfile.TemporaryDirectory(prefix="clipview-real-") as tmp:
            root = Path(tmp).resolve()
            state_dir = root / "state"
            media_root = root / "media"
            staging_dir = media_root / ".inbox"
            project_dir = media_root / "trip"
            for d in (state_dir, media_root, staging_dir, project_dir):
                d.mkdir(parents=True, exist_ok=True)

            photo_path = project_dir / "hill.jpg"
            buf = io.BytesIO()
            Image.new("RGB", (640, 360), (62, 92, 86)).save(buf, format="JPEG", quality=90)
            write_bytes_atomic(photo_path, buf.getvalue(), random_temp=True, cleanup="always")

            video_path = project_dir / "clip.mp4"
            has_video = _make_1s_mp4(video_path)
            media_path = video_path if has_video else photo_path
            media_sha = hashlib.sha256(media_path.read_bytes()).hexdigest()
            media_size = media_path.stat().st_size
            scan_id = "c" * 64
            asset_id = "1" * 32

            manifest = {
                "manifest_version": 2,
                "project_dir": str(project_dir),
                "items": [{
                    "assetId": asset_id,
                    "media_id": asset_id[:12],
                    "filename": media_path.name,
                    "relative_path": media_path.name,
                    "absolute_path": str(media_path),
                    "media_type": "video" if has_video else "image",
                    "sha256": media_sha,
                    "file_signature": [0, media_size, 0, 0],
                }],
            }
            write_json_atomic(staging_dir / f"{scan_id}.json", manifest, random_temp=True, cleanup="always")

            with mock.patch.dict(os.environ, {"LOCAL_MEDIA_ROOT": str(media_root)}):
                store = ProjectStore(state_dir)
                store.create_project(title="实测项目", local_workspace=str(project_dir))
                app = StudioApplication(store)
                server = ThreadingHTTPServer(("127.0.0.1", 0), app.handler())
                port = server.server_address[1]
                base = f"http://127.0.0.1:{port}"
                app.video_workflow.origin = base
                app.server = server
                server.desk_sessions = issue_session(state_dir, base + "/")
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    sessions = server.desk_sessions
                    cookie_pair = sessions.exchange(sessions.link.split("#")[1]).split(";")[0]
                    cookie_name, cookie_value = cookie_pair.split("=", 1)
                    cfg = {
                        "base": base,
                        "cookieName": cookie_name,
                        "cookieValue": cookie_value,
                        "scanId": scan_id,
                        "assetId": asset_id,
                        "hasVideo": has_video,
                        "version": media_sha[:8],
                    }
                    result = subprocess.run(
                        ["node", "--input-type=module"],
                        cwd=SYSTEM / "studio/static",
                        input=f"const CFG = {json.dumps(cfg)};\n" + REAL_BROWSER,
                        text=True,
                        capture_output=True,
                        timeout=60,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr[-2500:] + "\n" + result.stdout[-1000:])
                finally:
                    server.shutdown()
                    app.review_jobs.close()
                    try:
                        app.video_workflow.close()
                    finally:
                        server.server_close()
                    thread.join(timeout=5)

    @unittest.skipUnless(os.environ.get("PLAYWRIGHT_MODULE"), "需要开发机浏览器")
    def test_clipview_interactions_and_screenshots(self):
        mp4_hex = ""
        with tempfile.NamedTemporaryFile(suffix=".mp4") as tmp:
            if _make_1s_mp4(Path(tmp.name), size="160x90"):
                mp4_hex = Path(tmp.name).read_bytes().hex()
        result = subprocess.run(
            ["node", "--input-type=module"],
            cwd=SYSTEM / "studio/static",
            input=f"const TINY_MP4_HEX = {json.dumps(mp4_hex)};\n" + BROWSER,
            text=True,
            capture_output=True,
            timeout=120,
        )
        self.assertEqual(result.returncode, 0, result.stderr[-2500:] + "\n" + result.stdout[-1000:])


REAL_BROWSER = r"""
const {chromium} = await import(process.env.PLAYWRIGHT_MODULE.replace(/index\.js$/, 'index.mjs'));
import assert from 'node:assert/strict';

const browser = await chromium.launch({executablePath: process.env.VIDEO_RENDER_BROWSER || undefined});
try {
  const context = await browser.newContext({viewport: {width: 1440, height: 900}});
  await context.addCookies([{
    name: CFG.cookieName,
    value: CFG.cookieValue,
    url: CFG.base,
  }]);
  const page = await context.newPage();
  page.setDefaultTimeout(8000);
  const frameResponses = [];
  const clipResponses = [];
  page.on('response', resp => {
    const u = resp.url();
    if (u.includes('/api/footage/frame/')) frameResponses.push({status: resp.status(), ct: resp.headers()['content-type'] || ''});
    if (u.includes('/api/footage/clip/')) clipResponses.push({status: resp.status(), acceptRanges: resp.headers()['accept-ranges'] || '', ct: resp.headers()['content-type'] || ''});
  });

  await page.goto(`${CFG.base}/`);
  await page.waitForTimeout(200);

  await page.evaluate(async cfg => {
    const {openClipView} = await import('/ui/clipview.js');
    window.__realCv = openClipView({
      item: {
        assetId: cfg.assetId,
        version: 1,
        title: '实测素材 01',
        fileName: cfg.hasVideo ? 'clip.mp4' : 'hill.jpg',
        kind: cfg.hasVideo ? 'video' : 'photo',
        durationMs: cfg.hasVideo ? 1000 : null,
        facts: '走真实制作台接口读取画面与分段视频流。',
        tags: ['实测'],
        frame: `/api/footage/frame/${cfg.scanId}/${cfg.assetId}?v=${cfg.version}`,
        clipUrl: cfg.hasVideo ? `/api/footage/clip/${cfg.scanId}/${cfg.assetId}` : '',
        segments: [],
      },
      footer: {primaryLabel: '加进去', onPrimary: () => {}},
    });
  }, CFG);

  const dlg = page.locator('body > dialog.clipd[open]');
  await dlg.waitFor();
  const focusCheck = await page.evaluate(() => {
    const active = document.activeElement;
    return {
      isTitle: active?.matches('dialog.clipd [data-as="name"]') ?? false,
      isClose: active?.matches('dialog.clipd [data-close]') ?? false,
      outlineStyle: active ? getComputedStyle(active).outlineStyle : '',
    };
  });
  assert.equal(focusCheck.isTitle, true, `expected focus on title, got ${JSON.stringify(focusCheck)}`);
  assert.equal(focusCheck.isClose, false, 'must not focus close button on open');
  assert.equal(focusCheck.outlineStyle, 'none', 'title focus must not draw outline box');
  await page.keyboard.press('Tab');
  assert.equal(
    await page.evaluate(() => Boolean(document.activeElement?.closest('dialog.clipd'))),
    true,
    'Tab from title must move focus inside dialog'
  );
  if (CFG.hasVideo) {
    const playCheck = await dlg.locator('[data-play] svg').evaluate(svg => {
      const r = svg.getBoundingClientRect();
      return {d: svg.querySelector('path')?.getAttribute('d'), w: Math.round(r.width), h: Math.round(r.height)};
    });
    assert.equal(playCheck.d, 'M6 4v16l14-8z');
    assert.ok(playCheck.w >= 23 && playCheck.h >= 23, `play icon too small: ${JSON.stringify(playCheck)}`);
  }
  const stageCheck = await dlg.locator('.stage').evaluate(el => Math.round(el.getBoundingClientRect().width));
  assert.ok(stageCheck > 600, `stage must not be capped by review.css 560px: ${stageCheck}`);
  const tagBorder = await dlg.locator('.clip-tag').first().evaluate(el => getComputedStyle(el).borderTopWidth);
  assert.equal(tagBorder, '0px', `clip-tag must not leak border from review.css: ${tagBorder}`);
  const img = dlg.locator('.stage .pic img');
  await img.waitFor();
  await page.waitForFunction(() => {
    const el = document.querySelector('body > dialog.clipd[open] .stage .pic img');
    return el && el.complete && el.naturalWidth > 0;
  });
  assert.ok(frameResponses.some(r => r.status === 200 && r.ct.startsWith('image/jpeg')),
    `expected real 200 image/jpeg from /api/footage/frame, got ${JSON.stringify(frameResponses)}`);

  if (CFG.hasVideo) {
    await dlg.locator('[data-play]').click();
    const vid = dlg.locator('video.stage-video[controls]');
    await vid.waitFor();
    await page.waitForTimeout(500);
    assert.ok(clipResponses.some(r => (r.status === 206 || r.status === 200) && r.acceptRanges.includes('bytes')),
      `expected real byte-range response from /api/footage/clip, got ${JSON.stringify(clipResponses)}`);
  }

  await page.evaluate(() => window.__realCv.dispose());
  console.log('PASS real studio footage routes', {frameResponses, clipResponses});
} finally {
  await browser.close();
}
"""


BROWSER = r"""
const {chromium} = await import(process.env.PLAYWRIGHT_MODULE.replace(/index\.js$/, 'index.mjs'));
import {readFile, mkdir} from 'node:fs/promises';
import {homedir} from 'node:os';
import {join} from 'node:path';
import assert from 'node:assert/strict';

const outDir = join(homedir(), '.photo-content-os/evidence/pdesk-r7-f29');
await mkdir(outDir, {recursive: true});

function svgImage(w, h, bg, accent, label) {
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}">
    <defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="${bg}"/><stop offset="100%" stop-color="${accent}"/>
    </linearGradient></defs>
    <rect width="${w}" height="${h}" fill="url(#g)"/>
    <circle cx="${Math.round(w*0.52)}" cy="${Math.round(h*0.42)}" r="${Math.round(Math.min(w,h)*0.16)}" fill="rgba(255,255,255,0.28)"/>
    <path d="M0 ${Math.round(h*0.72)} Q ${Math.round(w*0.35)} ${Math.round(h*0.52)} ${Math.round(w*0.6)} ${Math.round(h*0.68)} T ${w} ${Math.round(h*0.62)} V ${h} H 0 Z" fill="rgba(13,19,20,0.36)"/>
    <text x="${Math.round(w*0.5)}" y="${Math.round(h*0.86)}" font-family="sans-serif" font-size="${Math.round(Math.min(w,h)*0.07)}" fill="rgba(255,255,255,0.85)" text-anchor="middle">${label}</text>
  </svg>`;
  return Buffer.from(svg, 'utf-8');
}

const PICS = {
  clip: svgImage(1280, 720, '#3e5c56', '#d8b47c', '山脊背影 16:9'),
  tall: svgImage(720, 1280, '#231f2e', '#d99a6c', '灯串 9:16'),
  photo: svgImage(1280, 853, '#3b556e', '#f0be78', '农舍日落 3:2'),
  orig: svgImage(1280, 853, '#5c4a38', '#2a241f', '手里的相机 已修'),
  fresh: svgImage(720, 1280, '#1e2736', '#a8c2d8', '晚会灯光 9:16'),
};

const TINY_MP4 = TINY_MP4_HEX ? Buffer.from(TINY_MP4_HEX, 'hex') : Buffer.from([
  0x00,0x00,0x00,0x18,0x66,0x74,0x79,0x70,0x6d,0x70,0x34,0x32,
  0x00,0x00,0x00,0x00,0x6d,0x70,0x34,0x32,0x69,0x73,0x6f,0x6d,
]);

const FIXTURE_HITS = [
  {
    assetId: 'a-clip', version: 1, title: '山脊背影 01', fileName: '20260515_山路_山脊背影_01.mov',
    facts: '一个人背着包站在山脊上，光从背后来。', capturedAt: '2026-05-15T18:42:00',
    place: '2026 / 20260515_山路', orientation: 'landscape', durationMs: 14000,
    projectId: 'p1', projectName: '周末去山里', starred: true, best: true, useCount: 1,
    publicStatus: '可以', tags: ['人物', '背影', '逆光', '山', '开场'],
    places: {pc: true, disk: true},
    frame: '/api/footage/frame/s1/a-clip?v=11111111',
    clipUrl: '/api/footage/clip/s1/a-clip',
    bestSegment: 1,
    segments: [
      {startMs: 2000, endMs: 5000, visual: '背着包往上走，手扶石头', stable: true},
      {startMs: 6000, endMs: 9000, visual: '站上山脊，光从背后来', stable: true},
      {startMs: 10000, endMs: 13000, visual: '转身往回看', stable: false},
    ],
  },
  {
    assetId: 'a-photo', version: 1, title: '农舍日落 01', fileName: '20260515_山路_农舍日落_01.heic',
    kind: 'photo', facts: '太阳落到农舍后面，草地发亮。', capturedAt: '2026-05-15T18:50:00',
    place: '2026 / 20260515_山路', orientation: 'landscape', durationMs: null,
    projectId: 'p1', projectName: '周末去山里', starred: false, useCount: 1,
    publicStatus: '可以', tags: ['空镜', '日落', '房子', '草地'],
    places: {pc: true, disk: true},
    frame: '/api/footage/frame/s1/a-photo?v=22222222',
  },
  {
    assetId: 'a-tall', version: 1, title: '灯串 01', fileName: '20260509_老街_灯串_01.mov',
    facts: '老街上方挂满灯串，路面反着光。', capturedAt: '2026-05-09T19:48:00',
    place: '2026 / 20260509_老街', orientation: 'portrait', durationMs: 11000,
    projectId: 'p2', projectName: '城市夜晚', starred: true, useCount: 1,
    publicStatus: '可以', tags: ['夜景', '空镜', '街道', '灯'],
    places: {pc: true, disk: false},
    speech: {startMs: 5000, endMs: 9000, text: '这条街的灯要到九点才全亮'},
    frame: '/api/footage/frame/s1/a-tall?v=33333333',
    clipUrl: '/api/footage/clip/s1/a-tall',
    bestSegment: 0,
    segments: [
      {startMs: 2000, endMs: 7000, visual: '灯串亮着，路面反光', stable: true},
      {startMs: 8000, endMs: 10000, visual: '有人从镜头前走过', stable: true},
    ],
  },
  {
    assetId: 'a-orig', version: 1, title: '手里的相机 01', fileName: '20260515_山路_手里的相机_01_已修.jpg',
    kind: 'photo', facts: '一只手握着老相机，背景是毛衣。', capturedAt: '2026-05-15T17:26:00',
    place: '2026 / 20260515_山路', orientation: 'landscape', durationMs: null,
    projectId: 'p1', projectName: '周末去山里', starred: true, useCount: 1,
    publicStatus: '可以', tags: ['特写', '手', '相机', '转场'],
    places: {pc: true, disk: true},
    original: {assetId: 'a-orig-raw', version: 1, title: '手里的相机 原片', partNo: null},
    frame: '/api/footage/frame/s1/a-orig?v=44444444',
  },
  {
    assetId: 'a-new', version: 1, title: '晚会灯光 01', fileName: '20250620_毕业典礼_晚会灯光_01.mov',
    facts: '台上的灯扫过人群，有人举着手。', capturedAt: '2025-06-20T20:15:00',
    place: '2025 / 20250620_毕业典礼', orientation: 'portrait', durationMs: 12000,
    projectId: 'p3', projectName: '毕业那天', starred: false, useCount: 0,
    publicStatus: '先别，里面有同学', tags: ['夜景', '人群', '舞台', '灯光'],
    places: {pc: false, disk: true},
    frame: '/api/footage/frame/s1/a-new?v=66666666',
    clipUrl: '/api/footage/clip/s1/a-new',
    segments: [],
  },
  {
    assetId: 'a-404', version: 1, title: '坏图素材 01', fileName: '20260510_测试_坏图_01.mov',
    facts: '这张图返回 404，应显示灰底与提示。', capturedAt: '2026-05-10T12:00:00',
    place: '2026 / 20260510_测试', orientation: 'landscape', durationMs: 8000,
    projectId: 'p1', projectName: '周末去山里', starred: false, useCount: 0,
    publicStatus: '可以', tags: ['测试'],
    places: {pc: true, disk: false},
    frame: '/api/footage/frame/s1/a-404?v=55555555',
    clipUrl: '/api/footage/clip/s1/a-404',
    segments: [],
  },
];

const shot = (page, name, opts = {}) =>
  page.screenshot({path: join(outDir, name), type: 'jpeg', quality: 82, ...opts});

const checkUniqueSlots = async (page, label) => {
  for (const s of ['where', 'said', 'tags']) {
    const n = await page.locator(`[data-slot="${s}"]`).count();
    assert.equal(n, 1, `${label}: expected exactly 1 [data-slot="${s}"], got ${n}`);
  }
};

const browser = await chromium.launch({executablePath: process.env.VIDEO_RENDER_BROWSER || undefined});
try {
  const page = await browser.newPage();
  page.setDefaultTimeout(5000);
  const errors = [];
  const requestedWidths = [];
  const requestedClips = [];
  page.on('pageerror', e => errors.push(e.message));

  await page.route('**/*', async r => {
    const url = new URL(r.request().url());
    const p = url.pathname;
    if (p === '/') {
      return r.fulfill({
        contentType: 'text/html',
        body: '<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">' +
              '<link rel="stylesheet" href="/typography-tokens.css"><link rel="stylesheet" href="/styles.css"><link rel="stylesheet" href="/review.css">' +
              '<main id="desk-page" style="padding:24px"></main>',
      });
    }
    if (p.startsWith('/api/footage/frame/')) {
      const id = p.split('/').pop();
      requestedWidths.push(`${id}:w=${url.searchParams.get('w')}`);
      if (id === 'a-404') return r.fulfill({status: 404, body: 'missing'});
      const buf = id === 'a-tall' ? PICS.tall : id === 'a-photo' ? PICS.photo : id === 'a-orig' ? PICS.orig : id === 'a-new' ? PICS.fresh : PICS.clip;
      return r.fulfill({status: 200, contentType: 'image/svg+xml', body: buf});
    }
    if (p.startsWith('/api/footage/clip/')) {
      requestedClips.push(p);
      const range = r.request().headers()['range'];
      if (range) {
        const m = /^bytes=(\d+)-(\d*)$/.exec(range);
        const start = m ? Number(m[1]) : 0;
        const end = m && m[2] ? Math.min(Number(m[2]), TINY_MP4.length - 1) : TINY_MP4.length - 1;
        return r.fulfill({
          status: 206,
          headers: {'Accept-Ranges': 'bytes', 'Content-Range': `bytes ${start}-${end}/${TINY_MP4.length}`},
          contentType: 'video/mp4',
          body: TINY_MP4.subarray(start, end + 1),
        });
      }
      return r.fulfill({status: 200, headers: {'Accept-Ranges': 'bytes'}, contentType: 'video/mp4', body: TINY_MP4});
    }
    if (['/styles.css', '/review.css', '/pages/library.js', '/ui/clipview.js', '/typography-tokens.css'].includes(p)) {
      const file = p === '/typography-tokens.css' ? '../../design/generated/typography-tokens.css' : p.slice(1);
      return r.fulfill({body: await readFile(file), contentType: p.endsWith('js') ? 'text/javascript' : 'text/css'});
    }
    return r.abort();
  });

  // 1. Empty state hides .lib-fine row.
  await page.setViewportSize({width: 1440, height: 900});
  await page.goto('http://127.0.0.1:8765/');
  await page.evaluate(async () => {
    const {mount} = await import('/pages/library.js');
    const root = document.querySelector('main');
    const stateBlock = (s, o = {}) => `<div class="desk-state" data-design-state="${s}">${o.title || s}</div>`;
    window.__libHandle = mount({
      root, signal: new AbortController().signal, draft: {}, stateBlock, onDispose(){}, go(){}, catalog: [],
      run: async () => ({data: {hits: [], total: 0, revision: 1, projects: [], cursor: null}}),
    });
  });
  await page.locator('[data-design-state="empty"]').waitFor();
  assert.equal(await page.locator('.lib-fine').isVisible(), false, 'empty library must hide .lib-fine');
  await shot(page, 'library-empty-pc.jpg', {fullPage: true});

  // 2. Populated library at 1440, 1710 (library-w2), and 390 (library-m-full).
  await page.goto('http://127.0.0.1:8765/');
  await page.evaluate(async hits => {
    const {mount} = await import('/pages/library.js');
    const root = document.querySelector('main');
    const stateBlock = (s, o = {}) => `<div class="desk-state" data-design-state="${s}">${o.title || s}</div>`;
    window.__libHandle = mount({
      root, signal: new AbortController().signal, draft: {}, stateBlock, onDispose(){}, go(){}, catalog: [],
      run: async (op, args) => {
        if (op === 'assets.list') {
          return {data: {hits, total: hits.length, revision: 1, projects: [{projectId: 'p1', name: '周末去山里'}, {projectId: 'p2', name: '城市夜晚'}, {projectId: 'p3', name: '毕业那天'}], cursor: null}};
        }
        if (op === 'assets.show') {
          if (args?.assetId === 'a-orig-raw') {
            return {data: {asset: {assetId: 'a-orig-raw', version: 1, title: '手里的相机 原片', facts: '未修原片。',
                                   kind: 'photo', tags: ['原片'], frame: '/api/footage/frame/s1/a-orig?v=raw'}}};
          }
          return {data: {asset: hits.find(h => h.assetId === args?.assetId) || null}};
        }
        if (op === 'works.list') {
          return {data: {works: [{projectId: 'p1', title: '湖边骑行 · 第一视角'}]}};
        }
        if (op === 'assets.add') {
          return {data: {starred: true, favorites: [], take: null}};
        }
        return {data: {images: []}};
      },
    });
  }, FIXTURE_HITS);

  await page.locator('[data-asset]').first().waitFor();
  assert.equal(await page.locator('.lib-fine').isVisible(), false, 'unsearched library hides .lib-fine');
  assert.equal(await page.locator('[data-asset="0"]').getAttribute('aria-pressed'), 'false', 'no card selected on initial load');
  assert.equal(await page.locator('aside.lib-side').count(), 0, 'old aside must be removed');
  await checkUniqueSlots(page, 'library-closed');
  await shot(page, 'library-pc-full.jpg', {fullPage: true});

  await page.setViewportSize({width: 1710, height: 1050});
  await page.waitForTimeout(80);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await shot(page, 'library-w2.jpg', {fullPage: true});

  await page.setViewportSize({width: 1440, height: 900});
  const firstCard = page.locator('[data-asset="0"]');
  await firstCard.focus();
  await firstCard.click();
  const dlg = page.locator('body > dialog.clipd[open]');
  await dlg.waitFor();
  const focusCheck = await page.evaluate(() => {
    const active = document.activeElement;
    return {
      isTitle: active?.matches('dialog.clipd [data-as="name"]') ?? false,
      isClose: active?.matches('dialog.clipd [data-close]') ?? false,
      outlineStyle: active ? getComputedStyle(active).outlineStyle : '',
    };
  });
  assert.equal(focusCheck.isTitle, true, `expected focus on title, got ${JSON.stringify(focusCheck)}`);
  assert.equal(focusCheck.isClose, false, 'must not focus close button on open');
  assert.equal(focusCheck.outlineStyle, 'none', 'title focus must not draw outline box');
  await page.keyboard.press('Tab');
  assert.equal(
    await page.evaluate(() => Boolean(document.activeElement?.closest('dialog.clipd'))),
    true,
    'Tab from title must move focus inside dialog'
  );
  const playCheck = await dlg.locator('[data-play] svg').evaluate(svg => {
    const r = svg.getBoundingClientRect();
    return {d: svg.querySelector('path')?.getAttribute('d'), w: Math.round(r.width), h: Math.round(r.height)};
  });
  assert.equal(playCheck.d, 'M6 4v16l14-8z');
  assert.ok(playCheck.w >= 23 && playCheck.h >= 23, `play icon too small: ${JSON.stringify(playCheck)}`);
  const stageCheck = await dlg.locator('.stage').evaluate(el => Math.round(el.getBoundingClientRect().width));
  assert.ok(stageCheck > 600, `stage must not be capped by review.css 560px: ${stageCheck}`);
  const tagBorder = await dlg.locator('.clip-tag').first().evaluate(el => getComputedStyle(el).borderTopWidth);
  assert.equal(tagBorder, '0px', `clip-tag must not leak border from review.css: ${tagBorder}`);
  await checkUniqueSlots(page, 'library-modal-open');
  assert.equal(await dlg.locator('h2.sec-title').innerText(), '山脊背影 01');
  assert.equal(await dlg.locator('[data-prev]').isHidden(), true, 'first item hides prev arrow');
  assert.equal(await dlg.locator('[data-next]').isHidden(), false);
  await page.waitForTimeout(150);
  assert.ok(requestedWidths.includes('a-clip:w=1280'), `expected w=1280, got ${requestedWidths}`);
  assert.ok(requestedWidths.includes('a-clip:w=320'), `expected w=320, got ${requestedWidths}`);

  // Library now wires real footer (works.list + footage.take + undo) and star (assets.add).
  await page.waitForTimeout(80);
  assert.equal(await dlg.locator('.crf').isVisible(), true, 'library modal shows .crf with real footer');
  assert.equal(await dlg.locator('.shz > header .ty-note').innerText(), '点哪段放哪段，加进作品也用这一段');

  // Auto-select "best" segment (index 1) on open; click once returns to whole clip, click again re-selects.
  assert.equal(await dlg.locator('[data-seg="1"]').getAttribute('aria-pressed'), 'true', 'best segment must be preselected on open');
  assert.equal(await dlg.locator('.tlb i.on').count(), 1, 'best segment timeline bar must be highlighted');
  await shot(page, 'library-clip-pc.jpg');
  await dlg.locator('[data-seg="1"]').click();
  assert.equal(await dlg.locator('[data-seg="1"]').getAttribute('aria-pressed'), 'false', 'clicking active segment clears selection');
  assert.equal(await dlg.locator('.tlb i.on').count(), 0);
  await dlg.locator('[data-seg="1"]').click();
  assert.equal(await dlg.locator('[data-seg="1"]').getAttribute('aria-pressed'), 'true');

  // Verify primary footer button is real and enabled for online asset.
  assert.equal(await dlg.locator('[data-added]').innerText(), '加进去');
  assert.equal(await dlg.locator('[data-added]').isDisabled(), false);

  // Click play -> requests clipUrl and mounts <video controls>.
  await dlg.locator('[data-play]').click();
  await page.waitForTimeout(200);
  assert.ok(requestedClips.some(u => u.includes('/api/footage/clip/s1/a-clip')), `expected clipUrl request, got ${requestedClips}`);
  if (TINY_MP4_HEX) {
    const vid = dlg.locator('video.stage-video[controls]');
    await vid.waitFor();
    assert.match(await vid.getAttribute('src'), /\/api\/footage\/clip\/s1\/a-clip/);
  }

  // Click next arrow button (verifies arrow button works).
  await dlg.locator('[data-next]').click();
  assert.equal(await dlg.locator('h2.sec-title').innerText(), '农舍日落 01');
  assert.equal(await dlg.locator('.shz').isVisible(), false);
  assert.equal(await dlg.locator('.crf').isVisible(), true);
  await shot(page, 'library-photo-pc.jpg');

  // Navigate to tall portrait video: bestSegment=0 auto-selected on open!
  await page.keyboard.press('ArrowRight');
  assert.equal(await dlg.locator('h2.sec-title').innerText(), '灯串 01');
  assert.equal(await dlg.locator('.stage .pic.tall').count(), 1);
  assert.equal(await dlg.locator('[data-seg="0"]').getAttribute('aria-pressed'), 'true', 'tall clip best segment must be preselected');
  assert.equal(await dlg.locator('.tlb i.on').count(), 1);
  const tallFit = await dlg.evaluate(el => {
    const s = el.querySelector('.stage').getBoundingClientRect();
    const i = el.querySelector('.stage .pic img').getBoundingClientRect();
    return {sw: Math.round(s.width), sh: Math.round(s.height), iw: Math.round(i.width), ih: Math.round(i.height)};
  });
  assert.ok(tallFit.ih <= tallFit.sh + 1 && tallFit.iw < tallFit.sw, `portrait image must fit inside stage: ${JSON.stringify(tallFit)}`);
  assert.match(await dlg.locator('[data-spoken]').innerText(), /这条街的灯要到九点才全亮/);
  // Clicking saidplay starts clip playback.
  await dlg.locator('[data-saidplay]').click();
  await page.waitForTimeout(150);
  assert.ok(requestedClips.some(u => u.includes('/api/footage/clip/s1/a-tall')), 'saidplay must trigger video clip request');
  await page.keyboard.press('ArrowLeft');
  await page.keyboard.press('ArrowRight');
  await page.waitForTimeout(80);
  await shot(page, 'library-tall-pc.jpg');
  await shot(page, 'library-said-pc.jpg');

  await page.keyboard.press('ArrowRight');
  assert.equal(await dlg.locator('h2.sec-title').innerText(), '手里的相机 01');
  assert.match(await dlg.locator('[data-design-id="library-orig"]').innerText(), /这是已修版，原片也留着，没改名/);
  await shot(page, 'library-orig-pc.jpg');
  // Clicking "看原片" switches item via assets.show (real effect).
  await dlg.locator('[data-original]').click();
  await page.waitForFunction(() => document.querySelector('body > dialog.clipd[open] h2.sec-title')?.textContent === '手里的相机 原片');
  // Re-open wall card index 4 (a-new, places.pc=false): footer shows disabled "插上外接盘再取".
  await dlg.locator('[data-close]').click();
  await page.locator('[data-asset="4"]').click();
  await dlg.waitFor();
  assert.equal(await dlg.locator('h2.sec-title').innerText(), '晚会灯光 01');
  assert.equal(await dlg.locator('[data-smallpic]').isVisible(), true);
  assert.match(await dlg.locator('[data-placenote]').innerText(), /外接盘没插，小样照样能看/);
  assert.equal(await dlg.locator('.crf').isVisible(), true);
  assert.equal(await dlg.locator('[data-added]').innerText(), '插上外接盘再取');
  assert.equal(await dlg.locator('[data-added]').isDisabled(), true);
  await shot(page, 'library-new-pc.jpg');

  await page.keyboard.press('ArrowRight');
  assert.equal(await dlg.locator('h2.sec-title').innerText(), '坏图素材 01');
  assert.equal(await dlg.locator('[data-next]').isHidden(), true, 'last item hides next arrow');
  await dlg.locator('.stage.is-broken').waitFor();
  assert.equal(await dlg.locator('[data-play]').isHidden(), true, 'broken frame must hide play button');
  assert.match(await dlg.locator('.stage-err').innerText(), /这张读不出来/);
  await shot(page, 'library-broken-pc.jpg');

  // Close restores focus and keeps slot count at 1.
  await dlg.locator('[data-close]').click();
  assert.equal(await page.locator('body > dialog.clipd[open]').count(), 0);
  await checkUniqueSlots(page, 'library-after-close');
  // Verify on close: no card stays pressed.
  assert.equal(await page.locator('[data-asset][aria-pressed="true"]').count(), 0, 'closing dialog must clear aria-pressed');
  const focusedAttr = await page.evaluate(() => document.activeElement?.getAttribute('data-asset'));
  assert.equal(focusedAttr, '4', 'closing dialog must restore focus');

  // 390x844 mobile screenshots (wall + clip + photo + tall).
  await page.setViewportSize({width: 390, height: 844});
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await shot(page, 'library-m-full.jpg', {fullPage: true});

  await firstCard.click();
  await dlg.waitFor();
  assert.equal(await dlg.locator('[data-seg="1"]').getAttribute('aria-pressed'), 'true', 'mobile clip opens with best selected');
  const mobileChecks = await dlg.evaluate(el => {
    const close = el.querySelector('[data-close]').getBoundingClientRect();
    const stageStyle = getComputedStyle(el.querySelector('.stage'));
    return {
      overflow: el.scrollWidth > el.clientWidth + 1,
      docOverflow: document.documentElement.scrollWidth > innerWidth,
      closeH: close.height,
      stageFlex: stageStyle.flexGrow,
    };
  });
  assert.equal(mobileChecks.overflow, false, 'mobile dialog no horizontal overflow');
  assert.equal(mobileChecks.docOverflow, false, 'mobile doc no horizontal overflow');
  assert.ok(mobileChecks.closeH >= 40, JSON.stringify(mobileChecks));
  assert.equal(mobileChecks.stageFlex, '0', 'mobile stage must be flex:none');
  await shot(page, 'library-clip-m.jpg');

  // F18d: mobile clipview close-button clearance & scroll stability
  const f18dDir = join(homedir(), '.photo-content-os/evidence/pdesk-f18d');
  await mkdir(f18dDir, {recursive: true});
  const mCtx = await browser.newContext({viewport: {width: 390, height: 844}, deviceScaleFactor: 2});
  const mPage = await mCtx.newPage();
  mPage.setDefaultTimeout(8000);
  await mPage.route('**/*', async route => {
    const reqUrl = new URL(route.request().url());
    const p = reqUrl.pathname;
    if (p.startsWith('/api/footage/frame/')) {
      return route.fulfill({status: 200, contentType: 'image/svg+xml', body: PICS.clip});
    }
    if (p === '/typography-tokens.css') {
      return route.fulfill({status: 200, contentType: 'text/css; charset=utf-8', body: await readFile(join(process.cwd(), '../../design/generated/typography-tokens.css'), 'utf-8')});
    }
    const target = p === '/' ? join(process.cwd(), 'index.html') : join(process.cwd(), p.replace(/^\/+/, ''));
    try {
      const body = await readFile(target);
      const ext = target.split('.').pop();
      const ct = ext === 'js' ? 'text/javascript; charset=utf-8' : ext === 'css' ? 'text/css; charset=utf-8' : ext === 'html' ? 'text/html; charset=utf-8' : 'application/octet-stream';
      return route.fulfill({status: 200, contentType: ct, body});
    } catch {
      return route.fulfill({status: 404, body: 'not found'});
    }
  });
  await mPage.goto('http://127.0.0.1:4199/');
  await mPage.evaluate(async () => {
    document.querySelector('.topbar')?.setAttribute('hidden', '');
    const {openClipView} = await import('/ui/clipview.js');
    window.__f18dCv = openClipView({
      item: {
        assetId: 'a-clip-f18d', version: 1, title: '山脊背影 01',
        fileName: '20260515_山路_山脊背影_01.mov',
        facts: '一个人背着包站在山脊上，光从背后来。', capturedAt: '2026-05-15T18:42:00',
        place: '2026 / 20260515_山路', orientation: 'landscape', durationMs: 14000,
        starred: true, best: true, useCount: 1, publicStatus: '可以',
        tags: ['人物', '背影', '逆光', '山', '开场', '旅行', '户外', '日落'],
        places: {pc: true, disk: true},
        frame: '/api/footage/frame/s1/a-clip?v=11111111',
        bestSegment: 1,
        segments: [
          {startMs: 2000, endMs: 5000, visual: '背着包往上走，手扶石头', stable: true},
          {startMs: 6000, endMs: 9000, visual: '站上山脊，光从背后来', stable: true},
          {startMs: 10000, endMs: 13000, visual: '转身往回看', stable: false},
        ],
      },
      star: {isPressed: () => true, onToggle: () => {}},
      footer: {primaryLabel: '加进去', onPrimary: () => {}},
    });
  });
  const mDlg = mPage.locator('body > dialog.clipd[open]');
  await mDlg.waitFor();
  await mPage.waitForTimeout(80);
  const measureClip = async () => mDlg.evaluate(el => {
    const dr = el.getBoundingClientRect();
    const keep = el.querySelector('[data-star]').getBoundingClientRect();
    const cx = el.querySelector('[data-close]').getBoundingClientRect();
    const titleBox = el.querySelector('.crh > div').getBoundingClientRect();
    const h2 = el.querySelector('.crh h2').getBoundingClientRect();
    const intersects = !(keep.right <= cx.left || keep.left >= cx.right || keep.bottom <= cx.top || keep.top >= cx.bottom);
    return {
      scrollTop: el.scrollTop,
      keepRightGap: dr.right - keep.right,
      intersects,
      titleBoxH: titleBox.height,
      h2H: h2.height,
      keepRect: {left: keep.left, right: keep.right, top: keep.top, bottom: keep.bottom},
      cxRect: {left: cx.left, right: cx.right, top: cx.top, bottom: cx.bottom},
      isClear: el.classList.contains('is-crh-clear'),
    };
  });
  const mTop = await measureClip();
  assert.ok(Math.abs(mTop.keepRightGap - 16) <= 1, `unscrolled keep right gap must be 16±1px, got ${JSON.stringify(mTop)}`);
  await mPage.screenshot({path: join(f18dDir, 'library-clip-m.png'), animations: 'disabled'});

  // Scroll past video so close button approaches header row.
  await mDlg.evaluate(el => { el.scrollTop = 200; });
  await mPage.waitForTimeout(80);
  const mScrolled = await measureClip();
  assert.equal(mScrolled.isClear, true, `scrolled dialog should enable is-crh-clear: ${JSON.stringify(mScrolled)}`);
  assert.equal(mScrolled.intersects, false, `scrolled keep & close must not intersect: ${JSON.stringify(mScrolled)}`);
  await mPage.screenshot({path: join(f18dDir, 'library-clip-scrolled-m.png'), animations: 'disabled'});

  // Also test with a long wrapping title: scroll back and forth 5 times; title row height must never change.
  await mPage.evaluate(() => {
    window.__f18dCv.update({
      item: {
        assetId: 'a-clip-f18d-long', version: 1, title: '山脊背影 01 这是一个稍微长一点会换行的标题用来测不跳行',
        fileName: '20260515_山路_山脊背影_01.mov',
        facts: '一个人背着包站在山脊上，光从背后来。', capturedAt: '2026-05-15T18:42:00',
        place: '2026 / 20260515_山路', orientation: 'landscape', durationMs: 14000,
        starred: true, best: true, useCount: 1, publicStatus: '可以',
        tags: ['人物', '背影', '逆光', '山', '开场', '旅行', '户外', '日落'],
        places: {pc: true, disk: true},
        frame: '/api/footage/frame/s1/a-clip?v=11111111',
        bestSegment: 1,
        segments: [
          {startMs: 2000, endMs: 5000, visual: '背着包往上走，手扶石头', stable: true},
          {startMs: 6000, endMs: 9000, visual: '站上山脊，光从背后来', stable: true},
          {startMs: 10000, endMs: 13000, visual: '转身往回看', stable: false},
        ],
      },
    });
  });
  await mDlg.evaluate(el => { el.scrollTop = 0; });
  await mPage.waitForTimeout(40);
  const longTop = await measureClip();
  const baseTitleH = longTop.titleBoxH;
  const baseH2H = longTop.h2H;
  for (let i = 0; i < 5; i += 1) {
    await mDlg.evaluate(el => { el.scrollTop = 200; });
    await mPage.waitForTimeout(30);
    const s = await measureClip();
    assert.equal(s.intersects, false, `round ${i} scrolled intersect: ${JSON.stringify(s)}`);
    assert.equal(s.titleBoxH, baseTitleH, `round ${i} scrolled titleBox height jumped: ${s.titleBoxH} vs ${baseTitleH}`);
    assert.equal(s.h2H, baseH2H, `round ${i} scrolled h2 height jumped: ${s.h2H} vs ${baseH2H}`);
    await mDlg.evaluate(el => { el.scrollTop = 0; });
    await mPage.waitForTimeout(30);
    const u = await measureClip();
    assert.ok(Math.abs(u.keepRightGap - 16) <= 1, `round ${i} unscrolled gap drifted: ${JSON.stringify(u)}`);
    assert.equal(u.titleBoxH, baseTitleH, `round ${i} unscrolled titleBox height jumped: ${u.titleBoxH} vs ${baseTitleH}`);
    assert.equal(u.h2H, baseH2H, `round ${i} unscrolled h2 height jumped: ${u.h2H} vs ${baseH2H}`);
  }
  await mCtx.close();

  await page.keyboard.press('ArrowRight');
  await page.waitForTimeout(80);
  await shot(page, 'library-photo-m.jpg');

  await page.keyboard.press('ArrowRight');
  await page.waitForTimeout(80);
  await shot(page, 'library-tall-m.jpg');
  await dlg.locator('[data-close]').click();

  // Dispose library cleanly before testing standalone openClipView with real footer.onPrimary & injected slots.
  await page.evaluate(() => {
    window.__libHandle?.dispose();
    document.querySelector('main').replaceChildren();
  });

  // Verify video with segments and NO "best" marker opens with zero segments selected.
  await page.setViewportSize({width: 1440, height: 900});
  await page.evaluate(async () => {
    const {openClipView} = await import('/ui/clipview.js');
    window.__noBest = openClipView({
      item: {
        assetId: 'no-best', version: 1, title: '无最好标记 01', durationMs: 8000,
        frame: '/api/footage/frame/s1/a-clip?v=11111111', tags: ['测试'],
        segments: [
          {startMs: 0, endMs: 3000, visual: '第一段'},
          {startMs: 4000, endMs: 7000, visual: '第二段'},
        ],
      },
      footer: {primaryLabel: '加进去', onPrimary: () => {}},
    });
  });
  await dlg.waitFor();
  assert.equal(await dlg.locator('[data-seg][aria-pressed="true"]').count(), 0, 'no best marker must select nothing');
  assert.match(await dlg.locator('[data-addpart]').innerText(), /加的是整条，0:08/);
  assert.doesNotMatch(await dlg.locator('[data-meta-more]').innerText(), /用在/, 'inbox/default openClipView hides 用在 row when unused');
  assert.equal(await dlg.locator('.shz > header .ty-note').innerText(), '点哪段放哪段，加进作品也用这一段');
  await page.evaluate(() => window.__noBest.dispose());

  // Standalone openClipView WITH real footer.onPrimary: verify --ac-soft (#18727A) button color + 1920x1243 crispness.
  await page.evaluate(async item => {
    const {openClipView} = await import('/ui/clipview.js');
    const holder = document.createElement('div');
    const where = document.createElement('div'); where.dataset.slot = 'where'; where.textContent = '电脑 有 · 外接盘 有，没插';
    const said = document.createElement('div'); said.dataset.slot = 'said';
    const tags = document.createElement('div'); tags.dataset.slot = 'tags';
    tags.innerHTML = '<div class="tagrow"><span class="clip-tag ty-label">人物</span><span class="clip-tag ty-label">背影</span><span class="clip-tag ty-label">逆光</span></div>';
    holder.append(where, said, tags);
    document.body.append(holder);
    window.__cv = openClipView({
      item, items: [item], index: 0, slots: {where, said, tags},
      tagsActionLabel: '分开改',
      star: {isPressed: () => true, onToggle: () => {}},
      footer: {primaryLabel: '加进去', select: {options: ['湖边骑行 · 第一视角', '夜景通勤']}, onPrimary: () => {}},
    });
  }, FIXTURE_HITS[0]);
  await dlg.waitFor();
  await checkUniqueSlots(page, 'standalone-openClipView');
  assert.equal(await dlg.locator('[data-slot="where"]').innerText(), '电脑 有 · 外接盘 有，没插');
  assert.equal(await dlg.locator('[data-archive-row]').isVisible(), false, '归档在 row must hide when [data-slot="where"] is non-empty');
  assert.match(await dlg.locator('[data-meta-more]').innerText(), /项目/, 'inbox/default openClipView keeps 项目 row');
  assert.match(await dlg.locator('[data-meta-more]').innerText(), /用在\s+用过 1 次/, 'used item still shows 用在 row');
  assert.match(await dlg.locator('[data-slot="tags"]').innerText(), /背影/);
  assert.equal(await dlg.locator('[data-star]').isVisible(), true);
  assert.match(await dlg.locator('[data-addpart]').innerText(), /0:06 到 0:09，3 秒/, 'best segment auto-selected updates footer');
  const priMeta = await dlg.locator('.crf .btn.pri').evaluate(el => {
    const cs = getComputedStyle(el);
    return {bg: cs.backgroundColor, fw: cs.fontWeight};
  });
  assert.equal(priMeta.bg, 'rgb(24, 114, 122)', `expected --ac-soft (#18727A), got ${priMeta.bg}`);
  assert.equal(priMeta.fw, '600', `expected bold primary CTA (600), got ${priMeta.fw}`);
  assert.ok((await dlg.locator('.addto select').evaluate(el => el.getBoundingClientRect().height)) >= 40);
  const keepMeta = await dlg.locator('[data-star]').evaluate(el => {
    const cs = getComputedStyle(el);
    const svg = el.querySelector('svg');
    return {radius: cs.borderRadius, fill: svg ? getComputedStyle(svg).fill : ''};
  });
  assert.equal(keepMeta.radius, '10px', `keep button radius must be 10px, got ${keepMeta.radius}`);
  await shot(page, 'library-tags-pc.jpg');

  // 1920x1243 full-screen dialog check with real footer CTA.
  await page.setViewportSize({width: 1920, height: 1243});
  await page.waitForFunction(() => {
    const img = document.querySelector('body > dialog.clipd[open] .stage .pic img');
    return img && img.complete && img.naturalWidth > 0;
  });
  const wideCheck = await dlg.evaluate(el => {
    const dRect = el.getBoundingClientRect();
    const img = el.querySelector('.stage .pic img');
    const iRect = img.getBoundingClientRect();
    const pri = el.querySelector('.crf .btn.pri').getBoundingClientRect();
    const crb = el.querySelector('.crb');
    return {
      naturalW: img.naturalWidth,
      renderedW: Math.round(iRect.width),
      priBottom: Math.round(pri.bottom),
      dlgBottom: Math.round(dRect.bottom),
      vh: innerHeight,
      crbScrollTop: crb.scrollTop,
    };
  });
  assert.ok(wideCheck.naturalW >= wideCheck.renderedW, `1920x1243 image upscaled/blurred: ${JSON.stringify(wideCheck)}`);
  assert.ok(wideCheck.priBottom <= wideCheck.dlgBottom && wideCheck.priBottom <= wideCheck.vh, `1920x1243 primary button clipped: ${JSON.stringify(wideCheck)}`);
  assert.equal(wideCheck.crbScrollTop, 0);
  await shot(page, '1920x1243-library-clip.jpg');

  await page.setViewportSize({width: 390, height: 844});
  await dlg.locator('[data-tags-section]').scrollIntoViewIfNeeded();
  await page.waitForTimeout(80);
  await shot(page, 'library-tags-m.jpg');
  await page.evaluate(() => window.__cv.dispose());

  // F12b3 item 13: async segments arriving via update() auto-select best (or first when defaultToFirstSegment=true),
  // while respecting user click (including deselect to whole clip).
  await page.evaluate(async () => {
    const {openClipView} = await import('/ui/clipview.js');
    window.__asyncBest = openClipView({
      defaultToFirstSegment: true,
      item: {assetId: 'ab1', version: 1, title: '异步段视频', kind: 'video', durationMs: 12000, frame: '/api/footage/frame/s1/a-clip?v=11111111', tags: []},
      footer: {primaryLabel: '加进去', onPrimary: () => {}},
    });
  });
  await dlg.waitFor();
  assert.equal(await dlg.locator('[data-seg]').count(), 0);
  await page.evaluate(() => {
    window.__asyncBest.update({
      item: {
        assetId: 'ab1', version: 1, title: '异步段视频', kind: 'video', durationMs: 12000, frame: '/api/footage/frame/s1/a-clip?v=11111111', tags: [],
        segments: [
          {startMs: 1000, endMs: 4000, visual: '第一段'},
          {startMs: 6000, endMs: 9000, visual: '最好段', best: true},
        ],
      },
    });
  });
  assert.equal(await dlg.locator('[data-seg="1"]').getAttribute('aria-pressed'), 'true', 'async segments auto-select best');
  assert.match(await dlg.locator('[data-addpart]').innerText(), /加的是 0:06 到 0:09，3 秒/);
  // User deselects to whole clip -> subsequent update must not override.
  await dlg.locator('[data-seg="1"]').click();
  assert.equal(await dlg.locator('[data-seg][aria-pressed="true"]').count(), 0);
  await page.evaluate(() => {
    window.__asyncBest.update({
      item: {
        assetId: 'ab1', version: 1, title: '异步段视频', kind: 'video', durationMs: 12000, frame: '/api/footage/frame/s1/a-clip?v=11111111', tags: ['刷新后'],
        segments: [
          {startMs: 1000, endMs: 4000, visual: '第一段'},
          {startMs: 6000, endMs: 9000, visual: '最好段', best: true},
        ],
      },
    });
  });
  assert.equal(await dlg.locator('[data-seg][aria-pressed="true"]').count(), 0, 'user selecting whole clip must persist across update');
  await page.evaluate(() => window.__asyncBest.dispose());

  // F12b3 item 14: formatUsed must never leak raw projectId; falls back to 用过 N 次.
  await page.evaluate(async () => {
    const {openClipView} = await import('/ui/clipview.js');
    window.__usedNoId = openClipView({
      showUnusedUsedRow: true,
      item: {
        assetId: 'u1', version: 1, title: '编号不外漏', kind: 'photo', frame: '/api/footage/frame/s1/a-clip?v=11111111', tags: [],
        usage: {added: [], used: [{projectId: 'proj_secret_01'}, {projectId: 'proj_secret_02'}]},
      },
      footer: {primaryLabel: '加进去', onPrimary: () => {}},
    });
  });
  await dlg.waitFor();
  const usedText = await dlg.locator('[data-meta-more]').innerText();
  assert.doesNotMatch(usedText, /proj_secret_/, `raw projectId leaked: ${usedText}`);
  assert.match(usedText, /用过 2 次/, `expected 用过 2 次 fallback, got: ${usedText}`);
  await page.evaluate(() => window.__usedNoId.dispose());

  // U6: stageState renders loading/error with optional retry, and default openClipView hides range badge.
  await page.evaluate(async () => {
    const {openClipView} = await import('/ui/clipview.js');
    window.__u6Retries = 0;
    window.__u6Stage = openClipView({
      item: {assetId: '', version: 1, title: '找那几秒', facts: '正在找那几秒', kind: 'photo'},
      items: [],
      index: -1,
      hideSegments: true,
      stageState: {kind: 'loading', message: '正在找那几秒'},
    });
  });
  await dlg.waitFor();
  assert.equal((await dlg.locator('[data-stage-message]').innerText()).trim(), '正在找那几秒');
  assert.equal(await dlg.locator('[data-range-badge]').isHidden(), true);
  assert.equal(await dlg.locator('[data-play]').isHidden(), true);
  await page.evaluate(() => {
    window.__u6Stage.update({
      stageState: {
        kind: 'error',
        message: '外接盘没插，插上再看',
        retryLabel: '再试一次',
        onRetry: () => { window.__u6Retries += 1; },
      },
    });
  });
  assert.equal((await dlg.locator('[data-stage-message]').innerText()).trim(), '外接盘没插，插上再看');
  await dlg.locator('[data-stage-retry]').click();
  assert.equal(await page.evaluate(() => window.__u6Retries), 1);
  await page.evaluate(() => window.__u6Stage.dispose());

  assert.deepEqual(errors, []);
  console.log('PASS F29 clipview UI checks');
} finally {
  await browser.close();
}
"""


if __name__ == "__main__":
    unittest.main()

"""F41 tests for studio/static/pages/inbox-done.js (7 variants, receipts-only numbers, real desk.js run + HTTP mock, withApproval, one-shot motion, real shell captures)."""
from __future__ import annotations

import base64
import json
import re
import subprocess
from pathlib import Path

from scripts.atomic_write import atomic_write_bytes

ROOT = Path(__file__).resolve().parents[1]
PAGE_JS = ROOT / 'studio/static/pages/inbox-done.js'


def test_inbox_done_static_hygiene():
    text = PAGE_JS.read_text(encoding='utf-8')
    assert 'export function mount(' in text
    assert 'doneSummary' in text
    assert '这张读不出来' in text
    assert '没拷进来' in text and '卡上的原件都没动' in text
    assert 'data-typo-role' in text and 'sec-title' in text
    assert 'radial-gradient(' in text
    m = re.search(r'const CSS = `(.*?)`;', text, re.S)
    assert m, 'CSS block missing in inbox-done.js'
    css = m.group(1)
    assert not re.search(r'#[0-9a-fA-F]{3,8}\b', css), 'hardcoded hex color in inbox-done CSS'
    assert not re.search(r'\brgba?\(', css), 'hardcoded rgb/rgba color in inbox-done CSS'
    assert not re.search(r'font-size:\s*\d', css), 'hardcoded font-size in inbox-done CSS'
    without_hover_media = re.sub(r'@media\s*\(hover:\s*hover\)\s*\{(?:[^{}]|\{[^{}]*\})*\}', '', css)
    assert ':hover' not in without_hover_media, 'found :hover outside @media (hover:hover) in inbox-done CSS'


def test_inbox_done_browser_variants_and_captures():
    from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright

    node, module = _resolve_node_and_playwright()
    result = subprocess.run(
        [node, '--input-type=module', '-', module, _resolve_browser_executable() or ''],
        input=BROWSER,
        text=True,
        capture_output=True,
        cwd=ROOT,
        timeout=120,
    )
    assert result.returncode == 0, f'STDOUT:\n{result.stdout[-1500:]}\nSTDERR:\n{result.stderr[-2500:]}'

    out = Path.home() / '.photo-content-os/evidence/pdesk-r7-f41'
    out.mkdir(parents=True, exist_ok=True)
    f44b_out = Path.home() / '.photo-content-os/evidence/pdesk-solid-f44b'
    f44b_out.mkdir(parents=True, exist_ok=True)
    saved = []
    f44b_saved = []
    gate_geom = None
    report = None
    for line in result.stdout.splitlines():
        if line.startswith('PNG '):
            _, name, png = line.split(' ', 2)
            atomic_write_bytes(out / f'{name}.png', base64.b64decode(png))
            saved.append(name)
        elif line.startswith('FPNG '):
            _, name, png = line.split(' ', 2)
            atomic_write_bytes(f44b_out / f'{name}.png', base64.b64decode(png))
            f44b_saved.append(name)
        elif line.startswith('GATE_GEOM '):
            gate_geom = json.loads(line[10:])
        elif line.startswith('REPORT '):
            report = json.loads(line[7:])

    assert report is not None, 'missing REPORT line'
    assert report['errors'] == [], report['errors']
    assert report['unexpected404'] == [], report['unexpected404']
    assert report['tyBodySize'], 'missing --ty-body-size from typography-tokens.css'
    assert gate_geom is not None, 'missing GATE_GEOM line'
    g1440 = gate_geom['1440']
    assert abs(g1440['dok']['left'] - 300) <= 2, f"1440 .dok left expected 300±2, got {g1440['dok']}"
    assert abs(g1440['dwall']['right'] - 1368) <= 2, f"1440 .dwall right expected 1368±2, got {g1440['dwall']}"
    assert g1440['gate']['paddingLeft'] == '0px' and g1440['gate']['paddingRight'] == '0px', g1440['gate']
    required_f44b = {'inbox-done-u-full', 'inbox-done-d-full', 'inbox-done-m-full'}
    assert required_f44b.issubset(set(f44b_saved)), f'missing f44b shots: {required_f44b - set(f44b_saved)}'
    assert gate_geom['u']['sumLines'] == 1, f"1594 summary must be 1 line, got {gate_geom['u']}"
    assert gate_geom['d']['sumLines'] == 1, f"1920 summary must be 1 line, got {gate_geom['d']}"
    assert gate_geom['m']['sumLines'] == 2, f"390 summary must be 2 lines, got {gate_geom['m']}"
    required_shots = {
        'inbox-all-done-pc',
        'inbox-all-done-m',
        'inbox-all-done-n',
        'inbox-all-done-x',
        'inbox-all-done-one-pc',
        'inbox-all-done-one-m',
        'inbox-all-done-none-pc',
        'inbox-all-done-none-m',
        'inbox-all-done-card-pc',
        'inbox-all-done-card-m',
    }
    assert required_shots.issubset(set(saved)), f'missing shots: {required_shots - set(saved)}'
    print(f"DONE_SHOTS={len(saved)} F44B_SHOTS={len(f44b_saved)} GATE_GEOM={json.dumps(gate_geom, ensure_ascii=False)} TY_BODY={report['tyBodySize']} PLAY_ONCE={report['playOnce']} BROKEN_OK={report['brokenFallbackOk']} BTNS={report['btnStyles']}")


BROWSER = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';

const [module, executable] = process.argv.slice(2);
const {chromium} = await import(module);
const browser = await chromium.launch({executablePath: executable || undefined});
const origin = 'http://127.0.0.1:8765';
const root = process.cwd();
const DRAFT_PICS = process.env.DRAFT_PICS || '';

const ALLOWED_404_PATHS = new Set([
  '/api/footage/frame/scan148/missing404',
]);

const MIME = {
  '.css': 'text/css; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.html': 'text/html; charset=utf-8',
  '.svg': 'image/svg+xml; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
};

function makeSvg(hue, label) {
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 500">
    <defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="hsl(${hue}, 38%, 24%)"/>
      <stop offset="55%" stop-color="hsl(${(hue + 26) % 360}, 42%, 44%)"/>
      <stop offset="100%" stop-color="hsl(${(hue + 56) % 360}, 36%, 22%)"/>
    </linearGradient></defs>
    <rect width="800" height="500" fill="url(#g)"/>
    <circle cx="560" cy="150" r="68" fill="rgba(255,255,255,0.22)"/>
    <path d="M0 360 Q200 250 420 330 T800 300 L800 500 L0 500 Z" fill="rgba(13,19,20,0.45)"/>
    <text x="40" y="450" font-family="sans-serif" font-size="24" fill="rgba(255,255,255,0.65)">${label}</text>
  </svg>`;
}

const F = id => `/api/footage/frame/scan148/${id}?sha=ok${id}`;
const COLORS = {
  '203': [198, '湖边骑行'],
  '482': [214, '峡湾'],
  '177': [42, '进山'],
  '469': [166, '独木舟'],
  '505': [28, '日出'],
  '191': [205, '山路'],
  '128': [156, '芦苇湖'],
  '507': [224, '远山'],
  '195': [32, '街角'],
  '193': [280, '展厅'],
  '180': [186, '水乡'],
  '202': [192, '林间路'],
  '182': [210, '夜路'],
  '103': [144, '广场'],
};

const REAL_INDEX = fs.readFileSync(path.join(root, 'studio/static/index.html'), 'utf-8')
  .replace('<script type="module" src="/app.js"></script>', '');

function makeFrames() {
  return ['203', '482', '177', '469', '505', '191', '128', '507'].map(id => ({assetId: id, frame: F(id)}));
}

function summaryTwo(extra = {}) {
  return {
    total: 148,
    archived: 140,
    freedBytes: 1200000000,
    cutMode: 'trash',
    leftOnDesk: 0,
    frames: makeFrames(),
    works: [
      {id: 'p-mt', title: '两天一夜 · 进山', count: 70, videoCount: 57, photoCount: 13, bestCount: 7, split: null, coverFrame: F('177')},
      {id: 'p-lake', title: '湖边骑行 · 第一视角', count: 43, videoCount: 31, photoCount: 12, bestCount: 0, split: {title: '骑车全程', parts: 26}, coverFrame: F('203')},
    ],
    libraryOnly: {count: 27, frames: [F('195'), F('193'), F('180')]},
    gone: {count: 8, frames: [F('202'), F('182'), F('103')]},
    undo: {runId: 'run-1', until: '2027-01-24T10:00:00Z'},
    ...extra,
  };
}

let serverSummary = summaryTwo();
const approvedAskIds = new Set();

try {
  const context = await browser.newContext({reducedMotion: 'reduce', deviceScaleFactor: 1});
  const page = await context.newPage();
  const errors = [];
  const unexpected404 = [];
  const isAllowed404 = raw => {
    try { return ALLOWED_404_PATHS.has(new URL(raw).pathname); } catch { return false; }
  };
  page.on('pageerror', e => errors.push(e.message));
  page.on('response', r => {
    if (r.status() === 404 && !isAllowed404(r.url())) unexpected404.push(r.url());
  });
  page.on('console', msg => {
    if (msg.type() !== 'error') return;
    const text = msg.text();
    const loc = msg.location()?.url || '';
    if (loc && isAllowed404(loc)) return;
    if (/Failed to load resource: the server responded with a status of 428/.test(text)) return;
    errors.push(`${text}${loc ? ` (${loc})` : ''}`);
  });
  page.setDefaultTimeout(8000);

  await page.route(`${origin}/**`, async route => {
    const url = new URL(route.request().url());
    const p = url.pathname;
    if (p === '/') {
      return route.fulfill({status: 200, contentType: 'text/html; charset=utf-8', body: REAL_INDEX});
    }
    if (p === '/typography-tokens.css') {
      const f = path.join(root, 'design/generated/typography-tokens.css');
      return route.fulfill({status: 200, contentType: 'text/css; charset=utf-8', body: fs.readFileSync(f)});
    }
    if (p === '/api/bootstrap') {
      return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, csrfToken: 'test-csrf'})});
    }
    if (p.startsWith('/api/desk/run/')) {
      const op = p.slice('/api/desk/run/'.length);
      const args = JSON.parse(route.request().postData() || '{}');
      if (op === 'asks.decide') {
        if (args.decision === 'approve') approvedAskIds.add(args.askId);
        return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {state: 'approved'}})});
      }
      if (op === 'footage.desk') {
        return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {scanId: 'scan148', planId: 'plan148', doneSummary: serverSummary}})});
      }
      if (op === 'footage.desk.undo') {
        if (!approvedAskIds.has('ask-undo')) {
          return route.fulfill({status: 428, contentType: 'application/json', body: JSON.stringify({ok: false, askId: 'ask-undo', ask: {op: 'archive.rename', cap: 0, calls: 1}})});
        }
        return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {undone: true}})});
      }
      return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {}})});
    }
    if (p.startsWith('/api/footage/frame/scan148/')) {
      const id = p.split('/').pop();
      if (id === 'missing404') {
        return route.fulfill({status: 404, contentType: 'text/plain', body: 'not found'});
      }
      if (DRAFT_PICS) {
        const w = url.searchParams.get('w');
        const lgPath = w === '1280' ? path.join(DRAFT_PICS, `lg-${id}.jpg`) : '';
        const picPath = (lgPath && fs.existsSync(lgPath)) ? lgPath : path.join(DRAFT_PICS, `${id}.jpg`);
        if (fs.existsSync(picPath)) {
          return route.fulfill({status: 200, contentType: 'image/jpeg', body: fs.readFileSync(picPath)});
        }
      }
      const [hue, label] = COLORS[id] || [198, id];
      return route.fulfill({status: 200, contentType: 'image/svg+xml', body: makeSvg(hue, label)});
    }
    const target = path.join(root, 'studio/static', p.replace(/^\/+/, ''));
    if (fs.existsSync(target) && fs.statSync(target).isFile()) {
      return route.fulfill({
        status: 200,
        contentType: MIME[path.extname(target)] || 'application/octet-stream',
        body: fs.readFileSync(target),
      });
    }
    return route.fulfill({status: 404, contentType: 'text/plain', body: 'not found'});
  });

  await page.setViewportSize({width: 1440, height: 900});
  await page.goto(origin, {waitUntil: 'networkidle'});

  const tyBodySize = await page.evaluate(async () => {
    const deskMod = await import('/ui/desk.js');
    deskMod.configureDesk('test-csrf', [
      {op: 'footage.desk'},
      {op: 'footage.desk.undo'},
      {op: 'asks.decide'},
    ]);
    window.__realRun = deskMod.run;
    document.querySelector('.topbar')?.setAttribute('hidden', '');
    document.querySelector('#review-screen')?.setAttribute('hidden', '');
    const desk = document.querySelector('#desk-page');
    desk.hidden = false;
    document.querySelectorAll('[data-nav]').forEach(el => {
      el.setAttribute('aria-current', el.dataset.nav === 'inbox' ? 'page' : 'false');
    });
    return getComputedStyle(document.documentElement).getPropertyValue('--ty-body-size').trim();
  });
  assert.ok(tyBodySize, '--ty-body-size must be loaded from typography-tokens.css');

  async function mountDone(summary, opts = {}) {
    serverSummary = summary;
    await page.evaluate(async ({opts}) => {
      const mod = await import('/pages/inbox-done.js');
      const res = await window.__realRun('footage.desk', {scanId: 'scan148'});
      const deskData = res?.data ?? res;
      window.__events = [];
      window.__doneHandle?.destroy?.();
      const root = document.querySelector('#desk-page');
      root.scrollTop = 0;
      window.scrollTo(0, 0);
      root.style.padding = '';
      window.__doneHandle = mod.mount({
        root,
        desk: deskData,
        fresh: Boolean(opts.fresh),
        go: (screen, ctx) => {
          window.__events.push({type: 'go', screen, ctx});
          if (opts.slow) return new Promise(r => setTimeout(r, 120));
        },
        onMore: () => {
          window.__events.push({type: 'more'});
          if (opts.slow) return new Promise(r => setTimeout(r, 120));
        },
        onUndo: async () => {
          window.__events.push({type: 'undo'});
          if (opts.approveUndo) {
            await window.__realRun('footage.desk.undo', {runId: 'run-1'});
          }
          if (opts.slow) return new Promise(r => setTimeout(r, 120));
        },
        onGone: () => {
          window.__events.push({type: 'gone'});
          if (opts.slow) return new Promise(r => setTimeout(r, 120));
        },
        onTakeAgain: item => {
          window.__events.push({type: 'takeAgain', item});
          if (opts.slow) return new Promise(r => setTimeout(r, 120));
        },
        onNotice: msg => window.__events.push({type: 'notice', msg}),
      });
      await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
      const imgs = [...root.querySelectorAll('img')];
      await Promise.all(imgs.map(img => img.complete ? null : new Promise(res => {
        img.addEventListener('load', res, {once: true});
        img.addEventListener('error', res, {once: true});
      })));
      await new Promise(r => requestAnimationFrame(r));
    }, {opts});
  }

  async function snap(name) {
    const buf = await page.screenshot({animations: 'disabled', fullPage: false});
    console.log(`PNG ${name} ${buf.toString('base64')}`);
  }

  async function measureGate() {
    return page.evaluate(() => {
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
          paddingLeft: cs.paddingLeft,
          paddingRight: cs.paddingRight,
          marginRight: cs.marginRight,
          fontSize: cs.fontSize,
          lineHeight: cs.lineHeight,
          borderRadius: cs.borderRadius,
        };
      };
      return {
        gate: pick('.gate.fin'),
        gt: pick('.gt'),
        dok: pick('.dok'),
        dhead: pick('[data-dhead]'),
        acts: pick('.gate.fin .acts'),
        dwall: pick('.dwall'),
        dworks: pick('.dworks'),
        drest: pick('.drest'),
        overflow: document.documentElement.scrollWidth > window.innerWidth,
      };
    });
  }

  async function measureAndCaptureFullPage(name, width, height, scale) {
    const ctx2 = await browser.newContext({viewport: {width, height}, deviceScaleFactor: scale, reducedMotion: 'reduce'});
    const p2 = await ctx2.newPage();
    await p2.route(`${origin}/**`, async route => {
      const url = new URL(route.request().url());
      const p = url.pathname;
      if (p === '/') return route.fulfill({status: 200, contentType: 'text/html; charset=utf-8', body: REAL_INDEX});
      if (p === '/typography-tokens.css') {
        return route.fulfill({status: 200, contentType: 'text/css; charset=utf-8', body: fs.readFileSync(path.join(root, 'design/generated/typography-tokens.css'))});
      }
      if (p === '/api/bootstrap') return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, csrfToken: 'test-csrf'})});
      if (p.startsWith('/api/desk/run/')) {
        const op = p.slice('/api/desk/run/'.length);
        if (op === 'footage.desk') {
          return route.fulfill({
            status: 200,
            contentType: 'application/json',
            body: JSON.stringify({
              ok: true,
              data: {
                scanId: 'scan148',
                planId: 'plan148',
                revision: 3,
                cutMode: 'trash',
                lanes: {ask: 'done', put: 'done', cut: 'done'},
                naming: {state: 'done', doneFrames: 148, totalFrames: 148},
                counts: {total: 148, archived: 140, put: 109, ask: 31, cut: 8, goneRecentCount: 1},
                doneSummary: summaryTwo(),
              },
            }),
          });
        }
        return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {}})});
      }
      if (p.startsWith('/api/footage/frame/scan148/')) {
        const id = p.split('/').pop();
        if (DRAFT_PICS) {
          const w = url.searchParams.get('w');
          const lgPath = w === '1280' ? path.join(DRAFT_PICS, `lg-${id}.jpg`) : '';
          const picPath = (lgPath && fs.existsSync(lgPath)) ? lgPath : path.join(DRAFT_PICS, `${id}.jpg`);
          if (fs.existsSync(picPath)) return route.fulfill({status: 200, contentType: 'image/jpeg', body: fs.readFileSync(picPath)});
        }
        const [hue, label] = COLORS[id] || [198, id];
        return route.fulfill({status: 200, contentType: 'image/svg+xml', body: makeSvg(hue, label)});
      }
      const target = path.join(root, 'studio/static', p.replace(/^\/+/, ''));
      if (fs.existsSync(target) && fs.statSync(target).isFile()) {
        return route.fulfill({status: 200, contentType: MIME[path.extname(target)] || 'application/octet-stream', body: fs.readFileSync(target)});
      }
      return route.fulfill({status: 404, contentType: 'text/plain', body: 'not found'});
    });
    try {
      await p2.goto(origin, {waitUntil: 'networkidle'});
      await p2.evaluate(async () => {
        const deskMod = await import('/ui/desk.js');
        deskMod.configureDesk('test-csrf', [{op: 'footage.desk'}]);
        document.querySelector('.topbar')?.setAttribute('hidden', '');
        document.querySelector('#review-screen')?.setAttribute('hidden', '');
        const desk = document.querySelector('#desk-page');
        desk.hidden = false;
        desk.style.padding = '';
        document.querySelectorAll('[data-nav]').forEach(el => {
          el.setAttribute('aria-current', el.dataset.nav === 'inbox' ? 'page' : 'false');
        });
        const acct = document.querySelector('.acct');
        if (acct) {
          acct.hidden = false;
          acct.dataset.designId = 'frame-desk';
          acct.classList.remove('off');
          const st = acct.querySelector('[data-deskstate]');
          const ln = acct.querySelector('[data-deskline]');
          const ac = acct.querySelector('[data-account]');
          const av = acct.querySelector('.av');
          if (st) st.textContent = '策划台已连上';
          if (ln) ln.textContent = '在等新稿';
          if (ac) ac.textContent = '山野的装备柜';
          if (av) av.textContent = '山';
        }
        const inboxMod = await import('/pages/inbox.js');
        const res = await deskMod.run('footage.desk', {scanId: 'scan148'});
        inboxMod.mount({
          root: desk,
          desk: res?.data ?? res,
          run: (op, args) => deskMod.run(op, args),
          go: () => {},
        });
        await document.fonts?.ready;
        const imgs = [...desk.querySelectorAll('img')];
        await Promise.all(imgs.map(img => img.complete ? null : new Promise(r => { img.addEventListener('load', r, {once: true}); img.addEventListener('error', r, {once: true}); })));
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
            bottom: Math.round(r.bottom * 10) / 10,
            width: Math.round(r.width * 10) / 10,
            height: Math.round(r.height * 10) / 10,
            paddingLeft: cs.paddingLeft,
            paddingRight: cs.paddingRight,
            marginRight: cs.marginRight,
            marginBottom: cs.marginBottom,
            fontSize: cs.fontSize,
            lineHeight: cs.lineHeight,
            borderRadius: cs.borderRadius,
          };
        };
        const sumEl = document.querySelector('.gate.fin [data-done] > .ty-reading-body');
        let sumLines = 0;
        if (sumEl) {
          const range = document.createRange();
          range.selectNodeContents(sumEl);
          const tops = [...range.getClientRects()]
            .filter(r => r.width > 1 && r.height > 1)
            .map(r => r.top)
            .sort((a, b) => a - b);
          let lastTop = -Infinity;
          for (const t of tops) {
            if (sumLines === 0 || t - lastTop > 6) {
              sumLines += 1;
              lastTop = t;
            }
          }
        }
        return {
          head: pick('[data-design-id="inbox-head"]'),
          acct: pick('details.acct'),
          gate: pick('.gate.fin'),
          gt: pick('.gt'),
          dok: pick('.dok'),
          dhead: pick('[data-dhead]'),
          acts: pick('.gate.fin .acts'),
          dwall: pick('.dwall'),
          dworks: pick('.dworks'),
          drest: pick('.drest'),
          sumLines,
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
      let buf = null;
      let lastErr = null;
      for (let attempt = 0; attempt < 2; attempt++) {
        try {
          buf = await p2.screenshot({animations: 'disabled', fullPage: true});
          break;
        } catch (err) {
          lastErr = err;
        }
      }
      if (!buf) throw lastErr;
      console.log(`FPNG ${name} ${buf.toString('base64')}`);
      return geom;
    } finally {
      await ctx2.close();
    }
  }

  // Case 1: Two works (pc, m, n=1280, x=1920x1243) + gradient & button style checks
  await page.setViewportSize({width: 1440, height: 900});
  await mountDone(summaryTwo(), {fresh: true});
  const geom1440 = await measureGate();
  assert.ok(Math.abs(geom1440.dok.left - 300) <= 2, `1440 .dok left expected 300±2, got ${JSON.stringify(geom1440.dok)}`);
  assert.ok(Math.abs(geom1440.dwall.right - 1368) <= 2, `1440 .dwall right expected 1368±2, got ${JSON.stringify(geom1440.dwall)}`);
  const twoCheck = await page.evaluate(() => ({
    head: document.querySelector('[data-dhead]').textContent,
    sum: document.querySelector('[data-dsum]').textContent,
    workH: document.querySelector('[data-dworkh]').textContent,
    cards: document.querySelectorAll('[data-dwork]').length,
    more: document.querySelector('.dmore .dml')?.textContent,
    playOnReduced: document.querySelector('.inbox-done-page')?.classList.contains('play'),
    overflow: document.documentElement.scrollWidth > window.innerWidth,
    gateBg: getComputedStyle(document.querySelector('.gate.fin')).backgroundImage,
  }));
  assert.equal(twoCheck.head, '148 个都整理好了');
  assert.equal(twoCheck.sum, '140 个入库，腾出 1.2 GB。');
  assert.equal(twoCheck.workH, '放进了这两件作品');
  assert.equal(twoCheck.cards, 2);
  assert.equal(twoCheck.more, '还有 133 个');
  assert.equal(twoCheck.playOnReduced, false);
  assert.equal(twoCheck.overflow, false);
  assert.ok(twoCheck.gateBg.includes('radial-gradient'), `expected radial-gradient on .gate.fin, got ${twoCheck.gateBg}`);

  const btnStyles = await page.evaluate(() => {
    const pick = sel => {
      const el = document.querySelector(sel);
      const cs = getComputedStyle(el);
      const r = el.getBoundingClientRect();
      return {w: Math.round(r.width), h: Math.round(r.height), size: cs.fontSize, weight: cs.fontWeight};
    };
    return {
      more: pick('[data-more]'),
      undo: pick('[data-undo]'),
      shots: pick('[data-go-shots]'),
    };
  });
  assert.equal(btnStyles.more.weight, '400', `expected more weight 400, got ${JSON.stringify(btnStyles.more)}`);
  assert.equal(btnStyles.undo.weight, '400', `expected undo weight 400, got ${JSON.stringify(btnStyles.undo)}`);
  assert.equal(btnStyles.shots.weight, '600', `expected shots weight 600, got ${JSON.stringify(btnStyles.shots)}`);
  assert.equal(btnStyles.shots.size, '15px', `expected shots font-size 15px, got ${JSON.stringify(btnStyles.shots)}`);
  assert.ok(btnStyles.more.h >= 46, `expected more height >= 46, got ${btnStyles.more.h}`);
  assert.ok(btnStyles.undo.h >= 46, `expected undo height >= 46, got ${btnStyles.undo.h}`);
  assert.ok(btnStyles.shots.h >= 44, `expected shots height >= 44, got ${btnStyles.shots.h}`);
  await snap('inbox-all-done-pc');

  // Verify real withApproval flow when undo requires approval
  await mountDone(summaryTwo(), {approveUndo: true});
  await page.click('[data-undo]');
  const approveDlg = page.locator('dialog.home-askd');
  await approveDlg.waitFor();
  await approveDlg.locator('[data-start]').click();
  await approveDlg.waitFor({state: 'detached'});

  // Verify every button triggers its callback and prevents double-clicks while Promise is pending.
  await mountDone(summaryTwo(), {slow: true});
  await page.click('[data-more]');
  assert.equal(await page.isDisabled('[data-more]'), true);
  await page.waitForTimeout(160);
  await page.click('[data-undo]');
  await page.waitForTimeout(160);
  await page.click('[data-go-shots="p-mt"]');
  await page.waitForTimeout(160);
  await page.click('[data-drest="lib"] [data-go-lib]');
  await page.waitForTimeout(160);
  await page.click('[data-drest="gone"] [data-go-gone]');
  await page.waitForTimeout(160);
  await page.click('.dmore');
  await page.waitForTimeout(160);
  const evTypes = await page.evaluate(() => window.__events.map(e => `${e.type}:${e.screen || ''}:${e.ctx?.projectId || ''}`));
  assert.deepEqual(evTypes, [
    'more::',
    'undo::',
    'go:shots:p-mt',
    'go:library:',
    'gone::',
    'go:library:',
  ]);

  await page.setViewportSize({width: 1280, height: 900});
  await mountDone(summaryTwo());
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth), false);
  await snap('inbox-all-done-n');

  await page.setViewportSize({width: 1920, height: 1243});
  await mountDone(summaryTwo());
  await snap('inbox-all-done-x');

  await page.setViewportSize({width: 390, height: 844});
  await mountDone(summaryTwo(), {mobile: true});
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth), false);
  await snap('inbox-all-done-m');

  // Case 2: One work + leftOnDesk
  const oneSummary = summaryTwo({
    total: 105,
    archived: 97,
    leftOnDesk: 43,
    works: [{id: 'p-mt', title: '两天一夜 · 进山', count: 70, videoCount: 57, photoCount: 13, bestCount: 7, split: null, coverFrame: F('177')}],
  });
  await page.setViewportSize({width: 1440, height: 900});
  await mountDone(oneSummary);
  assert.equal(await page.textContent('[data-dworkh]'), '放进了这件作品');
  assert.equal(await page.textContent('[data-dleft]'), '没勾的 43 个还在桌上。');
  assert.equal(await page.textContent('.dmore .dml'), '还有 90 个');
  await snap('inbox-all-done-one-pc');

  await page.setViewportSize({width: 390, height: 844});
  await mountDone(oneSummary, {mobile: true});
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth), false);
  await snap('inbox-all-done-one-m');

  // Case 3: Three works
  await page.setViewportSize({width: 1440, height: 900});
  await mountDone(summaryTwo({
    works: [
      {id: 'w1', title: '进山', count: 50, videoCount: 40, photoCount: 10, bestCount: 3, split: null, coverFrame: F('177')},
      {id: 'w2', title: '骑行', count: 40, videoCount: 30, photoCount: 10, bestCount: 0, split: {title: '全程', parts: 12}, coverFrame: F('203')},
      {id: 'w3', title: '海边', count: 23, videoCount: 15, photoCount: 8, bestCount: 2, split: null, coverFrame: F('128')},
    ],
  }));
  assert.equal(await page.textContent('[data-dworkh]'), '放进了这三件作品');
  assert.equal(await page.evaluate(() => document.querySelectorAll('[data-dwork]').length), 3);

  // Case 4: More than three works -> shows top 3 + "还有 N 件作品"
  await mountDone(summaryTwo({
    works: [
      {id: 'w1', title: '甲', count: 10, videoCount: 10, photoCount: 0, bestCount: 0, split: null, coverFrame: F('177')},
      {id: 'w2', title: '乙', count: 60, videoCount: 50, photoCount: 10, bestCount: 1, split: null, coverFrame: F('203')},
      {id: 'w3', title: '丙', count: 35, videoCount: 25, photoCount: 10, bestCount: 0, split: null, coverFrame: F('128')},
      {id: 'w4', title: '丁', count: 25, videoCount: 20, photoCount: 5, bestCount: 0, split: null, coverFrame: F('191')},
      {id: 'w5', title: '戊', count: 8, videoCount: 8, photoCount: 0, bestCount: 0, split: null, coverFrame: F('505')},
    ],
  }));
  const extraCheck = await page.evaluate(() => ({
    shownTitles: [...document.querySelectorAll('[data-dname]')].map(n => n.textContent),
    moreRow: document.querySelector('[data-drest="more"] b')?.textContent,
  }));
  assert.deepEqual(extraCheck.shownTitles, ['乙', '丙', '丁']);
  assert.equal(extraCheck.moreRow, '还有 2 件作品');
  await page.click('[data-go-projects]');
  assert.equal(await page.evaluate(() => window.__events[0]?.screen), 'projects');

  // Case 5: Zero works ("都进了素材库", no "去挑镜头", no duplicate libraryOnly row)
  const noneSummary = summaryTwo({
    works: [],
    libraryOnly: {count: 140, frames: [F('177'), F('195')]},
  });
  await page.setViewportSize({width: 1440, height: 900});
  await mountDone(noneSummary);
  assert.equal(await page.textContent('[data-dworkh]'), '都进了素材库');
  assert.equal(await page.evaluate(() => document.body.innerText.includes('去挑镜头')), false);
  assert.equal(await page.evaluate(() => Boolean(document.querySelector('[data-drest="lib"]'))), false);
  await page.click('[data-go-library]');
  assert.equal(await page.evaluate(() => window.__events[0]?.screen), 'library');
  await snap('inbox-all-done-none-pc');

  await page.setViewportSize({width: 390, height: 844});
  await mountDone(noneSummary, {mobile: true});
  await snap('inbox-all-done-none-m');

  // Case 6: Zero deleted (no "腾出", only lib row)
  await page.setViewportSize({width: 1440, height: 900});
  await mountDone(summaryTwo({total: 140, gone: {count: 0, frames: []}}));
  assert.equal(await page.evaluate(() => document.querySelector('[data-dsum]').textContent.includes('腾出')), false);
  assert.equal(await page.evaluate(() => document.querySelectorAll('.drest li').length), 1);
  assert.equal(await page.evaluate(() => Boolean(document.querySelector('[data-drest="gone"]'))), false);

  // Case 7: All went to works & zero deleted -> no .drest strip at all
  await mountDone(summaryTwo({total: 113, archived: 113, libraryOnly: {count: 0, frames: []}, gone: {count: 0, frames: []}}));
  assert.equal(await page.evaluate(() => Boolean(document.querySelector('.drest'))), false);

  // Card mode (cutMode: 'skip')
  const cardSummary = summaryTwo({cutMode: 'skip'});
  await page.setViewportSize({width: 1440, height: 900});
  await mountDone(cardSummary);
  assert.equal(await page.textContent('[data-dsum]'), '140 个入库，省 1.2 GB。');
  assert.equal(await page.textContent('[data-drest="gone"] b'), '8 个没拷进来');
  assert.equal(await page.textContent('[data-drest="gone"] .ty-body'), '卡上的原件都没动');
  await snap('inbox-all-done-card-pc');

  await page.setViewportSize({width: 390, height: 844});
  await mountDone(cardSummary, {mobile: true});
  await snap('inbox-all-done-card-m');

  // notTaken bar + update() changes numbers live
  await page.setViewportSize({width: 1440, height: 900});
  await mountDone(summaryTwo({notTaken: [{title: '湖边骑行', count: 43, why: '作品正在导出，先没往里放'}]}));
  assert.ok((await page.textContent('.dnt-tx b')).includes('43 个入了库，还没放进「湖边骑行」'));
  assert.equal(await page.textContent('.dnt-tx small'), '作品正在导出，先没往里放');
  await page.click('[data-take-again="0"]');
  assert.equal(await page.evaluate(() => window.__events[0]?.type), 'takeAgain');

  await page.evaluate(() => {
    window.__doneHandle.update({
      doneSummary: {
        total: 9,
        archived: 9,
        freedBytes: 0,
        cutMode: 'trash',
        leftOnDesk: 0,
        frames: [],
        works: [],
        libraryOnly: {count: 9, frames: []},
        gone: {count: 0, frames: []},
        undo: {runId: null, until: '2027-01-24T10:00:00Z'},
      },
    });
  });
  assert.equal(await page.textContent('[data-dhead]'), '9 个都整理好了');
  assert.equal(await page.evaluate(() => Boolean(document.querySelector('[data-not-taken]'))), false);

  // Broken image fallback
  await mountDone(summaryTwo({
    frames: [{assetId: 'missing404', frame: '/api/footage/frame/scan148/missing404'}],
    works: [{id: 'p-bad', title: '坏图测试', count: 2, videoCount: 2, photoCount: 0, bestCount: 0, split: null, coverFrame: '/api/footage/frame/scan148/missing404'}],
  }));
  const brokenFallbackOk = await page.evaluate(() => {
    const dwText = document.querySelector('.dw.is-broken .dw-err')?.textContent;
    const workText = document.querySelector('.dwork.is-broken .dwork-err')?.textContent;
    return dwText === '这张读不出来' && workText === '这张读不出来';
  });
  assert.equal(brokenFallbackOk, true);

  // One-shot animation test with no-preference context
  const animCtx = await browser.newContext({reducedMotion: 'no-preference', deviceScaleFactor: 1});
  const animPage = await animCtx.newPage();
  await animPage.route(`${origin}/**`, async route => {
    const url = new URL(route.request().url());
    const p = url.pathname;
    if (p === '/') return route.fulfill({status: 200, contentType: 'text/html; charset=utf-8', body: REAL_INDEX});
    if (p === '/typography-tokens.css') return route.fulfill({status: 200, contentType: 'text/css; charset=utf-8', body: fs.readFileSync(path.join(root, 'design/generated/typography-tokens.css'))});
    if (p.startsWith('/api/footage/frame/scan148/')) return route.fulfill({status: 200, contentType: 'image/svg+xml', body: makeSvg(198, 'a')});
    const target = path.join(root, 'studio/static', p.replace(/^\/+/, ''));
    if (fs.existsSync(target) && fs.statSync(target).isFile()) {
      return route.fulfill({status: 200, contentType: MIME[path.extname(target)] || 'application/octet-stream', body: fs.readFileSync(target)});
    }
    return route.fulfill({status: 404, body: 'not found'});
  });
  await animPage.goto(origin, {waitUntil: 'networkidle'});
  const playOnce = await animPage.evaluate(async s => {
    const mod = await import('/pages/inbox-done.js');
    const root = document.querySelector('#desk-page');
    root.hidden = false;
    const h = mod.mount({root, desk: {doneSummary: s}, fresh: true});
    const firstPlay = root.querySelector('.inbox-done-page').classList.contains('is-playing');
    await new Promise(r => setTimeout(r, 1500));
    const afterWait = root.querySelector('.inbox-done-page').classList.contains('is-playing');
    h.update({doneSummary: {...s, total: 149}});
    const afterUpdate = root.querySelector('.inbox-done-page').classList.contains('is-playing');
    h.destroy();
    return {firstPlay, afterWait, afterUpdate};
  }, summaryTwo());
  assert.deepEqual(playOnce, {firstPlay: true, afterWait: false, afterUpdate: false});
  await animCtx.close();

  const geomU = await measureAndCaptureFullPage('inbox-done-u-full', 1594, 884, 2);
  const geomD = await measureAndCaptureFullPage('inbox-done-d-full', 1920, 1080, 1);
  const geomM = await measureAndCaptureFullPage('inbox-done-m-full', 390, 844, 2);
  console.log('GATE_GEOM ' + JSON.stringify({'1440': geom1440, u: geomU, d: geomD, m: geomM}));

  console.log('REPORT ' + JSON.stringify({errors, unexpected404, tyBodySize, playOnce, brokenFallbackOk, btnStyles}));
} finally {
  await browser.close();
}
"""

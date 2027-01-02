"""F41 tests for studio/static/pages/inbox-peek.js (real desk.js run + HTTP mock, withApproval, layout, unsaved guards, 409 keep input, real shell captures)."""
from __future__ import annotations

import base64
import json
import re
import subprocess
from pathlib import Path

from scripts.atomic_write import atomic_write_bytes

ROOT = Path(__file__).resolve().parents[1]
PAGE_JS = ROOT / 'studio/static/pages/inbox-peek.js'


def test_inbox_peek_static_hygiene():
    text = PAGE_JS.read_text(encoding='utf-8')
    assert 'export function openPeek(' in text
    assert 'openClipView' in text
    assert 'mountSayline' in text
    assert "scope: 'one'" in text
    assert 'showUnchanged: true' in text
    assert 'footage.tell.apply' in text
    assert 'footage.tell.undo' in text
    assert '内容有变化，已刷新' in text
    assert '还没存，要存吗' in text
    assert '存好再关' in text
    assert 'YYYY-MM-DD' not in text
    m = re.search(r'const CSS = `(.*?)`;', text, re.S)
    assert m, 'CSS block missing in inbox-peek.js'
    css = m.group(1)
    assert not re.search(r'#[0-9a-fA-F]{3,8}\b', css), 'hardcoded hex color in inbox-peek CSS'
    assert not re.search(r'\brgba?\(', css), 'hardcoded rgb/rgba color in inbox-peek CSS'
    assert not re.search(r'font-size:\s*\d', css), 'hardcoded font-size in inbox-peek CSS'
    without_hover_media = re.sub(r'@media\s*\(hover:\s*hover\)\s*\{(?:[^{}]|\{[^{}]*\})*\}', '', css)
    assert ':hover' not in without_hover_media, 'found :hover outside @media (hover:hover) in inbox-peek CSS'


def test_inbox_peek_browser_interactions_and_captures():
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
    saved = []
    report = None
    for line in result.stdout.splitlines():
        if line.startswith('PNG '):
            _, name, png = line.split(' ', 2)
            atomic_write_bytes(out / f'{name}.png', base64.b64decode(png))
            saved.append(name)
        elif line.startswith('REPORT '):
            report = json.loads(line[7:])

    assert report is not None, 'missing REPORT line'
    assert report['errors'] == [], report['errors']
    assert report['unexpected404'] == [], report['unexpected404']
    assert report['tyBodySize'], 'missing --ty-body-size from typography-tokens.css'
    required_shots = {
        'inbox-one-pc',
        'inbox-one-m',
        'inbox-one-said-pc',
        'inbox-one-said-m',
        'inbox-one-said-pc-cut',
        'inbox-one-said-m-cut',
        'inbox-one-missing-pc',
        'inbox-one-missing-m',
        'inbox-one-missing-m-bottom',
    }
    assert required_shots.issubset(set(saved)), f'missing shots: {required_shots - set(saved)}'
    print(f"PEEK_SHOTS={len(saved)} TY_BODY={report['tyBodySize']} GAPS={report['stageGaps']} CHECKS_OK=True")


BROWSER = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';

const [module, executable] = process.argv.slice(2);
const {chromium} = await import(module);
const browser = await chromium.launch({executablePath: executable || undefined});
const origin = 'http://127.0.0.1:8765';
const root = process.cwd();

const ALLOWED_404_PATHS = new Set([]);

const MIME = {
  '.css': 'text/css; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.html': 'text/html; charset=utf-8',
  '.svg': 'image/svg+xml; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
};

function makeSvg(hue, label) {
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 960 540">
    <defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="hsl(${hue}, 38%, 18%)"/>
      <stop offset="50%" stop-color="hsl(${(hue + 28) % 360}, 48%, 42%)"/>
      <stop offset="100%" stop-color="hsl(${(hue + 52) % 360}, 42%, 22%)"/>
    </linearGradient></defs>
    <rect width="960" height="540" fill="url(#g)"/>
    <circle cx="480" cy="210" r="95" fill="rgba(255,244,200,0.35)"/>
    <path d="M0 400 Q260 280 540 360 T960 320 L960 540 L0 540 Z" fill="rgba(13,19,20,0.52)"/>
    <text x="36" y="500" font-family="sans-serif" font-size="24" fill="rgba(255,255,255,0.6)">${label}</text>
  </svg>`;
}

const F = id => `/api/footage/frame/scan148/${id}?sha=pk${id}`;
const REAL_INDEX = fs.readFileSync(path.join(root, 'studio/static/index.html'), 'utf-8')
  .replace('<script type="module" src="/app.js"></script>', '');

function makeInitialDesk() {
  return {
    scanId: 'scan148',
    planId: 'plan148',
    revision: 3,
    counts: {total: 148, ask: 31, put: 109, cut: 8},
    albums: [
      {
        id: 'alb-road',
        place: '山路',
        scenes: [
          {
            key: 's1',
            name: '02 山路',
            items: [
              {assetId: 'clip-1', event: '徒步', title: '林间路 02', what: '林间路', place: '山路', scene: '02 山路', tags: ['空镜', '树林', '公路', '逆光'], fileName: '20260515_山路_林间路_02.mp4', ext: 'mp4', frame: F('202')},
              {assetId: 'clip-2', title: '弯道 03', what: '弯道', place: '山路', scene: '02 山路', tags: ['空镜'], fileName: '20260515_山路_弯道_03.mp4', ext: 'mp4', frame: F('204')},
            ],
          },
          {
            key: 's2',
            name: '03 湖边',
            items: [],
          },
          {
            key: 's3',
            name: '04 铁路',
            items: [
              {assetId: 'clip-3', title: '铁轨 01', what: '铁轨', place: '铁路', scene: '04 铁路', tags: ['空镜'], fileName: '20260515_铁路_铁轨_01.mp4', ext: 'mp4', frame: F('206')},
            ],
          },
        ],
      },
    ],
    questions: [
      {
        id: 'q-1',
        no: 1,
        kind: 'name',
        assetIds: ['qclip-1', 'qclip-2'],
        frames: [F('202'), F('204')],
        answer: null,
        shortName: '① 是什么',
      },
    ],
    pile: [
      {assetId: 'qclip-1', what: '林间路', place: '山路', scene: '02 山路', tags: ['空镜'], ext: 'mp4', frame: F('202')},
      {assetId: 'qclip-2', what: '隧道口', place: '山路', scene: '02 山路', tags: ['暗光'], ext: 'mp4', frame: F('204')},
    ],
  };
}

// HTTP-layer fake server state (real /ui/desk.js + /ui/approval.js call these endpoints).
const server = {
  desk: makeInitialDesk(),
  undoSnap: null,
  force409: false,
  requireApprovalOps: new Set(),
  approvedAskIds: new Set(),
  tellOverride: null,
  calls: [],
};

function findItemInDesk(desk, aid) {
  for (const alb of desk.albums) {
    for (const sc of alb.scenes) {
      for (const it of sc.items) {
        if (it.assetId === aid) return it;
      }
    }
  }
  return desk.pile.find(p => p.assetId === aid) || null;
}

try {
  const context = await browser.newContext({reducedMotion: 'reduce', deviceScaleFactor: 1});
  const page = await context.newPage();
  const errors = [];
  const unexpected404 = [];
  page.on('pageerror', e => errors.push(e.message));
  page.on('response', r => {
    if (r.status() === 404 && !ALLOWED_404_PATHS.has(new URL(r.url()).pathname)) {
      unexpected404.push(r.url());
    }
  });
  page.on('console', msg => {
    if (msg.type() !== 'error') return;
    const text = msg.text();
    // Browser logs expected 409/428 HTTP responses during conflict/approval tests.
    if (/Failed to load resource: the server responded with a status of (409|428)/.test(text)) return;
    errors.push(text);
  });
  page.setDefaultTimeout(8000);

  await page.route(`${origin}/**`, async route => {
    const url = new URL(route.request().url());
    const p = url.pathname;
    if (p === '/') return route.fulfill({status: 200, contentType: 'text/html; charset=utf-8', body: REAL_INDEX});
    if (p === '/typography-tokens.css') {
      return route.fulfill({status: 200, contentType: 'text/css; charset=utf-8', body: fs.readFileSync(path.join(root, 'design/generated/typography-tokens.css'))});
    }
    if (p === '/api/bootstrap') {
      return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, csrfToken: 'test-csrf'})});
    }
    if (p.startsWith('/api/desk/run/')) {
      const op = p.slice('/api/desk/run/'.length);
      const args = JSON.parse(route.request().postData() || '{}');
      server.calls.push({op, args});
      if (op === 'asks.decide') {
        if (args.decision === 'approve') server.approvedAskIds.add(args.askId);
        return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {state: args.decision === 'approve' ? 'approved' : 'rejected'}})});
      }
      if (server.requireApprovalOps.has(op) && !server.approvedAskIds.has(`ask-${op}`)) {
        return route.fulfill({
          status: 428,
          contentType: 'application/json',
          body: JSON.stringify({
            ok: false,
            askId: `ask-${op}`,
            ask: {op, cap: 0.02, calls: 1},
          }),
        });
      }
      if (op === 'footage.desk') {
        return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: server.desk})});
      }
      if (op === 'footage.tell') {
        const fields = server.tellOverride || [
          {key: 'what', name: '画面是什么', to: '隧道口'},
          {key: 'scene', name: '放进哪个场景', to: '04 铁路'},
          {key: 'tags', name: '标签', to: ['空镜', '树林', '公路', '逆光', '夜景']},
        ];
        return route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({ok: true, data: {fields, unheard: [], revision: server.desk.revision}}),
        });
      }
      if (op === 'footage.tell.apply') {
        if (server.force409) {
          server.force409 = false;
          return route.fulfill({
            status: 409,
            contentType: 'application/json',
            body: JSON.stringify({ok: false, error: {code: 'stale_revision', message: 'stale'}}),
          });
        }
        server.undoSnap = structuredClone(server.desk);
        const [, aid] = String(args.targetRef || '').split('/');
        const item = findItemInDesk(server.desk, aid);
        if (item) {
          for (const f of args.fields || []) {
            if (f.key === 'what') {
              item.what = f.to;
              item.title = `${f.to} 02`;
              item.fileName = `20260515_${item.place}_${f.to}_02.mp4`;
              if (aid.startsWith('qclip-')) server.desk.questions[0].answer = f.to;
            } else if (f.key === 'place') {
              item.place = f.to;
              item.fileName = `20260515_${f.to}_${item.what}_02.mp4`;
            } else if (f.key === 'event') {
              item.event = f.to;
            } else if (f.key === 'scene') {
              item.scene = f.to;
            } else if (f.key === 'tags') {
              item.tags = Array.isArray(f.to) ? f.to : String(f.to).split('、');
            }
          }
        }
        server.desk.revision += 1;
        return route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({ok: true, data: {undoToken: 'tok-1', revision: server.desk.revision, applied: args.fields}}),
        });
      }
      if (op === 'footage.tell.undo') {
        if (server.undoSnap) {
          server.desk = server.undoSnap;
          server.undoSnap = null;
        }
        return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {revision: server.desk.revision}})});
      }
      return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {}})});
    }
    if (p.startsWith('/api/footage/frame/scan148/')) {
      const id = p.split('/').pop();
      const hue = id === '202' ? 92 : id === '204' ? 196 : 36;
      return route.fulfill({status: 200, contentType: 'image/svg+xml', body: makeSvg(hue, id)});
    }
    const target = path.join(root, 'studio/static', p.replace(/^\/+/, ''));
    if (fs.existsSync(target) && fs.statSync(target).isFile()) {
      return route.fulfill({status: 200, contentType: MIME[path.extname(target)] || 'application/octet-stream', body: fs.readFileSync(target)});
    }
    return route.fulfill({status: 404, body: 'not found'});
  });

  await page.setViewportSize({width: 1440, height: 900});
  await page.goto(origin, {waitUntil: 'networkidle'});

  const tyBodySize = await page.evaluate(async () => {
    const deskMod = await import('/ui/desk.js');
    deskMod.configureDesk('test-csrf', [
      {op: 'footage.desk'},
      {op: 'footage.tell'},
      {op: 'footage.tell.apply'},
      {op: 'footage.tell.undo'},
      {op: 'asks.decide'},
    ]);
    window.__realRun = deskMod.run;
    document.querySelector('.topbar')?.setAttribute('hidden', '');
    document.querySelector('#review-screen')?.setAttribute('hidden', '');
    const desk = document.querySelector('#desk-page');
    desk.hidden = false;
    desk.style.padding = '24px 28px';
    document.querySelectorAll('[data-nav]').forEach(el => {
      el.setAttribute('aria-current', el.dataset.nav === 'inbox' ? 'page' : 'false');
    });
    return getComputedStyle(document.documentElement).getPropertyValue('--ty-body-size').trim();
  });
  assert.ok(tyBodySize);

  async function openFor(assetId, deskOverride = null) {
    server.desk = deskOverride ? structuredClone(deskOverride) : makeInitialDesk();
    server.undoSnap = null;
    server.force409 = false;
    server.calls = [];
    server.tellOverride = null;
    server.requireApprovalOps.clear();
    server.approvedAskIds.clear();
    await page.evaluate(async ({assetId, deskData}) => {
      const mod = await import('/pages/inbox-peek.js');
      const askMod = await import('/pages/inbox-ask.js');
      window.__peek?.close?.();
      window.__notices = [];
      window.__onDeskHistory = [];
      window.__desk = structuredClone(deskData);
      const root = document.querySelector('#desk-page');
      root.innerHTML = '';
      askMod.mount({
        root,
        desk: window.__desk,
        run: window.__realRun,
      });

      window.__peek = mod.openPeek({
        desk: window.__desk,
        run: window.__realRun,
        onDesk: next => {
          window.__desk = structuredClone(next);
          window.__onDeskHistory.push(structuredClone(next));
        },
        onNotice: msg => window.__notices.push(msg),
      }, {assetId});
      await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
      const imgs = [...document.querySelectorAll('dialog img')];
      await Promise.all(imgs.map(img => img.complete ? null : new Promise(res => {
        img.addEventListener('load', res, {once: true});
        img.addEventListener('error', res, {once: true});
      })));
      await new Promise(r => requestAnimationFrame(r));
    }, {assetId, deskData: server.desk});
  }

  async function snap(name, clipSelector = null) {
    if (clipSelector) {
      const loc = page.locator(clipSelector).first();
      const buf = await loc.screenshot({animations: 'disabled'});
      console.log(`PNG ${name} ${buf.toString('base64')}`);
      return;
    }
    const buf = await page.screenshot({animations: 'disabled', fullPage: false});
    console.log(`PNG ${name} ${buf.toString('base64')}`);
  }

  // 1) Open from album + check stage edge alignment at 1440, 1710, 1920
  const stageGaps = {};
  for (const vp of [
    {width: 1440, height: 900, key: '1440'},
    {width: 1710, height: 900, key: '1710'},
    {width: 1920, height: 1243, key: '1920'},
  ]) {
    await page.setViewportSize({width: vp.width, height: vp.height});
    await openFor('clip-1');
    const gap = await page.evaluate(() => {
      const stageRect = document.querySelector('dialog.clipd .stage').getBoundingClientRect();
      const crRect = document.querySelector('dialog.clipd .cr').getBoundingClientRect();
      return Math.abs(stageRect.right - crRect.left);
    });
    stageGaps[vp.key] = gap;
    assert.ok(gap <= 1, `stage right edge gap too large at ${vp.key}: ${gap}`);
  }

  // Back to 1440x900 for PC captures and sentence weight/spacing checks
  await page.setViewportSize({width: 1440, height: 900});
  await openFor('clip-1');
  assert.equal(await page.textContent('[data-as="name"]'), '林间路 02');
  assert.equal(await page.textContent('[data-as="file"]'), '20260515_山路_林间路_02.mp4');
  assert.ok((await page.textContent('[data-as="line"]')).includes('在山路拍的林间路'));
  const typoCheck = await page.evaluate(() => {
    const b = document.querySelector('dialog.clipd .told1 b');
    const fileRect = document.querySelector('dialog.clipd [data-as="file"]').getBoundingClientRect();
    const lineRect = document.querySelector('dialog.clipd .told1').getBoundingClientRect();
    return {
      bWeight: getComputedStyle(b).fontWeight,
      fileToLineGap: Math.round(lineRect.top - fileRect.bottom),
    };
  });
  assert.equal(typoCheck.bWeight, '400', `expected regular weight on told1 b, got ${typoCheck.bWeight}`);
  assert.ok(typoCheck.fileToLineGap >= 18, `expected file-to-line gap >= 18px, got ${typoCheck.fileToLineGap}px`);
  await snap('inbox-one-pc');

  // Sayline proposal state (with unchanged "地点" visible and NO "AI 已填")
  const dlg = page.locator('dialog.clipd');
  await dlg.locator('[data-saytext]').fill('是隧道口，放进铁路，加上夜景');
  await dlg.locator('[data-saygo]').click();
  await dlg.locator('[data-aiform]:not([hidden])').waitFor();
  assert.equal(await page.evaluate(() => getComputedStyle(document.querySelector('dialog.clipd [data-footer]')).display), 'none');
  const formCheck = await page.evaluate(() => {
    const rows = [...document.querySelectorAll('dialog.clipd [data-airows] .air')];
    const labels = rows.map(r => r.querySelector('.field-label')?.textContent?.trim() || '标签');
    const placeRow = rows.find(r => r.querySelector('.field-label')?.textContent?.trim() === '地点');
    const placeTagHidden = placeRow ? Boolean(placeRow.querySelector('.airn')?.hidden) : false;
    const noteRect = document.querySelector('dialog.clipd [data-ainote]').getBoundingClientRect();
    const rowsRect = document.querySelector('dialog.clipd [data-airows]').getBoundingClientRect();
    return {
      count: rows.length,
      labels,
      placeTagHidden,
      noteToRowsGap: Math.round(rowsRect.top - noteRect.bottom),
    };
  });
  assert.equal(formCheck.count, 8, `expected 8 rows in AI form, got ${JSON.stringify(formCheck)}`);
  assert.deepEqual(formCheck.labels.slice(0, 6), ['地点', '事件', '画面', '拍摄日期', '拍摄时间', '序号']);
  assert.equal(formCheck.placeTagHidden, true, 'unchanged place row must not show AI 已填');
  assert.ok(formCheck.noteToRowsGap >= 12, `expected note-to-rows gap >= 12px, got ${formCheck.noteToRowsGap}px`);
  await snap('inbox-one-said-pc');
  await snap('inbox-one-said-pc-cut', 'dialog.clipd .sayl');

  assert.equal(await dlg.locator('[data-aiyes]').innerText(), '就这样');
  await dlg.locator('[data-aiyes]').click();
  await page.waitForFunction(() => !document.querySelector('dialog.clipd'));
  assert.equal(server.desk.albums[0].scenes[0].items[0].what, '隧道口');
  const lastDeskAfterApply = await page.evaluate(() => window.__onDeskHistory.at(-1));
  assert.equal(lastDeskAfterApply?.scanId, 'scan148');
  assert.equal(lastDeskAfterApply?.planId, 'plan148');
  assert.equal(server.calls.find(c => c.op === 'footage.tell').args.allowModel, true);
  const applyCall = server.calls.find(c => c.op === 'footage.tell.apply');
  assert.ok(applyCall.args.fields.every(f => f.by === 'human'));
  await page.locator('body > [data-heard] [data-sayback]').click();
  await page.waitForFunction(() => !document.querySelector('body > [data-heard]'));
  assert.equal(server.desk.albums[0].scenes[0].items[0].what, '林间路');

  // Real withApproval flow on 428
  await openFor('clip-1');
  server.requireApprovalOps.add('footage.tell');
  server.tellOverride = [{key: 'place', name: '地点', to: '东湖'}];
  await dlg.locator('[data-saytext]').fill('是在东湖拍的');
  await dlg.locator('[data-saygo]').click();
  const approveDlg = page.locator('dialog.home-askd');
  await approveDlg.waitFor();
  await approveDlg.locator('[data-start]').click();
  await dlg.locator('[data-aiform]:not([hidden])').waitFor();
  await dlg.locator('[data-aiyes]').click();
  await page.waitForFunction(() => !document.querySelector('dialog.clipd'));
  assert.equal(server.desk.albums[0].scenes[0].items[0].place, '东湖');
  const deskAfterPlace = await page.evaluate(() => window.__onDeskHistory.at(-1));
  assert.equal(deskAfterPlace?.scanId, 'scan148');
  assert.equal(deskAfterPlace?.planId, 'plan148');

  // Mobile captures
  await page.setViewportSize({width: 390, height: 844});
  await openFor('clip-1');
  await snap('inbox-one-m');
  await dlg.locator('[data-saytext]').fill('是隧道口，放进铁路，加上夜景');
  await dlg.locator('[data-saygo]').click();
  await dlg.locator('[data-aiform]:not([hidden])').waitFor();
  await snap('inbox-one-said-m');
  await snap('inbox-one-said-m-cut', 'dialog.clipd .sayl');

  const peekHalfGeom = await dlg.evaluate(dialogEl => {
    const dRow = dialogEl.querySelector('[data-key="date"]');
    const tRow = dialogEl.querySelector('[data-key="time"]');
    const dRect = dRow.getBoundingClientRect();
    const tRect = tRow.getBoundingClientRect();
    return {
      topDiff: Math.abs(dRect.top - tRect.top),
      widthDiff: Math.abs(dRect.width - tRect.width),
      dOverflow: dRow.scrollWidth - dRow.clientWidth,
      tOverflow: tRow.scrollWidth - tRow.clientWidth,
      dPlaceholder: dRow.querySelector('input').getAttribute('placeholder') || '',
    };
  });
  assert.ok(peekHalfGeom.topDiff <= 1, `390px peek date/time top diff > 1px: ${JSON.stringify(peekHalfGeom)}`);
  assert.ok(peekHalfGeom.widthDiff <= 1, `390px peek date/time width diff > 1px: ${JSON.stringify(peekHalfGeom)}`);
  assert.ok(peekHalfGeom.dOverflow <= 1 && peekHalfGeom.tOverflow <= 1, `390px peek date/time overflow: ${JSON.stringify(peekHalfGeom)}`);
  assert.ok(peekHalfGeom.dPlaceholder && !peekHalfGeom.dPlaceholder.includes('YYYY'), `390px peek date placeholder must not contain YYYY: ${peekHalfGeom.dPlaceholder}`);

  const peekDateInput = dlg.locator('[data-key="date"] input');
  await peekDateInput.fill('2026/05/15');
  const peekErrCheck = await dlg.evaluate(dialogEl => {
    const dRow = dialogEl.querySelector('[data-key="date"]');
    const input = dRow.querySelector('input');
    const note = dRow.querySelector('.airn');
    const desc = note.querySelector('[data-air-desc]');
    const inputRect = input.getBoundingClientRect();
    const noteRect = note.getBoundingClientRect();
    const rowRect = dRow.getBoundingClientRect();
    const cs = getComputedStyle(note);
    return {
      hidden: note.hidden,
      text: desc.textContent.trim(),
      noteTop: noteRect.top,
      inputBottom: inputRect.bottom,
      noteWidth: noteRect.width,
      noteHeight: noteRect.height,
      clippedX: note.scrollWidth > note.clientWidth + 1,
      clippedY: note.scrollHeight > note.clientHeight + 1,
      textOverflow: cs.textOverflow,
      insideRow: noteRect.right <= rowRect.right + 1,
    };
  });
  assert.equal(peekErrCheck.hidden, false, `390px peek date error must be visible: ${JSON.stringify(peekErrCheck)}`);
  assert.equal(peekErrCheck.text, '写成 2026-05-15 这样');
  assert.ok(peekErrCheck.noteTop >= peekErrCheck.inputBottom - 1, `390px peek date error must sit below input: ${JSON.stringify(peekErrCheck)}`);
  assert.ok(peekErrCheck.noteWidth > 0 && peekErrCheck.noteHeight > 0 && !peekErrCheck.clippedX && !peekErrCheck.clippedY && peekErrCheck.insideRow && peekErrCheck.textOverflow !== 'ellipsis',
    `390px peek date error must not be truncated: ${JSON.stringify(peekErrCheck)}`);
  await peekDateInput.fill('');

  async function reveal() {
    await dlg.locator('[data-saytext]').fill('是隧道口');
    await dlg.locator('[data-saygo]').click();
    await dlg.locator('[data-aiform]:not([hidden])').waitFor();
  }
  const missingDesk = makeInitialDesk();
  missingDesk.albums[0].scenes[0].items[0].event = '';
  for (const [width, height, suffix] of [[1440, 900, 'pc'], [390, 844, 'm']]) {
    await page.setViewportSize({width, height});
    await openFor('clip-1', missingDesk);
    await reveal();
    const form = dlg.locator('[data-aiform]');
    const eventInput = form.locator('[data-key="event"] input');
    const placeInput = form.locator('[data-key="place"] input');
    const eventHint = form.getByText('还差事件，补上才能入库', {exact: true});
    const placeHint = form.getByText('还差地点，补上才能入库', {exact: true});
    assert.equal(await eventInput.inputValue(), '');
    assert.equal(await eventHint.isVisible(), true);
    assert.equal(await placeHint.isHidden(), true);
    const warnColor = await eventHint.evaluate(el => getComputedStyle(el).color);
    assert.equal(await eventInput.evaluate(el => getComputedStyle(el).borderTopColor), warnColor);
    await eventHint.evaluate(el => el.scrollIntoView({block: 'center'}));
    await snap(`inbox-one-missing-${suffix}`);
    assert.ok(await form.evaluate(f => f.scrollWidth <= f.clientWidth + 1));
    assert.ok(await form.locator('input,button:visible').evaluateAll(nodes =>
      nodes.every(el => el.getBoundingClientRect().height >= 44)));
    if (width === 390) {
      await form.locator('[data-key="tags"] input').evaluate(el => el.scrollIntoView({block: 'end'}));
      await snap('inbox-one-missing-m-bottom');
    }
    await eventInput.fill('夜游');
    assert.equal(await eventHint.boundingBox(), null, 'hidden hint must consume no space');
    assert.notEqual(await eventInput.evaluate(el => getComputedStyle(el).borderTopColor), warnColor);
    await placeInput.fill('');
    assert.equal(await placeHint.isVisible(), true);
    assert.equal(await placeInput.evaluate(el => getComputedStyle(el).borderTopColor), warnColor);
  }

  await page.setViewportSize({width: 1440, height: 900});
  await openFor('clip-1');
  await reveal();
  const scenes = await dlg.locator('[data-key="scene"] option').evaluateAll(opts => opts.map(o => o.value));
  assert.deepEqual(scenes, ['02 山路', '03 湖边', '04 铁路']);
  await dlg.locator('[data-aiyes]').click();
  await page.waitForFunction(() => !document.querySelector('dialog.clipd'));
  await openFor('clip-1');
  await reveal();
  await dlg.locator('[data-key="place"] input').fill('老城区');
  await dlg.locator('[data-aiyes]').click();
  await page.waitForFunction(() => !document.querySelector('dialog.clipd'));
  const noticesAfterSave = await page.evaluate(() => window.__notices);
  assert.ok(noticesAfterSave.includes('改好了'), `expected notice 改好了, got ${JSON.stringify(noticesAfterSave)}`);
  assert.equal(server.desk.albums[0].scenes[0].items[0].place, '老城区');

  // 3) Unsaved guard on X, Esc, backdrop outside click (for BOTH dirty sep edit AND unsubmitted sayline text)
  for (const closeMethod of ['x', 'esc', 'outside']) {
    await openFor('clip-1');
    await reveal();
    await dlg.locator('[data-key="what"] input').fill('古街夜景');
    if (closeMethod === 'x') await dlg.locator('[data-close]').click();
    else if (closeMethod === 'esc') await page.keyboard.press('Escape');
    else await page.mouse.click(10, 10);

    await dlg.locator('[data-unsaved]:not([hidden])').waitFor();
    const promptTxt = await dlg.locator('[data-unsaved]').textContent();
    assert.ok(promptTxt.includes('存好再关') && promptTxt.includes('不存') && promptTxt.includes('留在这儿'), `${closeMethod} prompt missing 3 choices: ${promptTxt}`);
    await dlg.locator('[data-unsaved-stay]').click();
    assert.equal(await dlg.locator('[data-key="what"] input').inputValue(), '古街夜景');

    // Now test discard on close
    if (closeMethod === 'x') await dlg.locator('[data-close]').click();
    else if (closeMethod === 'esc') await page.keyboard.press('Escape');
    else await page.mouse.click(10, 10);
    await dlg.locator('[data-unsaved]:not([hidden])').waitFor();
    await dlg.locator('[data-unsaved-discard]').click();
    await page.waitForFunction(() => !document.querySelector('dialog.clipd'));
  }

  // Unsubmitted sayline text also prompts on close
  await openFor('clip-1');
  await dlg.locator('[data-saytext]').fill('还没发出去的话');
  await dlg.locator('[data-close]').click();
  await dlg.locator('[data-unsaved]:not([hidden])').waitFor();
  assert.ok((await dlg.locator('[data-unsaved]').textContent()).includes('存好再关'));
  await dlg.locator('[data-unsaved-stay]').click();
  assert.equal(await dlg.locator('[data-saytext]').inputValue(), '还没发出去的话');
  await dlg.locator('[data-close]').click();
  await dlg.locator('[data-unsaved]:not([hidden])').waitFor();
  await dlg.locator('[data-unsaved-discard]').click();
  await page.waitForFunction(() => !document.querySelector('dialog.clipd'));

  // "存好再关" saves dirty sep edit and closes with notice
  await openFor('clip-1');
  await reveal();
  await dlg.locator('[data-key="event"] input').fill('接站');
  await dlg.locator('[data-key="place"] input').fill('北站');
  await page.keyboard.press('Escape');
  await dlg.locator('[data-unsaved]:not([hidden])').waitFor();
  await dlg.locator('[data-unsaved-save]').click();
  await page.waitForFunction(() => !document.querySelector('dialog.clipd'));
  assert.equal(server.desk.albums[0].scenes[0].items[0].event, '接站');
  assert.equal(server.desk.albums[0].scenes[0].items[0].place, '北站');

  // 4) Unsaved guard on next/ArrowRight
  await openFor('clip-1');
  await reveal();
  await dlg.locator('[data-key="what"] input').fill('古街夜景');
  await dlg.locator('[data-next]').click();
  await dlg.locator('[data-unsaved]:not([hidden])').waitFor();
  assert.ok((await dlg.locator('[data-unsaved]').textContent()).includes('还没存，要存吗'));
  await dlg.locator('[data-unsaved-stay]').click();
  assert.equal(await dlg.locator('[data-key="what"] input').inputValue(), '古街夜景');
  await dlg.locator('[data-next]').click();
  await dlg.locator('[data-unsaved-discard]').click();
  await page.waitForFunction(() => document.querySelector('dialog.clipd [data-as="name"]').textContent === '弯道 03');

  // 5) 409 conflict keeps user input and dialog open, shows "内容有变化，已刷新"
  await openFor('clip-1');
  await reveal();
  await dlg.locator('[data-key="what"] input').fill('我的草稿字');
  server.force409 = true;
  await dlg.locator('[data-aiyes]').click();
  await dlg.locator('.peek-banner:not([hidden])').waitFor();
  assert.equal(await dlg.locator('.peek-banner').textContent(), '内容有变化，已刷新');
  assert.equal(await dlg.locator('[data-key="what"] input').inputValue(), '我的草稿字');
  assert.equal(await page.evaluate(() => Boolean(document.querySelector('dialog.clipd')?.open)), true);

  // 6) Open from question ("说几句"): can tell, apply answers question
  await openFor('qclip-1');
  await dlg.locator('[data-saytext]').fill('是隧道口');
  await dlg.locator('[data-saygo]').click();
  await dlg.locator('[data-aiform]:not([hidden])').waitFor();
  await dlg.locator('[data-aiyes]').click();
  await page.waitForFunction(() => !document.querySelector('dialog.clipd'));
  assert.equal(server.desk.questions[0].answer, '隧道口');

  // 7) Peek preview failure shows honest message without blocking save (never silently shows old fileName)
  await openFor('clip-1');
  await reveal();
  await page.waitForFunction(() => document.querySelector('dialog.clipd .name-preview')?.innerText.includes('名字没算出来，再改一下试试'));
  const peekPreviewTxt = await dlg.locator('.name-preview').innerText();
  assert.ok(!peekPreviewTxt.includes('20260515_山路_林间路_02.mp4'), 'peek preview failure must not silently show stale fileName');
  assert.equal(await dlg.locator('[data-aiyes]').isEnabled(), true, 'peek preview failure must not block save');
  await dlg.locator('[data-close]').click();
  await dlg.locator('[data-unsaved-discard]').click();
  await page.waitForFunction(() => !document.querySelector('dialog.clipd'));

  console.log('REPORT ' + JSON.stringify({errors, unexpected404, tyBodySize, stageGaps, typoCheck, formCheck}));
} finally {
  await browser.close();
}
"""

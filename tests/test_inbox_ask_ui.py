"""F31 tests for studio/static/pages/inbox-ask.js (ask cards, sayline, peek, dual dock, 5 states)."""
from __future__ import annotations

import base64
import json
import re
import subprocess
from pathlib import Path

from _support import TAP_HEIGHT_JS
from scripts.atomic_write import atomic_write_bytes

ROOT = Path(__file__).resolve().parents[1]
PAGE_JS = ROOT / 'studio/static/pages/inbox-ask.js'


def test_inbox_ask_static_hygiene():
    text = PAGE_JS.read_text(encoding='utf-8')
    # Never hardcode the old 1-jiao cost copy.
    assert '1 毛钱' not in text
    assert '起名约 1 毛' not in text
    # Must export mount and listen for inbox:desk.
    assert 'export function mount(' in text
    assert "'inbox:desk'" in text
    # Must append F35 w=640 / w=320 and broken image fallback.
    assert '640' in text and '320' in text
    assert '这张读不出来' in text
    # Extract CSS template literal and verify no hardcoded hex/rgb/font-size or stray :hover.
    m = re.search(r'const CSS = `(.*?)`;', text, re.S)
    assert m, 'CSS block missing in inbox-ask.js'
    css = m.group(1)
    assert not re.search(r'#[0-9a-fA-F]{3,8}\b', css), 'hardcoded hex color in inbox-ask CSS'
    assert not re.search(r'\brgba?\(', css), 'hardcoded rgb/rgba color in inbox-ask CSS'
    assert not re.search(r'font-size:\s*\d', css), 'hardcoded font-size in inbox-ask CSS'
    without_hover_media = re.sub(r'@media\s*\(hover:\s*hover\)\s*\{(?:[^{}]|\{[^{}]*\})*\}', '', css)
    assert ':hover' not in without_hover_media, 'found :hover outside @media (hover:hover) in inbox-ask CSS'


def test_inbox_ask_browser_interactions_and_captures():
    from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright

    node, module = _resolve_node_and_playwright()
    result = subprocess.run(
        [node, '--input-type=module', '-', module, _resolve_browser_executable() or ''],
        input=BROWSER.replace('__TAP_HEIGHT_JS__', TAP_HEIGHT_JS),
        text=True,
        capture_output=True,
        cwd=ROOT,
        timeout=120,
    )
    assert result.returncode == 0, f'STDOUT:\n{result.stdout[-1500:]}\nSTDERR:\n{result.stderr[-2500:]}'

    out = Path.home() / '.photo-content-os/evidence/pdesk-r7-f31'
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
    assert report['mobileGridHeight'] > 0
    required_shots = {
        'inbox-ask-pc',
        'inbox-ask-m',
        'inbox-said-pc',
        'inbox-said-m',
        'inbox-yes-pc',
        'inbox-yes-m',
        'inbox-ask-done-pc',
        'inbox-ask-done-m',
        'inbox-ask-1710',
        'inbox-ask-states-1440',
    }
    assert required_shots.issubset(set(saved)), f'missing shots: {required_shots - set(saved)}'
    print(
        f"MOBILE_GRID_HEIGHT={report['mobileGridHeight']} "
        f"PC_COLS={report['pcCols']} "
        f"BACK_COLOR={report['backColor']} "
        f"DISABLED_DOCK_BG={report['disabledDockBg']} "
        f"DISABLED_DOCK_FG={report['disabledDockFg']}"
    )


BROWSER = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';

const [module, executable] = process.argv.slice(2);
const {chromium} = await import(module);
const browser = await chromium.launch({executablePath: executable || undefined});
const origin = 'http://127.0.0.1:8765';
const root = process.cwd();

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

function makeSvg(hue, title) {
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 400">
    <defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="hsl(${hue}, 38%, 26%)"/>
      <stop offset="100%" stop-color="hsl(${(hue + 38) % 360}, 44%, 52%)"/>
    </linearGradient></defs>
    <rect width="640" height="400" fill="url(#g)"/>
    <circle cx="480" cy="120" r="56" fill="rgba(255,255,255,0.22)"/>
    <path d="M0 290 Q180 210 360 280 T640 250 L640 400 L0 400 Z" fill="rgba(13,19,20,0.42)"/>
    <text x="32" y="366" font-family="sans-serif" font-size="22" fill="rgba(255,255,255,0.85)">${title}</text>
  </svg>`;
}

const FRAME_COLORS = {
  '202': [198, '林间路'],
  '505': [28, '人影'],
  '206': [36, '日落'],
  '204': [162, '铁路桥'],
  '195': [214, '老城区'],
  '192': [224, '夜景'],
  '171': [190, '街角'],
  '193': [320, '活动'],
  '158': [280, '人群'],
  '103': [150, '广场'],
  '164': [180, '水乡'],
  '128': [168, '湖畔'],
  '473': [205, '小桥'],
  '180': [42, '微信'],
  '445': [52, '照片'],
  '201': [15, '桌面'],
  '504': [235, '截图'],
  '155': [260, '旧视频'],
};

function makeQuestions() {
  const f = id => `/api/footage/frame/scan148/${id}?sha=abc${id}`;
  return [
    {id: 'q-1', no: 1, kind: 'name', assetIds: ['202'], frames: [f('202')], ask: '是林子，还是隧道？', why: '太暗，看不出来', shortName: '① 是什么', options: ['林间路', '隧道口'], defaultOption: '林间路', answer: null, fileCount: 1, meta: {date: '20260515', place: '山路', scene: '02 山路', ext: 'mp4', tags: ['空镜']}},
    {id: 'q-2', no: 2, kind: 'name', assetIds: ['505'], frames: [f('505')], ask: '这个人在做什么？', why: '只看得见影子', shortName: '② 在做什么', options: ['天黑的人影', '等日出'], defaultOption: '天黑的人影', answer: null, fileCount: 1, meta: {date: '20260515', place: '山路', scene: '02 山路', ext: 'mov', tags: ['人物']}},
    {id: 'q-3', no: 3, kind: 'name', assetIds: ['206'], frames: [f('206')], ask: '是日落，还是日出？', why: '18:50 拍的，先算日落', shortName: '③ 日落还是日出', options: ['农舍日落', '农舍日出'], defaultOption: '农舍日落', answer: null, fileCount: 1, meta: {date: '20260515', place: '山路', scene: '02 山路', ext: 'heic', tags: ['空镜']}},
    {id: 'q-4', no: 4, kind: 'name', assetIds: ['204'], frames: [f('204')], ask: '两座桥，是哪一座？', why: '沿路有两座，长得像', shortName: '④ 是哪座桥', options: ['铁路桥', '老桥'], defaultOption: '铁路桥', answer: null, fileCount: 1, meta: {date: '20260515', place: '铁路', scene: '04 铁路', ext: 'mp4', tags: ['空镜']}},
    {id: 'q-5', no: 5, kind: 'day', assetIds: ['195', '192', '171'], frames: [f('195'), f('192'), f('171')], ask: '5 月 9 日在哪拍的？', why: '晚上 7 点到 8 点 40', shortName: '⑤ 5 月 9 日在哪', options: ['老城区', '先不写'], defaultOption: '先不写', answer: null, fileCount: 8, meta: {date: '20260509', ext: 'mov'}},
    {id: 'q-6', no: 6, kind: 'day', assetIds: ['193', '158', '103'], frames: [f('193'), f('158'), f('103')], ask: '5 月 11 日是什么活动？', why: '下午 2 点到 3 点半', shortName: '⑥ 5 月 11 日是什么活动', options: ['毕业典礼', '先不写'], defaultOption: '先不写', answer: null, fileCount: 6, meta: {date: '20260511', ext: 'mov'}},
    {id: 'q-7', no: 7, kind: 'day', assetIds: ['164', '128', '473'], frames: [f('164'), f('128'), f('473')], ask: '5 月 16 日在哪拍的？', why: '早上 9 点半到 10 点', shortName: '⑦ 5 月 16 日在哪', options: ['水乡', '先不写'], defaultOption: '先不写', answer: null, fileCount: 5, meta: {date: '20260516', ext: 'mov'}},
    {id: 'q-8', no: 8, kind: 'date', assetIds: ['180', '445', '201'], frames: [f('180'), f('445'), f('201')], ask: '微信存的 5 张，哪天拍的？', why: '只知道 5 月 16 日存进来', shortName: '⑧ 微信那 5 张哪天拍的', options: ['5 月 16 日', '不写日期'], defaultOption: '不写日期', answer: null, fileCount: 5, meta: {ext: 'jpg'}},
    {id: 'q-9', no: 9, kind: 'date', assetIds: ['504', '192'], frames: [f('504'), f('192')], ask: '2 张截图，算哪天的？', why: '是 15 日的导航路线', shortName: '⑨ 2 张截图算哪天', options: ['5 月 15 日', '不写日期'], defaultOption: '5 月 15 日', answer: null, fileCount: 2, meta: {ext: 'png'}},
    {id: 'q-10', no: 10, kind: 'date', assetIds: ['155'], frames: [f('155')], ask: '这段旧视频，哪天拍的？', why: '只有复制到电脑的时间', shortName: '⑩ 旧视频哪天拍的', options: ['不写日期', '5 月 16 日'], defaultOption: '不写日期', answer: null, fileCount: 1, meta: {ext: 'mov'}},
  ];
}

function makeDeskData() {
  return {
    scanId: 'scan148',
    planId: 'plan148',
    revision: 1,
    cutMode: 'trash',
    naming: {state: 'done', doneFrames: 148, totalFrames: 148, askExtraCost: null},
    counts: {total: 148, ask: 31, put: 109, cut: 8, said: 0},
    lanes: {ask: 'todo', put: 'todo', cut: 'todo'},
    questions: makeQuestions(),
  };
}

const realIndexHtml = fs.readFileSync(path.join(root, 'studio/static/index.html'), 'utf-8')
  .replace('<script type="module" src="/app.js"></script>', '');

try {
  const context = await browser.newContext({reducedMotion: 'reduce', deviceScaleFactor: 1});
  const page = await context.newPage();
  const errors = [];
  const unexpected404 = [];
  const isAllowed404Url = rawUrl => {
    try {
      return ALLOWED_404_PATHS.has(new URL(rawUrl).pathname);
    } catch {
      return false;
    }
  };
  page.on('pageerror', e => errors.push(e.message));
  page.on('response', resp => {
    if (resp.status() === 404 && !isAllowed404Url(resp.url())) {
      unexpected404.push(resp.url());
    }
  });
  page.on('console', msg => {
    if (msg.type() !== 'error') return;
    const locUrl = msg.location()?.url || '';
    if (locUrl && isAllowed404Url(locUrl)) return;
    errors.push(`${msg.text()}${locUrl ? ` (${locUrl})` : ''}`);
  });
  page.setDefaultTimeout(8000);

  await page.route(`${origin}/**`, async route => {
    const url = new URL(route.request().url());
    const p = url.pathname;
    if (p === '/') {
      return route.fulfill({
        status: 200,
        contentType: MIME['.html'],
        body: realIndexHtml,
      });
    }
    if (p.startsWith('/api/footage/frame/')) {
      const id = p.split('/').pop();
      if (id === 'missing404') {
        return route.fulfill({status: 404, body: 'missing'});
      }
      const [hue, label] = FRAME_COLORS[id] || [200, id];
      return route.fulfill({
        status: 200,
        contentType: MIME['.svg'],
        body: makeSvg(hue, label),
      });
    }
    const target = p === '/typography-tokens.css'
      ? path.join(root, 'design/generated/typography-tokens.css')
      : path.join(root, 'studio/static', p.replace(/^\//, ''));
    if (!fs.existsSync(target)) {
      return route.fulfill({status: 404, body: 'not found'});
    }
    const ext = path.extname(target);
    return route.fulfill({
      status: 200,
      contentType: MIME[ext] || 'application/octet-stream',
      body: fs.readFileSync(target),
    });
  });

  const emitPage = async name => {
    const buf = await page.screenshot({fullPage: false, animations: 'disabled'});
    console.log(`PNG ${name} ${buf.toString('base64')}`);
  };

  await page.setViewportSize({width: 1440, height: 900});
  await page.goto(origin);

  const tyBodySize = await page.evaluate(() => {
    const topbar = document.querySelector('.topbar');
    const review = document.querySelector('#review-screen');
    const deskPage = document.querySelector('#desk-page');
    if (topbar) topbar.hidden = true;
    if (review) review.hidden = true;
    if (deskPage) deskPage.hidden = false;
    for (const btn of document.querySelectorAll('[data-nav]')) {
      btn.setAttribute('aria-current', btn.dataset.nav === 'inbox' ? 'page' : 'false');
    }
    return getComputedStyle(document.documentElement).getPropertyValue('--ty-body-size').trim();
  });
  assert.equal(Boolean(tyBodySize), true, '--ty-body-size must be loaded from typography-tokens.css');

  const mountFresh = async initial => {
    return page.evaluate(async data => {
      if (window.__handle?.dispose) window.__handle.dispose();
      const stage = document.getElementById('desk-page');
      stage.replaceChildren();
      window.scrollTo(0, 0);
      const {mount} = await import('/pages/inbox-ask.js');
      const state = {
        desk: structuredClone(data),
        calls: [],
        navs: [],
        toasts: [],
        nextConflictOnce: false,
        undoSnapshot: null,
        failCardOnce: false,
      };
      const countSaid = qs => qs.filter(q => q.answer != null && q.answer !== '').length;
      const recalc = () => {
        state.desk.counts.said = countSaid(state.desk.questions);
      };

      const ctx = {
        root: stage,
        signal: new AbortController().signal,
        onNotice: msg => state.toasts.push(msg),
        onLane: lane => state.navs.push(lane),
        onHub: () => state.navs.push('hub'),
        openPeek: ({assetId}) => {
          state.peeks = state.peeks || [];
          state.peeks.push(assetId);
          return {close: () => {}};
        },
        onDispose: () => {},
        run: async (op, args) => {
          state.calls.push({op, args: structuredClone(args)});
          if (op === 'footage.desk') {
            return {data: structuredClone(state.desk)};
          }
          if (op === 'footage.desk.answer') {
            if (state.failCardOnce && args.action === 'set') {
              state.failCardOnce = false;
              throw Object.assign(new Error('save failed'), {status: 500, state: 'error'});
            }
            if (args.action === 'set') {
              for (const [k, v] of Object.entries(args.answers || {})) {
                const q = state.desk.questions.find(item => String(item.id) === String(k) || String(item.no) === String(k));
                if (q) q.answer = v;
              }
              state.desk.revision += 1;
              recalc();
              return {data: structuredClone(state.desk)};
            }
            if (args.action === 'fill_rest') {
              for (const q of state.desk.questions) {
                if (!q.answer) q.answer = q.defaultOption;
              }
              state.desk.revision += 1;
              recalc();
              return {data: structuredClone(state.desk)};
            }
            if (args.action === 'complete') {
              state.desk.lanes.ask = 'done';
              state.desk.revision += 1;
              return {data: structuredClone(state.desk)};
            }
            if (args.action === 'reopen') {
              state.desk.lanes.ask = 'todo';
              state.desk.revision += 1;
              return {data: structuredClone(state.desk)};
            }
          }
          if (op === 'footage.tell') {
            if (state.nextConflictOnce) {
              state.nextConflictOnce = false;
              state.desk.revision += 1;
              throw Object.assign(new Error('conflict'), {status: 409, state: 'conflict', code: 'stale_revision'});
            }
            return {
              data: {
                fields: [
                  {key: 'q-1', name: '① 是什么', from: '林间路', to: '隧道口', fixed: false},
                  {key: 'q-5', name: '⑤ 5 月 9 日在哪', from: '先不写', to: '老城区', fixed: false},
                  {key: 'q-8', name: '⑧ 微信那 5 张哪天拍的', from: '不写日期', to: '5 月 16 日', fixed: false},
                  {key: 'rest', name: '其余几个', from: '', to: '按虚线那个来', fixed: true},
                ],
                unheard: [],
                leftover: [],
              },
            };
          }
          if (op === 'footage.tell.apply') {
            if (state.nextConflictOnce) {
              state.nextConflictOnce = false;
              state.desk.revision += 1;
              throw Object.assign(new Error('conflict'), {status: 409, state: 'conflict', code: 'stale_revision'});
            }
            state.undoSnapshot = structuredClone(state.desk);
            for (const f of args.fields || []) {
              if (f.key === 'rest') {
                for (const q of state.desk.questions) {
                  if (!q.answer) q.answer = q.defaultOption;
                }
                continue;
              }
              const q = state.desk.questions.find(item => String(item.id) === String(f.key) || String(item.no) === String(f.key));
              if (q) q.answer = f.to;
            }
            state.desk.revision += 1;
            recalc();
            return {data: {undoToken: 'tok-1', desk: structuredClone(state.desk)}};
          }
          if (op === 'footage.tell.undo') {
            if (state.undoSnapshot) {
              state.desk = structuredClone(state.undoSnapshot);
              state.undoSnapshot = null;
            }
            return {data: {undone: true}};
          }
          return {data: {}};
        },
      };
      window.__ctx = ctx;
      window.__state = state;
      window.__handle = mount(ctx);
      ctx.root.dispatchEvent(new CustomEvent('inbox:desk', {detail: {desk: state.desk}}));
      {
        const deadline = performance.now() + 10000;
        while (performance.now() < deadline) {
          if (document.querySelector('.qc .qi img') && document.querySelector('.wf-head [data-hub]') && document.querySelector('h1')?.textContent) break;
          await new Promise(r => setTimeout(r, 20));
        }
      }

      const imgs = [...document.querySelectorAll('.qc .qi img')].map(img => ({
        src: img.getAttribute('src'),
        group: img.closest('.qi').classList.contains('grp'),
      }));
      const dockSub = document.querySelector('[data-design-id="inbox-bar-ask"] .ty-note').textContent;
      const h1 = document.querySelector('h1').textContent;
      const overflow = document.documentElement.scrollWidth > window.innerWidth;
      const pcCols = getComputedStyle(document.querySelector('.qgrid')).gridTemplateColumns.split(' ').length;
      const backColor = getComputedStyle(document.querySelector('.wf-head [data-hub]')).color;
      return {imgs, dockSub, h1, overflow, pcCols, backColor};
    }, initial);
  };

  const resolveTokenColors = async () => page.evaluate(() => {
    const probe = (varName, prop) => {
      const d = document.createElement('div');
      d.style[prop] = `var(${varName})`;
      document.body.append(d);
      const out = getComputedStyle(d)[prop];
      d.remove();
      return out;
    };
    return {
      acSoft: probe('--ac-soft', 'color'),
      panel2: probe('--panel-2', 'backgroundColor'),
      ink3: probe('--ink-3', 'color'),
    };
  });

  // 1) Initial desktop capture (fresh real shell, 1440x900).
  const setup = await mountFresh(makeDeskData());
  const tokens = await resolveTokenColors();
  assert.equal(setup.h1, '31 个要你说几句');
  assert.equal(setup.overflow, false, 'desktop 1440 horizontal overflow');
  assert.equal(setup.pcCols, 5, `desktop 1440 with 224px sidebar must show 5 columns, got ${setup.pcCols}`);
  assert.equal(setup.backColor, tokens.acSoft, `‹ 整理台 must use --ac-soft (${tokens.acSoft}), got ${setup.backColor}`);
  assert.equal(setup.dockSub.includes('1 毛'), false, 'must not hardcode 1 毛钱');
  assert.equal(setup.dockSub.includes('起名'), false, 'must hide cost hint when askExtraCost is null');
  assert.equal(setup.imgs.filter(i => !i.group).every(i => i.src.includes('w=640')), true, 'single image must append w=640');
  assert.equal(setup.imgs.filter(i => i.group).every(i => i.src.includes('w=320')), true, 'collage tiles must append w=320');
  await emitPage('inbox-ask-pc');

  // 2) Verify askExtraCost > 0 displays server number verbatim (e.g. 0.25 -> 0.25 元).
  const costShown = await page.evaluate(() => {
    const next = structuredClone(window.__state.desk);
    next.naming.askExtraCost = 0.25;
    window.__ctx.root.dispatchEvent(new CustomEvent('inbox:desk', {detail: {desk: next}}));
    return document.querySelector('[data-design-id="inbox-bar-ask"] .ty-note').textContent;
  });
  assert.equal(costShown.includes('0.25'), true, `expected server askExtraCost 0.25, got: ${costShown}`);

  // 3) Mobile 390x844 fresh capture, card height check, & touch targets >= 40px.
  await page.setViewportSize({width: 390, height: 844});
  await mountFresh(makeDeskData());
  const mobileCheck = await page.evaluate(() => {
    __TAP_HEIGHT_JS__
    const overflow = document.documentElement.scrollWidth > window.innerWidth;
    const card = document.querySelector('.qc');
    const picRect = card.querySelector('.qp').getBoundingClientRect();
    const btns = [...document.querySelectorAll('.qc .opt, .lsw button, .dock .btn:not([hidden])')]
      .filter(el => el.offsetParent !== null)
      .map(el => ({text: (el.textContent || '').trim().slice(0, 16), h: el.getBoundingClientRect().height, hitH: tapHeight(el)}));
    const minBtnHeight = Math.min(...btns.map(b => b.hitH));
    const shortBtns = btns.filter(b => b.hitH < 40);
    const gridRect = document.querySelector('.qgrid').getBoundingClientRect();
    const cardCount = document.querySelectorAll('.qc').length;
    return {
      overflow,
      picWidth: Math.round(picRect.width),
      minBtnHeight,
      shortBtns,
      mobileGridHeight: Math.round(gridRect.height),
      cardCount,
    };
  });
  assert.equal(mobileCheck.overflow, false, 'mobile 390 horizontal overflow');
  assert.equal(mobileCheck.picWidth, 112, `mobile pic width should be 112, got ${mobileCheck.picWidth}`);
  assert.equal(mobileCheck.minBtnHeight >= 40, true, `mobile button height ${mobileCheck.minBtnHeight} < 40: ${JSON.stringify(mobileCheck.shortBtns)}`);
  assert.equal(mobileCheck.cardCount, 10);
  // Draft 10 cards on 390px: 10 * ~104px + 9 * 10px = ~1130px; must stay within 40px.
  assert.equal(
    Math.abs(mobileCheck.mobileGridHeight - 1130) <= 40,
    true,
    `mobile 10-card height ${mobileCheck.mobileGridHeight} differs from draft ~1130 by > 40px`,
  );
  await emitPage('inbox-ask-m');

  // 4) "说别的" prefix focus & 409 conflict keeps user's original text.
  await page.setViewportSize({width: 1440, height: 900});
  await mountFresh(makeDeskData());
  await page.click('.qc[data-q="1"] [data-other]');
  const prefix1 = await page.evaluate(() => ({
    val: document.querySelector('[data-saytext]').value,
    focused: document.activeElement === document.querySelector('[data-saytext]'),
  }));
  assert.equal(prefix1.val, '1 是');
  assert.equal(prefix1.focused, true);

  await page.fill('[data-saytext]', '1 是隧道口，5 在老城区，8 是 16 日拍的，其余都对');
  await page.evaluate(() => { window.__state.nextConflictOnce = true; });
  await page.click('[data-saygo]');
  await page.waitForSelector('.sayl-state.warn');
  const conflictPreserved = await page.evaluate(() => ({
    text: document.querySelector('[data-saytext]').value,
    msg: document.querySelector('.sayl-state.warn').textContent,
  }));
  assert.equal(conflictPreserved.text, '1 是隧道口，5 在老城区，8 是 16 日拍的，其余都对', '409 must keep original text');
  assert.equal(conflictPreserved.msg.includes('内容有变化'), true);

  // 5) Fresh desktop inbox-said capture: "原来按", dock disabled colors, non-overlapping form/dock.
  await mountFresh(makeDeskData());
  await page.fill('[data-saytext]', '1 是隧道口，5 在老城区，8 是 16 日拍的，其余都对');
  await page.click('[data-saygo]');
  await page.waitForSelector('[data-aiform]:not([hidden])');
  await page.waitForFunction(({bg, fg}) => {
    const doneBtn = document.querySelector('[data-askdone]');
    if (!doneBtn || !doneBtn.disabled || !document.querySelector('.air.on')) return false;
    const cs = getComputedStyle(doneBtn);
    return cs.backgroundColor === bg && cs.color === fg;
  }, {bg: tokens.panel2, fg: tokens.ink3}, {timeout: 10000});
  const formLockedPc = await page.evaluate(() => {
    const doneBtn = document.querySelector('[data-askdone]');
    const restBtn = document.querySelector('[data-askrest]');
    const doneStyle = getComputedStyle(doneBtn);
    const sayRect = document.querySelector('[data-sayline="ask"]').getBoundingClientRect();
    const dockRect = document.querySelector('[data-design-id="inbox-bar-ask"]').getBoundingClientRect();
    const rowNotes = [...document.querySelectorAll('.air .airn')].map(el => el.textContent.trim());
    return {
      dockRestDisabled: restBtn.disabled,
      dockDoneDisabled: doneBtn.disabled,
      doneBg: doneStyle.backgroundColor,
      doneFg: doneStyle.color,
      waitText: document.querySelector('[data-sayline-wait]')?.textContent || '',
      rows: document.querySelectorAll('.air.on').length,
      sayBottom: sayRect.bottom,
      dockTop: dockRect.top,
      rowNotes,
    };
  });
  assert.equal(formLockedPc.dockRestDisabled, true, 'dock must be locked while sayline form is open');
  assert.equal(formLockedPc.dockDoneDisabled, true, 'dock must be locked while sayline form is open');
  assert.equal(formLockedPc.waitText.includes('先确认上面'), true);
  assert.equal(formLockedPc.doneBg, tokens.panel2, `disabled dock button bg must be --panel-2 (${tokens.panel2}), got ${formLockedPc.doneBg}`);
  assert.equal(formLockedPc.doneFg, tokens.ink3, `disabled dock button color must be --ink-3 (${tokens.ink3}), got ${formLockedPc.doneFg}`);
  assert.equal(formLockedPc.sayBottom <= formLockedPc.dockTop + 1, true, `desktop sayline (${formLockedPc.sayBottom}) must not overlap dock (${formLockedPc.dockTop})`);
  assert.equal(formLockedPc.rowNotes.some(t => t.includes('原来按「林间路」')), true, `expected 原来按「林间路」, got ${formLockedPc.rowNotes.join(' | ')}`);
  assert.equal(formLockedPc.rowNotes.some(t => t.includes('原来按「先不写」')), true, `expected 原来按「先不写」, got ${formLockedPc.rowNotes.join(' | ')}`);
  assert.equal(formLockedPc.rowNotes.some(t => t.includes('原来按「不写日期」')), true, `expected 原来按「不写日期」, got ${formLockedPc.rowNotes.join(' | ')}`);
  await emitPage('inbox-said-pc');

  // 6) Fresh mobile inbox-said capture: sayline form & dock do NOT overlap.
  await page.setViewportSize({width: 390, height: 844});
  await mountFresh(makeDeskData());
  await page.fill('[data-saytext]', '1 是隧道口，5 在老城区，8 是 16 日拍的，其余都对');
  await page.click('[data-saygo]');
  await page.waitForSelector('[data-aiform]:not([hidden])');
  await page.waitForFunction(() => document.querySelectorAll('.air.on').length > 0 && document.querySelector('[data-askdone]')?.disabled === true, null, {timeout: 10000});
  await page.evaluate(() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))));
  const formMobOverlap = await page.evaluate(() => {
    const sayRect = document.querySelector('[data-sayline="ask"]').getBoundingClientRect();
    const dockRect = document.querySelector('[data-design-id="inbox-bar-ask"]').getBoundingClientRect();
    return {
      sayBottom: Math.round(sayRect.bottom),
      dockTop: Math.round(dockRect.top),
      dockBottom: Math.round(dockRect.bottom),
      titleRectTop: Math.round(document.querySelector('[data-design-id="inbox-bar-ask"] .ty-row-title').getBoundingClientRect().top),
    };
  });
  assert.equal(
    formMobOverlap.sayBottom <= formMobOverlap.dockTop,
    true,
    `mobile sayline bottom (${formMobOverlap.sayBottom}) overlaps dock top (${formMobOverlap.dockTop})`,
  );
  assert.equal(
    formMobOverlap.sayBottom <= formMobOverlap.titleRectTop,
    true,
    `mobile sayline bottom (${formMobOverlap.sayBottom}) covers dock title top (${formMobOverlap.titleRectTop})`,
  );
  await emitPage('inbox-said-m');

  // 7) Fresh desktop & mobile inbox-yes capture + exact summary copy + undo check.
  await page.setViewportSize({width: 1440, height: 900});
  await mountFresh(makeDeskData());
  await page.fill('[data-saytext]', '1 是隧道口，5 在老城区，8 是 16 日拍的，其余都对');
  await page.click('[data-saygo]');
  await page.waitForSelector('[data-aiform]:not([hidden])');
  await page.click('[data-aiyes]');
  await page.waitForSelector('[data-heard]:not([hidden])');
  const afterApply = await page.evaluate(() => ({
    q1Done: document.querySelector('.qc[data-q="1"]').classList.contains('done'),
    q1Checked: Boolean(document.querySelector('.qc[data-q="1"] .qn[data-checked="1"]')),
    q1Solid: document.querySelector('.qc[data-q="1"] [data-ans="隧道口"]').getAttribute('aria-pressed'),
    heard: document.querySelector('[data-heard] [role="status"]').textContent.trim(),
    askn: document.querySelector('[data-askn]').textContent,
  }));
  assert.equal(afterApply.q1Done, true);
  assert.equal(afterApply.q1Checked, true);
  assert.equal(afterApply.q1Solid, 'true');
  assert.equal(
    afterApply.heard,
    '改好了 4 处：① 是「隧道口」；⑤ 是「老城区」；⑧ 是「5 月 16 日」；其余 7 个按虚线那个来',
  );
  assert.equal(afterApply.askn, '10');
  await emitPage('inbox-yes-pc');

  await page.setViewportSize({width: 390, height: 844});
  await mountFresh(makeDeskData());
  await page.fill('[data-saytext]', '1 是隧道口，5 在老城区，8 是 16 日拍的，其余都对');
  await page.click('[data-saygo]');
  await page.waitForSelector('[data-aiform]:not([hidden])');
  await page.click('[data-aiyes]');
  await page.waitForSelector('[data-heard]:not([hidden])');
  await emitPage('inbox-yes-m');

  // 8) Undo reverts cleanly; answered question shows "原来是".
  await page.setViewportSize({width: 1440, height: 900});
  await mountFresh(makeDeskData());
  await page.fill('[data-saytext]', '1 是隧道口，5 在老城区，8 是 16 日拍的，其余都对');
  await page.click('[data-saygo]');
  await page.waitForSelector('[data-aiyes]');
  await page.click('[data-aiyes]');
  await page.waitForSelector('[data-sayback]');
  await page.click('[data-sayback]');
  await page.waitForFunction(() => document.querySelector('[data-askn]')?.textContent === '0' && !document.querySelector('.qc[data-q="1"]').classList.contains('done'), null, {timeout: 10000});
  const afterUndo = await page.evaluate(() => ({
    q1Done: document.querySelector('.qc[data-q="1"]').classList.contains('done'),
    askn: document.querySelector('[data-askn]').textContent,
  }));
  assert.equal(afterUndo.q1Done, false);
  assert.equal(afterUndo.askn, '0');

  // 9) Direct answer click -> answered wording becomes "原来是"; save error keeps previous state + retry; peek modal works!
  await page.click('.qc[data-q="1"] [data-ans="林间路"]');
  await page.waitForFunction(() => document.querySelector('.qc[data-q="1"] [data-ans="林间路"]')?.getAttribute('aria-pressed') === 'true' && document.querySelector('[data-askn]')?.textContent === '1', null, {timeout: 10000});
  assert.equal(await page.getAttribute('.qc[data-q="1"] [data-ans="林间路"]', 'aria-pressed'), 'true');
  assert.equal(await page.textContent('[data-askn]'), '1');

  await page.fill('[data-saytext]', '1 是隧道口');
  await page.click('[data-saygo]');
  await page.waitForSelector('[data-aiform]:not([hidden])');
  const answeredNote = await page.evaluate(() => [...document.querySelectorAll('.air.on .airn')].map(el => el.textContent.trim()).join(' | '));
  assert.equal(answeredNote.includes('原来是「林间路」'), true, `answered question must say 原来是, got: ${answeredNote}`);
  await page.click('[data-aino]');

  await page.click('.qc[data-q="1"] [data-ans="隧道口"]');
  await page.waitForFunction(() => document.querySelector('.qc[data-q="1"] [data-ans="隧道口"]')?.getAttribute('aria-pressed') === 'true', null, {timeout: 10000});
  await page.evaluate(() => { window.__state.failCardOnce = true; });
  await page.click('.qc[data-q="1"] [data-ans="林间路"]');
  await page.waitForSelector('.qc[data-q="1"] .qerr');
  const errCheck = await page.evaluate(() => ({
    kept: document.querySelector('.qc[data-q="1"] [data-ans="隧道口"]').getAttribute('aria-pressed'),
    msg: document.querySelector('.qc[data-q="1"] .qerr').textContent,
  }));
  assert.equal(errCheck.kept, 'true', 'failed save must keep previous answer');
  assert.equal(errCheck.msg.includes('没存上'), true);
  await page.click('.qc[data-q="1"] [data-qretry]');
  await page.waitForFunction(() => document.querySelector('.qc[data-q="1"] [data-ans="林间路"]')?.getAttribute('aria-pressed') === 'true', null, {timeout: 10000});
  assert.equal(await page.getAttribute('.qc[data-q="1"] [data-ans="林间路"]', 'aria-pressed'), 'true');

  // Open peek delegates to unified openPeek({assetId})
  await page.click('.qc[data-q="2"] .qi');
  await page.waitForFunction(() => (window.__state.peeks || []).length >= 1, null, {timeout: 10000});
  assert.equal(await page.evaluate(() => (window.__state.peeks || []).length), 1);
  assert.equal(await page.evaluate(() => window.__state.peeks[0]), '505');

  // 10) Fresh desktop & mobile inbox-ask-done captures + reopen check.
  await page.setViewportSize({width: 1440, height: 900});
  await mountFresh(makeDeskData());
  await page.click('[data-askdone]');
  await page.waitForSelector('[data-design-id="inbox-bar-ask-done"]:not([hidden])');
  assert.equal(await page.evaluate(() => window.__state.navs.includes('put')), true);
  await emitPage('inbox-ask-done-pc');

  await page.setViewportSize({width: 390, height: 844});
  await mountFresh(makeDeskData());
  await page.click('[data-askdone]');
  await page.waitForSelector('[data-design-id="inbox-bar-ask-done"]:not([hidden])');
  await emitPage('inbox-ask-done-m');

  await page.setViewportSize({width: 1440, height: 900});
  await page.click('[data-askagain]');
  await page.waitForSelector('[data-design-id="inbox-bar-ask"]:not([hidden])');

  // 11) Wide viewport 1710x1050 check (fresh mount, no overflow, 5 columns cleanly).
  await page.setViewportSize({width: 1710, height: 1050});
  await mountFresh(makeDeskData());
  const wideCheck = await page.evaluate(() => ({
    overflow: document.documentElement.scrollWidth > window.innerWidth,
    cols: getComputedStyle(document.querySelector('.qgrid')).gridTemplateColumns.split(' ').length,
  }));
  assert.equal(wideCheck.overflow, false, 'wide 1710 horizontal overflow');
  assert.equal(wideCheck.cols >= 5, true, `expected >= 5 columns at 1710, got ${wideCheck.cols}`);
  await emitPage('inbox-ask-1710');

  // 12) Broken 404 image shows gray placeholder with "这张读不出来".
  await page.setViewportSize({width: 1440, height: 900});
  await mountFresh(makeDeskData());
  const brokenText = await page.evaluate(async () => {
    const next = structuredClone(window.__state.desk);
    next.questions[0].frames = ['/api/footage/frame/scan148/missing404'];
    window.__ctx.root.dispatchEvent(new CustomEvent('inbox:desk', {detail: {desk: next}}));
    const deadline = performance.now() + 10000;
    while (performance.now() < deadline) {
      const txt = document.querySelector('.qc[data-q="1"] .qi')?.textContent.trim() || '';
      if (txt === '这张读不出来') return txt;
      await new Promise(r => setTimeout(r, 20));
    }
    return document.querySelector('.qc[data-q="1"] .qi').textContent.trim();
  });
  assert.equal(brokenText, '这张读不出来');

  // 13) Five states verification & capture.
  await mountFresh(makeDeskData());
  const stateTexts = {};
  for (const st of ['loading', 'empty', 'error', 'denied', 'offline']) {
    stateTexts[st] = await page.evaluate(s => {
      window.__handle.setState(s);
      const bar = document.querySelector('.inbox-ask-offbar');
      const box = document.querySelector('.inbox-ask-state');
      return {
        offVisible: !bar.hidden,
        boxText: box.hidden ? '' : box.textContent.trim(),
        gridHidden: document.querySelector('.qgrid').hidden,
      };
    }, st);
  }
  assert.equal(stateTexts.loading.boxText.includes('正在读取'), true);
  assert.equal(stateTexts.empty.boxText.includes('没有要你说几句'), true);
  assert.equal(stateTexts.error.boxText.includes('没读到'), true);
  assert.equal(stateTexts.denied.boxText.includes('不让读'), true);
  assert.equal(stateTexts.offline.offVisible, true);
  assert.equal(stateTexts.offline.gridHidden, false, 'offline keeps existing questions visible');
  await page.evaluate(() => window.__handle.setState('error'));
  await emitPage('inbox-ask-states-1440');

  console.log('REPORT ' + JSON.stringify({
    errors,
    unexpected404,
    tyBodySize,
    mobileGridHeight: mobileCheck.mobileGridHeight,
    pcCols: setup.pcCols,
    backColor: setup.backColor,
    disabledDockBg: formLockedPc.doneBg,
    disabledDockFg: formLockedPc.doneFg,
  }));
} finally {
  await browser.close();
}
"""

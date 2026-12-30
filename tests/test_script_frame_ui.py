"""S15 browser and static tests for shared script/board/plan frame component."""
import base64
import json
from pathlib import Path
import re
import subprocess

from scripts.atomic_write import atomic_write_bytes

ROOT = Path(__file__).resolve().parents[1]
SCRIPTFRAME = ROOT / 'studio/static/ui/scriptframe.js'
FIXTURE = ROOT / 'tests/fixtures/script_sheet_pages.json'
FORBIDDEN_WORDS = ('同步', '冲突', '离线', '候选', '授权')


def test_scriptframe_static_rules():
    assert SCRIPTFRAME.exists(), 'missing studio/static/ui/scriptframe.js'
    assert FIXTURE.exists(), 'missing tests/fixtures/script_sheet_pages.json'
    src = SCRIPTFRAME.read_text(encoding='utf-8')
    assert 'mountFrame' in src and 'openPick' in src
    assert 'mountSayline' not in src, 'must not depend on mountSayline'

    # No forbidden words in module source (except maybe comments? enforce across full file to be safe)
    for word in FORBIDDEN_WORDS:
        assert word not in src, f'forbidden word in scriptframe.js: {word}'

    # Check CSS block inside scriptframe.js: no hardcoded hex/rgb colors, no raw px font-size, hover inside @media (hover:hover)
    css_match = re.search(r'const\s+FRAME_CSS\s*=\s*`([\s\S]*?)`;', src)
    assert css_match, 'missing FRAME_CSS template literal'
    css = css_match.group(1)
    assert not re.search(r'#[0-9a-fA-F]{3,8}\b', css), 'hardcoded hex color in FRAME_CSS'
    assert not re.search(r'\brgba?\(', css), 'hardcoded rgb/rgba color in FRAME_CSS'
    assert not re.search(r'font-size:\s*\d', css), 'hardcoded font-size in FRAME_CSS'
    without_hover_media = re.sub(
        r'@media\s*\(hover:\s*hover\)\s*\{(?:[^{}]|\{[^{}]*\})*\}',
        '',
        css,
    )
    assert ':hover' not in without_hover_media, 'found :hover outside @media (hover:hover) in FRAME_CSS'


def test_scriptframe_browser_and_captures():
    from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright

    node, module = _resolve_node_and_playwright()
    result = subprocess.run(
        [node, '--input-type=module', '-', module, _resolve_browser_executable() or ''],
        input=BROWSER,
        text=True,
        capture_output=True,
        cwd=ROOT,
        timeout=150,
    )
    assert result.returncode == 0, f'STDOUT:\n{result.stdout[-2000:]}\nSTDERR:\n{result.stderr[-3000:]}'

    out = Path.home() / '.photo-content-os/evidence/pdesk-r8-s15'
    out.mkdir(parents=True, exist_ok=True)
    saved = set()
    report = None
    for line in result.stdout.splitlines():
        if line.startswith('PNG '):
            _, name, png = line.split(' ', 2)
            atomic_write_bytes(out / f'{name}.png', base64.b64decode(png))
            saved.add(name)
        elif line.startswith('REPORT '):
            report = json.loads(line[7:])

    assert report is not None, 'missing REPORT line'
    assert report['errors'] == [], report['errors']

    required_pairs = [
        'script-told', 'script-ver', 'script-airun', 'script-aiask', 'script-aicap',
        'script-aidone', 'script-twaway', 'script-twboth', 'script-twlocal',
        'script-pick', 'board-twboth', 'plan-twaway',
    ]
    for stem in required_pairs:
        for vp in ('pc', 'm', 'w2'):
            assert f'{stem}-{vp}' in saved, f'missing capture {stem}-{vp}'
    for st in ('loading', 'empty', 'error', 'denied', 'offline', 'frame-loading', 'frame-empty'):
        assert f'state-{st}' in saved, f'missing state capture state-{st}'


BROWSER = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';

const [module, executable] = process.argv.slice(2);
const {chromium} = await import(module);
const browser = await chromium.launch({executablePath: executable || undefined});
const origin = 'http://127.0.0.1:8765';
const root = process.cwd();
const fixture = JSON.parse(fs.readFileSync(path.join(root, 'tests/fixtures/script_sheet_pages.json'), 'utf-8'));

const MIME = {
  '.css': 'text/css; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.html': 'text/html; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
};

const FORBIDDEN = ['同步', '冲突', '离线', '候选', '授权'];

const expectedHttpErrors = new Set();
const trackHttpError = (op, status) => {
  if (status >= 400) expectedHttpErrors.add(`${op}:${status}`);
};
try {
  const page = await browser.newPage({reducedMotion: 'reduce', deviceScaleFactor: 1});
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  page.on('console', msg => {
    if (msg.type() !== 'error') return;
    const text = msg.text();
    const loc = msg.location()?.url || '';
    if (text.startsWith('Failed to load resource: the server responded with a status of ')) {
      const m = text.match(/status of (\d+)/);
      const st = m ? m[1] : '';
      if (loc.includes('/api/desk/run/') && st !== '404') {
        const op = new URL(loc).pathname.slice('/api/desk/run/'.length);
        if (expectedHttpErrors.has(`${op}:${st}`)) return;
      }
    }
    errors.push(text);
  });
  page.setDefaultTimeout(8000);

  await page.route(`${origin}/**`, async route => {
    const url = new URL(route.request().url());
    const p = url.pathname;
    if (p.startsWith('/api/desk/run/')) {
      const op = p.slice('/api/desk/run/'.length);
      const body = route.request().postDataJSON() || {};
      const headers = route.request().headers();
      let res;
      try {
        res = await page.evaluate(
          async ({op, body, headers}) => {
            if (typeof window.__deskHttpMock !== 'function') {
              return {status: 200, json: {ok: true, data: {}}};
            }
            return await window.__deskHttpMock(op, body, headers);
          },
          {op, body, headers},
        );
      } catch {
        return route.abort('aborted').catch(() => {});
      }
      if (res?.delayMs) await new Promise(r => setTimeout(r, res.delayMs));
      if (res?.abort) return route.abort(res.abort).catch(() => {});
      const status = res?.status ?? 200;
      trackHttpError(op, status);
      return route.fulfill({
        status,
        contentType: 'application/json; charset=utf-8',
        body: JSON.stringify(res?.json ?? {ok: true, data: res?.data ?? {}}),
      }).catch(() => {});
    }
    if (p === '/') {
      return route.fulfill({
        status: 200,
        contentType: MIME['.html'],
        body: `<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>scriptframe test</title>
  <link rel="stylesheet" href="/typography-tokens.css">
  <link rel="stylesheet" href="/styles.css">
  <style>
    body{background:var(--bg);margin:0}
    .mock-body{min-height:360px;border-radius:16px;background:var(--panel);box-shadow:var(--shadow-card);display:grid;place-items:center;color:var(--ink-4);padding:24px}
    .mock-dock{display:flex;align-items:center;gap:8px;padding:10px 12px 10px 20px;border-radius:16px;background:var(--panel);box-shadow:var(--shadow-float),inset 0 0 0 1px var(--rule)}
    .mock-dock>div{flex:1;min-width:0}
    .mock-dock .btn{min-height:42px}
  </style>
</head>
<body>
  <div id="app" class="app">
    <aside class="side"><div class="side-content"><div class="brand"><div><b class="ty-card-title">制作台</b><small class="ty-note">在这台电脑上</small></div></div></div></aside>
    <main class="main"><section id="desk-page"></section></main>
  </div>
</body>
</html>`,
      });
    }
    const target = p === '/typography-tokens.css'
      ? path.join(root, 'design/generated/typography-tokens.css')
      : p === '/fixture.json'
      ? path.join(root, 'tests/fixtures/script_sheet_pages.json')
      : path.join(root, 'studio/static', p.replace(/^\//, ''));
    if (!fs.existsSync(target)) {
      return route.fulfill({status: 404, body: 'not found'});
    }
    return route.fulfill({
      status: 200,
      contentType: MIME[path.extname(target)] || 'application/octet-stream',
      body: fs.readFileSync(target),
    });
  });

  const emitShot = async (name, width, height) => {
    await page.setViewportSize({width, height});
    await page.evaluate(() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))));
    const buf = await page.screenshot({fullPage: false});
    console.log(`PNG ${name} ${buf.toString('base64')}`);
  };

  await page.setViewportSize({width: 1440, height: 900});
  await page.goto(`${origin}/`);
  await page.evaluate(async () => {
    const desk = await import('/ui/desk.js');
    const ops = [
      'shell.context', 'jobs.show', 'jobs.stop',
      'script.show', 'script.draft', 'script.lock', 'script.use',
      'script.ask', 'script.stop', 'script.settle', 'script.put',
      'script.compare', 'script.restore', 'script.ref',
    ].map(op => ({op}));
    desk.configureDesk('csrf-frame-test', ops);
    window.__deskRun = (op, args, options) => desk.run(op, args, options);
    window.__waitUntil = async (fn, msg = 'waitUntil timed out', timeoutMs = 10000) => {
      const deadline = performance.now() + timeoutMs;
      while (performance.now() < deadline) {
        const value = fn();
        if (value) return value;
        await new Promise(r => setTimeout(r, 20));
      }
      throw new Error(msg);
    };
  });

  // 1) Mount & verify twin height stability, actions, ops, keyboard, polling, dispose, forbidden words
  const checks = await page.evaluate(async (fx) => {
    const {mountFrame} = await import('/ui/scriptframe.js');
    const host = document.getElementById('desk-page');
    const calls = [];
    const navs = [];
    let currentSheet = structuredClone(fx.scriptPage);

    window.__deskHttpMock = async (op, args) => {
      calls.push({op, args});
      if (op === 'script.show') return {status: 200, json: {ok: true, data: structuredClone(currentSheet)}};
      if (op === 'script.ask') {
        currentSheet = {...currentSheet, ai: {...currentSheet.ai, state: 'running', askId: args.askId}};
        return {status: 200, json: {ok: true, data: {askId: args.askId, state: 'running'}}};
      }
      if (op === 'script.stop') {
        currentSheet = {...currentSheet, ai: {...currentSheet.ai, state: 'stopped'}};
        return {status: 200, json: {ok: true, data: {ok: true}}};
      }
      if (op === 'script.settle') {
        currentSheet = {...currentSheet, link: {...currentSheet.link, state: 'same', clashes: []}};
        return {status: 200, json: {ok: true, data: {ok: true}}};
      }
      if (op === 'script.put') {
        currentSheet = {...currentSheet, link: {...currentSheet.link, state: 'same', pending: 0}};
        return {status: 200, json: {ok: true, data: {ok: true}}};
      }
      if (op === 'script.compare') {
        return {
          status: 200,
          json: {
            ok: true,
            data: {
              fromVersion: args.fromVersion,
              toVersion: args.toVersion,
              segments: [
                {id: 'sg_a1', status: 'changed', from: '锁住的旧字', to: '锁住的新字', runs: [{t: '锁住的'}, {t: '新', new: true}, {t: '字'}]},
                {id: 'sg_b2', status: 'changed', from: '其实是怕：怕发出去没人看。', to: '其实是怕。上周我录好一条，改了九遍，最后没发。', runs: [{t: '其实是怕。'}, {t: '上周我录好一条，改了九遍，最后没发。', new: true}]},
                {id: 'sg_c3', status: 'same', from: '不变', to: '不变', runs: []},
                {id: 'sg_d4', status: 'same', from: '不变', to: '不变', runs: []},
              ],
            },
          },
        };
      }
      if (op === 'script.restore') {
        if (window.__restoreHandler) return window.__restoreHandler(args);
        const nextVer = Number(args.baseVersion) + 1;
        currentSheet = {...currentSheet, version: nextVer};
        return {status: 200, json: {ok: true, data: {version: nextVer, targetVersion: args.targetVersion, segmentId: args.segmentId || null}}};
      }
      if (op === 'script.ref') {
        return {status: 200, json: {ok: true, data: {ok: true}}};
      }
      return {status: 200, json: {ok: true, data: {}}};
    };

    const makeCtx = (pageName) => {
      const controller = new AbortController();
      const cleanups = [];
      return {
        root: host,
        projectId: currentSheet.projectId,
        screen: pageName,
        signal: controller.signal,
        onDispose: fn => cleanups.push(fn),
        go: (target, params) => navs.push({target, params}),
        run: (op, args, opts) => window.__deskRun(op, args, {
          ...opts,
          signal: opts?.signal ? AbortSignal.any([controller.signal, opts.signal]) : controller.signal,
        }),
        _abort: () => { controller.abort(); cleanups.forEach(fn => fn()); },
      };
    };

    const cloneWithLink = (state, why = null, pending = 0, clashes = []) => {
      const s = structuredClone(fx.scriptPage);
      s.link = {...s.link, state, why, pending, clashes};
      return s;
    };
    const clashObj = {
      no: 3, id: 'sg_c3',
      deskText: '后来我去翻后台。最差的那条，也有八百个人看完了开头。',
      deskAt: '21:40',
      deskRuns: [{t: '后来我去翻后台。最差的那条，也有八百个人'}, {t: '看完了开头', new: true}, {t: '。'}],
      hereText: '后来我去翻后台。最差的那条，也有八百个人从头听到了尾。',
      hereAt: '21:52',
      hereRuns: [{t: '后来我去翻后台。最差的那条，也有八百个人'}, {t: '从头听到了尾', new: true}, {t: '。'}],
    };

    // Check desktop twin height stability
    const ctx = makeCtx('script');
    const frame = await mountFrame(ctx, {page: 'script'});
    frame.body.innerHTML = '<div class="mock-body ty-body">正文区占位</div>';
    frame.dock.innerHTML = '<div class="mock-dock"><div><strong class="ty-row-title">有 2 处改法等你定</strong><p class="ty-note">用了以后，分镜第 2、3 镜也要跟着换</p></div><button type="button" class="btn">去看看</button></div>';

    const tops = [];
    for (const next of [
      cloneWithLink('same'),
      cloneWithLink('waiting', 'away', 3),
      cloneWithLink('waiting', 'sending', 2),
      cloneWithLink('both_changed', null, 0, [clashObj]),
      cloneWithLink('local_only', null, 0),
    ]) {
      currentSheet = next;
      await frame.refresh();
      tops.push(Math.round(frame.body.getBoundingClientRect().top));
    }
    const maxDelta = Math.max(...tops) - Math.min(...tops);

    // Check forbidden words in rendered text (across all 4 states)
    const texts = [];
    for (const next of [
      cloneWithLink('same'),
      cloneWithLink('waiting', 'away', 3),
      cloneWithLink('waiting', 'sending', 2),
      cloneWithLink('both_changed', null, 0, [clashObj]),
      cloneWithLink('local_only', null, 0),
    ]) {
      currentSheet = next;
      await frame.refresh();
      texts.push(host.innerText);
    }

    // Check local_only -> put button
    currentSheet = cloneWithLink('local_only');
    await frame.refresh();
    const showBeforePut = calls.filter(c => c.op === 'script.show').length;
    host.querySelector('[data-twput]').click();
    const putCall = await window.__waitUntil(() => calls.find(c => c.op === 'script.put'), 'script.put not called');
    await window.__waitUntil(() => calls.filter(c => c.op === 'script.show').length > showBeforePut, 'script.show after put not completed');

    // Check pick dialog -> desk, here, both
    const settleCalls = [];
    for (const choice of ['desk', 'here', 'both']) {
      currentSheet = cloneWithLink('both_changed', null, 0, [clashObj]);
      await frame.refresh();
      await window.__waitUntil(() => !document.querySelector('dialog.pickd[open]'), `previous pick dialog still open before ${choice}`);
      const beforeSettle = calls.filter(c => c.op === 'script.settle').length;
      host.querySelector('[data-pickopen]').click();
      const pickBtn = await window.__waitUntil(() => document.querySelector(`dialog.pickd[open] [data-pickuse="${choice}"]:not(:disabled)`), `pick button ${choice} missing`);
      pickBtn.click();
      const last = await window.__waitUntil(() => {
        const list = calls.filter(c => c.op === 'script.settle');
        return list.length > beforeSettle ? list.at(-1) : null;
      }, `script.settle for ${choice} not called`);
      await window.__waitUntil(() => !document.querySelector('dialog.pickd[open]'), `pick dialog did not close after ${choice}`);
      settleCalls.push(last?.args);
    }

    // Check keyboard: IME + Shift+Enter do not send; Enter sends script.ask
    currentSheet = cloneWithLink('same');
    await frame.refresh();
    const ta = host.querySelector('.aitell textarea');
    ta.value = '把第 2 段改短一点';
    ta.dispatchEvent(new Event('input', {bubbles: true}));
    const beforeAsk = calls.filter(c => c.op === 'script.ask').length;
    ta.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', isComposing: true, bubbles: true, cancelable: true}));
    ta.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', shiftKey: true, bubbles: true, cancelable: true}));
    const afterBlockedKeys = calls.filter(c => c.op === 'script.ask').length;
    ta.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true, cancelable: true}));
    const askCall = await window.__waitUntil(() => {
      const list = calls.filter(c => c.op === 'script.ask');
      return list.length > afterBlockedKeys ? list.at(-1) : null;
    }, 'script.ask not called after Enter');

    // Check stop button
    const beforeStop = calls.filter(c => c.op === 'script.stop').length;
    const stopBtn = await window.__waitUntil(() => host.querySelector('[data-aistop]'), 'stop button missing');
    const showBeforeStop = calls.filter(c => c.op === 'script.show').length;
    stopBtn.click();
    const stopCall = await window.__waitUntil(() => {
      const list = calls.filter(c => c.op === 'script.stop');
      return list.length > beforeStop ? list.at(-1) : null;
    }, 'script.stop not called');
    await window.__waitUntil(
      () => calls.filter(c => c.op === 'script.show').length > showBeforeStop
        && host.querySelector('.aistep')?.dataset.aist === 'stopped'
        && host.querySelector('[data-aistop]')?.offsetParent === null,
      'script.stop refresh did not complete',
    );

    // S21b: empty ai.targets fills unlocked segments; all-locked blocks ask; diff & restore modal + 409 conflict
    const emptyTargetsSheet = cloneWithLink('same');
    emptyTargetsSheet.ai = {...emptyTargetsSheet.ai, targets: [], state: 'idle'};
    currentSheet = emptyTargetsSheet;
    await frame.refresh();
    const askBeforeAuto = calls.filter(c => c.op === 'script.ask').length;
    const showBeforeAutoAsk = calls.filter(c => c.op === 'script.show').length;
    ta.value = '自动带上没锁的段';
    ta.dispatchEvent(new Event('input', {bubbles: true}));
    host.querySelector('[data-aigo]').click();
    const autoAskCall = await window.__waitUntil(() => {
      const list = calls.filter(c => c.op === 'script.ask');
      return list.length > askBeforeAuto ? list.at(-1) : null;
    }, 'script.ask with empty ai.targets did not fill unlocked segments');
    await window.__waitUntil(
      () => calls.filter(c => c.op === 'script.show').length > showBeforeAutoAsk && host.querySelector('[data-aist]')?.dataset.aist === 'running',
      'auto script.ask refresh did not settle'
    );

    const allLockedSheet = cloneWithLink('same');
    allLockedSheet.ai = {...allLockedSheet.ai, targets: [], state: 'idle'};
    allLockedSheet.script = {
      ...allLockedSheet.script,
      segments: allLockedSheet.script.segments.map(seg => ({...seg, locked: true})),
    };
    currentSheet = allLockedSheet;
    await frame.refresh();
    const askBeforeLocked = calls.filter(c => c.op === 'script.ask').length;
    ta.value = '全锁着试试';
    ta.dispatchEvent(new Event('input', {bubbles: true}));
    await window.__waitUntil(() => {
      const btn = host.querySelector('[data-aigo]');
      const step = host.querySelector('[data-aist]');
      return btn && !btn.disabled && step?.dataset.aist === 'idle';
    }, 'ai button did not return to idle before locked click');
    host.querySelector('[data-aigo]').click();
    const lockedHintEl = await window.__waitUntil(() => {
      const h = host.querySelector('.sf-ai-hint');
      return h && !h.hidden && h.textContent.includes('先写一段稿子，再让 AI 改') ? h : null;
    }, 'all-locked hint missing');
    const askAfterLocked = calls.filter(c => c.op === 'script.ask').length;

    // Diff & restore modal: locked seg hides 只退这一段, stale baseVersion gets 409 and keeps dialog open, then success restores
    currentSheet = cloneWithLink('same');
    await frame.refresh();
    host.querySelector('[data-auxtab="ver"]').click();
    const cmpBtn = await window.__waitUntil(() => host.querySelector('[data-auxp="ver"] button.btn.sm'), 'compare button missing');
    cmpBtn.click();
    const diffDlg = await window.__waitUntil(() => document.querySelector('dialog.sf-diffd[open]'), 'diff dialog did not open');
    const diffCheck = {
      title: diffDlg.querySelector('.dfh h2')?.textContent.trim() || '',
      sub: diffDlg.querySelector('.dfh .ty-note')?.textContent.trim() || '',
      sameStrip: diffDlg.querySelector('.dfsame')?.textContent.trim() || '',
      lockedHasSegBtn: Boolean(diffDlg.querySelector('[data-restore-seg="sg_a1"]')),
      unlockedHasSegBtn: Boolean(diffDlg.querySelector('[data-restore-seg="sg_b2"]')),
    };
    // Simulate another client advancing version while dialog stays open -> must send opened baseVersion (5), NOT 6!
    currentSheet = {...cloneWithLink('same'), version: 6};
    await frame.refresh();
    window.__restoreHandler = args => {
      if (args.baseVersion !== 6) {
        return {status: 409, json: {ok: false, error: {code: 'version_conflict', message: '稿子刚被别处改过'}}};
      }
      return {status: 200, json: {ok: true, data: {version: 7, targetVersion: args.targetVersion, segmentId: args.segmentId || null}}};
    };
    const restoreBefore = calls.filter(c => c.op === 'script.restore').length;
    diffDlg.querySelector('[data-restore-all]').click();
    const restore409Call = await window.__waitUntil(() => {
      const list = calls.filter(c => c.op === 'script.restore');
      return list.length > restoreBefore ? list.at(-1) : null;
    }, 'script.restore 409 call missing');
    const err409Text = await window.__waitUntil(() => {
      const e = diffDlg.querySelector('.dferr');
      return e && !e.hidden && e.textContent.trim() ? e.textContent.trim() : null;
    }, '409 error text did not show inside diff dialog');
    const dlgStillOpenOn409 = diffDlg.open;
    diffDlg.querySelector('.dfx').click();
    await window.__waitUntil(() => !document.querySelector('dialog.sf-diffd[open]'), 'diff dialog did not close');

    // Reopen on version 6 and restore successfully -> toast says 退回第 4 版了，存成第 7 版
    window.__restoreHandler = args => {
      currentSheet = {...cloneWithLink('same'), version: 7};
      return {status: 200, json: {ok: true, data: {version: 7, targetVersion: args.targetVersion, segmentId: args.segmentId || null}}};
    };
    host.querySelector('[data-auxtab="ver"]').click();
    const cmpBtn2 = await window.__waitUntil(() => host.querySelector('[data-auxp="ver"] button.btn.sm'), 'compare button 2 missing');
    cmpBtn2.click();
    const diffDlg2 = await window.__waitUntil(() => document.querySelector('dialog.sf-diffd[open]'), 'diff dialog 2 did not open');
    const showBeforeRestore = calls.filter(c => c.op === 'script.show').length;
    diffDlg2.querySelector('[data-restore-all]').click();
    await window.__waitUntil(() => !document.querySelector('dialog.sf-diffd[open]'), 'diff dialog 2 did not close after restore');
    await window.__waitUntil(() => calls.filter(c => c.op === 'script.show').length > showBeforeRestore, 'refresh after restore did not run');
    const restoreToast = await window.__waitUntil(() => {
      const text = document.querySelector('.sf-toast')?.textContent.trim() || '';
      return text === '退回第 5 版了，存成第 7 版' ? text : null;
    }, 'restore toast did not update to 退回第 5 版了，存成第 7 版');
    window.__restoreHandler = null;

    // Restore AI tab for remaining checks
    host.querySelector('[data-auxtab="ai"]').click();
    const s21bCheck = {
      autoAskTargets: autoAskCall?.args?.targets || [],
      lockedHint: lockedHintEl.textContent.trim(),
      askDeltaWhenLocked: askAfterLocked - askBeforeLocked,
      diffCheck,
      restore409BaseVersion: restore409Call?.args?.baseVersion,
      err409Text,
      dlgStillOpenOn409,
      restoreToast,
    };

    // Check "3 样参考" switches to ref tab & keeps draft text!
    ta.value = '留着这句话别丢';
    ta.dispatchEvent(new Event('input', {bubbles: true}));
    const seesBtn = host.querySelector('[data-seeref]');
    const seesLines = seesBtn.getClientRects().length;
    seesBtn.click();
    const refTabActive = host.querySelector('[data-auxtab="ref"]').getAttribute('aria-pressed');
    host.querySelector('[data-auxtab="ai"]').click();
    const preservedAfterTab = host.querySelector('.aitell textarea').value;

    // Check refs error state shows "参考暂时读不到" not "还没有参考"
    currentSheet = {...cloneWithLink('same'), refs: {error: '参考暂时读不到'}};
    await frame.refresh();
    host.querySelector('[data-auxtab="ref"]').click();
    const refErrText = await window.__waitUntil(() => {
      const t = host.querySelector('[data-auxp="ref"]')?.innerText || '';
      return t.includes('参考暂时读不到') ? t : null;
    }, 'ref error text did not render');

    // Check aib border-radius === 10px
    host.querySelector('[data-auxtab="ai"]').click();
    const aibRadius = getComputedStyle(host.querySelector('.aib')).borderTopLeftRadius;

    // Check ai.state === 'off' hides AI tab
    currentSheet = {...cloneWithLink('same'), ai: {...fx.scriptPage.ai, state: 'off'}};
    await frame.refresh();
    const aiTabWhenOff = host.querySelector('[data-auxtab="ai"]');

    // Check canEdit false replaces gradient box with plain sentence
    const readOnlyTexts = {};
    for (const pg of ['script', 'board', 'plan']) {
      ctx._abort();
      const c2 = makeCtx(pg);
      currentSheet = {...structuredClone(fx.scriptPage), page: pg, canEdit: {script: false, board: false, plan: false}};
      const f2 = await mountFrame(c2, {page: pg});
      if (pg === 'plan' || pg === 'board') {
        const defaultOff = host.querySelector('.sb').classList.contains('off');
        if (pg === 'plan') readOnlyTexts.planDefaultCollapsed = defaultOff;
        else readOnlyTexts.boardDefaultCollapsed = defaultOff;
        host.querySelector('[data-aux]').click();
      }
      readOnlyTexts[pg] = {
        hasEdge: Boolean(host.querySelector('.aiedge')),
        text: host.querySelector('[data-auxp="ai"]').innerText,
      };
      c2._abort();
    }

    // Check toast max 2 lines & above dock & 16px side margin & opaque --ink once settled
    const c3 = makeCtx('script');
    currentSheet = cloneWithLink('same');
    const f3 = await mountFrame(c3, {page: 'script'});
    f3.body.innerHTML = '<div class="mock-body">正文</div>';
    f3.dock.innerHTML = '<div class="mock-dock"><div><strong class="ty-row-title">底栏</strong><p class="ty-note">用了以后，分镜第 2、3 镜也要跟着换</p></div></div>';

    // Verify 5 polish details (colors, textarea font size, version dedupe, pick middle, toast)
    const ink3 = getComputedStyle(document.documentElement).getPropertyValue('--ink-3').trim();
    const probe = document.createElement('span');
    probe.style.color = ink3;
    document.body.append(probe);
    const ink3Rgb = getComputedStyle(probe).color;
    probe.remove();

    const stepTodoNoteColor = getComputedStyle(host.querySelectorAll('.steps li.todo .tx > .ty-note')[0]).color;
    const stepCurNoteColor = getComputedStyle(host.querySelector('.steps li.cur .tx > .ty-note')).color;
    const tabNoteColor = getComputedStyle(host.querySelector('[data-design-id="script-tabs"] [role="group"] button > .ty-note')).color;
    const dockNoteColor = getComputedStyle(f3.dock.querySelector('p.ty-note')).color;
    const crumbSepColor = getComputedStyle(host.querySelector('.crumb span[aria-hidden]')).color;
    const aibColor = getComputedStyle(host.querySelector('.aistep .aib')).color;
    const auxToggleLh = parseFloat(getComputedStyle(host.querySelector('[data-aux]')).lineHeight);
    const twinWidth = Math.round(host.querySelector('.utabs > .twin').getBoundingClientRect().width);
    const taStyle = getComputedStyle(host.querySelector('.aitell textarea'));
    const talkStyle = getComputedStyle(host.querySelector('.talk .it'));
    const textareaTypography = {
      fontSize: taStyle.fontSize,
      lineHeight: taStyle.lineHeight,
      talkFontSize: talkStyle.fontSize,
      talkLineHeight: talkStyle.lineHeight,
    };

    // Version 4 dedupe check: "Claude Code 起草的" must not repeat "起草的"
    host.querySelector('[data-auxtab="ver"]').click();
    const ver4Text = [...host.querySelectorAll('[data-auxp="ver"] li.vr')]
      .find(li => li.innerText.includes('第 4 版'))?.innerText || '';
    host.querySelector('[data-auxtab="ai"]').click();

    // Pick dialog "两句都留" vertically centered between left/right sentences
    f3.openPick(clashObj);
    const pickDlg = document.querySelector('dialog.pickd');
    const pkRect = pickDlg.querySelector('.pk2').getBoundingClientRect();
    const midRect = pickDlg.querySelector('.pkmid').getBoundingClientRect();
    const leftBtnRect = pickDlg.querySelector('[data-pickuse="desk"]').getBoundingClientRect();
    const pkMidCenterY = midRect.top + midRect.height / 2;
    const pkBoxCenterY = pkRect.top + pkRect.height / 2;
    const pickMidCentered = Math.abs(pkMidCenterY - pkBoxCenterY) <= 12 && midRect.bottom <= leftBtnRect.top + 8;
    pickDlg.close();

    // Wait for toast transition to complete before measuring opacity and background
    f3.say('改好了，新写的字下面画了绿线。点了「用这句」才算');
    const toastEl = await window.__waitUntil(() => {
      const el = document.querySelector('.sf-toast');
      return el && getComputedStyle(el).opacity === '1' ? el : null;
    }, 'toast did not reach opacity 1');
    const toastRect = toastEl.getBoundingClientRect();
    const toastStyle = getComputedStyle(toastEl);
    const toastOpacity = toastStyle.opacity;
    const toastBg = toastStyle.backgroundColor;
    const dockRect = f3.dock.getBoundingClientRect();

    // Check due tab note keeps --warn-ink
    const dueSheet = cloneWithLink('same');
    dueSheet.tabs = {...dueSheet.tabs, board: {shots: 7, missing: 0, due: 2}};
    currentSheet = dueSheet;
    await f3.refresh();
    const dueNoteColor = getComputedStyle(host.querySelector('[data-design-id="script-tabs"] .due')).color;

    // Check polling stops after dispose
    const callsBeforeDispose = calls.length;
    c3._abort();
    await new Promise(r => setTimeout(r, 2500));
    const callsAfterDispose = calls.length;

    return {
      tops,
      maxDelta,
      texts,
      putCall,
      settleCalls,
      beforeAsk,
      afterBlockedKeys,
      askCall,
      stopCall,
      seesLines,
      refTabActive,
      preservedAfterTab,
      refErrText,
      aibRadius,
      aiTabWhenOff: Boolean(aiTabWhenOff),
      readOnlyTexts,
      ink3Rgb,
      stepTodoNoteColor,
      stepCurNoteColor,
      tabNoteColor,
      dockNoteColor,
      crumbSepColor,
      aibColor,
      auxToggleLh,
      twinWidth,
      dueNoteColor,
      textareaTypography,
      ver4Text,
      pickMidCentered,
      toastAboveDock: toastRect.bottom <= dockRect.top + 1,
      toastOpacity,
      toastBg,
      toastLeftMargin: Math.round(toastRect.left),
      callsBeforeDispose,
      callsAfterDispose,
      s21bCheck,
    };
  }, fixture);

  assert.equal(checks.maxDelta, 0, `twin state jump detected: ${JSON.stringify(checks.tops)}`);
  for (const t of checks.texts) {
    for (const w of FORBIDDEN) {
      assert.equal(t.includes(w), false, `forbidden word "${w}" found in rendered text`);
    }
  }
  assert.ok(checks.putCall, 'expected script.put call');
  assert.equal(checks.putCall.args.projectId, fixture.scriptPage.projectId);
  assert.deepEqual(
    checks.settleCalls.map(x => x?.keep),
    ['desk', 'here', 'both'],
  );
  for (const sc of checks.settleCalls) {
    assert.equal(sc.id, 'sg_c3');
    assert.equal(sc.projectId, fixture.scriptPage.projectId);
  }
  assert.equal(checks.afterBlockedKeys, checks.beforeAsk, 'IME or Shift+Enter must not submit');
  assert.ok(checks.askCall, 'Enter must send script.ask');
  assert.equal(checks.askCall.args.say, '把第 2 段改短一点');
  assert.equal(checks.askCall.args.page, 'script');
  assert.ok(checks.askCall.args.askId);
  assert.ok(checks.stopCall, 'Stop button must send script.stop');
  assert.equal(checks.stopCall.args.askId, checks.askCall.args.askId);
  assert.equal(checks.seesLines, 1, '3 样参考 must stay on one line');
  assert.equal(checks.refTabActive, 'true');
  assert.equal(checks.preservedAfterTab, '留着这句话别丢');
  assert.ok(checks.refErrText.includes('参考暂时读不到'));
  assert.equal(checks.refErrText.includes('还没有参考'), false);
  assert.equal(checks.aibRadius, '10px');
  assert.equal(checks.aiTabWhenOff, false);
  assert.equal(checks.readOnlyTexts.planDefaultCollapsed, true);
  assert.equal(checks.readOnlyTexts.boardDefaultCollapsed, true);
  assert.equal(checks.readOnlyTexts.board.hasEdge, false);
  assert.ok(checks.readOnlyTexts.board.text.includes('文字在策划台改，这里能换素材'));
  assert.equal(checks.readOnlyTexts.plan.hasEdge, false);
  assert.ok(checks.readOnlyTexts.plan.text.includes('文字在策划台改'));
  assert.equal(checks.readOnlyTexts.script.hasEdge, false);
  assert.ok(checks.readOnlyTexts.script.text.includes('第一次要连上策划台才能改'));
  assert.equal(checks.stepTodoNoteColor, checks.ink3Rgb, 'todo step note must use --ink-3');
  assert.equal(checks.stepCurNoteColor, 'rgb(24, 114, 122)', 'current step note must keep --ac-soft');
  assert.equal(checks.tabNoteColor, checks.ink3Rgb, 'tab note must use --ink-3');
  assert.equal(checks.dockNoteColor, checks.ink3Rgb, 'dock note must use --ink-3');
  assert.equal(checks.crumbSepColor, checks.ink3Rgb, 'crumb slash must use --ink-3');
  assert.equal(checks.aibColor, 'rgb(21, 32, 33)', '一键改好 must use --ink');
  assert.ok(Math.abs(checks.auxToggleLh - 18.85) <= 0.5, `收起辅助栏 line-height must use ty-note (~18.85), got ${checks.auxToggleLh}`);
  assert.ok(checks.twinWidth >= 360, `desktop .twin width must be >= 360px, got ${checks.twinWidth}`);
  assert.notEqual(checks.dueNoteColor, checks.ink3Rgb, 'due tab note must keep --warn-ink');
  assert.equal(checks.textareaTypography.fontSize, checks.textareaTypography.talkFontSize);
  assert.equal(checks.textareaTypography.lineHeight, checks.textareaTypography.talkLineHeight);
  assert.ok(checks.ver4Text.includes('Claude Code 起草的'), `unexpected ver4 text: ${checks.ver4Text}`);
  assert.equal(checks.ver4Text.includes('起草的，起草的'), false, `duplicate what in ver4: ${checks.ver4Text}`);
  assert.equal(checks.pickMidCentered, true, '两句都留 must sit vertically centered between left/right sentences');
  assert.deepEqual(checks.s21bCheck.autoAskTargets, ['sg_b2', 'sg_c3', 'sg_d4', 'sg_f6'], 'empty ai.targets must expand to unlocked segments only');
  assert.equal(checks.s21bCheck.askDeltaWhenLocked, 0, 'all-locked segments must not call script.ask');
  assert.ok(checks.s21bCheck.lockedHint.includes('先写一段稿子，再让 AI 改'));
  assert.equal(checks.s21bCheck.diffCheck.title, '第 4 版和现在差在哪');
  assert.equal(checks.s21bCheck.diffCheck.sub, '退回去，淡红的字回来，画绿线的字没了');
  assert.equal(checks.s21bCheck.diffCheck.sameStrip, '另外 2 段没变');
  assert.equal(checks.s21bCheck.diffCheck.lockedHasSegBtn, false, 'locked segment must hide 只退这一段');
  assert.equal(checks.s21bCheck.diffCheck.unlockedHasSegBtn, true, 'unlocked segment must show 只退这一段');
  assert.equal(checks.s21bCheck.restore409BaseVersion, 5, 'restore must send opened baseVersion to trigger 409');
  assert.ok(checks.s21bCheck.err409Text.includes('稿子刚被别处改过'), checks.s21bCheck.err409Text);
  assert.equal(checks.s21bCheck.dlgStillOpenOn409, true, '409 must keep diff dialog open without overwriting');
  assert.equal(checks.s21bCheck.restoreToast, '退回第 5 版了，存成第 7 版');
  assert.equal(checks.toastAboveDock, true, 'toast must sit above dock');
  assert.equal(checks.toastOpacity, '1', 'toast must settle at opacity 1');
  assert.equal(checks.toastBg, 'rgb(21, 32, 33)', 'toast must use opaque --ink background');
  assert.equal(checks.callsAfterDispose, checks.callsBeforeDispose, 'must not poll after dispose');

  // 2) Check 2s polling only on running/ask/cap and visibility hidden stops polling
  const pollCheck = await page.evaluate(async (fx) => {
    const {mountFrame} = await import('/ui/scriptframe.js');
    const host = document.getElementById('desk-page');
    let count = 0;
    const sheet = structuredClone(fx.scriptPage);
    sheet.ai = {...sheet.ai, state: 'running', askId: 'ask_p1'};
    window.__deskHttpMock = async () => {
      count += 1;
      return {status: 200, json: {ok: true, data: structuredClone(sheet)}};
    };
    const c = new AbortController();
    const fns = [];
    const ctx = {
      root: host, projectId: sheet.projectId, screen: 'script', signal: c.signal,
      onDispose: fn => fns.push(fn), go: () => {},
      run: (op, args, opts) => window.__deskRun(op, args, {
        ...opts,
        signal: opts?.signal ? AbortSignal.any([c.signal, opts.signal]) : c.signal,
      }),
    };
    await mountFrame(ctx, {page: 'script'});
    const afterMount = count;
    await window.__waitUntil(() => count > afterMount, 'expected 2s poll in running state', 10000);
    const after2s = count;

    // Simulate tab hidden: polling must stop
    Object.defineProperty(document, 'hidden', {configurable: true, value: true});
    document.dispatchEvent(new Event('visibilitychange'));
    const whenHidden = count;
    await new Promise(r => setTimeout(r, 2300));
    const afterHidden = count;
    delete document.hidden;

    c.abort();
    fns.forEach(fn => fn());
    await new Promise(r => setTimeout(r, 2300));
    const afterStop = count;
    return {afterMount, after2s, whenHidden, afterHidden, afterStop};
  }, fixture);
  assert.ok(pollCheck.after2s > pollCheck.afterMount, `expected 2s poll in running state: ${JSON.stringify(pollCheck)}`);
  assert.equal(pollCheck.afterHidden, pollCheck.whenHidden, `must stop polling when hidden: ${JSON.stringify(pollCheck)}`);
  assert.equal(pollCheck.afterStop, pollCheck.afterHidden);

  // 3) Check 390px horizontal overflow, button height >= 40, twin height stability on mobile
  await page.setViewportSize({width: 390, height: 844});
  const mobCheck = await page.evaluate(async (fx) => {
    const {mountFrame} = await import('/ui/scriptframe.js');
    const host = document.getElementById('desk-page');
    let s = structuredClone(fx.scriptPage);
    window.__deskHttpMock = async () => ({status: 200, json: {ok: true, data: structuredClone(s)}});
    const c = new AbortController();
    const fns = [];
    const frame = await mountFrame({
      root: host, projectId: s.projectId, screen: 'script', signal: c.signal,
      onDispose: fn => fns.push(fn), go: () => {},
      run: (op, args, opts) => window.__deskRun(op, args, {
        ...opts,
        signal: opts?.signal ? AbortSignal.any([c.signal, opts.signal]) : c.signal,
      }),
    }, {page: 'script'});
    frame.body.innerHTML = '<div class="mock-body">正文</div>';
    frame.dock.innerHTML = '<div class="mock-dock"><div><strong class="ty-row-title">底栏</strong></div></div>';
    const clashObj = {
      no: 3, id: 'sg_c3', deskText: '那边改的', deskAt: '21:40', hereText: '这边改的', hereAt: '21:52',
    };
    const tops = [];
    for (const [st, why, p, cl] of [
      ['same', null, 0, []],
      ['waiting', 'away', 3, []],
      ['waiting', 'sending', 2, []],
      ['both_changed', null, 0, [clashObj]],
      ['local_only', null, 0, []],
    ]) {
      s = structuredClone(fx.scriptPage);
      s.link = {...s.link, state: st, why, pending: p, clashes: cl};
      await frame.refresh();
      tops.push(Math.round(frame.body.getBoundingClientRect().top));
    }
    const overflow = document.documentElement.scrollWidth > document.documentElement.clientWidth;
    const touchHeight = (b) => {
      const r = b.getBoundingClientRect();
      const after = getComputedStyle(b, '::after');
      if (after && after.content && after.content !== 'none' && after.position === 'absolute' && after.pointerEvents !== 'none') {
        const ah = parseFloat(after.height);
        const top = parseFloat(after.top) || 0;
        const bottom = parseFloat(after.bottom) || 0;
        const expanded = Number.isFinite(ah) && ah > 0 ? ah : r.height - top - bottom;
        return Math.max(r.height, expanded);
      }
      return r.height;
    };
    const smallBtns = [...host.querySelectorAll('button')]
      .filter(b => {
        const r = b.getBoundingClientRect();
        return r.width > 0 && r.height > 0 && !b.closest('.crumb') && touchHeight(b) < 39.5;
      })
      .map(b => ({text: b.textContent.trim(), h: Math.round(b.getBoundingClientRect().height), touchH: Math.round(touchHeight(b))}));
    const segBtn = host.querySelector('.hd .seg3 button');
    const tryBtn = host.querySelector('.tries .btn.sm');
    const twinMobExactH = host.querySelector('.utabs > .twin').getBoundingClientRect().height;
    const twinMobH = Math.round(twinMobExactH);
    const mobBtnGeometry = {
      segVisualH: Math.round(segBtn.getBoundingClientRect().height),
      segTouchH: Math.round(touchHeight(segBtn)),
      tryVisualH: Math.round(tryBtn.getBoundingClientRect().height),
      tryTouchH: Math.round(touchHeight(tryBtn)),
      twinMobH,
      twinMobExactH,
    };
    // Verify stepbar todo/cur/done circle number colors, visibility, and non-occlusion
    s = structuredClone(fx.scriptPage);
    s.steps = [
      {key: 'script', state: 'done', note: '已定'},
      {key: 'takes', state: 'cur', note: '放原片'},
      {key: 'first', state: 'todo', note: '放好就自动剪'},
      {key: 'edit', state: 'todo', note: '还没开始'},
      {key: 'film', state: 'todo', note: '还没出片'},
    ];
    await frame.refresh();
    const probeVis = (el) => {
      if (!el) return null;
      const r = el.getBoundingClientRect();
      const cs = getComputedStyle(el);
      const cx = r.left + r.width / 2;
      const cy = r.top + r.height / 2;
      const hit = r.width > 0 && r.height > 0 ? document.elementFromPoint(cx, cy) : null;
      return {
        w: Number(r.width.toFixed(2)),
        h: Number(r.height.toFixed(2)),
        color: cs.color,
        vis: cs.visibility,
        uncovered: Boolean(hit && (el.contains(hit) || hit.contains(el))),
      };
    };
    const doneIm = host.querySelector('.steps .done .im');
    const stepProbe = {
      todo: probeVis(host.querySelector('.steps .todo .im .ty-label')),
      cur: probeVis(host.querySelector('.steps .cur .im .ty-label')),
      doneNum: probeVis(host.querySelector('.steps .done .im .ty-label')),
      doneCheckContent: doneIm ? getComputedStyle(doneIm, '::before').content : '',
      doneCheckW: doneIm ? parseFloat(getComputedStyle(doneIm, '::before').width) : 0,
      doneCheckH: doneIm ? parseFloat(getComputedStyle(doneIm, '::before').height) : 0,
    };
    c.abort();
    fns.forEach(fn => fn());
    return {tops, delta: Math.max(...tops) - Math.min(...tops), overflow, smallBtns, mobBtnGeometry, stepProbe};
  }, fixture);
  assert.equal(mobCheck.overflow, false, '390px must not horizontally overflow');
  assert.equal(mobCheck.delta, 0, `390px twin jump: ${JSON.stringify(mobCheck.tops)}`);
  assert.deepEqual(mobCheck.smallBtns, [], `buttons below 40px touch target on 390px: ${JSON.stringify(mobCheck.smallBtns)}`);
  assert.equal(mobCheck.mobBtnGeometry.segVisualH, 32, `mobile seg3 visual height must be 32px: ${JSON.stringify(mobCheck.mobBtnGeometry)}`);
  assert.ok(mobCheck.mobBtnGeometry.segTouchH >= 40, `mobile seg3 touch height must be >= 40px: ${JSON.stringify(mobCheck.mobBtnGeometry)}`);
  assert.equal(mobCheck.mobBtnGeometry.tryVisualH, 32, `mobile sm btn visual height must be 32px: ${JSON.stringify(mobCheck.mobBtnGeometry)}`);
  assert.ok(mobCheck.mobBtnGeometry.tryTouchH >= 40, `mobile sm btn touch height must be >= 40px: ${JSON.stringify(mobCheck.mobBtnGeometry)}`);
  assert.ok(mobCheck.mobBtnGeometry.twinMobH >= 50, `mobile twin height must match draft ~52px: ${JSON.stringify(mobCheck.mobBtnGeometry)}`);
  assert.ok(Math.abs(mobCheck.mobBtnGeometry.twinMobExactH - 52.8) <= 0.2, `mobile .utabs>.twin height must be 52.8+-0.2px: ${JSON.stringify(mobCheck.mobBtnGeometry)}`);
  assert.ok(mobCheck.stepProbe.todo && mobCheck.stepProbe.todo.w > 0 && mobCheck.stepProbe.todo.h > 0 && mobCheck.stepProbe.todo.uncovered, `todo step num must be visible: ${JSON.stringify(mobCheck.stepProbe)}`);
  assert.equal(mobCheck.stepProbe.todo.color, 'rgb(95, 110, 111)', `todo step num must be --ink-3: ${JSON.stringify(mobCheck.stepProbe)}`);
  assert.ok(mobCheck.stepProbe.cur && mobCheck.stepProbe.cur.w > 0 && mobCheck.stepProbe.cur.h > 0 && mobCheck.stepProbe.cur.uncovered, `cur step num must be visible: ${JSON.stringify(mobCheck.stepProbe)}`);
  assert.equal(mobCheck.stepProbe.cur.color, 'rgb(24, 114, 122)', `cur step num must stay --ac-soft: ${JSON.stringify(mobCheck.stepProbe)}`);
  assert.equal(mobCheck.stepProbe.doneNum.vis, 'hidden', `done step num must stay hidden: ${JSON.stringify(mobCheck.stepProbe)}`);
  assert.ok(mobCheck.stepProbe.doneCheckContent && mobCheck.stepProbe.doneCheckContent !== 'none' && mobCheck.stepProbe.doneCheckW > 0 && mobCheck.stepProbe.doneCheckH > 0, `done step checkmark must stay visible: ${JSON.stringify(mobCheck.stepProbe)}`);

  // 4) Render and capture all 12 scenarios at pc (1440x900), w2 (1710x1050), m (390x844)
  const clashObj = {
    no: 3, id: 'sg_c3',
    deskText: '后来我去翻后台。最差的那条，也有八百个人看完了开头。',
    deskAt: '21:40',
    deskRuns: [{t: '后来我去翻后台。最差的那条，也有八百个人'}, {t: '看完了开头', new: true}, {t: '。'}],
    hereText: '后来我去翻后台。最差的那条，也有八百个人从头听到了尾。',
    hereAt: '21:52',
    hereRuns: [{t: '后来我去翻后台。最差的那条，也有八百个人'}, {t: '从头听到了尾', new: true}, {t: '。'}],
  };

  const scenarios = [
    {name: 'script-told', page: 'script', tab: 'ai'},
    {name: 'script-ver', page: 'script', tab: 'ver'},
    {name: 'script-airun', page: 'script', tab: 'ai'},
    {name: 'script-aiask', page: 'script', tab: 'ai'},
    {name: 'script-aicap', page: 'script', tab: 'ai'},
    {name: 'script-aidone', page: 'script', tab: 'ai', toast: '改好了，新写的字下面画了绿线。点了「用这句」才算'},
    {name: 'script-twaway', page: 'script', tab: 'ai'},
    {name: 'script-twboth', page: 'script', tab: 'ai'},
    {name: 'script-twlocal', page: 'script', tab: 'ai'},
    {name: 'script-pick', page: 'script', tab: 'ai', pick: true},
    {name: 'board-twboth', page: 'board', tab: 'ai'},
    {name: 'plan-twaway', page: 'plan', tab: 'ai'},
  ];

  for (const sc of scenarios) {
    await page.evaluate(async ({sc, fx, clashObj}) => {
      if (window.__sfPrevAbort) window.__sfPrevAbort();
      document.querySelectorAll('dialog.pickd').forEach(d => d.remove());
      const {mountFrame} = await import('/ui/scriptframe.js');
      const host = document.getElementById('desk-page');
      host.replaceChildren();
      const s = structuredClone(fx.scriptPage);
      s.page = sc.page;
      if (sc.page === 'board') {
        s.talk.now = [{who: 'me', text: '第 6 镜我没拍，有没有能顶上的'}, {who: 'ai', text: '素材库里有一段手拿相机的，动作不对。建议补拍，5 秒就够。'}];
        s.ai.targets = ['sh_6'];
      } else if (sc.page === 'plan') {
        s.talk.now = [{who: 'me', text: '中间再快一点'}, {who: 'ai', text: '第 2、3 镜各短半秒，整片 31 秒。'}];
        s.ai.targets = [];
      }
      if (sc.name === 'script-twaway') {
        s.link.state = 'waiting'; s.link.why = 'away'; s.link.pending = 3;
      } else if (sc.name === 'script-twboth' || sc.name === 'script-pick' || sc.name === 'board-twboth') {
        s.link.state = 'both_changed'; s.link.clashes = [clashObj];
        if (sc.name === 'board-twboth') s.canEdit.board = true;
      } else if (sc.name === 'script-twlocal') {
        s.link.state = 'local_only'; s.finalVersion = null;
      } else if (sc.name === 'script-airun') {
        s.ai.state = 'running'; s.ai.askId = 'ask_1';
      } else if (sc.name === 'script-aiask') {
        s.ai.state = 'ask'; s.ai.openUrl = 'https://desk.example/nod/1';
      } else if (sc.name === 'script-aicap') {
        s.ai.state = 'cap'; s.ai.openUrl = 'https://desk.example/nod/1';
      } else if (sc.name === 'script-aidone') {
        s.ai.state = 'done'; s.ai.spentCny = '0.01';
      } else if (sc.name === 'plan-twaway') {
        s.canEdit.plan = true; s.link.state = 'waiting'; s.link.why = 'away'; s.link.pending = 3;
      }
      const ctrl = new AbortController();
      const disposers = [];
      window.__sfPrevAbort = () => { ctrl.abort(); disposers.forEach(fn => fn()); };
      window.__deskHttpMock = async () => ({status: 200, json: {ok: true, data: structuredClone(s)}});
      const frame = await mountFrame({
        root: host, projectId: s.projectId, screen: sc.page, signal: ctrl.signal,
        onDispose: fn => disposers.push(fn), go: () => {},
        run: (op, args, opts) => window.__deskRun(op, args, {
          ...opts,
          signal: opts?.signal ? AbortSignal.any([ctrl.signal, opts.signal]) : ctrl.signal,
        }),
      }, {page: sc.page});
      frame.body.innerHTML = '<div class="mock-body ty-body">正文区（本单用灰块占位）</div>';
      frame.dock.innerHTML = '<div class="mock-dock"><div><strong class="ty-row-title">有 2 处改法等你定</strong><p class="ty-note">用了以后，分镜第 2、3 镜也要跟着换</p></div><button type="button" class="btn">去看看</button></div>';
      if (sc.page === 'plan' || sc.page === 'board') {
        const toggle = host.querySelector('[data-aux]');
        if (toggle && host.querySelector('.sb')?.classList.contains('off')) toggle.click();
      }
      if (sc.tab && sc.tab !== 'ai') {
        host.querySelector(`[data-auxtab="${sc.tab}"]`)?.click();
      }
      if (sc.toast) frame.say(sc.toast);
      if (sc.pick) frame.openPick(clashObj);
    }, {sc, fx: fixture, clashObj});

    if (sc.toast) {
      await page.waitForFunction(() => {
        const el = document.querySelector('.sf-toast');
        return el && getComputedStyle(el).opacity === '1';
      }, {timeout: 2000});
    }
    await emitShot(`${sc.name}-pc`, 1440, 900);
    await emitShot(`${sc.name}-w2`, 1710, 1050);
    await emitShot(`${sc.name}-m`, 390, 844);
  }

  // 5) Capture 5 states: loading, empty, error, denied, offline — verify tabs & draft preserved
  const statePreserve = {};
  for (const st of ['loading', 'empty', 'error', 'denied', 'offline']) {
    const res = await page.evaluate(async ({st, fx}) => {
      document.querySelectorAll('dialog.pickd').forEach(d => d.remove());
      const {mountFrame} = await import('/ui/scriptframe.js');
      const host = document.getElementById('desk-page');
      host.replaceChildren();
      const s = structuredClone(fx.scriptPage);
      if (st === 'loading') {
        const lc = new AbortController();
        window.__deskHttpMock = () => new Promise(res => {
          lc.signal.addEventListener('abort', () => res({abort: 'aborted'}), {once: true});
        });
        const p = mountFrame({
          root: host, projectId: s.projectId, screen: 'script', signal: lc.signal,
          onDispose: () => {}, go: () => {},
          run: (op, args, opts) => window.__deskRun(op, args, {
            ...opts,
            signal: opts?.signal ? AbortSignal.any([lc.signal, opts.signal]) : lc.signal,
          }),
        }, {page: 'script'});
        await window.__waitUntil(() => host.querySelector('.sf-state [data-design-state="loading"]'), 'loading skeleton did not appear');
        const ta = host.querySelector('.aitell textarea');
        ta.value = '状态变化也留着这句话';
        ta.dispatchEvent(new Event('input', {bubbles: true}));
        const hasSkeleton = Boolean(host.querySelector('.sf-state [data-design-state="loading"]'));
        window.__loadingAbort = () => lc.abort();
        void p;
        return {hasTabs: Boolean(host.querySelector('.utabs')), draft: ta.value, hasSkeleton};
      }
      if (window.__loadingAbort) { window.__loadingAbort(); window.__loadingAbort = null; }
      let failMode = null;
      window.__deskHttpMock = async () => {
        if (failMode === 'error') return {status: 500, json: {ok: false, error: {code: 'server_error', message: 'read fail'}}};
        if (failMode === 'denied') return {status: 403, json: {ok: false, error: {code: 'forbidden', message: 'denied'}}};
        if (failMode === 'offline') return {status: 503, json: {ok: false, error: {code: 'offline', message: 'offline'}}};
        if (failMode === 'empty') {
          const e = structuredClone(s);
          e.script.segments = [];
          return {status: 200, json: {ok: true, data: e}};
        }
        return {status: 200, json: {ok: true, data: structuredClone(s)}};
      };
      const frame = await mountFrame({
        root: host, projectId: s.projectId, screen: 'script', signal: new AbortController().signal,
        onDispose: () => {}, go: () => {},
        run: (op, args, opts) => window.__deskRun(op, args, opts),
      }, {page: 'script'});
      const ta = host.querySelector('.aitell textarea');
      ta.value = '状态变化也留着这句话';
      ta.dispatchEvent(new Event('input', {bubbles: true}));
      failMode = st;
      await frame.refresh();
      return {
        hasTabs: Boolean(host.querySelector('.utabs')),
        draft: host.querySelector('.aitell textarea')?.value || '',
      };
    }, {st, fx: fixture});
    statePreserve[st] = res;
    assert.equal(res.hasTabs, true, `tabs must remain in state ${st}`);
    assert.equal(res.draft, '状态变化也留着这句话', `draft must remain in state ${st}`);
    if (st === 'loading') assert.equal(res.hasSkeleton, true, 'initial loading must show skeleton');
    await emitShot(`state-${st}`, 1440, 900);
  }

  // 6) Verify R2 frame additions: onSheet startedAt, beforeWrite gate, no skeleton on refresh with previous sheet,
  //    openPick forwards onClose/labels/hint and renders '这一段删掉了' when deskText/hereText is null
  const r2FrameCheck = await page.evaluate(async (fx) => {
    document.querySelectorAll('.sf-toast').forEach(t => t.remove());
    const {mountFrame, openPick} = await import('/ui/scriptframe.js');
    const host = document.getElementById('desk-page');
    host.replaceChildren();
    const s = structuredClone(fx.scriptPage);
    let allowWrite = false;
    let askCount = 0;
    let putCount = 0;
    let beforeWriteCalls = 0;
    let startedAtVal = null;
    const c = new AbortController();
    const fns = [];
    window.__deskHttpMock = async (op) => {
      if (op === 'script.show') return {status: 200, json: {ok: true, data: structuredClone(s)}};
      if (op === 'script.ask') { askCount += 1; return {status: 200, json: {ok: true, data: {askId: 'a1', state: 'running'}}}; }
      if (op === 'script.put') { putCount += 1; return {status: 200, json: {ok: true, data: {ok: true}}}; }
      return {status: 200, json: {ok: true, data: {}}};
    };
    const ctx = {
      root: host, projectId: s.projectId, screen: 'script', signal: c.signal,
      onDispose: fn => fns.push(fn), go: () => {},
      beforeWrite: async () => { beforeWriteCalls += 1; return allowWrite; },
      run: (op, args, opts) => window.__deskRun(op, args, {
        ...opts,
        signal: opts?.signal ? AbortSignal.any([c.signal, opts.signal]) : c.signal,
      }),
    };
    const frame = await mountFrame(ctx, {page: 'script'});
    frame.onSheet((_d, meta) => { startedAtVal = meta?.startedAt ?? null; });

    // Refresh over existing sheet does NOT show skeleton
    const ta = host.querySelector('.aitell textarea');
    ta.value = '先存再发';
    ta.dispatchEvent(new Event('input', {bubbles: true}));
    host.querySelector('[data-aigo]').click();
    const blockedToastEl = await window.__waitUntil(() => document.querySelector('.sf-toast.show'), 'blocked toast missing');
    const blockedToast = blockedToastEl.textContent.trim();
    const askWhileBlocked = askCount;
    const bwBeforePut = beforeWriteCalls;
    host.querySelector('[data-twput]').click();
    await window.__waitUntil(() => beforeWriteCalls > bwBeforePut, 'beforeWrite not called for twput');
    await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
    const putWhileBlocked = putCount;

    allowWrite = true;
    host.querySelector('[data-aigo]').click();
    await window.__waitUntil(() => askCount >= 1, 'script.ask not called after allowWrite=true');
    const askAfterAllowed = askCount;

    // openPick with null side + custom labels + onClose
    let closedVal = null;
    frame.openPick(
      {id: 'sg_x', no: 2, deskText: null, hereText: '我写的这句'},
      {
        labels: {left: 'AI 改的', right: '现在这一句'},
        hint: '自定义提示',
        onPick: async () => {},
        onClose: (v) => { closedVal = v; },
      },
    );
    const dlg = document.querySelector('dialog.pickd[open]');
    const dlgText = dlg?.innerText || '';
    const focusedTag = document.activeElement?.tagName || '';
    const focusedClose = document.activeElement?.hasAttribute('data-pickno') || false;
    dlg?.querySelector('[data-pickno]')?.click();
    await window.__waitUntil(() => closedVal !== null, 'openPick onClose not called');

    // R3-8: openPick displays error message and re-enables buttons when onPick rejects
    const failDlg = openPick(
      {id: 'sg_err', no: 4, deskText: '那边句', hereText: '这边句'},
      {
        onPick: async () => { throw new Error('这一段刚才已经挑过了'); },
      },
    );
    failDlg.querySelector('[data-pickuse="desk"]').click();
    await window.__waitUntil(() => {
      const err = failDlg.querySelector('.pk-err');
      return err && !err.hidden && err.textContent.trim().length > 0;
    }, 'pick error message did not appear');
    const errText = failDlg.querySelector('.pk-err')?.textContent.trim() || '';
    const errHidden = failDlg.querySelector('.pk-err')?.hidden ?? true;
    const btnDisabledAfterFail = failDlg.querySelector('[data-pickuse="desk"]')?.disabled ?? true;
    const failStillOpen = failDlg.open;
    failDlg.querySelector('[data-pickno]')?.click();

    c.abort(); fns.forEach(fn => fn());

    return {
      hasStartedAt: typeof startedAtVal === 'number' && startedAtVal > 0,
      blockedToast, askWhileBlocked, putWhileBlocked, askAfterAllowed,
      dlgText, closedVal, focusedTag, focusedClose,
      errText, errHidden, btnDisabledAfterFail, failStillOpen,
    };
  }, fixture);
  assert.equal(r2FrameCheck.hasStartedAt, true, 'onSheet must pass {startedAt}');
  assert.equal(r2FrameCheck.blockedToast, '刚打的字还没存上，稍等再点');
  assert.equal(r2FrameCheck.askWhileBlocked, 0);
  assert.equal(r2FrameCheck.putWhileBlocked, 0);
  assert.equal(r2FrameCheck.askAfterAllowed, 1);
  assert.ok(r2FrameCheck.dlgText.includes('AI 改的'));
  assert.ok(r2FrameCheck.dlgText.includes('现在这一句'));
  assert.ok(r2FrameCheck.dlgText.includes('这一段删掉了'));
  assert.ok(r2FrameCheck.dlgText.includes('自定义提示'));
  assert.equal(r2FrameCheck.closedVal, 'cancel');
  assert.equal(r2FrameCheck.focusedTag, 'H2', 'pick dialog initial focus must be on heading h2');
  assert.equal(r2FrameCheck.focusedClose, false, 'pick dialog must not focus close X button');
  assert.equal(r2FrameCheck.failStillOpen, true, 'pick dialog stays open on settle failure');
  assert.equal(r2FrameCheck.errHidden, false, 'pick dialog shows error line on failure');
  assert.equal(r2FrameCheck.errText, '这一段刚才已经挑过了');
  assert.equal(r2FrameCheck.btnDisabledAfterFail, false, 'pick dialog re-enables buttons after failure');


  // 7) Verify R4 frame fixes (items 4-8) and capture state-frame-loading / state-frame-empty
  const r4FrameCheck = await page.evaluate(async (fx) => {
    document.querySelectorAll('.sf-toast').forEach(t => t.remove());
    document.querySelectorAll('dialog.pickd').forEach(d => d.remove());
    const {mountFrame} = await import('/ui/scriptframe.js');
    const host = document.getElementById('desk-page');
    const s = structuredClone(fx.scriptPage);

    // 7a) Item 4/5/6/7: initial loading on board with unknown title
    host.replaceChildren();
    const lc1 = new AbortController();
    window.__deskHttpMock = () => new Promise(res => {
      lc1.signal.addEventListener('abort', () => res({abort: 'aborted'}), {once: true});
    });
    void mountFrame({
      root: host, projectId: s.projectId, screen: 'board', signal: lc1.signal,
      onDispose: () => {}, go: () => {},
      run: (op, args, opts) => window.__deskRun(op, args, {
        ...opts,
        signal: opts?.signal ? AbortSignal.any([lc1.signal, opts.signal]) : lc1.signal,
      }),
    }, {page: 'board'});
    await window.__waitUntil(() => host.querySelector('.sf-skel-title'), 'loading title skeleton did not appear');
    const loadingCheck = {
      titleText: host.querySelector('.hd h1')?.textContent.trim() || '',
      hasSkelTitle: Boolean(host.querySelector('.sf-skel-title')),
      stepsHidden: host.querySelector('.steps')?.hidden ?? false,
      twinOn: host.querySelector('.twin')?.dataset.on || '',
      twinVisibleCount: [...host.querySelectorAll('.twin .twr')].filter(n => getComputedStyle(n).visibility === 'visible').length,
      aigText: host.querySelector('.aig')?.textContent.trim() || '',
      aiGoDisabled: host.querySelector('[data-aigo]')?.disabled ?? false,
      costIdle: host.querySelector('[data-cost="idle"]')?.textContent.trim() || '',
      seesHidden: host.querySelector('[data-seeref]')?.hidden ?? false,
    };
    window.__r4LoadingAbort = () => lc1.abort();
    return {loadingCheck};
  }, fixture);
  assert.equal(r4FrameCheck.loadingCheck.titleText, '', 'loading title must not say 加载中');
  assert.equal(r4FrameCheck.loadingCheck.hasSkelTitle, true, 'loading title must show skeleton bar when unknown');
  assert.equal(r4FrameCheck.loadingCheck.stepsHidden, true, 'steps bar must be hidden before loaded');
  assert.equal(r4FrameCheck.loadingCheck.twinOn, 'none', 'twin status line must stay empty before loaded');
  assert.equal(r4FrameCheck.loadingCheck.twinVisibleCount, 0, 'no twin row visible before loaded');
  assert.equal(r4FrameCheck.loadingCheck.aigText, '先有稿子，才能让 AI 改');
  assert.equal(r4FrameCheck.loadingCheck.aiGoDisabled, true);
  assert.equal(r4FrameCheck.loadingCheck.costIdle, '');
  assert.equal(r4FrameCheck.loadingCheck.seesHidden, true);
  await emitShot('state-frame-loading', 1440, 900);

  const r4Rest = await page.evaluate(async (fx) => {
    if (window.__r4LoadingAbort) { window.__r4LoadingAbort(); window.__r4LoadingAbort = null; }
    const {mountFrame} = await import('/ui/scriptframe.js');
    const host = document.getElementById('desk-page');
    const s = structuredClone(fx.scriptPage);

    // 7b) Item 4: loading with known projectTitle
    host.replaceChildren();
    const lc2 = new AbortController();
    window.__deskHttpMock = () => new Promise(res => {
      lc2.signal.addEventListener('abort', () => res({abort: 'aborted'}), {once: true});
    });
    void mountFrame({
      root: host, projectId: s.projectId, projectTitle: '已知片名', screen: 'board', signal: lc2.signal,
      onDispose: () => {}, go: () => {},
      run: (op, args, opts) => window.__deskRun(op, args, {
        ...opts,
        signal: opts?.signal ? AbortSignal.any([lc2.signal, opts.signal]) : lc2.signal,
      }),
    }, {page: 'board'});
    await window.__waitUntil(() => host.querySelector('.hd h1')?.textContent.trim() === '已知片名', 'known project title did not render');
    const knownTitleText = host.querySelector('.hd h1')?.textContent.trim() || '';
    lc2.abort();

    // 7c) Item 7: pending=0 away & grant copy; Item 8: readOnly with & without openUrl
    const makeMounted = async (pg, data) => {
      host.replaceChildren();
      const c = new AbortController();
      window.__deskHttpMock = async () => ({status: 200, json: {ok: true, data: structuredClone(data)}});
      const frame = await mountFrame({
        root: host, projectId: data.projectId, screen: pg, signal: c.signal,
        onDispose: () => {}, go: () => {},
        run: (op, args, opts) => window.__deskRun(op, args, {
          ...opts,
          signal: opts?.signal ? AbortSignal.any([c.signal, opts.signal]) : c.signal,
        }),
      }, {page: pg});
      return {frame, abort: () => c.abort()};
    };

    const away0 = structuredClone(s);
    away0.link = {state: 'waiting', pending: 0, clashes: [], why: 'away', openUrl: null};
    let m = await makeMounted('script', away0);
    const away0Text = host.querySelector('[data-tw="away"]')?.innerText || '';
    m.abort();

    const grant0 = structuredClone(s);
    grant0.link = {state: 'waiting', pending: 0, clashes: [], why: 'grant', openUrl: null};
    m = await makeMounted('script', grant0);
    const grant0Text = host.querySelector('[data-tw="away"]')?.innerText || '';
    m.abort();

    const roWithUrl = structuredClone(s);
    roWithUrl.page = 'board';
    roWithUrl.canEdit = {script: true, board: false, plan: false};
    roWithUrl.link = {state: 'same', pending: 0, clashes: [], why: null, openUrl: 'https://desk.example/works/w_demo'};
    m = await makeMounted('board', roWithUrl);
    const roUrlBtnHidden = host.querySelector('.sf-ro .link')?.hidden ?? true;
    const roUrlText = host.querySelector('.sf-ro')?.innerText || '';
    m.abort();

    const roNoUrl = structuredClone(s);
    roNoUrl.page = 'board';
    roNoUrl.canEdit = {script: true, board: false, plan: false};
    roNoUrl.link = {state: 'waiting', pending: 0, clashes: [], why: 'away', openUrl: null};
    m = await makeMounted('board', roNoUrl);
    const roNoUrlBtnHidden = host.querySelector('.sf-ro .link')?.hidden ?? false;
    m.abort();

    // 7d) Item 5: board loaded with shots & no targets
    const boardLoaded = structuredClone(s);
    boardLoaded.page = 'board';
    boardLoaded.canEdit = {script: true, board: true, plan: true};
    boardLoaded.ai = {...boardLoaded.ai, targets: [], state: 'idle'};
    boardLoaded.board = {shots: [{id: 'sh_1', no: 1, text: '画面'}]};
    boardLoaded.refs = [{title: '参考一', url: 'https://example.com/1'}];
    m = await makeMounted('board', boardLoaded);
    const boardLoadedAig = host.querySelector('.aig')?.textContent.trim() || '';
    const boardLoadedDisabled = host.querySelector('[data-aigo]')?.disabled ?? true;
    const boardLoadedRefs = host.querySelector('[data-seeref]');
    const boardLoadedRefsHidden = boardLoadedRefs?.hidden ?? true;
    const boardLoadedRefsText = boardLoadedRefs?.textContent.trim() || '';
    const boardLoadedRefsChips = boardLoadedRefs?.querySelectorAll('.sees-stk > span').length ?? 0;
    const boardLoadedRefsAria = boardLoadedRefs?.getAttribute('aria-label') || '';
    m.abort();

    // 7e) Item 5/6: board empty with 0 refs (keep mounted for state-frame-empty shot)
    const boardEmpty = structuredClone(s);
    boardEmpty.page = 'board';
    boardEmpty.canEdit = {script: true, board: true, plan: true};
    boardEmpty.title = '还没有分镜的作品';
    boardEmpty.ai = {...boardEmpty.ai, targets: [], state: 'idle', payer: 'quota', via: 'Codex'};
    boardEmpty.board = {shots: []};
    boardEmpty.refs = [];
    boardEmpty.link = {state: 'local_only', pending: 0, clashes: [], why: null, openUrl: null};
    m = await makeMounted('board', boardEmpty);
    const emptyCheck = {
      aigText: host.querySelector('.aig')?.textContent.trim() || '',
      aiGoDisabled: host.querySelector('[data-aigo]')?.disabled ?? false,
      costIdle: host.querySelector('[data-cost="idle"]')?.textContent.trim() || '',
      seesHidden: host.querySelector('[data-seeref]')?.hidden ?? false,
      stepsHidden: host.querySelector('.steps')?.hidden ?? true,
    };
    return {
      knownTitleText, away0Text, grant0Text,
      roUrlBtnHidden, roUrlText, roNoUrlBtnHidden,
      boardLoadedAig, boardLoadedDisabled, boardLoadedRefsHidden, boardLoadedRefsText,
      boardLoadedRefsChips, boardLoadedRefsAria,
      emptyCheck,
    };
  }, fixture);
  assert.equal(r4Rest.knownTitleText, '已知片名');
  assert.ok(r4Rest.away0Text.includes('连不上策划台，现在看的是电脑上这份'), r4Rest.away0Text);
  assert.ok(!r4Rest.away0Text.includes('0 处改动'), r4Rest.away0Text);
  assert.ok(r4Rest.grant0Text.includes('还没在策划台允许，现在看的是电脑上这份'), r4Rest.grant0Text);
  assert.equal(r4Rest.roUrlBtnHidden, false, 'readOnly board with openUrl must show 去那边看');
  assert.ok(r4Rest.roUrlText.includes('去那边看'));
  assert.equal(r4Rest.roNoUrlBtnHidden, true, 'readOnly board without openUrl hides 去那边看');
  assert.equal(r4Rest.boardLoadedAig, '改分镜，AI 一键改好');
  assert.equal(r4Rest.boardLoadedDisabled, false);
  assert.equal(r4Rest.boardLoadedRefsHidden, false);
  assert.equal(r4Rest.boardLoadedRefsText, '1 样参考');
  assert.equal(r4Rest.boardLoadedRefsChips, 1);
  assert.equal(r4Rest.boardLoadedRefsAria, 'AI 会看 1 样参考：参考一');
  assert.equal(r4Rest.emptyCheck.aigText, '先有稿子，才能让 AI 改');
  assert.equal(r4Rest.emptyCheck.aiGoDisabled, true);
  assert.equal(r4Rest.emptyCheck.costIdle, '');
  assert.equal(r4Rest.emptyCheck.seesHidden, true);
  assert.equal(r4Rest.emptyCheck.stepsHidden, false);
  await emitShot('state-frame-empty', 1440, 900);

  // 8) U1 chat-dock geometry, scroll preservation, read-only roundtrip, and mobile invariance
  const waitRaf = async () => {
    await page.evaluate(() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))));
  };
  const rectsOverlap = (a, b) => !(a.bottom <= b.top + 0.5 || a.top >= b.bottom - 0.5 || a.right <= b.left + 0.5 || a.left >= b.right - 0.5);

  const longTalk = Array.from({length: 14}, (_, i) => ({
    who: i % 2 === 0 ? 'me' : 'ai',
    text: i % 2 === 0
      ? `第 ${i + 1} 句：把这一镜节奏再收紧一点，让开头更抓人。`
      : `第 ${i + 1} 句：好的，我把前面铺垫减掉半秒，留出停顿给字幕。`,
  }));

  const mountChatDock = async (withDock, talkList, canEditBoard = true) => {
    await page.evaluate(async ({fx, withDock, talkList, canEditBoard}) => {
      if (window.__u1Abort) window.__u1Abort();
      document.querySelectorAll('.sf-toast').forEach(t => t.remove());
      document.querySelectorAll('dialog.pickd').forEach(d => d.remove());
      const {mountFrame} = await import('/ui/scriptframe.js');
      const host = document.getElementById('desk-page');
      host.replaceChildren();
      const s = structuredClone(fx.scriptPage);
      s.page = 'board';
      s.canEdit = {script: true, board: canEditBoard, plan: false};
      s.board = {shots: [{id: 'sh_1', no: 1, text: '画面'}]};
      s.talk = {
        earlier: [
          {who: 'me', text: '之前说过的一句需求'},
          {who: 'ai', text: '好的，已经按之前那版处理了'},
        ],
        earlierLabel: '之前说过 1 句',
        now: structuredClone(talkList),
      };
      window.__u1Sheet = s;
      window.__deskHttpMock = async () => ({status: 200, json: {ok: true, data: structuredClone(window.__u1Sheet)}});
      const ctrl = new AbortController();
      const cleanups = [];
      window.__u1Abort = () => { ctrl.abort(); cleanups.forEach(fn => fn()); };
      const frame = await mountFrame({
        root: host, projectId: s.projectId, screen: 'board', signal: ctrl.signal,
        onDispose: fn => cleanups.push(fn), go: () => {},
        run: (op, args, opts) => window.__deskRun(op, args, {
          ...opts,
          signal: opts?.signal ? AbortSignal.any([ctrl.signal, opts.signal]) : ctrl.signal,
        }),
      }, {page: 'board'});
      // These measurements exercise the expanded board rail.
      host.querySelector('[data-aux]').click();
      window.__u1Frame = frame;
      frame.body.innerHTML = '<div class="mock-body ty-body" style="min-height:2400px;align-content:start">长分镜页占位</div>';
      if (withDock) {
        frame.dock.innerHTML = '<div class="mock-dock"><div><strong class="ty-row-title">有 2 处改法等你定</strong><p class="ty-note">用了以后，分镜第 2、3 镜也要跟着换</p></div><button type="button" class="btn">去看看</button></div>';
      } else {
        frame.dock.replaceChildren();
      }
    }, {fx: fixture, withDock, talkList, canEditBoard});
    await waitRaf();
  };

  const u1Report = {desktop: {}, expandedTop: {}, emptyDock: {}, narrow1280: null, longChat: null, roRoundtrip: null, mobile390: null, otherTabs: null};

  // 8a) 1594x884 and 1920x1065: long board page at top & bottom
  for (const [w, h] of [[1594, 884], [1920, 1065]]) {
    await page.setViewportSize({width: w, height: h});
    await mountChatDock(true, fixture.scriptPage.talk.now);
    const topGeo = await page.evaluate(() => {
      window.scrollTo(0, 0);
      const ai = document.querySelector('.auxp[data-auxp="ai"] .sf-ask .aitell').getBoundingClientRect();
      const dock = document.querySelector('.sf-dock-slot').getBoundingClientRect();
      const seg = document.querySelector('.aux > .seg3').getBoundingClientRect();
      const told = document.querySelector('.told3 > summary').getBoundingClientRect();
      const tries = document.querySelector('.sf-chat .tries').getBoundingClientRect();
      return {
        gap: Math.round((dock.top - ai.bottom) * 10) / 10,
        toldGap: Math.round((told.top - seg.bottom) * 10) / 10,
        triesToAiGap: Math.round((ai.top - tries.bottom) * 10) / 10,
        ai: {top: ai.top, bottom: ai.bottom, left: ai.left, right: ai.right},
        seg: {top: seg.top, bottom: seg.bottom, left: seg.left, right: seg.right},
        tries: {top: tries.top, bottom: tries.bottom, left: tries.left, right: tries.right},
      };
    });
    await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
    await waitRaf();
    const botGeo = await page.evaluate(() => {
      const ai = document.querySelector('.auxp[data-auxp="ai"] .sf-ask .aitell').getBoundingClientRect();
      const dock = document.querySelector('.sf-dock-slot').getBoundingClientRect();
      const seg = document.querySelector('.aux > .seg3').getBoundingClientRect();
      return {
        gap: Math.round((dock.top - ai.bottom) * 10) / 10,
        ai: {top: ai.top, bottom: ai.bottom, left: ai.left, right: ai.right},
        seg: {top: seg.top, bottom: seg.bottom, left: seg.left, right: seg.right},
      };
    });
    assert.ok(topGeo.toldGap >= 0 && topGeo.toldGap <= 24, `${w}x${h} top: 昨天说过 gap below tabs out of 0..24px: ${topGeo.toldGap}`);
    assert.ok(topGeo.triesToAiGap >= -0.5, `${w}x${h} top: tries bottom crosses aiBox top: ${topGeo.triesToAiGap}`);
    assert.ok(topGeo.gap >= 8 && topGeo.gap <= 40, `${w}x${h} top gap out of 8..40px: ${topGeo.gap}`);
    assert.ok(botGeo.gap >= 8 && botGeo.gap <= 40, `${w}x${h} bottom gap out of 8..40px: ${botGeo.gap}`);
    assert.equal(rectsOverlap(topGeo.ai, topGeo.seg), false, `${w}x${h} top: aiBox overlaps tabs`);
    assert.equal(rectsOverlap(botGeo.ai, botGeo.seg), false, `${w}x${h} bottom: aiBox overlaps tabs`);
    u1Report.desktop[`${w}x${h}`] = {topGap: topGeo.gap, bottomGap: botGeo.gap, toldGap: topGeo.toldGap, triesToAiGap: topGeo.triesToAiGap};

    // Long chat + expanded "昨天说过" at top: aiBox still 8..40px above dock and does not overlap tries
    await mountChatDock(true, longTalk);
    const expandedGeo = await page.evaluate(async () => {
      window.scrollTo(0, 0);
      document.querySelector('.told3').open = true;
      await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
      const ai = document.querySelector('.auxp[data-auxp="ai"] .sf-ask .aitell').getBoundingClientRect();
      const dock = document.querySelector('.sf-dock-slot').getBoundingClientRect();
      const tries = document.querySelector('.sf-chat .tries').getBoundingClientRect();
      return {
        gap: Math.round((dock.top - ai.bottom) * 10) / 10,
        triesToAiGap: Math.round((ai.top - tries.bottom) * 10) / 10,
        ai: {top: ai.top, bottom: ai.bottom, left: ai.left, right: ai.right},
        tries: {top: tries.top, bottom: tries.bottom, left: tries.left, right: tries.right},
      };
    });
    assert.ok(expandedGeo.gap >= 8 && expandedGeo.gap <= 40, `${w}x${h} expanded top gap out of 8..40px: ${expandedGeo.gap}`);
    assert.equal(rectsOverlap(expandedGeo.ai, expandedGeo.tries), false, `${w}x${h} expanded top: aiBox overlaps tries: ${JSON.stringify(expandedGeo)}`);
    assert.ok(expandedGeo.triesToAiGap >= -0.5, `${w}x${h} expanded top: tries bottom crosses aiBox top: ${expandedGeo.triesToAiGap}`);
    u1Report.expandedTop[`${w}x${h}`] = {gap: expandedGeo.gap, triesToAiGap: expandedGeo.triesToAiGap};

    // Empty dock: .sf-ask box bottom sits 14px above window bottom (while page has room to scroll)
    await mountChatDock(false, fixture.scriptPage.talk.now);
    const emptyGeo = await page.evaluate(() => {
      window.scrollTo(0, 0);
      const dock = document.querySelector('.sf-dock-slot');
      const aiEl = document.querySelector('.auxp[data-auxp="ai"] .sf-ask .aitell');
      const ai = aiEl.getBoundingClientRect();
      return {
        dockDisplay: getComputedStyle(dock).display,
        winBottomGap: Math.round((window.innerHeight - ai.bottom) * 10) / 10,
        askBottomCss: getComputedStyle(aiEl).bottom,
      };
    });
    assert.equal(emptyGeo.dockDisplay, 'none', `${w}x${h} empty dock must be display:none`);
    assert.equal(emptyGeo.askBottomCss, '14px', `${w}x${h} empty dock must stick ask box at bottom:14px`);
    assert.ok(Math.abs(emptyGeo.winBottomGap - 14) <= 2, `${w}x${h} empty dock input bottom gap expected ~14px, got ${emptyGeo.winBottomGap}`);
    u1Report.emptyDock[`${w}x${h}`] = emptyGeo;
  }

  // 8b) 1280x720: "之前说过" row must not overlap tabs at top or scrolled
  await page.setViewportSize({width: 1280, height: 720});
  await mountChatDock(true, longTalk);
  const check1280 = await page.evaluate(async () => {
    const measure = () => {
      const seg = document.querySelector('.aux > .seg3').getBoundingClientRect();
      const told = document.querySelector('.told3 > summary').getBoundingClientRect();
      return {
        seg: {top: seg.top, bottom: seg.bottom, left: seg.left, right: seg.right},
        told: {top: told.top, bottom: told.bottom, left: told.left, right: told.right},
      };
    };
    window.scrollTo(0, 0);
    await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
    const top = measure();
    window.scrollTo(0, 600);
    await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
    const mid = measure();
    window.scrollTo(0, document.documentElement.scrollHeight);
    await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
    const bot = measure();
    return {top, mid, bot};
  });
  for (const pos of ['top', 'mid', 'bot']) {
    assert.equal(rectsOverlap(check1280[pos].told, check1280[pos].seg), false, `1280x720 ${pos}: 之前说过 overlaps tabs: ${JSON.stringify(check1280[pos])}`);
  }
  assert.ok(check1280.top.told.top >= check1280.top.seg.bottom - 0.5, `1280x720 top: 之前说过 must sit below tabs: ${JSON.stringify(check1280.top)}`);
  u1Report.narrow1280 = {
    topClearance: Math.round((check1280.top.told.top - check1280.top.seg.bottom) * 10) / 10,
    midClearance: Math.round((check1280.mid.told.top - check1280.mid.seg.bottom) * 10) / 10,
    botClearance: Math.round((check1280.bot.told.top - check1280.bot.seg.bottom) * 10) / 10,
  };

  // 8c) Long chat (14 turns): internal scroll, opens at bottom, unchanged refresh keeps user scroll, new turn scrolls to bottom
  await page.setViewportSize({width: 1594, height: 884});
  await mountChatDock(true, longTalk);
  const longChatRes = await page.evaluate(async () => {
    const talk = document.querySelector('.sf-chat > .talk');
    const open = {
      scrollHeight: talk.scrollHeight,
      clientHeight: talk.clientHeight,
      scrollTop: talk.scrollTop,
      gapFromBottom: talk.scrollHeight - talk.clientHeight - talk.scrollTop,
    };
    talk.scrollTop = 24;
    const scrolledTo = talk.scrollTop;
    await window.__u1Frame.refresh();
    const afterSameRefresh = talk.scrollTop;
    window.__u1Sheet = {
      ...window.__u1Sheet,
      talk: {
        ...window.__u1Sheet.talk,
        now: [...window.__u1Sheet.talk.now, {who: 'ai', text: '新来的一条回复，应该自动滚到最底。'}],
      },
    };
    await window.__u1Frame.refresh();
    const afterNewTurnGap = talk.scrollHeight - talk.clientHeight - talk.scrollTop;
    return {open, scrolledTo, afterSameRefresh, afterNewTurnGap};
  });
  assert.ok(longChatRes.open.scrollHeight > longChatRes.open.clientHeight, `long chat must scroll internally: ${JSON.stringify(longChatRes.open)}`);
  assert.ok(longChatRes.open.gapFromBottom <= 2, `long chat must open at bottom: ${JSON.stringify(longChatRes.open)}`);
  assert.equal(longChatRes.afterSameRefresh, longChatRes.scrolledTo, `unchanged refresh must preserve scrollTop: ${JSON.stringify(longChatRes)}`);
  assert.ok(longChatRes.afterNewTurnGap <= 2, `new turn must scroll to bottom: ${JSON.stringify(longChatRes)}`);
  u1Report.longChat = longChatRes;

  // 8d) Read-only -> editable roundtrip: roBox sticks to bottom while chat stays on top; aiBox returns inside .sf-ask with draft preserved and roBox takes 0 space
  const roRoundtrip = await page.evaluate(async () => {
    window.scrollTo(0, 0);
    const ta = document.querySelector('.aitell textarea');
    ta.value = '切只读再回来也不丢的草稿';
    ta.dispatchEvent(new Event('input', {bubbles: true}));
    window.__u1Sheet = {...window.__u1Sheet, canEdit: {script: true, board: false, plan: false}};
    await window.__u1Frame.refresh();
    await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
    const roEl = document.querySelector('.sf-ro');
    const roRect = roEl.getBoundingClientRect();
    const chatRect = document.querySelector('.sf-chat').getBoundingClientRect();
    const dockRect = document.querySelector('.sf-dock-slot').getBoundingClientRect();
    const duringRo = {
      hasAiBox: Boolean(document.querySelector('.aitell')),
      roVisible: !roEl.hidden,
      roInsideAsk: roEl.parentElement?.classList.contains('sf-ask') || false,
      roGap: Math.round((dockRect.top - roRect.bottom) * 10) / 10,
      chatAboveRo: chatRect.bottom <= roRect.top + 0.5,
    };
    window.__u1Sheet = {...window.__u1Sheet, canEdit: {script: true, board: true, plan: false}};
    await window.__u1Frame.refresh();
    await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
    const aiBox = document.querySelector('.aitell');
    const ask = document.querySelector('.sf-ask');
    const aiRect = aiBox.getBoundingClientRect();
    const roAfter = document.querySelector('.sf-ro');
    const roAfterRect = roAfter.getBoundingClientRect();
    const dockAfter = document.querySelector('.sf-dock-slot').getBoundingClientRect();
    return {
      duringRo,
      aiReturned: Boolean(aiBox),
      insideAsk: Boolean(aiBox && ask && aiBox.parentElement === ask),
      aiGap: Math.round((dockAfter.top - aiRect.bottom) * 10) / 10,
      roHidden: Boolean(roAfter?.hidden),
      roDisplay: getComputedStyle(roAfter).display,
      roHeight: roAfterRect.height,
      draft: document.querySelector('.aitell textarea')?.value || '',
    };
  });
  assert.equal(roRoundtrip.duringRo.hasAiBox, false, 'read-only must detach aiBox');
  assert.equal(roRoundtrip.duringRo.roVisible, true, 'read-only must show .sf-ro');
  assert.equal(roRoundtrip.duringRo.roInsideAsk, true, 'read-only box must live inside .sf-ask');
  assert.ok(roRoundtrip.duringRo.roGap >= 8 && roRoundtrip.duringRo.roGap <= 40, `read-only box gap out of 8..40px: ${roRoundtrip.duringRo.roGap}`);
  assert.equal(roRoundtrip.duringRo.chatAboveRo, true, 'chat must stay above read-only box');
  assert.equal(roRoundtrip.aiReturned, true, 'editable must restore aiBox');
  assert.equal(roRoundtrip.insideAsk, true, 'restored aiBox must live inside .sf-ask');
  assert.ok(roRoundtrip.aiGap >= 8 && roRoundtrip.aiGap <= 40, `restored aiBox gap out of 8..40px: ${roRoundtrip.aiGap}`);
  assert.equal(roRoundtrip.roHidden, true, 'editable must hide .sf-ro');
  assert.equal(roRoundtrip.roDisplay, 'none', 'hidden .sf-ro must be display:none');
  assert.equal(roRoundtrip.roHeight, 0, 'hidden .sf-ro must take 0 height');
  assert.equal(roRoundtrip.draft, '切只读再回来也不丢的草稿', 'draft must survive read-only roundtrip');
  u1Report.roRoundtrip = roRoundtrip;

  // 8e) .sb.off still hides aux; ver/ref tabs remain top-aligned
  const otherTabs = await page.evaluate(async () => {
    document.querySelector('[data-auxtab="ver"]').click();
    await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
    const seg = document.querySelector('.aux > .seg3').getBoundingClientRect();
    const ver = document.querySelector('.auxp[data-auxp="ver"]');
    const verRect = ver.getBoundingClientRect();
    const verFirst = ver.firstElementChild?.getBoundingClientRect();
    const verGrow = getComputedStyle(ver).flexGrow;
    document.querySelector('[data-auxtab="ref"]').click();
    await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
    const ref = document.querySelector('.auxp[data-auxp="ref"]');
    const refGrow = getComputedStyle(ref).flexGrow;
    document.querySelector('[data-auxtab="ai"]').click();
    document.querySelector('[data-aux]').click();
    const auxDisplayWhenOff = getComputedStyle(document.querySelector('.aux')).display;
    document.querySelector('[data-aux]').click();
    return {
      verTopDelta: Math.round((verRect.top - seg.bottom) * 10) / 10,
      verFirstDelta: verFirst ? Math.round((verFirst.top - verRect.top) * 10) / 10 : null,
      verGrow,
      refGrow,
      auxDisplayWhenOff,
    };
  });
  assert.equal(otherTabs.verGrow, '0', 'ver tab must not stretch');
  assert.equal(otherTabs.refGrow, '0', 'ref tab must not stretch');
  assert.ok(Math.abs(otherTabs.verTopDelta - 14) <= 1, `ver tab must start 14px below tabs, got ${otherTabs.verTopDelta}`);
  assert.equal(otherTabs.auxDisplayWhenOff, 'none', '.sb.off must hide .aux on desktop');
  u1Report.otherTabs = otherTabs;

  // 8f) 390x844: no desktop chat-dock styles applied, aux position & height match plain flow
  await page.setViewportSize({width: 390, height: 844});
  await mountChatDock(true, fixture.scriptPage.talk.now);
  const mobile390 = await page.evaluate(() => {
    window.scrollTo(0, 0);
    const aux = document.querySelector('.aux');
    const seg = document.querySelector('.aux > .seg3');
    const auxp = document.querySelector('.auxp[data-auxp="ai"]');
    const chat = document.querySelector('.sf-chat');
    const ask = document.querySelector('.sf-ask');
    const ai = document.querySelector('.sf-ask .aitell');
    const talk = document.querySelector('.sf-chat > .talk');
    const auxRect = aux.getBoundingClientRect();
    const segRect = seg.getBoundingClientRect();
    const chatRect = chat.getBoundingClientRect();
    const askRect = ask.getBoundingClientRect();
    return {
      auxDisplay: getComputedStyle(aux).display,
      segPosition: getComputedStyle(seg).position,
      auxpDisplay: getComputedStyle(auxp).display,
      chatPosition: getComputedStyle(chat).position,
      chatMarginTop: getComputedStyle(chat).marginTop,
      askDisplay: getComputedStyle(ask).display,
      aiPosition: getComputedStyle(ai).position,
      aiMarginTop: getComputedStyle(ai).marginTop,
      talkMaxHeight: getComputedStyle(talk).maxHeight,
      talkOverflowY: getComputedStyle(talk).overflowY,
      chatToAskGap: Math.round(askRect.top - chatRect.bottom),
      auxRect: {top: Math.round(auxRect.top), left: Math.round(auxRect.left), height: Math.round(auxRect.height)},
      expectedHeight: Math.round(segRect.height + 14 + (askRect.bottom - chatRect.top) + 4 + 16),
    };
  });
  assert.equal(mobile390.auxDisplay, 'block', `390px aux must stay block: ${JSON.stringify(mobile390)}`);
  assert.equal(mobile390.segPosition, 'static', `390px seg3 must stay static: ${JSON.stringify(mobile390)}`);
  assert.equal(mobile390.auxpDisplay, 'block', `390px auxp must stay block: ${JSON.stringify(mobile390)}`);
  assert.equal(mobile390.chatPosition, 'static', `390px sf-chat must stay static: ${JSON.stringify(mobile390)}`);
  assert.equal(mobile390.chatMarginTop, '0px', `390px sf-chat must have 0px margin-top: ${JSON.stringify(mobile390)}`);
  assert.equal(mobile390.askDisplay, 'block', `390px sf-ask must stay block: ${JSON.stringify(mobile390)}`);
  assert.equal(mobile390.aiPosition, 'static', `390px aiBox must stay static: ${JSON.stringify(mobile390)}`);
  assert.equal(mobile390.aiMarginTop, '0px', `390px aiBox must have 0px margin-top: ${JSON.stringify(mobile390)}`);
  assert.equal(mobile390.talkMaxHeight, 'none', `390px talk must have no max-height: ${JSON.stringify(mobile390)}`);
  assert.equal(mobile390.talkOverflowY, 'visible', `390px talk must have overflow-y: visible: ${JSON.stringify(mobile390)}`);
  assert.equal(mobile390.chatToAskGap, 12, `390px .tries margin-bottom must collapse to 12px gap: ${JSON.stringify(mobile390)}`);
  assert.ok(Math.abs(mobile390.auxRect.height - mobile390.expectedHeight) <= 1, `390px aux height must match plain wrapped flow: ${JSON.stringify(mobile390)}`);
  u1Report.mobile390 = mobile390;

  await page.evaluate(() => { if (window.__u1Abort) window.__u1Abort(); });

  console.log('REPORT ' + JSON.stringify({errors, checks, pollCheck, mobCheck, statePreserve, r2FrameCheck, r4FrameCheck, r4Rest, u1Report}));
} finally {
  await browser.close();
}
"""

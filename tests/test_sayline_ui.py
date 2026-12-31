"""F28 tests for shared sayline.js component, AI color tokens, 1592/1520 width cap, and 5 states."""
import base64
import json
from pathlib import Path
import re
import subprocess

from scripts.atomic_write import atomic_write_bytes

ROOT = Path(__file__).resolve().parents[1]
STYLES = ROOT / 'studio/static/styles.css'
SAYLINE = ROOT / 'studio/static/ui/sayline.js'

EXPECTED_AI_TOKENS = {
    '--ai-violet': '#5b249f',
    '--ai-rose': '#8c216f',
    '--ai-indigo': '#2f4fa9',
    '--ai-lilac': '#dfc9ff',
    '--ai-pink': '#f6c9e4',
    '--ai-blue': '#cbdcff',
    '--ai-ink': '#3d1d68',
}


def test_styles_ai_tokens_width_and_rules():
    css = STYLES.read_text(encoding='utf-8')
    assert SAYLINE.exists()

    # Exact 7 AI tokens from palette.css in :root
    root_match = re.search(r':root\{([^}]*)\}', css)
    assert root_match, 'missing :root block'
    root_body = root_match.group(1)
    for token, value in EXPECTED_AI_TOKENS.items():
        assert f'{token}:{value}' in root_body, f'missing {token}:{value} in :root'

    # 1592 outer / 1520 content (36px side padding) scoped to .page / #desk-page only (must not narrow legacy .screen)
    assert '#desk-page{width:100%;max-width:1592px;margin:0 auto;padding:28px 36px 48px}' in css
    assert '.page{width:100%;max-width:1592px;margin:0 auto;padding:28px 36px 48px}' in css
    assert '.main>.screen' not in css, 'must not apply 1592 cap/padding to legacy .main>.screen'

    # New sayline section checks: no hardcoded colors, no raw px font-size, hover inside @media (hover:hover)
    marker = '/* Shared sayline component'
    assert marker in css
    tail = css.split(marker, 1)[1]
    assert not re.search(r'#[0-9a-fA-F]{3,8}\b', tail), 'hardcoded hex color in sayline CSS'
    assert not re.search(r'\brgba?\(', tail), 'hardcoded rgb/rgba color in sayline CSS'
    assert not re.search(r'font-size:\s*\d', tail), 'hardcoded font-size in sayline CSS'

    # Every :hover in sayline CSS must appear inside @media (hover:hover)
    without_hover_media = re.sub(r'@media\s*\(hover:\s*hover\)\s*\{(?:[^{}]|\{[^{}]*\})*\}', '', tail)
    assert ':hover' not in without_hover_media, 'found :hover outside @media (hover:hover) in sayline CSS'


def test_sayline_browser_interactions_and_captures():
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

    out = Path.home() / '.photo-content-os/evidence/pdesk-r7-f28'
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
    required_shots = {
        'inbox-said-pc-cut',
        'inbox-said-m-cut',
        'inbox-put-said-pc-cut',
        'inbox-put-said-m-cut',
        'inbox-one-said-pc-cut',
        'inbox-one-said-m-cut',
        'library-tags-said-pc-cut',
        'library-tags-said-m-cut',
        'sayline-wide-1710',
        'sayline-states-1440',
        'sayline-states-390',
    }
    assert required_shots.issubset(set(saved)), f'missing shots: {required_shots - set(saved)}'


BROWSER = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';

const [module, executable] = process.argv.slice(2);
const {chromium} = await import(module);
const browser = await chromium.launch({executablePath: executable || undefined});
const origin = 'http://127.0.0.1:8765';
const root = process.cwd();

const MIME = {
  '.css': 'text/css; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.html': 'text/html; charset=utf-8',
};

try {
  const page = await browser.newPage({reducedMotion: 'reduce', deviceScaleFactor: 1});
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  page.on('console', msg => { if (msg.type() === 'error') errors.push(msg.text()); });
  page.setDefaultTimeout(7000);

  await page.route(`${origin}/**`, async route => {
    const url = new URL(route.request().url());
    const p = url.pathname;
    if (p === '/') {
      return route.fulfill({
        status: 200,
        contentType: MIME['.html'],
        body: `<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>sayline test</title>
  <link rel="stylesheet" href="/typography-tokens.css">
  <link rel="stylesheet" href="/styles.css">
  <style>
    body{background:var(--bg);margin:0}
    .bp{display:grid;gap:16px}
    .dock{position:sticky;bottom:14px;z-index:5;display:flex;align-items:center;gap:8px;padding:10px 12px 10px 20px;border-radius:16px;background:var(--panel);box-shadow:var(--shadow-float),inset 0 0 0 1px var(--rule)}
    .dock>div{flex:1;min-width:0}
    .dock .btn{min-height:42px}
    .dock .btn.pri{background:var(--ac-soft);border-color:var(--ac-soft);color:var(--on-ac)}
    .panel-440{max-width:440px;background:var(--panel);padding:20px 24px;border-radius:16px}
    .states-grid{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:10px}
    @media(max-width:860px){.states-grid{grid-template-columns:minmax(0,1fr)}}
  </style>
</head>
<body>
  <main class="page" id="stage"></main>
</body>
</html>`,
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

  const emitClip = async (name, locator) => {
    const buf = await locator.screenshot();
    console.log(`PNG ${name} ${buf.toString('base64')}`);
  };
  const emitPage = async (name) => {
    const buf = await page.screenshot({fullPage: true});
    console.log(`PNG ${name} ${buf.toString('base64')}`);
  };

  await page.setViewportSize({width: 1440, height: 900});
  await page.goto(`${origin}/`);

  // 1) Mount scope=ask with dock & verify IME, Shift+Enter, auto-grow, dock lock, manual edit, cancel, confirm, undo
  await page.evaluate(async () => {
    const {mountSayline} = await import('/ui/sayline.js');
    const host = document.createElement('div');
    document.body.append(host);
    const ctrl = mountSayline(host, {
      scope: 'one',
      splitForm: {fields: [{key:'place', name:'地点', was:''}, {key:'event', name:'事件', was:''}], action:'就这样'},
      onTell: async text => {
        if (text === '失败') throw new Error('暂时读不到');
        return {fields: [{key:'event', to:text}]};
      },
    });
    window.splitCtrl = ctrl;
  });
  const splitBox = page.locator('.split-form');
  assert.ok(await splitBox.locator('[data-saygo]').isDisabled());
  assert.ok(await splitBox.locator('[data-aiform]').isHidden());
  await splitBox.locator('[data-saytext]').fill('失败');
  await splitBox.locator('[data-saygo]').click();
  await splitBox.getByText('自己填', {exact:true}).waitFor();
  assert.equal(await splitBox.locator('[data-saytext]').inputValue(), '失败');
  await splitBox.locator('[data-saytext]').fill('骑行');
  await splitBox.locator('[data-saygo]').click();
  await splitBox.locator('[data-key=place] input').fill('湖边');
  await splitBox.locator('[data-saytext]').fill('修车');
  await splitBox.locator('[data-saygo]').click();
  assert.equal(await splitBox.locator('[data-key=place] input').inputValue(), '湖边');
  assert.equal(await splitBox.locator('[data-key=event] input').inputValue(), '修车');
  assert.match(await splitBox.innerText(), /保留了你改的地点/);
  await page.evaluate(() => {
    const host = window.splitCtrl.el.parentNode;
    window.splitCtrl.destroy();
    host.remove();
  });

  const askResult = await page.evaluate(async () => {
    const {mountSayline} = await import('/ui/sayline.js');
    const stage = document.getElementById('stage');
    stage.innerHTML = `<div class="bp" id="bp-ask">
      <div id="mount-ask"></div>
      <div class="dock"><div><strong class="ty-row-title">这一批可以认了</strong><p class="ty-note">还有 4 件等你确认</p></div><button type="button" class="btn">先保存</button><button type="button" class="btn pri">认下并继续</button></div>
    </div>`;
    let tellCalls = 0;
    let undoCalls = [];
    let applyCalls = [];
    const ctrl = mountSayline(document.getElementById('mount-ask'), {
      scope: 'ask',
      sticky: true,
      onTell: async text => {
        tellCalls += 1;
        return {
          fields: [
            {key: '1', name: '① 是什么', kind: 'text', value: '隧道口', was: '', guess: '林间路'},
            {key: '5', name: '⑤ 5 月 9 日在哪', kind: 'select', value: '老城区', was: '', guess: '先不写', options: ['老城区', '先不写']},
            {key: '8', name: '⑧ 微信那 5 张哪天拍的', kind: 'select', value: '5 月 16 日', was: '', guess: '不写日期', options: ['5 月 16 日', '不写日期']},
            {key: 'rest', name: '其余几个', kind: 'fixed', value: '按虚线那个来', was: '按虚线那个来'},
          ],
        };
      },
      onApply: async changes => {
        applyCalls.push(changes);
        return {undoToken: 'tok-ask-1'};
      },
      onUndo: async token => {
        undoCalls.push(token);
      },
    });
    window.__ask = {ctrl, getTellCalls: () => tellCalls, undoCalls, applyCalls};

    // IME composition Enter must NOT submit
    const ta = ctrl.textarea;
    ta.value = '1 是隧道口，5 在老城区，8 是 16 日拍的，其余都对';
    const baseHeight = ta.getBoundingClientRect().height;
    ta.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', isComposing: true, bubbles: true, cancelable: true}));
    await new Promise(r => setTimeout(r, 30));
    const afterIme = tellCalls;

    // Shift+Enter must NOT submit, and multiline text must grow textarea height
    ta.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', shiftKey: true, bubbles: true, cancelable: true}));
    ta.value = ta.value + '\n第二行说明';
    ta.dispatchEvent(new Event('input', {bubbles: true}));
    const grownHeight = ta.getBoundingClientRect().height;
    const afterShiftEnter = tellCalls;

    // Reset to single line for clean screenshot & normal Enter submit
    ta.value = '1 是隧道口，5 在老城区，8 是 16 日拍的，其余都对';
    ta.dispatchEvent(new Event('input', {bubbles: true}));
    ta.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true, cancelable: true}));
    await new Promise(r => setTimeout(r, 50));

    const posWhileOpen = getComputedStyle(ctrl.el).position;
    const dockWait = document.querySelector('.dock [data-sayline-wait]').textContent;
    const dockDisabled = [...document.querySelectorAll('.dock button')].every(b => b.disabled);
    const isVisible = el => el.offsetParent !== null && !el.hidden && getComputedStyle(el).visibility !== 'hidden';
    const visibleBtns = [...ctrl.el.querySelectorAll('button')].filter(isVisible);
    const btnHeights = visibleBtns.map(b => Math.round(b.getBoundingClientRect().height));
    const overflow = document.documentElement.scrollWidth > window.innerWidth;
    return {afterIme, afterShiftEnter, tellCalls, baseHeight, grownHeight, posWhileOpen, dockWait, dockDisabled, btnHeights, overflow};
  });

  assert.equal(askResult.afterIme, 0, 'IME Enter must not submit');
  assert.equal(askResult.afterShiftEnter, 0, 'Shift+Enter must not submit');
  assert.equal(askResult.tellCalls, 1, 'plain Enter must submit once');
  assert.ok(askResult.grownHeight > askResult.baseHeight, `textarea should auto-grow: ${askResult.baseHeight} -> ${askResult.grownHeight}`);
  assert.equal(askResult.posWhileOpen, 'relative', 'expanded sayline must not be sticky');
  assert.equal(askResult.dockWait, '先确认上面这 4 处');
  assert.equal(askResult.dockDisabled, true, 'dock buttons must be disabled while form is open');
  assert.equal(askResult.overflow, false, 'no overflow at 1440');
  assert.ok(askResult.btnHeights.length > 0 && askResult.btnHeights.every(h => h >= 40), `buttons must be >=40px: ${askResult.btnHeights}`);

  // Screenshot: inbox-said-pc-cut (1440)
  await emitClip('inbox-said-pc-cut', page.locator('[data-sayline=ask]'));

  // Wide 1710 check + screenshot
  await page.setViewportSize({width: 1710, height: 1050});
  const wideCheck = await page.evaluate(() => {
    const pageEl = document.querySelector('.page');
    const rect = pageEl.getBoundingClientRect();
    const cs = getComputedStyle(pageEl);
    const contentWidth = rect.width - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
    return {
      outerWidth: Math.round(rect.width),
      padLeft: parseFloat(cs.paddingLeft),
      padRight: parseFloat(cs.paddingRight),
      contentWidth: Math.round(contentWidth),
      overflow: document.documentElement.scrollWidth > window.innerWidth,
    };
  });
  assert.equal(wideCheck.outerWidth, 1592);
  assert.equal(wideCheck.contentWidth, 1520);
  assert.equal(wideCheck.padLeft, 36);
  assert.equal(wideCheck.padRight, 36);
  assert.equal(wideCheck.overflow, false);
  await emitPage('sayline-wide-1710');

  // Mobile 390 check + screenshot: inbox-said-m-cut
  await page.setViewportSize({width: 390, height: 844});
  const mobileAsk = await page.evaluate(() => {
    const el = document.querySelector('[data-sayline=ask]');
    const ta = el.querySelector('textarea');
    const isVisible = node => node.offsetParent !== null && !node.hidden && getComputedStyle(node).visibility !== 'hidden';
    const visibleBtns = [...el.querySelectorAll('button')].filter(isVisible);
    const btnHeights = visibleBtns.map(b => Math.round(b.getBoundingClientRect().height));
    const goBtn = el.querySelector('[data-saygo]');
    const goSvg = goBtn.querySelector('svg');
    const goSpan = goBtn.querySelector('span');
    const goStyle = getComputedStyle(goBtn);
    const iconRect = goSvg.getBoundingClientRect();
    const btnRect = goBtn.getBoundingClientRect();
    const iconCentered = Math.abs((iconRect.left + iconRect.width / 2) - (btnRect.left + btnRect.width / 2)) <= 2
      && Math.abs((iconRect.top + iconRect.height / 2) - (btnRect.top + btnRect.height / 2)) <= 2;
    const spanVisible = goSpan && getComputedStyle(goSpan).display !== 'none';
    const sameRowAligned = !spanVisible || (() => {
      const spanRect = goSpan.getBoundingClientRect();
      return Math.abs((iconRect.top + iconRect.height / 2) - (spanRect.top + spanRect.height / 2)) <= 2;
    })();
    return {
      taFontSize: getComputedStyle(ta).fontSize,
      overflow: document.documentElement.scrollWidth > window.innerWidth,
      btnHeights,
      goDisplay: goStyle.display,
      spanVisible,
      iconCentered,
      sameRowAligned,
    };
  });
  assert.equal(mobileAsk.taFontSize, '17px', '390px textarea must be 17px to prevent auto-zoom');
  assert.equal(mobileAsk.overflow, false, 'no overflow at 390');
  assert.ok(mobileAsk.btnHeights.length > 0 && mobileAsk.btnHeights.every(h => h >= 40), `390px buttons must be >=40px: ${mobileAsk.btnHeights}`);
  assert.ok(['flex', 'inline-flex'].includes(mobileAsk.goDisplay), `expected flex/inline-flex, got ${mobileAsk.goDisplay}`);
  assert.equal(mobileAsk.spanVisible ? mobileAsk.sameRowAligned : mobileAsk.iconCentered, true, 'mobile button icon/text must be centered on one row');
  await emitClip('inbox-said-m-cut', page.locator('[data-sayline=ask]'));

  // Test remove fixed row, manual edit -> 你改的, cancel preserves text, confirm clears & shows plain heard bar, undo restores text
  await page.setViewportSize({width: 1440, height: 900});
  const editFlow = await page.evaluate(async () => {
    const {ctrl, undoCalls, applyCalls} = window.__ask;
    // Remove fixed row ("先不认")
    ctrl.el.querySelector('[data-airm]').click();
    const afterRm = document.querySelector('.dock [data-sayline-wait]').textContent;
    const nAfterRm = ctrl.el.querySelector('[data-ain]').textContent;

    // Manual edit first text input -> switches from AI 已填 to 你改的
    const firstInput = ctrl.el.querySelector('.air input[type=text]');
    firstInput.value = '山洞口';
    firstInput.dispatchEvent(new Event('input', {bubbles: true}));
    const firstRow = firstInput.closest('.air');
    const tagHidden = firstRow.querySelector('.aitag').hidden;
    const descText = firstRow.querySelector('[data-air-desc]').textContent;

    // Click 不改了 -> form folds, dock unlocks, text stays!
    ctrl.el.querySelector('[data-aino]').click();
    const textAfterCancel = ctrl.textarea.value;
    const dockEnabledAfterCancel = [...document.querySelectorAll('.dock button')].every(b => !b.disabled);
    const waitHiddenAfterCancel = document.querySelector('.dock [data-sayline-wait]').hidden;

    // Re-open & confirm -> clears textarea, shows heard bar with plain color (no gradient bg)
    await ctrl.submit();
    ctrl.el.querySelector('[data-aiyes]').click();
    await new Promise(r => setTimeout(r, 40));
    const textAfterConfirm = ctrl.textarea.value;
    const heard = ctrl.el.querySelector('[data-heard]');
    const heardHidden = heard.hidden;
    const heardText = heard.querySelector('[role=status]').textContent;
    const heardBg = getComputedStyle(heard).backgroundImage;
    const rootDone = ctrl.el.classList.contains('done');
    const rootBgWhenDone = getComputedStyle(ctrl.el).backgroundImage;
    const dockEnabledAfterConfirm = [...document.querySelectorAll('.dock button')].every(b => !b.disabled);

    // Click 撤回 -> restores original text & calls onUndo
    ctrl.el.querySelector('[data-sayback]').click();
    await new Promise(r => setTimeout(r, 40));
    const textAfterUndo = ctrl.textarea.value;
    const heardHiddenAfterUndo = heard.hidden;
    const rootDoneAfterUndo = ctrl.el.classList.contains('done');
    return {
      afterRm, nAfterRm, tagHidden, descText,
      textAfterCancel, dockEnabledAfterCancel, waitHiddenAfterCancel,
      textAfterConfirm, heardHidden, heardText, heardBg, rootDone, rootBgWhenDone, dockEnabledAfterConfirm,
      textAfterUndo, heardHiddenAfterUndo, rootDoneAfterUndo, undoCalls, applyCount: applyCalls.length,
    };
  });
  assert.equal(editFlow.afterRm, '先确认上面这 3 处');
  assert.equal(editFlow.nAfterRm, '3');
  assert.equal(editFlow.tagHidden, true);
  assert.equal(editFlow.descText, '你改的');
  assert.equal(editFlow.textAfterCancel, '1 是隧道口，5 在老城区，8 是 16 日拍的，其余都对');
  assert.equal(editFlow.dockEnabledAfterCancel, true);
  assert.equal(editFlow.waitHiddenAfterCancel, true);
  assert.equal(editFlow.textAfterConfirm, '');
  assert.equal(editFlow.heardHidden, false);
  assert.ok(editFlow.heardText.startsWith('改好了 4 处：'));
  assert.equal(editFlow.heardBg, 'none', 'heard bar must not have AI gradient');
  assert.equal(editFlow.rootDone, true, 'completed sayline must drop 3-color border');
  assert.equal(editFlow.rootBgWhenDone, 'none', 'completed sayline must have no gradient border');
  assert.equal(editFlow.dockEnabledAfterConfirm, true);
  assert.equal(editFlow.textAfterUndo, '1 是隧道口，5 在老城区，8 是 16 日拍的，其余都对');
  assert.equal(editFlow.heardHiddenAfterUndo, true);
  assert.equal(editFlow.rootDoneAfterUndo, false, 'undo must restore AI 3-color border');
  assert.deepEqual(editFlow.undoCalls, ['tok-ask-1']);
  assert.equal(editFlow.applyCount, 1);

  // 2) scope=put captures (pc + mobile)
  await page.evaluate(async () => {
    const {mountSayline} = await import('/ui/sayline.js');
    const stage = document.getElementById('stage');
    stage.innerHTML = '<div id="mount-put"></div>';
    const ctrl = mountSayline(document.getElementById('mount-put'), {
      scope: 'put',
      initialText: '湖边那批在东湖拍的，还有我表妹',
      onTell: async () => ({
        fields: [
          {key: 'b1place', name: '湖边那批 · 地点', kind: 'text', value: '东湖', was: '湖边'},
          {key: 'b1memo', name: '湖边那批 · 备注', kind: 'text', value: '推车的是表弟，正脸先别公开，还有我表妹', was: '', memo: true},
        ],
      }),
    });
    await ctrl.submit();
  });
  await page.setViewportSize({width: 1440, height: 900});
  await emitClip('inbox-put-said-pc-cut', page.locator('[data-sayline=put]'));
  await page.setViewportSize({width: 390, height: 844});
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true);
  await emitClip('inbox-put-said-m-cut', page.locator('[data-sayline=put]'));

  // 3) scope=one captures inside 440px panel (pc + mobile)
  await page.evaluate(async () => {
    const {mountSayline} = await import('/ui/sayline.js');
    const stage = document.getElementById('stage');
    stage.innerHTML = '<div class="panel-440" id="mount-one"></div>';
    const ctrl = mountSayline(document.getElementById('mount-one'), {
      scope: 'one',
      initialText: '是隧道口，放进铁路，加上夜景',
      onTell: async () => ({
        fields: [
          {key: 'place', name: '地点或活动', kind: 'text', value: '山路', was: '山路', show: true},
          {key: 'what', name: '画面是什么', kind: 'text', value: '隧道口', was: '林间路'},
          {key: 'scene', name: '放进哪个场景', kind: 'select', value: '04 铁路', was: '02 山路', options: ['02 山路', '03 湖边', '04 铁路', '人像']},
          {key: 'tags', name: '标签', kind: 'text', value: '空镜、树林、公路、逆光、夜景', was: '空镜、树林、公路、逆光'},
        ],
      }),
    });
    await ctrl.submit();
  });
  await page.setViewportSize({width: 1440, height: 900});
  await emitClip('inbox-one-said-pc-cut', page.locator('[data-sayline=one]'));
  await page.setViewportSize({width: 390, height: 844});
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true);
  await emitClip('inbox-one-said-m-cut', page.locator('[data-sayline=one]'));

  // 4) scope=tags chips undo + N=0 disable + captures
  const tagsResult = await page.evaluate(async () => {
    const {mountSayline} = await import('/ui/sayline.js');
    const stage = document.getElementById('stage');
    stage.innerHTML = '<div class="panel-440" id="mount-tags"></div>';
    const ctrl = mountSayline(document.getElementById('mount-tags'), {
      scope: 'tags',
      initialText: '加上下雨，去掉人物',
      onTell: async () => ({
        fields: [
          {
            key: 'tags',
            name: '标签',
            chips: true,
            was: ['人物', '背影', '逆光', '山', '开场'],
            value: ['背影', '逆光', '山', '开场', '下雨'],
          },
        ],
      }),
    });
    await ctrl.submit();
    window.__tags = ctrl;
    return {
      initialN: ctrl.el.querySelector('[data-ain]').textContent,
      initialDisabled: ctrl.el.querySelector('[data-aiyes]').disabled,
    };
  });
  assert.equal(tagsResult.initialN, '2');
  assert.equal(tagsResult.initialDisabled, false);
  await page.setViewportSize({width: 1440, height: 900});
  await emitClip('library-tags-said-pc-cut', page.locator('[data-sayline=tags]'));
  await page.setViewportSize({width: 390, height: 844});
  await emitClip('library-tags-said-m-cut', page.locator('[data-sayline=tags]'));

  const chipUndo = await page.evaluate(() => {
    const ctrl = window.__tags;
    const chips = [...ctrl.el.querySelectorAll('[data-aichip]')];
    const rain = chips.find(b => b.textContent === '下雨');
    const person = chips.find(b => b.textContent === '人物');
    rain.click();
    const afterOne = {
      n: ctrl.el.querySelector('[data-ain]').textContent,
      desc: ctrl.el.querySelector('[data-air-desc]').textContent,
      tagHidden: ctrl.el.querySelector('.aitag').hidden,
    };
    person.click();
    const afterZero = {
      n: ctrl.el.querySelector('[data-ain]').textContent,
      disabled: ctrl.el.querySelector('[data-aiyes]').disabled,
    };
    return {afterOne, afterZero};
  });
  assert.equal(chipUndo.afterOne.n, '1');
  assert.ok(chipUndo.afterOne.desc.includes('你改的'));
  assert.equal(chipUndo.afterOne.tagHidden, true);
  assert.equal(chipUndo.afterZero.n, '0');
  assert.equal(chipUndo.afterZero.disabled, true, 'N=0 must disable confirm button');

  // 5) 409 conflict keeps original text & invokes onConflict on both apply and tell
  const conflictCheck = await page.evaluate(async () => {
    const {mountSayline} = await import('/ui/sayline.js');
    const stage = document.getElementById('stage');
    stage.innerHTML = '<div id="mount-409"></div>';
    const phases = [];
    const ctrl = mountSayline(document.getElementById('mount-409'), {
      scope: 'ask',
      initialText: '把 1 改成隧道口',
      onTell: async () => ({
        fields: [{key: '1', name: '① 是什么', kind: 'text', value: '隧道口', was: '林间路'}],
      }),
      onApply: async () => {
        throw Object.assign(new Error('内容有变化'), {status: 409, state: 'conflict'});
      },
      onConflict: (_err, ctx) => phases.push(ctx.phase),
    });
    await ctrl.submit();
    ctrl.el.querySelector('[data-aiyes]').click();
    await new Promise(r => setTimeout(r, 40));
    const afterApply = {text: ctrl.textarea.value, phases: phases.slice()};

    const ctrl2 = mountSayline(document.getElementById('mount-409'), {
      scope: 'ask',
      initialText: '这句也要留着',
      onTell: async () => {
        throw Object.assign(new Error('冲突'), {status: 409});
      },
      onConflict: (_err, ctx) => phases.push(ctx.phase),
    });
    await ctrl2.submit();
    const afterTell = {text: ctrl2.textarea.value, phases: phases.slice()};
    return {afterApply, afterTell};
  });
  assert.equal(conflictCheck.afterApply.text, '把 1 改成隧道口');
  assert.deepEqual(conflictCheck.afterApply.phases, ['apply']);
  assert.equal(conflictCheck.afterTell.text, '这句也要留着');
  assert.deepEqual(conflictCheck.afterTell.phases, ['apply', 'tell']);

  // 6) Five states (states-inbox-say) + loading abort + offline preserves text + screenshots
  await page.setViewportSize({width: 1440, height: 900});
  const statesCheck = await page.evaluate(async () => {
    const {mountSayline} = await import('/ui/sayline.js');
    const stage = document.getElementById('stage');
    stage.innerHTML = '<div class="states-grid" id="states-all"></div>';
    const box = document.getElementById('states-all');
    const configs = [
      ['loading', {initialText: '读取中的原话'}],
      ['empty', {initialText: ''}],
      ['error', {initialText: '在老地方拍的', stateOptions: {title: '「老地方」没听懂'}}],
      ['denied', {initialText: '改名成山路'}],
      ['offline', {initialText: '离线时写的话'}],
    ];
    const ctrls = {};
    for (const [st, extra] of configs) {
      const host = document.createElement('div');
      box.append(host);
      ctrls[st] = mountSayline(host, {scope: 'ask', sticky: false, initialState: st, ...extra});
    }
    const offlineSubmitDisabled = ctrls.offline.el.querySelector('[data-saygo]').disabled;
    const offlineText = ctrls.offline.textarea.value;
    const errorRole = ctrls.error.el.querySelector('[data-design-state="error"] .stc').getAttribute('role');
    const errorText = ctrls.error.textarea.value;

    // Abort in-flight loading
    const abortHost = document.createElement('div');
    let aborted = false;
    const abortCtrl = mountSayline(abortHost, {
      scope: 'ask',
      sticky: false,
      initialText: '停下后要还在',
      onTell: (_text, {signal}) => new Promise((_resolve, reject) => {
        signal.addEventListener('abort', () => { aborted = true; reject(new DOMException('aborted', 'AbortError')); });
      }),
    });
    abortCtrl.submit();
    abortHost.querySelector('[data-state-action="loading"]').click();
    await new Promise(r => setTimeout(r, 20));
    return {
      offlineSubmitDisabled,
      offlineText,
      errorRole,
      errorText,
      aborted,
      afterStopText: abortCtrl.textarea.value,
      overflow: document.documentElement.scrollWidth > window.innerWidth,
    };
  });
  assert.equal(statesCheck.offlineSubmitDisabled, true);
  assert.equal(statesCheck.offlineText, '离线时写的话');
  assert.equal(statesCheck.errorRole, 'alert');
  assert.equal(statesCheck.errorText, '在老地方拍的');
  assert.equal(statesCheck.aborted, true);
  assert.equal(statesCheck.afterStopText, '停下后要还在');
  assert.equal(statesCheck.overflow, false);
  await emitPage('sayline-states-1440');

  await page.setViewportSize({width: 390, height: 844});
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true);
  await emitPage('sayline-states-390');

  console.log('REPORT ' + JSON.stringify({errors}));
} finally {
  await browser.close();
}
"""

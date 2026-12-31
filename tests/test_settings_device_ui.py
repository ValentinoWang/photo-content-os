"""H07 UI tests for settings-device.js (set-desk & set-agent drawers, real shell, real desk.js run, 5 states, captures)."""
from __future__ import annotations

import base64
import json
import re
import subprocess
from pathlib import Path

from scripts.atomic_write import atomic_write_bytes

ROOT = Path(__file__).resolve().parents[1]
PAGE_JS = ROOT / "studio/static/pages/settings-device.js"
PY_MOD = ROOT / "studio/settings/desk_device.py"


def test_settings_device_static_hygiene() -> None:
    text = PAGE_JS.read_text(encoding="utf-8")
    assert "export function mount(" in text
    assert "export function renderDevice(" in text
    assert "write_json_atomic" in PY_MOD.read_text(encoding="utf-8")
    m = re.search(r"const STYLES = `(.*?)`;", text, re.S)
    assert m, "STYLES block missing"
    css = m.group(1)
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", css), "hardcoded hex color in settings-device CSS"
    assert not re.search(r"\brgba?\(", css), "hardcoded rgb/rgba color in settings-device CSS"
    assert not re.search(r"font-size:\s*\d", css), "hardcoded font-size in settings-device CSS"

    defined = set(re.findall(r"\.(sdev-[a-z0-9-]+)", css))
    assert defined, "expected sdev- prefixed classes"
    for name in ("review.css", "review-cut.css", "workflow.css", "direct.css", "styles.css"):
        other = set(re.findall(r"\.([a-zA-Z_][a-zA-Z0-9_-]*)", (ROOT / "studio/static" / name).read_text(encoding="utf-8")))
        assert not (defined & other), f"CSS class collision with {name}: {sorted(defined & other)}"


def test_settings_device_browser_drawers_states_and_captures() -> None:
    from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright

    node, module = _resolve_node_and_playwright()
    result = subprocess.run(
        [node, "--input-type=module", "-", module, _resolve_browser_executable() or ""],
        input=BROWSER,
        text=True,
        capture_output=True,
        cwd=ROOT,
        timeout=120,
    )
    assert result.returncode == 0, f"STDOUT:\n{result.stdout[-1500:]}\nSTDERR:\n{result.stderr[-2500:]}"

    out = Path.home() / ".photo-content-os/evidence/pdesk-h07"
    out.mkdir(parents=True, exist_ok=True)
    saved = []
    report = None
    for line in result.stdout.splitlines():
        if line.startswith("PNG "):
            _, name, png = line.split(" ", 2)
            atomic_write_bytes(out / f"{name}.png", base64.b64decode(png))
            saved.append(name)
        elif line.startswith("REPORT "):
            report = json.loads(line[7:])

    assert report is not None, "missing REPORT line"
    assert report["errors"] == [], report["errors"]
    assert report["unexpected404"] == [], report["unexpected404"]
    assert report["tyBodySize"], "missing --ty-body-size from typography-tokens.css"
    required = {
        "set-desk-1440",
        "set-desk-390",
        "set-desk-paused-1440",
        "set-desk-notrunning-1440",
        "set-desk-unpaired-390",
        "set-desk-unpaired-1440",
        "set-desk-unpaired-hover-1440",
        "set-agent-1440",
        "set-agent-390",
        "set-agent-revoked-1440",
        "set-agent-filtered-1440",
        "set-agent-empty-1440",
        "set-desk-loading-1440",
        "set-desk-error-1440",
        "set-desk-denied-1440",
        "set-desk-offline-1440",
    }
    assert required.issubset(set(saved)), f"missing captures: {required - set(saved)}"
    print(f"H07_SHOTS={len(saved)} TY_BODY={report['tyBodySize']} OVERFLOWS={report['overflows']}")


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
  '.svg': 'image/svg+xml; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
};

const REAL_SHELL = fs.readFileSync(path.join(root, 'studio/static/index.html'), 'utf-8')
  .replace('<script type="module" src="/app.js"></script>', '');

const CATALOG = [
  {op: 'shell.context', slots: [{screen: 'settings', name: 'device', module: 'settings-device'}]},
  {op: 'doctor', slots: []},
  {op: 'agent.show', slots: []},
  {op: 'agent.open', slots: []},
  {op: 'agent.stop', slots: []},
  {op: 'agent.pair', slots: []},
  {op: 'settings.device.agents', slots: []},
  {op: 'settings.device.activity', slots: []},
  {op: 'settings.device.revoke', slots: []},
  {op: 'settings.device.allow', slots: []},
];

function makeDeskState(overrides = {}) {
  return {
    destination: 'https://mediapilot.cloud',
    online: true,
    lastContact: new Date().toISOString(),
    enabled: true,
    running: true,
    canReceive: true,
    refining: false,
    queued: 0,
    ...overrides,
  };
}

function makeAgents() {
  const threeDaysAgo = new Date(Date.now() - 3 * 86400000 - 60000).toISOString();
  return [
    {id: 'claude-code', label: 'Claude Code', scope: 'local', status: 'active', lastUsedAt: null, activityCount: 1},
    {id: 'codex', label: 'Codex', scope: 'local', status: 'active', lastUsedAt: threeDaysAgo, activityCount: 0},
  ];
}

function makeSixAgents() {
  return [
    ...makeAgents(),
    {id: 'mediapilot-desk', label: '命令行', scope: 'local', status: 'active', lastUsedAt: null, activityCount: 0},
    {id: 'helper-a', label: '助手甲', scope: 'local', status: 'active', lastUsedAt: null, activityCount: 0},
    {id: 'helper-b', label: '助手乙', scope: 'local', status: 'active', lastUsedAt: null, activityCount: 0},
    {id: 'helper-c', label: '助手丙', scope: 'local', status: 'active', lastUsedAt: null, activityCount: 0},
  ];
}

const errors = [];
const unexpected404 = [];
const overflows = [];

async function setupContext(viewport, scenario) {
  const context = await browser.newContext({viewport, reducedMotion: 'reduce'});
  const page = await context.newPage();
  page.setDefaultTimeout(10000);
  page.on('pageerror', e => errors.push(e.message));
  page.on('console', msg => {
    if (msg.type() === 'error') {
      const text = msg.text();
      if (!scenario.allowConsoleError && !text.includes('Failed to load resource')) {
        errors.push('console: ' + text);
      }
    }
  });

  await page.route('**/*', async r => {
    const url = new URL(r.request().url());
    const {pathname: p} = url;
    if (url.origin !== origin) { errors.push('external: ' + url.origin); return r.abort(); }
    if (p === '/') return r.fulfill({contentType: MIME['.html'], body: REAL_SHELL});
    if (p === '/typography-tokens.css') {
      return r.fulfill({contentType: MIME['.css'], body: fs.readFileSync(path.join(root, 'design/generated/typography-tokens.css'))});
    }
    if (p === '/api/bootstrap') return r.fulfill({json: {ok: true, csrfToken: 'test-csrf', projects: []}});
    if (p === '/api/desk/catalog') return r.fulfill({json: {ok: true, operations: CATALOG}});
    if (p === '/api/settings') {
      return r.fulfill({json: {ok: true, settings: {
        upstream: {upstream_features_available: !!scenario.desk.destination, destination: 'mediapilot.cloud', accountLabel: '测试账号'},
        archive: {lifecycle: 'active', locations: []},
        model_providers: [{provider: 'codex_openai', model: 'Codex'}],
        chatcut: {available: false, can_connect: false},
      }}});
    }
    if (p === '/api/diagnostics') {
      return r.fulfill({json: {ok: true, diagnostics: {checks: [{id: 'concat', status: 'ready', summary: '内置剪辑'}], fixable: [], runId: 1, checked_at: new Date().toISOString(), checking: false}}});
    }
    if (p === '/api/settings/analysis-budget') {
      return r.fulfill({json: {ok: true, analysisBudget: {revision: 1, budget: {max_preview_assets: 60, preview_images_per_asset: 3, deep_images_per_asset: 8, max_deep_assets: 15, max_audio_minutes: 60}}}});
    }
    if (p === '/api/settings/active-model') {
      return r.fulfill({json: {ok: true, activeModel: {provider: 'codex_cli', label: 'Codex', revision: 1}, options: [{provider: 'codex_cli', label: 'Codex', available: true, statusText: '已登录'}]}});
    }
    if (p === '/api/settings/archive/second-copy') {
      return r.fulfill({json: {
        ok: true,
        state: 'ready',
        counted: true,
        totalCount: 0,
        localCount: 0,
        hasSecondCopyCount: 0,
        missingSecondCopyCount: 0,
        unreadableReceiptsCount: 0,
        primaryExternal: null,
        locations: [],
        local: {label: '这台电脑', online: true, availableBytes: null, inUseCount: 0},
        verifyJob: null,
        revision: 0,
        lifecycle: 'active',
        checkedAt: '2026-12-25T03:00:00Z',
      }});
    }
    if (p === '/api/review/music-settings') {
      return r.fulfill({json: {ok: true, egress: {state: 'configured'}, account: {state: 'absent'}}});
    }
    if (p === '/api/desk/run/shell.context') return r.fulfill({json: {ok: true, data: {browser: true}}});
    if (p === '/api/desk/run/agent.show') {
      if (scenario.agentShowDelay) await new Promise(res => setTimeout(res, scenario.agentShowDelay));
      if (scenario.agentShowOffline) return r.abort('failed');
      if (scenario.agentShowStatus) {
        return r.fulfill({status: scenario.agentShowStatus, json: {ok: false, error: {code: scenario.agentShowCode || 'agent_unavailable'}}});
      }
      return r.fulfill({json: {ok: true, data: scenario.desk}});
    }
    if (p === '/api/desk/run/agent.stop') {
      scenario.calls.push('agent.stop');
      scenario.desk = {...scenario.desk, enabled: false, running: false, canReceive: false, online: true};
      return r.fulfill({json: {ok: true, data: scenario.desk}});
    }
    if (p === '/api/desk/run/agent.open') {
      scenario.calls.push('agent.open');
      scenario.desk = {...scenario.desk, enabled: true, running: true, canReceive: true, online: true, lastContact: new Date().toISOString()};
      return r.fulfill({json: {ok: true, data: scenario.desk}});
    }
    if (p === '/api/desk/run/agent.pair') {
      const body = JSON.parse(r.request().postData() || '{}');
      scenario.calls.push(`agent.pair:${body.target}:${body.deviceGrant}`);
      if (body.deviceGrant === 'bad-grant') {
        return r.fulfill({status: 403, json: {ok: false, error: {code: 'grant_required'}}});
      }
      if (body.target.includes('unreachable')) {
        return r.fulfill({status: 503, json: {ok: false, error: {code: 'agent_unavailable'}}});
      }
      scenario.desk = {destination: body.target, online: true, lastContact: new Date().toISOString(), enabled: true, running: true, canReceive: true, refining: false, queued: 0};
      return r.fulfill({json: {ok: true, data: scenario.desk}});
    }
    if (p === '/api/desk/run/settings.device.agents') {
      return r.fulfill({json: {ok: true, data: {items: scenario.agents}}});
    }
    if (p === '/api/desk/run/settings.device.activity') {
      const body = JSON.parse(r.request().postData() || '{}');
      const items = body.id === 'claude-code'
        ? [{askId: 'a1', op: 'footage.draft', label: '看图起名', state: 'pending', stateLabel: '等你点头', targetsCount: 1, calls: 1, cap: 0.1}]
        : [];
      return r.fulfill({json: {ok: true, data: {id: body.id, items}}});
    }
    if (p === '/api/desk/run/settings.device.revoke') {
      const body = JSON.parse(r.request().postData() || '{}');
      scenario.calls.push(`revoke:${body.id}`);
      scenario.agents = scenario.agents.map(a => a.id === body.id ? {...a, status: 'revoked'} : a);
      return r.fulfill({json: {ok: true, data: {id: body.id, revoked: true, alreadyRevoked: false}}});
    }
    if (p === '/api/desk/run/settings.device.allow') {
      const body = JSON.parse(r.request().postData() || '{}');
      scenario.calls.push(`allow:${body.id}`);
      scenario.agents = scenario.agents.map(a => a.id === body.id ? {...a, status: 'active'} : a);
      return r.fulfill({json: {ok: true, data: {id: body.id, allowed: true, alreadyAllowed: false}}});
    }
    const localFile = path.join(root, 'studio/static', p.replace(/^\//, ''));
    if (fs.existsSync(localFile) && fs.statSync(localFile).isFile()) {
      return r.fulfill({contentType: MIME[path.extname(localFile)] || 'application/octet-stream', body: fs.readFileSync(localFile)});
    }
    unexpected404.push(p);
    return r.fulfill({status: 404, body: 'not found'});
  });

  await page.goto(origin + '/');
  const tyBodySize = await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--ty-body-size').trim());
  assert.ok(tyBodySize, '--ty-body-size must be set');

  await page.evaluate(async (catalog) => {
    const desk = await import('/ui/desk.js');
    desk.configureDesk('test-csrf', catalog);
    document.querySelector('.topbar').hidden = true;
    document.querySelector('#review-screen').hidden = true;
    const pageRoot = document.querySelector('#desk-page');
    pageRoot.hidden = false;
    for (const btn of document.querySelectorAll('.nav [data-nav]')) {
      btn.setAttribute('aria-current', btn.dataset.nav === 'settings' ? 'page' : 'false');
    }
    // Mirror the sidebar account card listener from app.js so we verify live sync.
    const acct = document.querySelector('.acct');
    acct.hidden = false;
    document.addEventListener('studio:agent-updated', event => {
      const data = event.detail;
      if (!data) return;
      const connected = !!data.online;
      const paused = data.running === false && data.enabled !== true;
      const notRunning = data.running === false && data.enabled === true;
      acct.classList.toggle('off', !connected);
      acct.querySelector('[data-deskstate]').textContent = connected ? '策划台已连上' : '没连上';
      acct.querySelector('[data-deskline]').textContent = connected ? (notRunning ? '后台没在跑' : paused ? '已暂停' : '在等新稿') : '点这里重连';
      acct.querySelector('[data-account]').textContent = '策划台';
      acct.querySelector('.av').textContent = '策';
    });
    window.__h07 = desk.mountPage('settings', {
      root: pageRoot,
      status: document.querySelector('#desk-status'),
      fallback: () => {},
      onFailure: () => {},
      updateFrame: () => {},
    });
    await window.__h07.ready;
  }, CATALOG);

  return {context, page, tyBodySize};
}

async function measureMargins(page, sheetSelector, label) {
  const issues = await page.evaluate((sel) => {
    const sheet = document.querySelector(sel);
    if (!sheet) return ['missing sheet ' + sel];
    const sr = sheet.getBoundingClientRect();
    const errs = [];
    for (const row of sheet.querySelectorAll('.sdev-row')) {
      const dot = row.querySelector('.sdev-dot');
      if (dot) {
        const leftGap = dot.getBoundingClientRect().left - sr.left;
        if (leftGap < 18) errs.push(`dot left gap ${leftGap.toFixed(1)}px < 18px`);
      }
      for (const btn of row.querySelectorAll('.sdev-acts button')) {
        const rightGap = sr.right - btn.getBoundingClientRect().right;
        if (rightGap < 18) errs.push(`btn "${btn.textContent.trim()}" right gap ${rightGap.toFixed(1)}px < 18px`);
      }
    }
    return errs;
  }, sheetSelector);
  assert.deepEqual(issues, [], `${label} margins: ${issues.join('; ')}`);
}

async function moveCursorAway(page) {
  const vp = page.viewportSize() || {width: 1440, height: 900};
  await page.mouse.move(vp.width - 2, vp.height - 2);
}

async function shot(page, name, {keepMouse = false} = {}) {
  if (!keepMouse) await moveCursorAway(page);
  const buf = await page.screenshot({fullPage: false, animations: 'disabled'});
  console.log('PNG ' + name + ' ' + buf.toString('base64'));
  const over = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
  if (over) overflows.push(name);
}

try {
  // 1. set-desk paired idle -> stop -> focus + card + sidebar paused -> reopen (1440 & 390)
  let tyBodySize = '';
  {
    const scenario = {desk: makeDeskState(), agents: makeAgents(), calls: []};
    const {context, page, tyBodySize: t} = await setupContext({width: 1440, height: 900}, scenario);
    tyBodySize = t;
    await page.locator('[data-card="desk"] [data-sheetopen="desk"]').click();
    await page.locator('[data-sdev-desk-row]').waitFor();
    assert.equal(await page.locator('[data-sdev-desk-detail]').textContent(), '开机自动启动，正在等新稿');
    assert.equal(await page.locator('.sdev-facts').count(), 0, '5-row facts block must be removed');
    const slotText = await page.locator('[data-slot="device"]').textContent();
    assert.ok(!slotText.includes('已连上'), 'must not duplicate 已连上 inside device slot');
    assert.ok(!slotText.includes('解除'), 'must not duplicate 解除 inside device slot');
    assert.equal(await page.locator('[data-deskline]').textContent(), '在等新稿');
    await measureMargins(page, '[data-sheet="desk"]', 'set-desk-1440');
    await shot(page, 'set-desk-1440');

    // Focus moves to 先不停 on stop click, returns to 停掉 on cancel.
    await page.locator('[data-sdev-stop-ask]').click();
    const confirmText = await page.locator('.sdev-confirm').textContent();
    assert.ok(confirmText.includes('排队等着') && confirmText.includes('一条不少领回来'));
    assert.equal(await page.evaluate(() => document.activeElement?.hasAttribute('data-sdev-stop-cancel')), true, 'focus must move to 先不停');
    await page.locator('[data-sdev-stop-cancel]').click();
    assert.equal(await page.evaluate(() => document.activeElement?.hasAttribute('data-sdev-stop-ask')), true, 'focus must return to 停掉');

    // Confirm stop -> NO green banner, live sidebar + card sync!
    await page.locator('[data-sdev-stop-ask]').click();
    await page.locator('[data-sdev-stop-confirm]').click();
    await page.waitForFunction(() => document.querySelector('[data-deskline]').textContent === '已暂停');
    assert.ok((await page.locator('[data-sdev-desk-detail]').textContent()).includes('已暂停'));
    assert.equal(await page.locator('.sdev-banner').count(), 0, 'success must not render banner');
    assert.ok((await page.locator('[data-card="desk"]').textContent()).includes('已连上，接稿停着'), 'desk card must sync on stop');
    await shot(page, 'set-desk-paused-1440');

    // Reopen
    await page.locator('[data-sdev-open]').click();
    await page.waitForFunction(() => document.querySelector('[data-deskline]').textContent === '在等新稿');
    assert.ok((await page.locator('[data-sdev-desk-detail]').textContent()).includes('正在等新稿'));
    assert.equal(await page.locator('.sdev-banner').count(), 0, 'success reopen must not render banner');
    assert.ok((await page.locator('[data-card="desk"]').textContent()).includes('已连上，在等新稿'));

    // Fold shows current destination + last contact, failed re-pair keeps old target.
    await page.locator('[data-sdev-pair-fold] summary').click();
    const foldCurrent = await page.locator('[data-sdev-current]').textContent();
    assert.ok(foldCurrent.includes('现在连的是 mediapilot.cloud') && foldCurrent.includes('最近联系'), foldCurrent);
    await page.locator('[data-sdev-pair-form] input[name="target"]').fill('https://other.example.invalid');
    await page.locator('[data-sdev-pair-form] input[name="deviceGrant"]').fill('bad-grant');
    await page.locator('[data-sdev-pair-form] button[type="submit"]').click();
    await page.locator('.sdev-banner').waitFor();
    assert.ok((await page.locator('.sdev-banner').textContent()).includes('配对码不对或已过期'));
    assert.ok((await page.locator('[data-sdev-current]').textContent()).includes('mediapilot.cloud'));

    await page.locator('[data-sdev-pair-form] input[name="target"]').fill('https://unreachable.example.invalid');
    await page.locator('[data-sdev-pair-form] input[name="deviceGrant"]').fill('valid-grant');
    await page.locator('[data-sdev-pair-form] button[type="submit"]').click();
    await page.waitForFunction(() => document.querySelector('.sdev-banner')?.textContent.includes('暂时连不上策划台'));
    assert.ok((await page.locator('[data-sdev-current]').textContent()).includes('mediapilot.cloud'));
    await context.close();
  }

  // 1b. set-desk not-running (enabled=true, running=false)
  {
    const scenario = {desk: makeDeskState({enabled: true, running: false, canReceive: false, online: true}), agents: makeAgents(), calls: []};
    const {context, page} = await setupContext({width: 1440, height: 900}, scenario);
    await page.locator('[data-card="desk"] [data-sheetopen="desk"]').click();
    await page.locator('[data-sdev-desk-row]').waitFor();
    assert.equal(await page.locator('[data-sdev-desk-detail]').textContent(), '后台没在跑，策划台交来的稿子会排队等着');
    assert.equal(await page.locator('[data-deskline]').textContent(), '后台没在跑');
    assert.ok((await page.locator('[data-card="desk"]').textContent()).includes('后台没在跑'));
    assert.equal(await page.locator('[data-sdev-open]').textContent(), '打开');
    await shot(page, 'set-desk-notrunning-1440');
    await context.close();
  }

  // 2. set-desk 390px
  {
    const scenario = {desk: makeDeskState(), agents: makeAgents(), calls: []};
    const {context, page} = await setupContext({width: 390, height: 844}, scenario);
    await page.locator('[data-card="desk"] [data-sheetopen="desk"]').click();
    await page.locator('[data-sdev-desk-row]').waitFor();
    await measureMargins(page, '[data-sheet="desk"]', 'set-desk-390');
    await shot(page, 'set-desk-390');
    await context.close();
  }

  // 3. set-desk unpaired -> no duplicate row/heading, default target, hover pri button white text
  {
    const scenario = {desk: {destination: null, online: false, lastContact: null, enabled: false, running: false, canReceive: false, refining: false, queued: 0}, agents: makeAgents(), calls: []};
    const {context, page} = await setupContext({width: 1440, height: 900}, scenario);
    await page.locator('[data-card="desk"] [data-sheetopen="desk"]').click();
    await page.locator('[data-sdev-pair-form]').waitFor();
    assert.equal(await page.locator('[data-slot="device"] .sdev-row').count(), 0, 'unpaired must not render redundant 后台接稿 row');
    assert.equal(await page.locator('[data-sdev-pair-form] input[name="target"]').inputValue(), 'https://mediapilot.cloud');
    assert.equal(await page.locator('[data-sdev-pair-form] .sdev-step-label').count(), 2);
    assert.equal(await page.locator('label[for="sdev-grant-input"]').textContent(), '配对码');
    assert.equal(await page.locator('#sdev-grant-input').getAttribute('placeholder'), '粘贴策划台生成的配对码');
    const pairFormText = await page.locator('[data-sdev-pair-form]').textContent();
    const guide = page.locator('[data-sdev-pair-form] .sdev-guide p');
    assert.equal(await guide.textContent(), '在策划台打开「素材与资料」，点「连接电脑」，选「用配对码连」（手机上不用选），再点「生成配对码」，把码粘到这里。');
    assert.ok(!pairFormText.includes('连接素材所在的终端') && !pairFormText.includes('设备配对与历史任务'), pairFormText);
    assert.ok(!pairFormText.includes('/media-agent') && !pairFormText.includes('授权码'), pairFormText);
    const loginBtn = page.locator('[data-open-login]');
    assert.equal(await loginBtn.textContent(), '登录账号');
    assert.equal(await loginBtn.evaluate(el => el.classList.contains('pri')), false, '登录账号 must be secondary');
    assert.equal(await page.locator('[data-sheet="desk"] .btn.pri').count(), 1, 'unpaired desk drawer must have only 1 primary button');
    assert.ok((await page.locator('[data-desk-body]').textContent()).includes('登录以后能打开策划台看稿；后台接稿要在下面配对'));
    assert.notEqual(await loginBtn.evaluate(el => getComputedStyle(el).color), 'rgb(255, 255, 255)', '登录账号 must not be white-on-primary');
    await shot(page, 'set-desk-unpaired-1440');
    await page.setViewportSize({width: 390, height: 844});
    await shot(page, "set-desk-unpaired-390");
    assert.ok(await guide.evaluate(el => el.scrollWidth <= el.clientWidth && el.getBoundingClientRect().right <= innerWidth), '390px 配对说明横向溢出');
    await page.setViewportSize({width: 1440, height: 900});
    await loginBtn.hover();
    assert.notEqual(await loginBtn.evaluate(el => getComputedStyle(el).color), 'rgb(255, 255, 255)', '登录账号 hover must stay secondary');
    await shot(page, 'set-desk-unpaired-hover-1440', {keepMouse: true});

    await page.locator('[data-sdev-pair-form] input[name="deviceGrant"]').fill('good-grant');
    await page.locator('[data-sdev-pair-form] button[type="submit"]').click();
    await page.locator('[data-sdev-desk-row]').waitFor();
    assert.equal(await page.locator('.sdev-banner').count(), 0, 'pair success must not render banner');
    await context.close();
  }

  // 4. set-agent list (2 items -> no filter), honest metadata, activity, revoke stays in list, focus, allow
  {
    const scenario = {desk: makeDeskState(), agents: makeAgents(), calls: []};
    const {context, page} = await setupContext({width: 1440, height: 900}, scenario);
    await page.locator('[data-agent-summary]').click();
    await page.locator('[data-sdev-agent-id="claude-code"]').waitFor();
    assert.equal(await page.locator('[data-sdev-agent-filter]').count(), 0, 'search bar hidden with < 6 agents');
    const claudeMeta = await page.locator('[data-sdev-agent-id="claude-code"] .sdev-row-note').textContent();
    assert.equal(claudeMeta, '这台电脑', 'must not fabricate missing usage');
    const codexMeta = await page.locator('[data-sdev-agent-id="codex"] .sdev-row-note').textContent();
    assert.ok(codexMeta.includes('天前用过') && !codexMeta.includes('权限还剩'), 'no fake expiry: ' + codexMeta);
    await page.locator('[data-sdev-activity="claude-code"]').click();
    await page.locator('.sdev-activity-item').waitFor();
    assert.ok((await page.locator('.sdev-activity').textContent()).includes('看图起名'));
    await measureMargins(page, '[data-sheet="agent"]', 'set-agent-1440');
    await shot(page, 'set-agent-1440');

    // Focus moves to 先不撤 on revoke click, returns to 撤掉 on cancel.
    await page.locator('[data-sdev-revoke-ask="claude-code"]').click();
    assert.ok((await page.locator('.sdev-confirm').textContent()).includes('下一次操作会直接被拒'));
    assert.equal(await page.evaluate(() => document.activeElement?.hasAttribute('data-sdev-revoke-cancel')), true, 'focus must move to 先不撤');
    await page.locator('[data-sdev-revoke-cancel]').click();
    assert.equal(await page.evaluate(() => document.activeElement?.dataset?.sdevRevokeAsk), 'claude-code', 'focus must return to 撤掉');

    // Confirm revoke -> stays in list with revoked copy and 重新允许 button, NO green banner.
    await page.locator('[data-sdev-revoke-ask="claude-code"]').click();
    await page.locator('[data-sdev-revoke-confirm="claude-code"]').click();
    await page.locator('[data-sdev-allow="claude-code"]').waitFor();
    assert.ok(scenario.calls.includes('revoke:claude-code'));
    assert.equal(await page.locator('.sdev-banner').count(), 0, 'revoke success must not render banner');
    assert.equal(await page.locator('[data-sdev-agent-id="claude-code"] .sdev-row-note').textContent(), '权限已撤掉，它再来会被拒');
    await measureMargins(page, '[data-sheet="agent"]', 'set-agent-revoked-1440');
    await shot(page, 'set-agent-revoked-1440');

    // Re-allow switches back to active.
    await page.locator('[data-sdev-allow="claude-code"]').click();
    await page.locator('[data-sdev-revoke-ask="claude-code"]').waitFor();
    assert.ok(scenario.calls.includes('allow:claude-code'));
    await context.close();
  }

  // 4b. set-agent >= 6 items shows filter -> filtered empty state
  {
    const scenario = {desk: makeDeskState(), agents: makeSixAgents(), calls: []};
    const {context, page} = await setupContext({width: 1440, height: 900}, scenario);
    await page.locator('[data-agent-summary]').click();
    await page.locator('[data-sdev-agent-filter]').waitFor();
    await page.locator('[data-sdev-agent-filter]').fill('不存在的助手');
    await page.locator('[data-design-state="filtered"]').waitFor();
    await shot(page, 'set-agent-filtered-1440');
    await page.locator('[data-state-action="clear"]').click();
    await page.locator('[data-sdev-agent-id="claude-code"]').waitFor();
    await context.close();
  }

  // 5. set-agent 390px
  {
    const scenario = {desk: makeDeskState(), agents: makeAgents(), calls: []};
    const {context, page} = await setupContext({width: 390, height: 844}, scenario);
    await page.locator('[data-agent-summary]').click();
    await page.locator('[data-sdev-agent-id="claude-code"]').waitFor();
    await measureMargins(page, '[data-sheet="agent"]', 'set-agent-390');
    await shot(page, 'set-agent-390');
    await context.close();
  }

  // 6. States: empty, loading, error (upstream), denied, offline
  {
    const scenario = {desk: makeDeskState(), agents: [], calls: []};
    const {context, page} = await setupContext({width: 1440, height: 900}, scenario);
    await page.locator('[data-agent-summary]').click();
    await page.locator('.sdev-empty').waitFor();
    await shot(page, 'set-agent-empty-1440');
    await context.close();
  }
  {
    const scenario = {desk: makeDeskState(), agents: [], calls: [], agentShowDelay: 1500};
    const {context, page} = await setupContext({width: 1440, height: 900}, scenario);
    await page.locator('[data-card="desk"] [data-sheetopen="desk"]').click();
    await page.locator('[data-slot="device"] [data-design-state="loading"]').waitFor();
    await shot(page, 'set-desk-loading-1440');
    await context.close();
  }
  {
    const scenario = {desk: makeDeskState(), agents: [], calls: [], agentShowStatus: 503, agentShowCode: 'agent_unavailable', allowConsoleError: true};
    const {context, page} = await setupContext({width: 1440, height: 900}, scenario);
    await page.locator('[data-card="desk"] [data-sheetopen="desk"]').click();
    await page.locator('[data-slot="device"] [data-design-state="upstream"]').waitFor();
    assert.equal(await page.locator('[data-sdev-pair-form]').count(), 0, 'upstream error must not show pair form');
    assert.equal(await page.locator('[data-slot="device"] [data-state-action="retry"]').textContent(), '再试一次');
    assert.ok((await page.locator('[data-desk-body]').textContent()).includes('暂时连不上'));
    assert.equal(await page.locator('[data-desk-body] .dot.warn').count(), 1, 'upstream error drawer first row must be orange');
    await shot(page, 'set-desk-error-1440');
    await context.close();
  }
  {
    const scenario = {desk: makeDeskState(), agents: [], calls: [], agentShowStatus: 403, agentShowCode: 'grant_required', allowConsoleError: true};
    const {context, page} = await setupContext({width: 1440, height: 900}, scenario);
    await page.locator('[data-card="desk"] [data-sheetopen="desk"]').click();
    await page.locator('[data-slot="device"] [data-design-state="denied"]').waitFor();
    assert.equal(await page.locator('[data-sdev-pair-form]').count(), 0, 'denied must not show pair form');
    assert.equal(await page.locator('[data-slot="device"] [data-state-action="settings"]').count(), 0, 'denied must not show 设置与诊断 button');
    await shot(page, 'set-desk-denied-1440');
    await context.close();
  }
  {
    const scenario = {desk: makeDeskState(), agents: [], calls: [], agentShowOffline: true, allowConsoleError: true};
    const {context, page} = await setupContext({width: 1440, height: 900}, scenario);
    await page.locator('[data-card="desk"] [data-sheetopen="desk"]').click();
    await page.locator('[data-slot="device"] [data-design-state="offline"]').waitFor();
    assert.equal(await page.locator('[data-sdev-pair-form]').count(), 0, 'offline must not show pair form');
    await shot(page, 'set-desk-offline-1440');
    await context.close();
  }

  console.log('REPORT ' + JSON.stringify({errors, unexpected404, tyBodySize, overflows}));
} finally {
  await browser.close();
}
"""

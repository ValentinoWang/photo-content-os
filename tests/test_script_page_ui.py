"""S16 static, browser interaction and real-shell visual tests for script page."""
from __future__ import annotations

import base64
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests"))

from _support import SHORT_TAPS_JS
from scripts.atomic_write import atomic_write_bytes

SCRIPT_PAGE = ROOT / "studio/static/pages/script.js"
APP_JS = ROOT / "studio/static/app.js"
FIXTURE = ROOT / "tests/fixtures/script_sheet_pages.json"
FORBIDDEN_WORDS = ("同步", "冲突", "离线", "候选", "授权")


def test_script_page_static_and_relay_route():
    assert SCRIPT_PAGE.exists(), "missing studio/static/pages/script.js"
    assert FIXTURE.exists(), "missing tests/fixtures/script_sheet_pages.json"

    src = SCRIPT_PAGE.read_text(encoding="utf-8")
    assert re.search(r"export\s+(?:async\s+)?function\s+mount\b", src), "must export mount"
    assert "mountFrame" in src, "must reuse mountFrame from scriptframe.js"
    assert "openPick" in src, "must reuse openPick"

    for word in FORBIDDEN_WORDS:
        assert word not in src, f"forbidden word in script.js: {word}"

    css_match = re.search(r"const\s+PAPER_CSS\s*=\s*`([\s\S]*?)`;", src)
    assert css_match, "missing PAPER_CSS template literal"
    css = css_match.group(1)
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", css), "hardcoded hex color in PAPER_CSS"
    assert not re.search(r"\brgba?\(", css), "hardcoded rgb/rgba color in PAPER_CSS"
    assert not re.search(r"font-size:\s*\d", css), "hardcoded font-size in PAPER_CSS"
    without_hover_media = re.sub(
        r"@media\s*\(hover:\s*hover\)\s*\{(?:[^{}]|\{[^{}]*\})*\}",
        "",
        css,
    )
    assert ":hover" not in without_hover_media, "found :hover outside @media (hover:hover)"

    app_src = APP_JS.read_text(encoding="utf-8")
    legacy_match = re.search(r"async function legacy\(route\)\s*\{([\s\S]*?)\n\}", app_src)
    assert legacy_match, "missing legacy(route) in app.js"
    legacy_body = legacy_match.group(1)
    assert "relay" in legacy_body
    # Verify relay resolves to ptab === 'script'
    check = subprocess.run(
        [
            "node",
            "--input-type=module",
            "-e",
            (
                "import assert from 'node:assert/strict';"
                f"const body = {json.dumps(legacy_body)};"
                "const ptabLine = body.split('\\n').find(l => l.includes('const ptab'));"
                "assert.ok(ptabLine, 'missing ptab line in legacy()');"
                "const fn = new Function('view', ptabLine + '; return ptab;');"
                "assert.equal(fn('relay'), 'script', 'relay must map to script ptab');"
                "assert.equal(fn('script'), 'script');"
                "assert.equal(fn('board'), 'script');"
                "assert.equal(fn('plan'), 'script');"
                "assert.equal(fn('direct'), 'direct');"
                "assert.equal(fn('shots'), 'vlog');"
                "console.log('RELAY_OK');"
            ),
        ],
        text=True,
        capture_output=True,
        timeout=15,
    )
    assert check.returncode == 0 and "RELAY_OK" in check.stdout, (
        f"legacy relay route check failed:\nSTDOUT: {check.stdout}\nSTDERR: {check.stderr}"
    )


def test_script_page_browser_and_captures():
    from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright

    node, module = _resolve_node_and_playwright()
    result = subprocess.run(
        [node, "--input-type=module", "-", module, _resolve_browser_executable() or ""],
        input=BROWSER.replace("__SHORT_TAPS_JS__", SHORT_TAPS_JS),
        text=True,
        capture_output=True,
        cwd=ROOT,
        timeout=180,
    )
    assert result.returncode == 0, f"STDOUT:\n{result.stdout[-2500:]}\nSTDERR:\n{result.stderr[-3000:]}"

    out = Path.home() / ".photo-content-os/evidence/pdesk-r8-s16"
    out.mkdir(parents=True, exist_ok=True)
    l30_out = Path.home() / ".photo-content-os/evidence/pdesk-l30"
    l30_out.mkdir(parents=True, exist_ok=True)
    f18e_out = Path.home() / ".photo-content-os/evidence/pdesk-f18e"
    f18e_out.mkdir(parents=True, exist_ok=True)
    saved = set()
    report = None
    for line in result.stdout.splitlines():
        if line.startswith("PNG "):
            _, name, png = line.split(" ", 2)
            raw = base64.b64decode(png)
            if name.endswith(("-u-full", "-d-full", "-m-full")):
                atomic_write_bytes(l30_out / f"{name}.png", raw)
                atomic_write_bytes(f18e_out / f"{name}.png", raw)
            else:
                atomic_write_bytes(out / f"{name}.png", raw)
            saved.add(name)
        elif line.startswith("REPORT "):
            report = json.loads(line[7:])

    assert report is not None, "missing REPORT line"
    assert report["errors"] == [], f"console/page errors: {report['errors']}"
    assert report["unexpected404s"] == [], f"unexpected 404s: {report['unexpected404s']}"
    assert report["tyBodySize"] != "", "missing --ty-body-size CSS token"

    expected_shots = {
        "script-pc-full",
        "script-w2-full",
        "script-m-full",
        "script-u-full",
        "script-d-full",
        "script-m-mid",
        "script-ver-pc",
        "script-ver-m",
        "script-pick-pc",
        "script-pick-m",
        "state-loading",
        "state-empty",
        "state-error",
        "state-denied",
        "state-offline",
    }
    assert expected_shots.issubset(saved), f"missing captures: {sorted(expected_shots - saved)}"
    dp = report["dockProbe"]
    dpm = report["dockProbeMid"]
    assert dp["sb"]["overflow"] == "visible", f".sf-root .sb must not clip paper: {dp['sb']}"
    assert dp["sb"]["height"] >= dp["paper"]["height"] - 2, f".sf-root .sb clipped paper: {dp['sb']} vs {dp['paper']}"
    assert dpm["scrollY"] > 0, f"mobile page must scroll: {dpm}"
    assert dpm["dock"]["bottom"] <= dpm["side"]["top"] + 1, f"dock overlapped mobile nav: {dpm}"
    assert dpm["paper"]["top"] < dpm["dock"]["top"] and dpm["paper"]["bottom"] > dpm["dock"]["bottom"], (
        f"body must be visible above and below dock in script-m-mid: {dpm}"
    )


BROWSER = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';

const [module, executable] = process.argv.slice(2);
const {chromium} = await import(module);
const browser = await chromium.launch({executablePath: executable || undefined});
const origin = 'http://127.0.0.1:8766';
const root = process.cwd();
const fixture = JSON.parse(fs.readFileSync(path.join(root, 'tests/fixtures/script_sheet_pages.json'), 'utf-8'));

const MIME = {
  '.css': 'text/css; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.html': 'text/html; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.svg': 'image/svg+xml',
};

// Explicit allowlist of intentionally failing URLs (empty: zero 404s allowed)
const ALLOWED_404_PATHS = new Set();
const expectedHttpErrors = new Set();
const unexpected404s = [];
const errors = [];
const FORBIDDEN = ['同步', '冲突', '离线', '候选', '授权'];

try {
  const context = await browser.newContext({reducedMotion: 'reduce', deviceScaleFactor: 1});
  const page = await context.newPage();
  page.on('pageerror', e => errors.push(`pageerror: ${e.message}`));
  page.on('response', resp => {
    if (resp.status() === 404) {
      const pathname = new URL(resp.url()).pathname;
      if (!ALLOWED_404_PATHS.has(pathname)) unexpected404s.push(pathname);
    }
  });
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
    errors.push(`console.error: ${text}`);
  });
  page.setDefaultTimeout(10000);

  // Real shell per 拍图外壳.md: strip only app.js script tag
  const rawIndexHtml = fs.readFileSync(path.join(root, 'studio/static/index.html'), 'utf-8');
  const shellHtml = rawIndexHtml.replace(/<script\s+type="module"\s+src="\/app\.js"><\/script>\s*/, '');

  const scriptRoute = async route => {
    const p = new URL(route.request().url()).pathname;
    if (p.startsWith('/api/desk/run/')) {
      const op = p.slice('/api/desk/run/'.length);
      const body = route.request().postDataJSON() || {};
      const headers = route.request().headers();
      let res;
      try {
        res = await route.request().frame().page().evaluate(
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
      if (res?.recordNavSave) {
        if (!globalThis.__navSaveLog) globalThis.__navSaveLog = [];
        globalThis.__navSaveLog.push({op, body, completedAt: Date.now()});
      }
      if (res?.abort) return route.abort(res.abort).catch(() => {});
      const status = res?.status ?? 200;
      if (status >= 400) expectedHttpErrors.add(`${op}:${status}`);
      return route.fulfill({
        status,
        contentType: 'application/json; charset=utf-8',
        body: JSON.stringify(res?.json ?? {ok: true, data: res?.data ?? {}}),
      }).catch(() => {});
    }
    if (p === '/') {
      return route.fulfill({status: 200, contentType: MIME['.html'], body: shellHtml});
    }
    const target = p === '/typography-tokens.css'
      ? path.join(root, 'design/generated/typography-tokens.css')
      : path.join(root, 'studio/static', p.replace(/^\//, ''));
    if (!fs.existsSync(target) || !fs.statSync(target).isFile()) {
      return route.fulfill({status: 404, body: 'not found'});
    }
    return route.fulfill({
      status: 200,
      contentType: MIME[path.extname(target)] || 'application/octet-stream',
      body: fs.readFileSync(target),
    });
  };
  await page.route(`${origin}/**`, scriptRoute);

  const setupShell = async () => {
    await page.evaluate(() => {
      document.querySelectorAll('dialog').forEach(d => d.remove());
      document.querySelectorAll('.sf-toast').forEach(t => t.remove());
      const topbar = document.querySelector('.topbar');
      if (topbar) topbar.hidden = true;
      const review = document.querySelector('#review-screen');
      if (review) review.hidden = true;
      const desk = document.querySelector('#desk-page');
      if (desk) {
        desk.hidden = false;
        desk.replaceChildren();
      }
      document.querySelectorAll('[data-nav]').forEach(btn => {
        btn.setAttribute('aria-current', btn.dataset.nav === 'projects' ? 'page' : 'false');
      });
      window.scrollTo(0, 0);
      window.__waitUntil = async (pred, label = 'condition', timeoutMs = 5000) => {
        const start = Date.now();
        while (Date.now() - start < timeoutMs) {
          if (pred()) return;
          await new Promise(r => setTimeout(r, 10));
        }
        throw new Error(`timeout waiting for ${label}`);
      };
    });
  };

  const emitShot = async (name, width, height) => {
    await page.setViewportSize({width, height});
    await page.waitForTimeout(50);
    const buf = await page.screenshot({animations: 'disabled', fullPage: false});
    console.log(`PNG ${name} ${buf.toString('base64')}`);
  };

  const waitFullHeightAndShot = async (name, width, height, deviceScaleFactor) => {
    const shotCtx = await browser.newContext({
      viewport: {width, height},
      deviceScaleFactor,
      reducedMotion: 'reduce',
    });
    const sp = await shotCtx.newPage();
    await sp.route(`${origin}/**`, scriptRoute);
    await sp.goto(`${origin}/`);
    await sp.evaluate(async (fx) => {
      document.querySelectorAll('dialog').forEach(d => d.remove());
      const topbar = document.querySelector('.topbar');
      if (topbar) topbar.hidden = true;
      const review = document.querySelector('#review-screen');
      if (review) review.hidden = true;
      const host = document.getElementById('desk-page');
      host.hidden = false;
      host.replaceChildren();
      document.querySelectorAll('[data-nav]').forEach(btn => {
        btn.setAttribute('aria-current', btn.dataset.nav === 'projects' ? 'page' : 'false');
      });
      const desk = await import('/ui/desk.js');
      const ops = [
        'shell.context', 'jobs.show', 'jobs.stop',
        'script.show', 'script.draft', 'script.lock', 'script.use',
        'script.ask', 'script.stop', 'script.settle', 'script.put',
        'script.compare', 'script.ref',
      ].map(op => ({op}));
      desk.configureDesk('csrf-script-test', ops);
      const s = structuredClone(fx.scriptPage);
      window.__deskHttpMock = async () => ({status: 200, json: {ok: true, data: structuredClone(s)}});
      const {mount} = await import('/pages/script.js');
      const c = new AbortController();
      await mount({
        root: host, projectId: s.projectId, screen: 'script', draft: {},
        signal: c.signal, onDispose: () => {}, go: () => {},
        run: (op, args, opts) => desk.run(op, args, opts),
      });
      host.querySelector('[data-auxtab="ai"]')?.click();
      window.scrollTo(0, 0);
    }, fixture);
    await sp.waitForTimeout(200);
    const fullH = await sp.evaluate(() => Math.max(document.documentElement.scrollHeight, document.body.scrollHeight));
    await sp.setViewportSize({width, height: Math.max(height, fullH)});
    await sp.evaluate(() => window.scrollTo(0, 0));
    await sp.waitForTimeout(150);
    const overflow = await sp.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
    assert.equal(overflow, false, `horizontal overflow in ${name}`);
    const metrics = await sp.evaluate(() => {
      const touchH = (el) => {
        if (!el) return 0;
        const r = el.getBoundingClientRect();
        const a = getComputedStyle(el, '::after');
        if (a && a.content && a.content !== 'none' && a.position === 'absolute' && a.pointerEvents !== 'none') {
          const ah = parseFloat(a.height);
          return Math.max(r.height, Number.isFinite(ah) && ah > 0 ? ah : r.height);
        }
        return r.height;
      };
      const twinSame = document.querySelector('[data-tw="same"] small.ty-note');
      const aib = document.querySelector('.aistep .aib');
      const slash = document.querySelector('.crumb span[aria-hidden]');
      const rejectBtn = document.querySelector('[data-reject]');
      const oldBtn = document.querySelector('[data-oldshow]');
      const segBtn = document.querySelector('.hd .seg3 button');
      return {
        scrollH: Math.max(document.documentElement.scrollHeight, document.body.scrollHeight),
        twinSameX: twinSame ? Math.round(twinSame.getBoundingClientRect().left) : null,
        slashColor: slash ? getComputedStyle(slash).color : '',
        aibColor: aib ? getComputedStyle(aib).color : '',
        rejectH: rejectBtn ? Math.round(rejectBtn.getBoundingClientRect().height) : 0,
        rejectTouchH: Math.round(touchH(rejectBtn)),
        oldH: oldBtn ? Math.round(oldBtn.getBoundingClientRect().height) : 0,
        oldTouchH: Math.round(touchH(oldBtn)),
        segH: segBtn ? Math.round(segBtn.getBoundingClientRect().height) : 0,
        segTouchH: Math.round(touchH(segBtn)),
      };
    });
    if (name === 'script-u-full') {
      assert.equal(metrics.slashColor, 'rgb(95, 110, 111)', `script-u crumb / must be --ink-3: ${JSON.stringify(metrics)}`);
      assert.equal(metrics.aibColor, 'rgb(21, 32, 33)', `script-u 一键改好 must be --ink: ${JSON.stringify(metrics)}`);
      assert.ok(Math.abs(metrics.twinSameX - 1121) <= 2, `script-u 和策划台是同一份 x must match draft ~1121: ${JSON.stringify(metrics)}`);
    } else if (name === 'script-m-full') {
      assert.equal(metrics.segH, 32, `script-m seg3 visual height must be 32: ${JSON.stringify(metrics)}`);
      assert.ok(metrics.segTouchH >= 40, `script-m seg3 touch height must be >= 40: ${JSON.stringify(metrics)}`);
      assert.equal(metrics.rejectH, 38, `script-m 都不要 visual height must be 38: ${JSON.stringify(metrics)}`);
      assert.ok(metrics.rejectTouchH >= 40, `script-m 都不要 touch height must be >= 40: ${JSON.stringify(metrics)}`);
      assert.equal(metrics.oldH, 32, `script-m 看原来的 visual height must be 32: ${JSON.stringify(metrics)}`);
      assert.ok(metrics.oldTouchH >= 40, `script-m 看原来的 touch height must be >= 40: ${JSON.stringify(metrics)}`);
      assert.ok(Math.abs(metrics.scrollH - 1738) <= 2, `script-m full height must match draft 1738+-2: ${JSON.stringify(metrics)}`);
    }
    const buf = await sp.screenshot({animations: 'disabled', fullPage: false});
    await shotCtx.close();
    console.log(`PNG ${name} ${buf.toString('base64')}`);
  };

  await page.setViewportSize({width: 1440, height: 900});
  await page.goto(`${origin}/`);
  await setupShell();

  await page.evaluate(async () => {
    const desk = await import('/ui/desk.js');
    const ops = [
      'shell.context', 'jobs.show', 'jobs.stop',
      'script.show', 'script.draft', 'script.lock', 'script.use',
      'script.ask', 'script.stop', 'script.settle', 'script.put',
      'script.compare', 'script.ref',
    ].map(op => ({op}));
    desk.configureDesk('csrf-script-test', ops);
    window.__deskRun = (op, args, options) => desk.run(op, args, options);
    window.__fetchKeepalive = [];
    const origFetch = window.fetch.bind(window);
    window.fetch = (input, init) => {
      const url = typeof input === 'string' ? input : (input?.url || '');
      if (url.includes('/api/desk/run/script.draft')) {
        window.__fetchKeepalive.push({keepalive: Boolean(init?.keepalive), url});
      }
      return origFetch(input, init);
    };
  });

  const tyBodySize = await page.evaluate(() =>
    getComputedStyle(document.documentElement).getPropertyValue('--ty-body-size').trim()
  );
  assert.ok(tyBodySize.length > 0, '--ty-body-size must be loaded from /typography-tokens.css');

  // 1) Decide proposals one by one ("用这句" and "不要") & bulk ("都不要" / "2 处都用")
  const decideCheck = await page.evaluate(async (fx) => {
    const {mount} = await import('/pages/script.js');
    const host = document.getElementById('desk-page');
    const calls = [];
    const navs = [];
    let sheet = structuredClone(fx.scriptPage);

    window.__deskHttpMock = async (op, args) => {
      calls.push({op, args});
      if (op === 'script.show') return {status: 200, json: {ok: true, data: structuredClone(sheet)}};
      if (op === 'script.use') {
        let changed = false;
        for (const item of args.items) {
          const seg = sheet.script.segments.find(s => s.id === item.id);
          if (seg?.proposal) {
            if (item.use) seg.text = seg.proposal.text;
            seg.proposal = null;
            changed = true;
          }
        }
        if (changed) {
          sheet.version += 1;
          sheet.tabs.script.version = sheet.version;
          sheet.tabs.board.due = 2;
          sheet.versions.unshift({
            version: sheet.version,
            at: '2026-12-25T22:05:00+08:00',
            where: '制作台',
            by: null,
            what: '用了 AI 的改法',
            kept: null,
          });
        }
        return {
          status: 200,
          json: {
            ok: true,
            data: {
              version: sheet.version,
              segments: structuredClone(sheet.script.segments),
              affects: sheet.script.affects,
              seconds: sheet.script.seconds,
              moved: [],
              clashes: [],
            },
          },
        };
      }
      return {status: 200, json: {ok: true, data: {}}};
    };

    const makeCtx = () => {
      const c = new AbortController();
      const cleanups = [];
      return {
        root: host,
        projectId: sheet.projectId,
        screen: 'script',
        draft: {},
        signal: c.signal,
        onDispose: fn => cleanups.push(fn),
        go: (target, params) => navs.push({target, params}),
        run: (op, args, opts) => window.__deskRun(op, args, {
          ...opts,
          signal: opts?.signal ? AbortSignal.any([c.signal, opts.signal]) : c.signal,
        }),
        _abort: () => { c.abort(); cleanups.forEach(fn => fn()); },
      };
    };

    const ctx = makeCtx();
    await mount(ctx);

    const renderedText = host.innerText;
    const bodyFontSize = getComputedStyle(host.querySelector('[data-design-id="script-paper"] .prose')).fontSize;
    const initHeaderMeta = host.querySelector('[data-design-id="script-paper"] header small').textContent.trim();
    const initAdopt = host.querySelector('[data-adopt]')?.textContent.trim();
    const initDock = host.querySelector('[data-design-id="script-bar"]').innerText;

    // Toggle "看原来的"
    const seg2 = host.querySelector('[data-seg-id="sg_b2"]');
    const oldBefore = seg2.querySelector('[data-oldline]').hidden;
    seg2.querySelector('[data-oldshow]').click();
    const oldAfter = seg2.querySelector('[data-oldline]').hidden;
    seg2.querySelector('[data-oldshow]').click();

    // Verify invented label
    const inventedText = seg2.querySelector('.mind')?.textContent.trim();

    // Click "用这句" on sg_b2
    seg2.querySelector('[data-use="1"]').click();
    await window.__waitUntil(
      () => calls.filter(c => c.op === 'script.use').length >= 1
        && !host.querySelector('[data-seg-id="sg_b2"] [data-use]')
        && host.querySelector('[data-adopt]')?.textContent.trim() === '1 处都用'
        && host.querySelector('[data-design-id="script-bar"]')?.innerText.includes('有 1 处改法等你定'),
      'script.use #1',
    );
    const use1Calls = calls.filter(c => c.op === 'script.use');
    const afterUse1Adopt = host.querySelector('[data-adopt]')?.textContent.trim();
    const afterUse1Dock = host.querySelector('[data-design-id="script-bar"]').innerText;
    const seg2AfterUse1 = host.querySelector('[data-seg-id="sg_b2"]');
    const seg2HasUnderline = Boolean(seg2AfterUse1.querySelector('u'));
    const seg2HasBtns = Boolean(seg2AfterUse1.querySelector('[data-use]'));

    // Click "不要" on sg_c3
    host.querySelector('[data-seg-id="sg_c3"] [data-use="0"]').click();
    await window.__waitUntil(
      () => calls.filter(c => c.op === 'script.use').length >= 2
        && !host.querySelector('[data-seg-id="sg_c3"] [data-use]')
        && !(host.querySelector('[data-adopt]') && !host.querySelector('[data-adopt]').closest('[hidden]')),
      'script.use #2',
    );
    const use2Calls = calls.filter(c => c.op === 'script.use');
    const adoptEl2 = host.querySelector('[data-adopt]');
    const afterUse2Adopt = Boolean(adoptEl2 && !adoptEl2.closest('[hidden]'));
    const afterUse2Dock = host.querySelector('[data-design-id="script-bar"]').innerText;
    const seg3Text = host.querySelector('[data-seg-id="sg_c3"] [data-seg-text]').textContent;

    // Dock navigation buttons
    host.querySelector('[data-design-id="script-bar"] [data-go="direct"]').click();
    host.querySelector('[data-design-id="script-bar"] [data-go="board"]').click();

    ctx._abort();
    return {
      renderedText, bodyFontSize, initHeaderMeta, initAdopt, initDock,
      oldBefore, oldAfter, inventedText,
      use1Count: use1Calls.length, use1Args: use1Calls[0]?.args,
      afterUse1Adopt, afterUse1Dock, seg2HasUnderline, seg2HasBtns,
      use2Count: use2Calls.length, use2Args: use2Calls[1]?.args,
      afterUse2Adopt, afterUse2Dock, seg3Text,
      navTargets: navs.map(n => n.target),
    };
  }, fixture);

  for (const w of FORBIDDEN) {
    assert.equal(decideCheck.renderedText.includes(w), false, `forbidden word "${w}" in script page`);
  }
  assert.equal(decideCheck.bodyFontSize, '17px', 'body text must be 17px');
  assert.ok(decideCheck.initHeaderMeta.includes('第 5 版') && decideCheck.initHeaderMeta.includes('6 段'));
  assert.equal(decideCheck.initAdopt, '2 处都用');
  assert.ok(decideCheck.initDock.includes('有 2 处改法等你定'));
  assert.ok(decideCheck.initDock.includes('2、3'));
  assert.equal(decideCheck.oldBefore, true);
  assert.equal(decideCheck.oldAfter, false);
  assert.equal(decideCheck.inventedText, '「改了九遍」是 AI 编的例子，用之前换成真事');
  assert.equal(decideCheck.use1Count, 1, 'clicking 用这句 must send script.use exactly once');
  assert.deepEqual(decideCheck.use1Args.items, [{id: 'sg_b2', use: true}]);
  assert.equal(decideCheck.seg2HasUnderline, false);
  assert.equal(decideCheck.seg2HasBtns, false);
  assert.equal(decideCheck.afterUse1Adopt, '1 处都用');
  assert.ok(decideCheck.afterUse1Dock.includes('有 1 处改法等你定'));
  assert.equal(decideCheck.use2Count, 2, 'clicking 不要 must send script.use once more');
  assert.deepEqual(decideCheck.use2Args.items, [{id: 'sg_c3', use: false}]);
  assert.equal(decideCheck.afterUse2Adopt, false);
  assert.ok(decideCheck.afterUse2Dock.includes('第 7 版已保存'));
  assert.ok(decideCheck.afterUse2Dock.includes('还是按旧稿配的'));
  assert.equal(decideCheck.seg3Text, '后来我翻了后台，最差的那条也有八百人看过。');
  assert.deepEqual(decideCheck.navTargets, ['direct', 'board']);

  // 2) Bulk "2 处都用" sends single script.use with both items
  await setupShell();
  const bulkCheck = await page.evaluate(async (fx) => {
    const {mount} = await import('/pages/script.js');
    const host = document.getElementById('desk-page');
    const useCalls = [];
    const sheet = structuredClone(fx.scriptPage);
    const c = new AbortController();
    const cleanups = [];
    window.__deskHttpMock = async (op, args) => {
      if (op === 'script.show') return {status: 200, json: {ok: true, data: structuredClone(sheet)}};
      if (op === 'script.use') {
        useCalls.push(args);
        return {status: 200, json: {ok: true, data: {version: 6, segments: sheet.script.segments.map(s => ({...s, text: s.proposal?.text ?? s.text, proposal: null})), affects: [2, 3], seconds: 36}}};
      }
      return {status: 200, json: {ok: true, data: {}}};
    };
    await mount({
      root: host, projectId: sheet.projectId, screen: 'script', draft: {},
      signal: c.signal, onDispose: fn => cleanups.push(fn), go: () => {},
      run: (op, args, opts) => window.__deskRun(op, args, {
        ...opts,
        signal: opts?.signal ? AbortSignal.any([c.signal, opts.signal]) : c.signal,
      }),
    });
    host.querySelector('[data-adopt]').click();
    await window.__waitUntil(() => useCalls.length >= 1, 'script.use not called after adopt');
    c.abort(); cleanups.forEach(fn => fn());
    return useCalls;
  }, fixture);
  assert.equal(bulkCheck.length, 1);
  assert.deepEqual(bulkCheck[0].items, [{id: 'sg_b2', use: true}, {id: 'sg_c3', use: true}]);

  // 3) Editing: lock protection, IME Enter guard, Enter split, Backspace merge, paste multi-line, ctx.draft refresh persistence
  await setupShell();
  const editCheck = await page.evaluate(async (fx) => {
    const {mount} = await import('/pages/script.js');
    const host = document.getElementById('desk-page');
    const sheet = structuredClone(fx.scriptPage);
    sheet.script.segments.forEach(s => { s.proposal = null; });
    const draft = {};
    const draftCalls = [];
    const lockCalls = [];
    const c = new AbortController();
    const cleanups = [];
    window.__deskHttpMock = async (op, args) => {
      if (op === 'script.show') return {status: 200, json: {ok: true, data: structuredClone(sheet)}};
      if (op === 'script.lock') {
        lockCalls.push(args);
        const s = sheet.script.segments.find(x => x.id === args.segmentId);
        if (s) s.locked = args.locked;
        sheet.version += 1;
        return {status: 200, json: {ok: true, data: {version: sheet.version, segmentId: args.segmentId, locked: args.locked, segments: structuredClone(sheet.script.segments)}}};
      }
      if (op === 'script.draft') {
        draftCalls.push(args);
        sheet.version += 1;
        return {status: 200, json: {ok: true, data: {version: sheet.version, saved: [], clashes: [], segments: structuredClone(sheet.script.segments)}}};
      }
      return {status: 200, json: {ok: true, data: {}}};
    };
    const ctx = {
      root: host, projectId: sheet.projectId, screen: 'script', draft,
      signal: c.signal, onDispose: fn => cleanups.push(fn), go: () => {},
      run: (op, args, opts) => window.__deskRun(op, args, {
        ...opts,
        signal: opts?.signal ? AbortSignal.any([c.signal, opts.signal]) : c.signal,
      }),
    };
    await mount(ctx);

    // Locked segment cannot edit & clicking hints "先点小锁解开"
    const seg1P = host.querySelector('[data-seg-id="sg_a1"] [data-seg-text]');
    const seg1Editable = seg1P.getAttribute('contenteditable');
    seg1P.click();
    await window.__waitUntil(
      () => document.querySelector('.sf-toast')?.textContent.trim() === '先点小锁解开',
      'lock hint toast missing'
    );
    const lockHint = document.querySelector('.sf-toast')?.textContent.trim();

    // IME composing Enter does NOT split segment
    const countBeforeIme = host.querySelectorAll('[data-seg-id]').length;
    const seg4P = host.querySelector('[data-seg-id="sg_d4"] [data-seg-text]');
    seg4P.focus();
    seg4P.dispatchEvent(new CompositionEvent('compositionstart', {bubbles: true}));
    seg4P.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', isComposing: true, bubbles: true, cancelable: true}));
    const countDuringIme = host.querySelectorAll('[data-seg-id]').length;
    seg4P.dispatchEvent(new CompositionEvent('compositionend', {bubbles: true}));

    // Real Enter splits segment at caret offset 4
    const range = document.createRange();
    range.setStart(seg4P.firstChild, 4);
    range.collapse(true);
    const sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
    seg4P.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true, cancelable: true}));
    await window.__waitUntil(
      () => host.querySelectorAll('[data-seg-id]').length === countBeforeIme + 1,
      'Enter did not split segment'
    );
    const itemsAfterSplit = [...host.querySelectorAll('[data-seg-id]')];
    const countAfterSplit = itemsAfterSplit.length;
    const newSegId = itemsAfterSplit[4]?.dataset.segId || '';
    const splitLeft = itemsAfterSplit[3]?.querySelector('[data-seg-text]').textContent;
    const splitRight = itemsAfterSplit[4]?.querySelector('[data-seg-text]').textContent;

    // Backspace at offset 0 of new segment merges back
    const newP = itemsAfterSplit[4].querySelector('[data-seg-text]');
    const r2 = document.createRange();
    r2.setStart(newP.firstChild, 0);
    r2.collapse(true);
    sel.removeAllRanges();
    sel.addRange(r2);
    newP.dispatchEvent(new KeyboardEvent('keydown', {key: 'Backspace', bubbles: true, cancelable: true}));
    await window.__waitUntil(
      () => host.querySelectorAll('[data-seg-id]').length === countBeforeIme,
      'Backspace did not merge segment'
    );
    const countAfterMerge = host.querySelectorAll('[data-seg-id]').length;
    const mergedText = host.querySelectorAll('[data-seg-id]')[3].querySelector('[data-seg-text]').textContent;

    // Type text and simulate refresh (keep draft object, remount against stale server sheet)
    const seg6P = host.querySelector('[data-seg-id="sg_f6"] [data-seg-text]');
    seg6P.focus();
    seg6P.textContent = '做得不好，也先发出去，下周继续。';
    seg6P.dispatchEvent(new Event('input', {bubbles: true}));
    const savedDraftSnapshot = structuredClone(ctx.draft);
    c.abort(); cleanups.forEach(fn => fn());

    // Remount with restored draft against OLD server sheet
    const c2 = new AbortController();
    const cleanups2 = [];
    host.replaceChildren();
    window.__deskHttpMock = async (op) => {
      if (op === 'script.show') return {status: 200, json: {ok: true, data: structuredClone(fx.scriptPage)}};
      return {status: 200, json: {ok: true, data: {version: 6, saved: [], clashes: []}}};
    };
    await mount({
      root: host, projectId: sheet.projectId, screen: 'script', draft: savedDraftSnapshot,
      signal: c2.signal, onDispose: fn => cleanups2.push(fn), go: () => {},
      run: (op, args, opts) => window.__deskRun(op, args, {
        ...opts,
        signal: opts?.signal ? AbortSignal.any([c2.signal, opts.signal]) : c2.signal,
      }),
    });
    const textAfterRefresh = host.querySelector('[data-seg-id="sg_f6"] [data-seg-text]')?.textContent;
    c2.abort(); cleanups2.forEach(fn => fn());

    // Multi-line paste splits into multiple segments
    const c3 = new AbortController();
    const cleanups3 = [];
    const pasteSheet = structuredClone(fx.scriptPage);
    pasteSheet.script.segments.forEach(s => { s.proposal = null; });
    host.replaceChildren();
    window.__deskHttpMock = async (op) => {
      if (op === 'script.show') return {status: 200, json: {ok: true, data: structuredClone(pasteSheet)}};
      return {status: 200, json: {ok: true, data: {version: 6, saved: [], clashes: []}}};
    };
    await mount({
      root: host, projectId: pasteSheet.projectId, screen: 'script', draft: {},
      signal: c3.signal, onDispose: fn => cleanups3.push(fn), go: () => {},
      run: (op, args, opts) => window.__deskRun(op, args, {
        ...opts,
        signal: opts?.signal ? AbortSignal.any([c3.signal, opts.signal]) : c3.signal,
      }),
    });
    const pasteTarget = host.querySelector('[data-seg-id="sg_f6"] [data-seg-text]');
    pasteTarget.focus();
    const pr = document.createRange();
    pr.setStart(pasteTarget.firstChild, pasteTarget.textContent.length);
    pr.collapse(true);
    window.getSelection().removeAllRanges();
    window.getSelection().addRange(pr);
    const dt = new DataTransfer();
    dt.setData('text/plain', '第一新行\n第二新行\n第三新行');
    pasteTarget.dispatchEvent(new ClipboardEvent('paste', {clipboardData: dt, bubbles: true, cancelable: true}));
    await window.__waitUntil(
      () => host.querySelectorAll('[data-seg-id]').length === 8,
      'paste did not add segments'
    );
    const pasteCount = host.querySelectorAll('[data-seg-id]').length;
    const pastedTexts = [...host.querySelectorAll('[data-seg-id]')].slice(5).map(el => el.querySelector('[data-seg-text]').textContent);
    c3.abort(); cleanups3.forEach(fn => fn());

    return {
      seg1Editable, lockHint,
      countBeforeIme, countDuringIme,
      countAfterSplit, newSegId, splitLeft, splitRight,
      countAfterMerge, mergedText,
      textAfterRefresh,
      pasteCount, pastedTexts,
    };
  }, fixture);

  assert.equal(editCheck.seg1Editable, 'false');
  assert.equal(editCheck.lockHint, '先点小锁解开');
  assert.equal(editCheck.countDuringIme, editCheck.countBeforeIme, 'IME Enter must not split');
  assert.equal(editCheck.countAfterSplit, editCheck.countBeforeIme + 1);
  assert.ok(editCheck.newSegId.startsWith('new_'), `expected new_ temp id, got ${editCheck.newSegId}`);
  assert.equal(editCheck.splitLeft, '八百人，');
  assert.equal(editCheck.splitRight, '坐满一个小剧场。');
  assert.equal(editCheck.countAfterMerge, editCheck.countBeforeIme);
  assert.equal(editCheck.mergedText, '八百人，坐满一个小剧场。');
  assert.equal(editCheck.textAfterRefresh, '做得不好，也先发出去，下周继续。', 'refresh must preserve unsaved edits');
  assert.equal(editCheck.pasteCount, 8, 'pasting 3 lines must add 2 segments');
  assert.deepEqual(editCheck.pastedTexts, ['做得不好，也先发出去。第一新行', '第二新行', '第三新行']);

  // 4) Out-of-order save responses, segment ID rewrite without redrawing active node, 409 block_missing / block_clashed, clashes -> openPick, putPending & link.say
  await setupShell();
  const raceCheck = await page.evaluate(async (fx) => {
    const {mount} = await import('/pages/script.js');
    const host = document.getElementById('desk-page');
    const sheet = structuredClone(fx.scriptPage);
    sheet.script.segments.forEach(s => { s.proposal = null; });
    const pendingSaves = [];
    const putCalls = [];
    let currentSheet = structuredClone(sheet);
    const c = new AbortController();
    const cleanups = [];
    window.__deskHttpMock = async (op, args) => {
      if (op === 'script.show') return {status: 200, json: {ok: true, data: structuredClone(currentSheet)}};
      if (op === 'script.draft') {
        return await new Promise((resolve) => pendingSaves.push({args, resolve}));
      }
      if (op === 'script.put') {
        putCalls.push(args);
        currentSheet = {...currentSheet, link: {...currentSheet.link, putPending: false, say: null, state: 'same'}};
        return {status: 200, json: {ok: true, data: {ok: true}}};
      }
      return {status: 200, json: {ok: true, data: {}}};
    };
    await mount({
      root: host, projectId: sheet.projectId, screen: 'script', draft: {},
      signal: c.signal, onDispose: fn => cleanups.push(fn), go: () => {},
      run: (op, args, opts) => window.__deskRun(op, args, {
        ...opts,
        signal: opts?.signal ? AbortSignal.any([c.signal, opts.signal]) : c.signal,
      }),
    });

    // Trigger Save #1 (blur on seg 4) then Save #2 while #1 is in flight (serialized: only 1 in flight at a time!)
    const seg4Node = host.querySelector('[data-seg-id="sg_d4"] [data-seg-text]');
    seg4Node.focus();
    seg4Node.textContent = '旧的一次修改';
    seg4Node.dispatchEvent(new Event('input', {bubbles: true}));
    seg4Node.dispatchEvent(new FocusEvent('focusout', {bubbles: true}));
    await window.__waitUntil(() => pendingSaves.length >= 1, 'save #1 in flight');

    seg4Node.focus();
    seg4Node.textContent = '新的一次修改';
    seg4Node.dispatchEvent(new Event('input', {bubbles: true}));
    seg4Node.dispatchEvent(new FocusEvent('focusout', {bubbles: true}));
    await new Promise(r => setTimeout(r, 30));
    const inFlightOnlyOne = pendingSaves.length === 1;

    // Resolve Save #1 (renames sg_d4 -> p_realid000001). Save #2 runs next automatically with '新的一次修改'!
    const baseSegs1 = structuredClone(sheet.script.segments);
    baseSegs1[3].text = '旧的一次修改';
    baseSegs1[3].id = 'p_realid000001';
    pendingSaves[0].resolve({
      status: 200,
      json: {ok: true, data: {version: 6, saved: ['p_realid000001'], renamed: {sg_d4: 'p_realid000001'}, clashes: [], segments: baseSegs1}},
    });
    await window.__waitUntil(() => pendingSaves.length >= 2, 'save #2 queued');
    const afterSave1Queued = pendingSaves.length === 2;
    const baseSegs2 = structuredClone(baseSegs1);
    baseSegs2[3].text = '新的一次修改';
    pendingSaves[1].resolve({
      status: 200,
      json: {ok: true, data: {version: 7, saved: ['p_realid000001'], renamed: {sg_d4: 'p_realid000001'}, clashes: [], segments: baseSegs2}},
    });
    await window.__waitUntil(
      () => host.querySelectorAll('[data-seg-id]')[3]?.dataset.segId === 'p_realid000001'
        && host.querySelectorAll('[data-seg-id]')[3]?.querySelector('[data-seg-text]')?.textContent === '新的一次修改',
      'save #2 applied',
    );
    const afterSave2Id = host.querySelectorAll('[data-seg-id]')[3].dataset.segId;
    const sameNodeAfterRewrite = host.querySelectorAll('[data-seg-id]')[3].querySelector('[data-seg-text]') === seg4Node;
    const textAfterSave2 = host.querySelectorAll('[data-seg-id]')[3].querySelector('[data-seg-text]').textContent;

    // 409 block_missing retries once, then keeps typed text and shows human copy by error code
    const seg6Node = host.querySelector('[data-seg-id="sg_f6"] [data-seg-text]');
    seg6Node.focus();
    seg6Node.textContent = '留着这句话不能丢';
    seg6Node.dispatchEvent(new Event('input', {bubbles: true}));
    seg6Node.dispatchEvent(new FocusEvent('focusout', {bubbles: true}));
    await window.__waitUntil(() => pendingSaves.length >= 3, '409 block_missing #1');
    pendingSaves[2].resolve({status: 409, json: {ok: false, error: {code: 'block_missing', message: 'missing'}}});
    await window.__waitUntil(() => pendingSaves.length >= 4, '409 block_missing retry');
    pendingSaves[3].resolve({status: 409, json: {ok: false, error: {code: 'block_missing', message: 'missing'}}});
    await window.__waitUntil(() => document.querySelector('.sf-toast')?.textContent.includes('已经不在了'), 'toast after 409 block_missing');
    const textAfter409 = seg6Node.textContent;
    const toastAfter409 = document.querySelector('.sf-toast')?.textContent.trim();

    // 409 block_clashed also keeps typed text and shows human copy by error code
    seg6Node.focus();
    seg6Node.textContent = '两边撞了也要留着';
    seg6Node.dispatchEvent(new Event('input', {bubbles: true}));
    seg6Node.dispatchEvent(new FocusEvent('focusout', {bubbles: true}));
    await window.__waitUntil(() => pendingSaves.length >= 5, '409 block_clashed #1');
    pendingSaves[4].resolve({status: 409, json: {ok: false, error: {code: 'block_clashed', message: 'clashed'}}});
    await window.__waitUntil(() => pendingSaves.length >= 6, '409 block_clashed retry');
    pendingSaves[5].resolve({status: 409, json: {ok: false, error: {code: 'block_clashed', message: 'clashed'}}});
    await window.__waitUntil(() => document.querySelector('.sf-toast')?.textContent.includes('两边都改过'), 'toast after 409 block_clashed');
    const textAfterClashed409 = seg6Node.textContent;
    const toastAfterClashed409 = document.querySelector('.sf-toast')?.textContent.trim();

    // 200 clashes with TWO items: while still focused it does NOT pop; once blurred it pops #1, then closing pops #2!
    seg6Node.focus();
    seg6Node.textContent = '这边又改了一次';
    seg6Node.dispatchEvent(new Event('input', {bubbles: true}));
    seg6Node.blur();
    await window.__waitUntil(() => pendingSaves.length >= 7, 'clash save in flight');
    pendingSaves[6].resolve({
      status: 200,
      json: {
        ok: true,
        data: {
          version: 8,
          saved: [],
          clashes: [
            {no: 6, id: 'sg_f6', deskText: '那边的话', hereText: '这边又改了一次'},
            {no: 5, id: 'sg_e5', deskText: '第五段那边', hereText: '第五段这边'},
          ],
          segments: baseSegs2,
        },
      },
    });
    await window.__waitUntil(() => document.querySelector('dialog.pickd[open] h2')?.textContent.includes('第 6 段'), 'pick dialog #1');
    const pick1Title = document.querySelector('dialog.pickd[open] h2')?.textContent.trim() || '';
    document.querySelector('dialog.pickd [data-pickno]')?.click();
    await window.__waitUntil(() => document.querySelector('dialog.pickd[open] h2')?.textContent.includes('第 5 段'), 'pick dialog #2');
    const pick2Title = document.querySelector('dialog.pickd[open] h2')?.textContent.trim() || '';
    document.querySelector('dialog.pickd [data-pickno]')?.click();
    await window.__waitUntil(() => !document.querySelector('dialog.pickd[open]'), 'pick dialog closed');

    c.abort(); cleanups.forEach(fn => fn());

    // putPending + link.say test
    host.replaceChildren();
    currentSheet = structuredClone(sheet);
    currentSheet.link = {...currentSheet.link, state: 'waiting', putPending: true, say: '上传慢了，等会再试'};
    const c2 = new AbortController();
    const cleanups2 = [];
    await mount({
      root: host, projectId: sheet.projectId, screen: 'script', draft: {},
      signal: c2.signal, onDispose: fn => cleanups2.push(fn), go: () => {},
      run: (op, args, opts) => window.__deskRun(op, args, {
        ...opts,
        signal: opts?.signal ? AbortSignal.any([c2.signal, opts.signal]) : c2.signal,
      }),
    });
    const twinPendingText = host.querySelector('.twin').innerText;
    host.querySelector('[data-put-resume]')?.click();
    await window.__waitUntil(() => putCalls.length >= 1, 'put resume call');
    c2.abort(); cleanups2.forEach(fn => fn());

    return {
      inFlightOnlyOne, afterSave1Queued,
      afterSave2Id, sameNodeAfterRewrite, textAfterSave2,
      textAfter409, toastAfter409, textAfterClashed409, toastAfterClashed409,
      pick1Title, pick2Title,
      twinPendingText, putCallsCount: putCalls.length,
    };
  }, fixture);

  assert.equal(raceCheck.inFlightOnlyOne, true, 'only one script.draft may be in flight');
  assert.equal(raceCheck.afterSave1Queued, true, 'queued save must fire right after first finishes');
  assert.equal(raceCheck.afterSave2Id, 'p_realid000001');
  assert.equal(raceCheck.sameNodeAfterRewrite, true, 'must not recreate active paragraph node on ID change');
  assert.equal(raceCheck.textAfterSave2, '新的一次修改');
  assert.equal(raceCheck.textAfter409, '留着这句话不能丢', '409 block_missing must keep typed text');
  assert.equal(raceCheck.toastAfter409, '这一段已经不在了，你的字先留着');
  assert.equal(raceCheck.textAfterClashed409, '两边撞了也要留着', '409 block_clashed must keep typed text');
  assert.equal(raceCheck.toastAfterClashed409, '这一段两边都改过，先挑一句');
  assert.equal(raceCheck.pick1Title, '第 6 段两边都改过');
  assert.equal(raceCheck.pick2Title, '第 5 段两边都改过');
  assert.ok(raceCheck.twinPendingText.includes('正在放到策划台，还没放完'));
  assert.ok(raceCheck.twinPendingText.includes('上传慢了，等会再试'));
  assert.equal(raceCheck.putCallsCount, 1);

  // 4b) R2 core interaction tests:
  //   - typing + 3 background reads preserves activeElement, caret offset, and DOM node
  //   - split while saving produces no duplicate
  //   - desk edits untouched segment while user edits another -> both kept
  //   - offline/fail shows '还没存上，正在重试', reconnect succeeds
  //   - beforeinput insertParagraph/insertLineBreak & Shift+Enter split; empty segment collapses on blur
  await setupShell();
  const r2Check = await page.evaluate(async (fx) => {
    const {mount} = await import('/pages/script.js');
    const host = document.getElementById('desk-page');
    let serverSheet = structuredClone(fx.scriptPage);
    serverSheet.script.segments.forEach(s => { s.proposal = null; });
    serverSheet.link.state = 'local_only';
    let failDraft = false;
    let draftCount = 0;
    let nextReal = 1;
    let holdDraft = null;

    const c = new AbortController();
    const cleanups = [];
    window.__deskHttpMock = async (op, args) => {
      if (op === 'script.show') return {status: 200, json: {ok: true, data: structuredClone(serverSheet)}};
      if (op === 'script.draft') {
        draftCount += 1;
        if (holdDraft) return await holdDraft(args);
        if (failDraft) return {status: 503, json: {ok: false, error: {code: 'desk_away', message: 'net'}}};
        const renamed = {};
        for (const ch of args.changes) {
          if (ch.drop) {
            const i = serverSheet.script.segments.findIndex(s => s.id === ch.id);
            if (i >= 0) serverSheet.script.segments.splice(i, 1);
          } else if (ch.after !== undefined) {
            const existing = serverSheet.script.segments.find(s => s.id === ch.id);
            if (existing) {
              existing.text = ch.text;
            } else {
              const rid = `p_srv_${nextReal++}`;
              renamed[ch.id] = rid;
              const ai = ch.after ? serverSheet.script.segments.findIndex(s => s.id === ch.after) : -1;
              serverSheet.script.segments.splice(ai + 1, 0, {id: rid, no: ai + 2, text: ch.text, locked: false, proposal: null});
            }
          } else {
            const s = serverSheet.script.segments.find(x => x.id === ch.id);
            if (s) s.text = ch.text;
          }
        }
        serverSheet.version += 1;
        serverSheet.script.segments.forEach((s, i) => { s.no = i + 1; });
        return {status: 200, json: {ok: true, data: {version: serverSheet.version, clashes: [], renamed, segments: structuredClone(serverSheet.script.segments)}}};
      }
      return {status: 200, json: {ok: true, data: {}}};
    };
    const mounted = await mount({
      root: host, projectId: serverSheet.projectId, screen: 'script', draft: {},
      signal: c.signal, onDispose: fn => cleanups.push(fn), go: () => {},
      run: (op, args, opts) => window.__deskRun(op, args, {
        ...opts,
        signal: opts?.signal ? AbortSignal.any([c.signal, opts.signal]) : c.signal,
      }),
    });

    // A) Typing + 3 background reads keeps activeElement, exact node, and caret offset
    const seg4P = host.querySelector('[data-seg-id="sg_d4"] [data-seg-text]');
    seg4P.focus();
    seg4P.textContent = '八百人看完了';
    const r = document.createRange();
    r.setStart(seg4P.firstChild, 3);
    r.collapse(true);
    window.getSelection().removeAllRanges();
    window.getSelection().addRange(r);
    seg4P.dispatchEvent(new Event('input', {bubbles: true}));

    for (let i = 0; i < 3; i += 1) {
      serverSheet.script.segments[1].text = `策划台改第 ${i + 1} 次`;
      serverSheet.version += 1;
      await mounted.refresh({silent: true});
    }
    const sel = window.getSelection();
    const caretCheck = {
      sameNode: host.querySelector('[data-seg-id="sg_d4"] [data-seg-text]') === seg4P,
      activeIsSeg4: document.activeElement === seg4P,
      caretOffset: sel.rangeCount ? sel.getRangeAt(0).startOffset : -1,
      seg2Updated: host.querySelector('[data-seg-id="sg_b2"] [data-seg-text]').textContent,
    };

    // B) Desk edit on untouched seg 2 + user edit on seg 4 -> both saved cleanly
    seg4P.dispatchEvent(new FocusEvent('focusout', {bubbles: true}));
    await window.__waitUntil(
      () => serverSheet.script.segments.find(s => s.id === 'sg_d4')?.text === '八百人看完了',
      'seg 4 saved',
    );
    const bothKept = {
      seg2: serverSheet.script.segments.find(s => s.id === 'sg_b2')?.text,
      seg4: serverSheet.script.segments.find(s => s.id === 'sg_d4')?.text,
    };

    // C) Split while a save is in flight -> no duplicate!
    let resolveInFlight;
    holdDraft = () => new Promise(res => { resolveInFlight = res; });
    const seg6P = host.querySelector('[data-seg-id="sg_f6"] [data-seg-text]');
    seg6P.focus();
    seg6P.textContent = '先发出去';
    seg6P.dispatchEvent(new Event('input', {bubbles: true}));
    seg6P.dispatchEvent(new FocusEvent('focusout', {bubbles: true}));
    await window.__waitUntil(() => typeof resolveInFlight === 'function', 'holdDraft started');
    // Split seg 6 via Shift+Enter while save is in flight
    seg6P.focus();
    const sr = document.createRange();
    sr.setStart(seg6P.firstChild, 2);
    sr.collapse(true);
    window.getSelection().removeAllRanges();
    window.getSelection().addRange(sr);
    seg6P.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', shiftKey: true, bubbles: true, cancelable: true}));
    holdDraft = null;
    serverSheet.script.segments[5].text = '先发出去';
    serverSheet.version += 1;
    resolveInFlight({status: 200, json: {ok: true, data: {version: serverSheet.version, clashes: [], renamed: {}, segments: structuredClone(serverSheet.script.segments)}}});
    await window.__waitUntil(() => serverSheet.script.segments.map(s => s.text).includes('出去'), 'split save #1');
    // Trigger final flush by blurring new split segment
    document.activeElement?.dispatchEvent(new FocusEvent('focusout', {bubbles: true}));
    await window.__waitUntil(() => serverSheet.script.segments.map(s => s.text).includes('先发'), 'split save #2');
    const textsAfterSplit = serverSheet.script.segments.map(s => s.text);

    // D) Offline fail shows '还没存上，正在重试', then reconnect saves
    failDraft = true;
    const lastP = host.querySelectorAll('[data-seg-text]')[host.querySelectorAll('[data-seg-text]').length - 1];
    lastP.focus();
    lastP.textContent = '断网打的字';
    lastP.dispatchEvent(new Event('input', {bubbles: true}));
    lastP.dispatchEvent(new FocusEvent('focusout', {bubbles: true}));
    await window.__waitUntil(
      () => host.querySelector('[data-design-id="script-bar"] b')?.textContent.trim() === '还没存上，正在重试',
      'offline retry dock',
    );
    const dockDuringFail = host.querySelector('[data-design-id="script-bar"] b').textContent.trim();
    failDraft = false;
    await mounted.refresh({silent: true});
    // Trigger blur/flush after reconnect
    lastP.focus();
    lastP.dispatchEvent(new FocusEvent('focusout', {bubbles: true}));
    await window.__waitUntil(
      () => host.querySelector('[data-design-id="script-bar"] b')?.textContent.includes('已保存'),
      'saved dock after reconnect',
    );
    const dockAfterRecover = host.querySelector('[data-design-id="script-bar"] b').textContent.trim();

    // E) beforeinput insertParagraph splits segment (mobile keyboard without keydown)
    const countBeforeBi = host.querySelectorAll('[data-seg-id]').length;
    lastP.focus();
    const biR = document.createRange();
    biR.setStart(lastP.firstChild, 2);
    biR.collapse(true);
    window.getSelection().removeAllRanges();
    window.getSelection().addRange(biR);
    lastP.dispatchEvent(new InputEvent('beforeinput', {inputType: 'insertParagraph', bubbles: true, cancelable: true}));
    await window.__waitUntil(() => host.querySelectorAll('[data-seg-id]').length === countBeforeBi + 1, 'beforeinput split');
    const countAfterBi = host.querySelectorAll('[data-seg-id]').length;

    // F) Clearing the newly created segment and blurring collapses it
    const emptyNewP = host.querySelectorAll('[data-seg-text]')[host.querySelectorAll('[data-seg-text]').length - 1];
    emptyNewP.textContent = '   ';
    emptyNewP.dispatchEvent(new Event('input', {bubbles: true}));
    emptyNewP.dispatchEvent(new FocusEvent('focusout', {bubbles: true}));
    await window.__waitUntil(() => host.querySelectorAll('[data-seg-id]').length === countBeforeBi, 'empty blur collapse');
    const countAfterEmptyBlur = host.querySelectorAll('[data-seg-id]').length;

    c.abort(); cleanups.forEach(fn => fn());
    return {caretCheck, bothKept, textsAfterSplit, dockDuringFail, dockAfterRecover, countBeforeBi, countAfterBi, countAfterEmptyBlur};
  }, fixture);

  assert.equal(r2Check.caretCheck.sameNode, true, 'active paragraph DOM node must survive 3 background reads');
  assert.equal(r2Check.caretCheck.activeIsSeg4, true, 'document.activeElement must stay on active segment');
  assert.equal(r2Check.caretCheck.caretOffset, 3, 'caret offset must stay unchanged');
  assert.equal(r2Check.caretCheck.seg2Updated, '策划台改第 3 次', 'untouched segment follows server');
  assert.equal(r2Check.bothKept.seg2, '策划台改第 3 次');
  assert.equal(r2Check.bothKept.seg4, '八百人看完了');
  assert.equal(r2Check.textsAfterSplit.filter(t => t === '出去').length, 1, `duplicate split segment: ${JSON.stringify(r2Check.textsAfterSplit)}`);
  assert.equal(r2Check.textsAfterSplit.filter(t => t === '先发').length, 1);
  assert.equal(r2Check.dockDuringFail, '还没存上，正在重试');
  assert.ok(r2Check.dockAfterRecover.includes('已保存'), `expected saved dock after reconnect, got ${r2Check.dockAfterRecover}`);
  assert.equal(r2Check.countAfterBi, r2Check.countBeforeBi + 1, 'beforeinput insertParagraph must split');
  assert.equal(r2Check.countAfterEmptyBlur, r2Check.countBeforeBi, 'emptying segment on blur must collapse it');

  // 5) Real-shell captures: pc (1440x900), w2 (1710x1050), m (390x844), ver-pc, ver-m
  const captureScenario = async ({proposals, tab, name, width, height}) => {
    await setupShell();
    await page.setViewportSize({width, height});
    await page.evaluate(async ({fx, proposals, tab}) => {
      if (window.__spAbort) window.__spAbort();
      const {mount} = await import('/pages/script.js');
      const host = document.getElementById('desk-page');
      const s = structuredClone(fx.scriptPage);
      if (!proposals) {
        s.version = 6;
        s.tabs.script.version = 6;
        s.tabs.board.due = 2;
        s.steps[0].note = '口播稿第 6 版';
        s.script.seconds = 36;
        s.script.segments[1].text = s.script.segments[1].proposal.text;
        s.script.segments[1].proposal = null;
        s.script.segments[2].text = s.script.segments[2].proposal.text;
        s.script.segments[2].proposal = null;
        s.versions.unshift({
          version: 6,
          at: new Date().toISOString(),
          where: '制作台',
          by: null,
          what: '用了 AI 的改法',
          kept: null,
          justNow: true,
        });
      }
      const c = new AbortController();
      const cleanups = [];
      window.__spAbort = () => { c.abort(); cleanups.forEach(fn => fn()); };
      window.__deskHttpMock = async () => ({status: 200, json: {ok: true, data: structuredClone(s)}});
      await mount({
        root: host, projectId: s.projectId, screen: 'script', draft: {},
        signal: c.signal, onDispose: fn => cleanups.push(fn), go: () => {},
        run: (op, args, opts) => window.__deskRun(op, args, {
          ...opts,
          signal: opts?.signal ? AbortSignal.any([c.signal, opts.signal]) : c.signal,
        }),
      });
      if (tab) host.querySelector(`[data-auxtab="${tab}"]`)?.click();
      window.scrollTo(0, 0);
    }, {fx: fixture, proposals, tab});
    await emitShot(name, width, height);
  };

  await captureScenario({proposals: true, tab: 'ai', name: 'script-pc-full', width: 1440, height: 900});
  await captureScenario({proposals: true, tab: 'ai', name: 'script-w2-full', width: 1710, height: 1050});
  // Verify step number color matches --ink-3, desktop prose line-height stays 29.75px, and closed aux toggle says 打开辅助栏
  const scriptStyle = await page.evaluate(() => {
    const numEl = document.querySelector('.sf-root .steps .todo .im .ty-label');
    const curEl = document.querySelector('.sf-root .steps .cur .im .ty-label');
    const proseEl = document.querySelector('.sf-root .mp .prose');
    const auxBtn = document.querySelector('[data-aux]');
    const closedBefore = auxBtn?.textContent?.trim();
    auxBtn?.click();
    const closedText = auxBtn?.textContent?.trim();
    auxBtn?.click();
    const probe = (el) => {
      if (!el) return null;
      const r = el.getBoundingClientRect();
      const cs = getComputedStyle(el);
      const hit = r.width > 0 && r.height > 0 ? document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2) : null;
      return {w: +r.width.toFixed(2), h: +r.height.toFixed(2), color: cs.color, fs: cs.fontSize, lh: cs.lineHeight, uncovered: Boolean(hit && (el.contains(hit) || hit.contains(el)))};
    };
    return {
      stepNumColor: numEl ? getComputedStyle(numEl).color : '',
      stepTodo: probe(numEl),
      stepCur: probe(curEl),
      proseDesktop: probe(proseEl),
      closedBefore,
      closedText,
    };
  });
  assert.equal(scriptStyle.stepNumColor, 'rgb(95, 110, 111)', `script step num color mismatch: ${JSON.stringify(scriptStyle)}`);
  assert.ok(scriptStyle.stepTodo?.w > 0 && scriptStyle.stepTodo?.h > 0 && scriptStyle.stepTodo?.uncovered, `script todo step num not visible: ${JSON.stringify(scriptStyle.stepTodo)}`);
  assert.equal(scriptStyle.stepCur?.color, 'rgb(24, 114, 122)', `script cur step num must stay --ac-soft: ${JSON.stringify(scriptStyle.stepCur)}`);
  assert.equal(scriptStyle.proseDesktop?.fs, '17px', `desktop prose fontSize must stay 17px: ${JSON.stringify(scriptStyle.proseDesktop)}`);
  assert.equal(scriptStyle.proseDesktop?.lh, '29.75px', `desktop prose lineHeight must stay 29.75px: ${JSON.stringify(scriptStyle.proseDesktop)}`);
  assert.equal(scriptStyle.closedText, '打开辅助栏', `aux toggle when closed must say 打开辅助栏: ${JSON.stringify(scriptStyle)}`);
  await waitFullHeightAndShot('script-u-full', 1594, 884, 2);
  await waitFullHeightAndShot('script-d-full', 1920, 1080, 1);
  await waitFullHeightAndShot('script-m-full', 390, 844, 2);
  await page.setViewportSize({width: 390, height: 844});
  await page.waitForTimeout(100);
  // F18e: verify mobile prose line-height (28px, fontSize 16px) and step circle colors/visibility
  const scriptMobAudit = await page.evaluate(() => {
    const p = document.querySelector('.sf-root .mp .prose');
    const numEl = document.querySelector('.sf-root .steps .todo .im .ty-label');
    const curEl = document.querySelector('.sf-root .steps .cur .im .ty-label');
    const probe = (el) => {
      if (!el) return null;
      const r = el.getBoundingClientRect();
      const cs = getComputedStyle(el);
      const hit = r.width > 0 && r.height > 0 ? document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2) : null;
      return {w: +r.width.toFixed(2), h: +r.height.toFixed(2), color: cs.color, fs: cs.fontSize, lh: parseFloat(cs.lineHeight), uncovered: Boolean(hit && (el.contains(hit) || hit.contains(el)))};
    };
    return {
      prose: probe(p),
      stepTodo: probe(numEl),
      stepCur: probe(curEl),
      paperH: +document.querySelector('.sf-root .paper').getBoundingClientRect().height.toFixed(2),
      scrollH: document.documentElement.scrollHeight,
    };
  });
  console.log('F18E_SCRIPT_MOB ' + JSON.stringify(scriptMobAudit));
  assert.ok(scriptMobAudit.prose && scriptMobAudit.prose.w > 0 && scriptMobAudit.prose.h > 0 && scriptMobAudit.prose.uncovered, `mobile prose not visible: ${JSON.stringify(scriptMobAudit.prose)}`);
  assert.equal(scriptMobAudit.prose.fs, '16px', `mobile prose fontSize must match draft 16px: ${JSON.stringify(scriptMobAudit.prose)}`);
  assert.ok(Math.abs(scriptMobAudit.prose.lh - 28) <= 1.0, `mobile prose lineHeight must match draft 28px: ${JSON.stringify(scriptMobAudit.prose)}`);
  assert.equal(scriptMobAudit.stepTodo?.color, 'rgb(95, 110, 111)', `mobile script todo step num must be --ink-3: ${JSON.stringify(scriptMobAudit.stepTodo)}`);
  assert.ok(scriptMobAudit.stepTodo?.w > 0 && scriptMobAudit.stepTodo?.h > 0 && scriptMobAudit.stepTodo?.uncovered, `mobile script todo step num not visible: ${JSON.stringify(scriptMobAudit.stepTodo)}`);
  assert.equal(scriptMobAudit.stepCur?.color, 'rgb(24, 114, 122)', `mobile script cur step num must be --ac-soft: ${JSON.stringify(scriptMobAudit.stepCur)}`);
  const scriptShortTaps = await page.evaluate(() => {
    __SHORT_TAPS_JS__
    return shortTaps();
  });
  assert.deepEqual(scriptShortTaps, [], `script mobile shortTaps must be empty: ${JSON.stringify(scriptShortTaps)}`);

  // Measure mobile dock layout & clipping causes in real browser
  const dockProbe = await page.evaluate(() => {
    const info = (sel) => {
      const el = document.querySelector(sel);
      if (!el) return null;
      const r = el.getBoundingClientRect();
      const cs = getComputedStyle(el);
      return {
        sel,
        top: Math.round(r.top),
        bottom: Math.round(r.bottom),
        height: Math.round(r.height),
        pos: cs.position,
        bottomCss: cs.bottom,
        overflow: cs.overflow,
        overflowY: cs.overflowY,
        marginTop: cs.marginTop,
        marginBottom: cs.marginBottom,
        paddingBottom: cs.paddingBottom,
        zIndex: cs.zIndex,
        display: cs.display,
      };
    };
    return {
      vh: window.innerHeight,
      scrollY: window.scrollY,
      scrollHeight: document.documentElement.scrollHeight,
      app: info('#app'),
      side: info('#app > .side'),
      main: info('#app > .main'),
      deskPage: info('#desk-page'),
      sfRoot: info('.sf-root'),
      sb: info('.sf-root .sb'),
      paper: info('.sf-root .paper'),
      dockSlot: info('.sf-dock-slot'),
      dock: info('.sf-root .dock'),
    };
  });

  // Capture mobile scrolled to middle (body visible above and below dock)
  await page.evaluate(() => window.scrollTo(0, 200));
  await page.waitForTimeout(50);
  const dockProbeMid = await page.evaluate(() => {
    const info = (sel) => {
      const el = document.querySelector(sel);
      if (!el) return null;
      const r = el.getBoundingClientRect();
      const cs = getComputedStyle(el);
      return {top: Math.round(r.top), bottom: Math.round(r.bottom), height: Math.round(r.height), pos: cs.position, bottomCss: cs.bottom, overflow: cs.overflow};
    };
    return {
      vh: window.innerHeight, scrollY: window.scrollY,
      side: info('#app > .side'), main: info('#app > .main'),
      deskPage: info('#desk-page'), paper: info('.sf-root .paper'),
      dockSlot: info('.sf-dock-slot'), dock: info('.sf-root .dock'),
      sb: info('.sf-root .sb'),
    };
  });
  await emitShot('script-m-mid', 390, 844);
  await page.evaluate(() => window.scrollTo(0, 0));

  // Check mobile overflow on script-m-full
  const mobOverflow = await page.evaluate(() =>
    document.documentElement.scrollWidth > document.documentElement.clientWidth
  );
  assert.equal(mobOverflow, false, '390px script page must not horizontally overflow');

  await captureScenario({proposals: false, tab: 'ver', name: 'script-ver-pc', width: 1440, height: 900});
  await captureScenario({proposals: false, tab: 'ver', name: 'script-ver-m', width: 390, height: 844});

  // Capture pick dialog on desktop & mobile (local-only / same-name clash)
  for (const [name, width, height] of [['script-pick-pc', 1440, 900], ['script-pick-m', 390, 844]]) {
    await setupShell();
    await page.setViewportSize({width, height});
    await page.evaluate(async (fx) => {
      if (window.__spAbort) window.__spAbort();
      const {mount} = await import('/pages/script.js');
      const {openPick} = await import('/ui/scriptframe.js');
      const host = document.getElementById('desk-page');
      const s = structuredClone(fx.scriptPage);
      s.link.state = 'local_only';
      const c = new AbortController();
      const cleanups = [];
      window.__spAbort = () => { c.abort(); cleanups.forEach(fn => fn()); };
      window.__deskHttpMock = async () => ({status: 200, json: {ok: true, data: structuredClone(s)}});
      await mount({
        root: host, projectId: s.projectId, screen: 'script', draft: {},
        signal: c.signal, onDispose: fn => cleanups.push(fn), go: () => {},
        run: (op, args, opts) => window.__deskRun(op, args, {
          ...opts,
          signal: opts?.signal ? AbortSignal.any([c.signal, opts.signal]) : c.signal,
        }),
      });
      openPick(
        {
          id: 'sg_c3', no: 3,
          deskText: '后来我去翻后台。最差的那条，也有八百个人看完了开头。',
          deskAt: '21:40',
          hereText: '后来我去翻后台。最差的那条，也有八百个人从头听到了尾。',
          hereAt: '21:52',
        },
        {labels: {left: '在别处改的', right: '在这里改的'}},
      );
    }, fixture);
    await emitShot(name, width, height);
    await page.evaluate(() => document.querySelectorAll('dialog.pickd').forEach(d => d.remove()));
  }

  // 6) 5 States per ODW/states.md: loading, empty (with "写第一版", dock hidden!), error ("稿子没读到，上一版还在"), denied, offline
  for (const st of ['loading', 'empty', 'error', 'denied', 'offline']) {
    await setupShell();
    await page.setViewportSize({width: 1440, height: 900});
    const stCheck = await page.evaluate(async ({fx, st}) => {
      if (window.__spAbort) window.__spAbort();
      const {mount} = await import('/pages/script.js');
      const host = document.getElementById('desk-page');
      const s = structuredClone(fx.scriptPage);
      const c = new AbortController();
      const cleanups = [];
      window.__spAbort = () => { c.abort(); cleanups.forEach(fn => fn()); };
      if (st === 'loading') {
        window.__deskHttpMock = () => new Promise(res => {
          c.signal.addEventListener('abort', () => res({abort: 'aborted'}), {once: true});
        });
        const p = mount({
          root: host, projectId: s.projectId, screen: 'script', draft: {},
          signal: c.signal, onDispose: fn => cleanups.push(fn), go: () => {},
          run: (op, args, opts) => window.__deskRun(op, args, {
            ...opts,
            signal: opts?.signal ? AbortSignal.any([c.signal, opts.signal]) : c.signal,
          }),
        });
        await window.__waitUntil(
          () => Boolean(host.querySelector('.sf-state [data-design-state="loading"]')),
          'loading skeleton did not appear'
        );
        void p;
        return {text: host.innerText, clickedEmpty: false, dockHidden: true};
      }
      let mode = st === 'empty' ? 'empty' : 'ok';
      window.__deskHttpMock = async (op) => {
        if (op === 'script.show') {
          if (mode === 'error') return {status: 500, json: {ok: false, error: {code: 'server_error', message: 'read fail'}}};
          if (mode === 'denied') return {status: 403, json: {ok: false, error: {code: 'forbidden', message: 'denied'}}};
          if (mode === 'offline') return {status: 503, json: {ok: false, error: {code: 'offline', message: 'offline'}}};
          if (mode === 'empty') {
            const e = structuredClone(s);
            e.script.segments = [];
            return {status: 200, json: {ok: true, data: e}};
          }
          return {status: 200, json: {ok: true, data: structuredClone(s)}};
        }
        return {status: 200, json: {ok: true, data: {}}};
      };
      const ctx = {
        root: host, projectId: s.projectId, screen: 'script', draft: {},
        signal: c.signal, onDispose: fn => cleanups.push(fn), go: () => {},
        run: (op, args, opts) => window.__deskRun(op, args, {
          ...opts,
          signal: opts?.signal ? AbortSignal.any([c.signal, opts.signal]) : c.signal,
        }),
      };
      const mounted = await mount(ctx);
      if (st !== 'empty') {
        mode = st;
        await mounted.refresh();
      }
      const text = host.innerText;
      let clickedEmpty = false;
      const dockEl = host.querySelector('[data-design-id="script-bar"]');
      const dockHidden = !dockEl || dockEl.hidden;
      if (st === 'empty') {
        const btn = host.querySelector('.sf-state [data-state-action]');
        clickedEmpty = btn?.textContent.trim() === '写第一版';
      }
      return {text, clickedEmpty, dockHidden};
    }, {fx: fixture, st});
    if (st === 'empty') {
      assert.equal(stCheck.clickedEmpty, true, 'empty state must offer 写第一版');
      assert.ok(stCheck.text.includes('还没有稿子'));
      assert.equal(stCheck.dockHidden, true, 'empty script must hide bottom dock');
    } else if (st === 'error') {
      assert.ok(stCheck.text.includes('稿子没读到，上一版还在'), `unexpected error text: ${stCheck.text}`);
      assert.equal(stCheck.text.includes('还没有稿子'), false, 'error must not look like empty script');
    }
    await emitShot(`state-${st}`, 1440, 900);
  }

  // L15 Item 3: offline on VERY FIRST read must clear skeleton title and show 没读到作品名, then recover
  await setupShell();
  const offlineFirstCheck = await page.evaluate(async (fx) => {
    const {mount} = await import('/pages/script.js');
    const host = document.getElementById('desk-page');
    const s = structuredClone(fx.scriptPage);
    let mode = 'offline';
    const c = new AbortController();
    window.__deskHttpMock = async (op) => {
      if (op === 'script.show') {
        if (mode === 'offline') return {status: 503, json: {ok: false, error: {code: 'offline', message: 'offline'}}};
        return {status: 200, json: {ok: true, data: structuredClone(s)}};
      }
      return {status: 200, json: {ok: true, data: {}}};
    };
    const mounted = await mount({
      root: host, projectId: s.projectId, screen: 'script', draft: {},
      signal: c.signal, onDispose: () => {}, go: () => {},
      run: (op, args, opts) => window.__deskRun(op, args, {
        ...opts,
        signal: opts?.signal ? AbortSignal.any([c.signal, opts.signal]) : c.signal,
      }),
    });
    const before = {
      skelCount: host.querySelectorAll('.sf-skel-title').length,
      title: (host.querySelector('.hd h1')?.textContent || '').trim(),
      offbarVisible: !host.querySelector('.sf-offbar')?.hidden,
    };
    mode = 'ok';
    await mounted.refresh();
    const after = {
      title: (host.querySelector('.hd h1')?.textContent || '').trim(),
      offbarHidden: Boolean(host.querySelector('.sf-offbar')?.hidden),
    };
    c.abort();
    return {before, after, expectedTitle: s.title};
  }, fixture);
  assert.equal(offlineFirstCheck.before.skelCount, 0, 'script offline first read must clear skeleton title');
  assert.equal(offlineFirstCheck.before.title, '没读到作品名', 'script offline first read must show 没读到作品名');
  assert.equal(offlineFirstCheck.before.offbarVisible, true, 'script offline bar must be visible');
  assert.equal(offlineFirstCheck.after.offbarHidden, true, 'script offline bar must hide after reconnect');
  assert.equal(offlineFirstCheck.after.title, offlineFirstCheck.expectedTitle, 'script title must recover after reconnect');

  // Verify clicking 写第一版 in empty state opens an editable new paragraph
  await setupShell();
  const emptyStartCheck = await page.evaluate(async (fx) => {
    const {mount} = await import('/pages/script.js');
    const host = document.getElementById('desk-page');
    const e = structuredClone(fx.scriptPage);
    e.script.segments = [];
    const c = new AbortController();
    const cleanups = [];
    window.__deskHttpMock = async () => ({status: 200, json: {ok: true, data: structuredClone(e)}});
    await mount({
      root: host, projectId: e.projectId, screen: 'script', draft: {},
      signal: c.signal, onDispose: fn => cleanups.push(fn), go: () => {},
      run: (op, args, opts) => window.__deskRun(op, args, {
        ...opts,
        signal: opts?.signal ? AbortSignal.any([c.signal, opts.signal]) : c.signal,
      }),
    });
    host.querySelector('.sf-state [data-state-action]').click();
    await window.__waitUntil(() => Boolean(host.querySelector('[data-seg-text]')), 'empty start paragraph');
    const p = host.querySelector('[data-seg-text]');
    const id = host.querySelector('[data-seg-id]')?.dataset.segId || '';
    const focused = document.activeElement === p;
    c.abort(); cleanups.forEach(fn => fn());
    return {hasP: Boolean(p), id, focused};
  }, fixture);
  assert.equal(emptyStartCheck.hasP, true);
  assert.ok(emptyStartCheck.id.startsWith('new_'));
  assert.equal(emptyStartCheck.focused, true);

  // 7) R3 real-HTTP regression checks (real click '去看分镜' with 300ms HTTP delay,
  //    keepalive on pagehide, non-retryable dock copy, lock tip + unlock auto flush,
  //    restoreDraft immediate merge+save, local_only pick save failure still closes dialog)
  await setupShell();
  await page.evaluate(() => {
    globalThis.__navSaveLog = [];
  });
  await page.evaluate(async (fx) => {
    const {mount} = await import('/pages/script.js');
    const host = document.getElementById('desk-page');
    const s = structuredClone(fx.scriptPage);
    s.script.segments.forEach(seg => { seg.proposal = null; });
    s.link.state = 'local_only';
    window.__r3NavSheet = s;
    const c = new AbortController();
    const cleanups = [];
    window.__r3NavCleanup = () => { c.abort(); cleanups.forEach(fn => fn()); };
    window.__deskHttpMock = async (op, args) => {
      if (op === 'script.show') return {status: 200, json: {ok: true, data: structuredClone(window.__r3NavSheet)}};
      if (op === 'script.draft') {
        const nextSegs = structuredClone(window.__r3NavSheet.script.segments);
        for (const ch of args.changes || []) {
          const hit = nextSegs.find(x => x.id === ch.id);
          if (hit && ch.text) hit.text = ch.text;
        }
        window.__r3NavSheet.version += 1;
        window.__r3NavSheet.script.segments = nextSegs;
        return {
          delayMs: 300,
          recordNavSave: true,
          status: 200,
          json: {ok: true, data: {version: window.__r3NavSheet.version, renamed: {}, clashes: [], segments: nextSegs}},
        };
      }
      return {status: 200, json: {ok: true, data: {}}};
    };
    await mount({
      root: host, projectId: s.projectId, screen: 'script', draft: {},
      signal: c.signal, onDispose: fn => cleanups.push(fn),
      go: (target) => {
        window.__r3NavTarget = target;
        // Simulate real app.js unmounting the page right on hashchange!
        window.__r3NavCleanup();
      },
      run: (op, args, opts) => window.__deskRun(op, args, {
        ...opts,
        signal: opts?.signal ? AbortSignal.any([c.signal, opts.signal]) : c.signal,
      }),
    });
    const seg4P = host.querySelector('[data-seg-id="sg_d4"] [data-seg-text]');
    seg4P.focus();
    seg4P.textContent = '点去看分镜之前最后打的完整一句话';
    seg4P.dispatchEvent(new Event('input', {bubbles: true}));
  }, fixture);
  // Real mouse click on '去看分镜' (fires pointerdown/mousedown -> focusout -> click -> leaveTo -> dispose)
  await page.click('[data-design-id="script-bar"] [data-go="board"]');
  await page.waitForFunction(
    () => window.__r3NavTarget === 'board'
      && window.__r3NavSheet?.script?.segments?.find(x => x.id === 'sg_d4')?.text === '点去看分镜之前最后打的完整一句话'
  );
  const r3NavResult = await page.evaluate(() => ({
    target: window.__r3NavTarget,
    savedText: window.__r3NavSheet?.script?.segments?.find(x => x.id === 'sg_d4')?.text || '',
  }));
  assert.equal(r3NavResult.target, 'board');
  assert.equal(r3NavResult.savedText, '点去看分镜之前最后打的完整一句话', 'save triggered while clicking 去分镜 must survive unmount');

  await setupShell();
  const r3More = await page.evaluate(async (fx) => {
    const {mount} = await import('/pages/script.js');
    const host = document.getElementById('desk-page');

    // A) non-retryable error (too_many_segments / empty_script) shows real reason, NOT '正在重试'
    const dockCopies = {};
    for (const [code, expected] of [['too_many_segments', '段数太多，分成两条稿子写'], ['empty_script', '至少留一段']]) {
      host.replaceChildren();
      const s = structuredClone(fx.scriptPage);
      s.script.segments.forEach(seg => { seg.proposal = null; });
      const c = new AbortController();
      const fns = [];
      let draftCalled = false;
      window.__deskHttpMock = async (op) => {
        if (op === 'script.show') return {status: 200, json: {ok: true, data: structuredClone(s)}};
        if (op === 'script.draft') {
          draftCalled = true;
          return {status: 422, json: {ok: false, error: {code, message: 'err'}}};
        }
        return {status: 200, json: {ok: true, data: {}}};
      };
      await mount({
        root: host, projectId: s.projectId, screen: 'script', draft: {},
        signal: c.signal, onDispose: fn => fns.push(fn), go: () => {},
        run: (op, args, opts) => window.__deskRun(op, args, opts),
      });
      const beforeDock = host.querySelector('[data-design-id="script-bar"] b').textContent.trim();
      const p = host.querySelector('[data-seg-id="sg_d4"] [data-seg-text]');
      p.focus();
      p.textContent = '触发限制错误';
      p.dispatchEvent(new Event('input', {bubbles: true}));
      p.dispatchEvent(new FocusEvent('focusout', {bubbles: true}));
      await window.__waitUntil(() => {
        const text = host.querySelector('[data-design-id="script-bar"] b')?.textContent.trim() || '';
        return draftCalled && text && text !== '正在保存…' && text !== beforeDock;
      }, `dock copy did not settle for ${code}`);
      dockCopies[code] = host.querySelector('[data-design-id="script-bar"] b').textContent.trim();
      c.abort(); fns.forEach(fn => fn());
    }

    // B) Locked dirty segment shows '这一段锁住了，解开才能存', others still save, unlocking auto-flushes
    host.replaceChildren();
    const lockSheet = structuredClone(fx.scriptPage);
    lockSheet.script.segments.forEach(seg => { seg.proposal = null; });
    lockSheet.link.state = 'local_only';
    const lockDrafts = [];
    const cL = new AbortController();
    const fnsL = [];
    window.__deskHttpMock = async (op, args) => {
      if (op === 'script.show') return {status: 200, json: {ok: true, data: structuredClone(lockSheet)}};
      if (op === 'script.draft') {
        lockDrafts.push(args.changes);
        for (const ch of args.changes) {
          const hit = lockSheet.script.segments.find(x => x.id === ch.id);
          if (hit?.locked) return {status: 409, json: {ok: false, error: {code: 'block_locked', message: 'locked'}}};
          if (hit) hit.text = ch.text;
        }
        lockSheet.version += 1;
        return {status: 200, json: {ok: true, data: {version: lockSheet.version, clashes: [], renamed: {}, segments: structuredClone(lockSheet.script.segments)}}};
      }
      if (op === 'script.lock') {
        const hit = lockSheet.script.segments.find(x => x.id === args.segmentId);
        if (hit) hit.locked = args.locked;
        lockSheet.version += 1;
        return {status: 200, json: {ok: true, data: {version: lockSheet.version, segmentId: args.segmentId, locked: args.locked, segments: structuredClone(lockSheet.script.segments)}}};
      }
      return {status: 200, json: {ok: true, data: {}}};
    };
    const mL = await mount({
      root: host, projectId: lockSheet.projectId, screen: 'script', draft: {},
      signal: cL.signal, onDispose: fn => fnsL.push(fn), go: () => {},
      run: (op, args, opts) => window.__deskRun(op, args, opts),
    });
    const p2 = host.querySelector('[data-seg-id="sg_b2"] [data-seg-text]');
    const p3 = host.querySelector('[data-seg-id="sg_c3"] [data-seg-text]');
    p2.textContent = '锁前改第二段';
    p2.dispatchEvent(new Event('input', {bubbles: true}));
    p3.textContent = '改第三段照存';
    p3.dispatchEvent(new Event('input', {bubbles: true}));
    // Remote locks sg_b2
    lockSheet.script.segments.find(x => x.id === 'sg_b2').locked = true;
    await mL.refresh({silent: true});
    const lockTipText = host.querySelector('[data-seg-id="sg_b2"] .lock-tip')?.textContent.trim() || '';
    p3.dispatchEvent(new FocusEvent('focusout', {bubbles: true}));
    await window.__waitUntil(() => lockSheet.script.segments.find(x => x.id === 'sg_c3')?.text === '改第三段照存', 'seg 3 saved while seg 2 locked');
    const seg3SavedWhileSeg2Locked = lockSheet.script.segments.find(x => x.id === 'sg_c3').text;
    // Unlock sg_b2 via gutter click -> auto flushes sg_b2
    host.querySelector('[data-seg-id="sg_b2"] [data-lock]').click();
    await window.__waitUntil(
      () => lockSheet.script.segments.find(x => x.id === 'sg_b2')?.text === '锁前改第二段' && !host.querySelector('[data-seg-id="sg_b2"] .lock-tip'),
      'seg 2 saved after unlock',
    );
    const seg2SavedAfterUnlock = lockSheet.script.segments.find(x => x.id === 'sg_b2').text;
    const lockTipAfterUnlock = Boolean(host.querySelector('[data-seg-id="sg_b2"] .lock-tip'));
    cL.abort(); fnsL.forEach(fn => fn());

    // C) restoreDraft merges immediately and saves unsaved edit without waiting 20s
    host.replaceChildren();
    const restoreSheet = structuredClone(fx.scriptPage);
    restoreSheet.script.segments.forEach(seg => { seg.proposal = null; });
    restoreSheet.link.state = 'local_only';
    let restoreDraftSaved = '';
    const cR = new AbortController();
    const fnsR = [];
    window.__deskHttpMock = async (op, args) => {
      if (op === 'script.show') return {status: 200, json: {ok: true, data: structuredClone(restoreSheet)}};
      if (op === 'script.draft') {
        restoreDraftSaved = args.changes?.[0]?.text || '';
        const hit = restoreSheet.script.segments.find(x => x.id === args.changes?.[0]?.id);
        if (hit) hit.text = restoreDraftSaved;
        restoreSheet.version += 1;
        return {status: 200, json: {ok: true, data: {version: restoreSheet.version, clashes: [], renamed: {}, segments: structuredClone(restoreSheet.script.segments)}}};
      }
      return {status: 200, json: {ok: true, data: {}}};
    };
    const savedDraft = {
      script: {
        projectId: restoreSheet.projectId,
        baseVersion: restoreSheet.version,
        dirty: true,
        dropped: [],
        clashes: [],
        segments: restoreSheet.script.segments.map(s => ({
          id: s.id, no: s.no,
          text: s.id === 'sg_d4' ? '回到页面立刻补存' : s.text,
          was: s.text, locked: s.locked,
        })),
      },
    };
    await mount({
      root: host, projectId: restoreSheet.projectId, screen: 'script', draft: savedDraft,
      signal: cR.signal, onDispose: fn => fnsR.push(fn), go: () => {},
      run: (op, args, opts) => window.__deskRun(op, args, opts),
    });
    await window.__waitUntil(() => restoreDraftSaved === '回到页面立刻补存', 'restoreDraft immediate save');
    cR.abort(); fnsR.forEach(fn => fn());

    // D) pagehide sends keepalive: true
    host.replaceChildren();
    const kaSheet = structuredClone(fx.scriptPage);
    kaSheet.script.segments.forEach(seg => { seg.proposal = null; });
    window.__fetchKeepalive = [];
    const cK = new AbortController();
    const fnsK = [];
    window.__deskHttpMock = async (op) => {
      if (op === 'script.show') return {status: 200, json: {ok: true, data: structuredClone(kaSheet)}};
      return {status: 200, json: {ok: true, data: {version: kaSheet.version + 1, clashes: [], renamed: {}, segments: structuredClone(kaSheet.script.segments)}}};
    };
    await mount({
      root: host, projectId: kaSheet.projectId, screen: 'script', draft: {},
      signal: cK.signal, onDispose: fn => fnsK.push(fn), go: () => {},
      run: (op, args, opts) => window.__deskRun(op, args, opts),
    });
    const pk = host.querySelector('[data-seg-id="sg_d4"] [data-seg-text]');
    pk.textContent = '关页前带 keepalive';
    pk.dispatchEvent(new Event('input', {bubbles: true}));
    window.dispatchEvent(new Event('pagehide'));
    await window.__waitUntil(() => window.__fetchKeepalive.some(x => x.keepalive === true), 'pagehide keepalive fetch');
    const sawKeepalive = window.__fetchKeepalive.some(x => x.keepalive === true);
    cK.abort(); fnsK.forEach(fn => fn());

    // E) local_only pick dialog closes cleanly even when save fails (handed off to auto-retry)
    host.replaceChildren();
    const lpSheet = structuredClone(fx.scriptPage);
    lpSheet.script.segments.forEach(seg => { seg.proposal = null; });
    lpSheet.link.state = 'local_only';
    const cP = new AbortController();
    const fnsP = [];
    window.__deskHttpMock = async (op) => {
      if (op === 'script.show') return {status: 200, json: {ok: true, data: structuredClone(lpSheet)}};
      if (op === 'script.draft') {
        return {status: 503, json: {ok: false, error: {code: 'desk_away', message: 'net'}}};
      }
      return {status: 200, json: {ok: true, data: {}}};
    };
    const mP = await mount({
      root: host, projectId: lpSheet.projectId, screen: 'script', draft: {},
      signal: cP.signal, onDispose: fn => fnsP.push(fn), go: () => {},
      run: (op, args, opts) => window.__deskRun(op, args, opts),
    });
    lpSheet.link.clashes = [{id: 'sg_d4', no: 4, deskText: '别处那句', hereText: '这里这句'}];
    await mP.refresh({silent: true});
    await window.__waitUntil(() => Boolean(document.querySelector('dialog.pickd[open]')), 'local_only pick dialog');
    const lpDlg = document.querySelector('dialog.pickd[open]');
    const lpFocusedTag = document.activeElement?.tagName || '';
    lpDlg?.querySelector('[data-pickuse="here"]')?.click();
    await window.__waitUntil(() => !document.querySelector('dialog.pickd[open]'), 'local_only pick dialog closed');
    const lpStillOpen = Boolean(document.querySelector('dialog.pickd[open]'));
    const lpSeg4Text = host.querySelector('[data-seg-id="sg_d4"] [data-seg-text]')?.textContent || '';
    cP.abort(); fnsP.forEach(fn => fn());

    return {
      dockCopies, lockTipText, seg3SavedWhileSeg2Locked, seg2SavedAfterUnlock, lockTipAfterUnlock,
      restoreDraftSaved, sawKeepalive, lpFocusedTag, lpStillOpen, lpSeg4Text,
    };
  }, fixture);

  assert.equal(r3More.dockCopies.too_many_segments, '段数太多，分成两条稿子写');
  assert.equal(r3More.dockCopies.empty_script, '至少留一段');
  assert.equal(r3More.lockTipText, '这一段锁住了，解开才能存');
  assert.equal(r3More.seg3SavedWhileSeg2Locked, '改第三段照存');
  assert.equal(r3More.seg2SavedAfterUnlock, '锁前改第二段');
  assert.equal(r3More.lockTipAfterUnlock, false);
  assert.equal(r3More.restoreDraftSaved, '回到页面立刻补存');
  assert.equal(r3More.sawKeepalive, true, 'pagehide save must pass keepalive: true to fetch');
  assert.equal(r3More.lpFocusedTag, 'H2');
  assert.equal(r3More.lpStillOpen, false, 'local_only pick must close even if follow-up save fails');
  assert.equal(r3More.lpSeg4Text, '这里这句');

  console.log('REPORT ' + JSON.stringify({errors, unexpected404s, tyBodySize, dockProbe, dockProbeMid}));
} finally {
  await browser.close();
}
"""

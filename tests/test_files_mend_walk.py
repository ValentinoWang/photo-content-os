"""F20 end-to-end real walkthrough across projects -> files -> renamesheet -> mend -> storage evict/restore -> mend undo."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlparse

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
for _p in (str(ROOT), str(SCRIPTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from atomic_write import write_json_atomic  # noqa: E402
from intake import asset_library_index as ali  # noqa: E402
from intake import project_usage  # noqa: E402
from media import file_sha256, now_iso  # noqa: E402
from studio.server import serve  # noqa: E402
from studio.settings import archive_location_config  # noqa: E402
from tests.test_media_processing_history import (  # noqa: E402
    _TempTrashBackend,
    _add_asset_to_index,
    _make_distinct_photo,
    _retouch_photo,
)

EVIDENCE_DIR = Path.home() / ".photo-content-os" / "evidence" / "pdesk-solid-f20b"


def _resolve_playwright() -> tuple[str, str, str]:
    try:
        from scripts.qa.capture_nfd_gallery import (
            _resolve_browser_executable,
            _resolve_node_and_playwright,
        )

        node, module = _resolve_node_and_playwright()
        executable = _resolve_browser_executable() or ""
        return node, module, executable
    except Exception:
        module = os.environ.get("PLAYWRIGHT_MODULE")
        if not module:
            pytest.skip("Playwright browser unavailable in this environment")
        return "node", module, os.environ.get("VIDEO_RENDER_BROWSER") or ""


def _read_asset_archive_path(index_path: Path, ext_root: Path, asset_id: str) -> tuple[str, Path]:
    idx = ali.load_index(index_path)
    asset = ali.get_asset(idx, asset_id)
    assert asset is not None, f"missing asset {asset_id} in index"
    latest = asset["versions"][-1]
    locs = [loc for loc in (latest.get("locations") or []) if loc.get("kind") == "original"]
    assert locs, f"missing original location for {asset_id}"
    rel = str(locs[0]["path"])
    return rel, ext_root / rel


def _start_verifier(check_fn) -> tuple[ThreadingHTTPServer, int]:
    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            step = (parse_qs(parsed.query).get("step") or [""])[0]
            try:
                result = check_fn(step)
                body = json.dumps({"ok": True, "step": step, "result": result}, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
            except Exception as exc:
                body = json.dumps({"ok": False, "step": step, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False).encode("utf-8")
                self.send_response(500)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    t = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    t.start()
    return server, server.server_port


WALK_JS = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';

const [modulePath, executable, configJson] = process.argv.slice(2);
const cfg = JSON.parse(configJson);
const require = createRequire(import.meta.url);
const { chromium } = require(modulePath);

const errors = [];
const badResponses = [];
const steps = {};
const shots = [];

async function verifyDisk(step) {
  const res = await fetch(`${cfg.verifyUrl}/verify?step=${encodeURIComponent(step)}`);
  const body = await res.json();
  if (!res.ok || !body.ok) {
    throw new Error(`disk verify failed at ${step}: ${JSON.stringify(body)}`);
  }
  return body.result;
}

async function checkVisibleTextAndColors(page, stepName) {
  const check = await page.evaluate(() => {
    const text = document.body.innerText || '';
    const badTokens = /\b(undefined|null|NaN)\b/.test(text);
    const badMatches = badTokens ? (text.match(/\b(undefined|null|NaN)\b/g) || []).slice(0, 5) : [];

    const imgs = [...document.querySelectorAll('img')].filter(img => {
      const r = img.getBoundingClientRect();
      return r.width > 0 && r.height > 0 && getComputedStyle(img).visibility !== 'hidden';
    });
    const imgIssues = [];
    for (const img of imgs) {
      const r = img.getBoundingClientRect();
      if (!img.complete || img.naturalWidth <= 0) {
        imgIssues.push({ src: img.getAttribute('src') || '', w: r.width, h: r.height, nw: img.naturalWidth });
      }
    }

    const controls = [...document.querySelectorAll('button, input[type="range"], [role="progressbar"], .fst-bar, .fst-bar-fill, .md-bai')].filter(el => {
      const r = el.getBoundingClientRect();
      const s = getComputedStyle(el);
      return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
    });
    const zeroSize = [];
    const colorChecks = [];
    for (const el of controls) {
      const r = el.getBoundingClientRect();
      if (r.width <= 0 || r.height <= 0) zeroSize.push(el.tagName);
      if (el.matches('.btn--pri, .fl-pri, .fst-pri, .fst-bar-fill')) {
        const s = getComputedStyle(el);
        const bg = s.backgroundColor;
        const parentBg = el.parentElement ? getComputedStyle(el.parentElement).backgroundColor : '';
        const fg = s.color;
        if (el.matches('.fst-bar-fill')) {
          colorChecks.push({ cls: el.className, bg, parentBg, ok: bg !== parentBg });
        } else {
          colorChecks.push({ cls: el.className, fg, bg, ok: fg !== bg });
        }
      }
    }
    return { badTokens, badMatches, imgCount: imgs.length, imgIssues, zeroSize, colorChecks };
  });
  assert.equal(check.badTokens, false, `${stepName}: forbidden tokens on page: ${JSON.stringify(check.badMatches)}`);
  assert.deepEqual(check.imgIssues, [], `${stepName}: broken visible images: ${JSON.stringify(check.imgIssues)}`);
  const badColors = check.colorChecks.filter(c => !c.ok);
  assert.deepEqual(badColors, [], `${stepName}: invisible contrast colors: ${JSON.stringify(badColors)}`);
  return check;
}

async function shoot(page, name) {
  fs.mkdirSync(cfg.evidenceDir, { recursive: true });
  await page.setViewportSize({ width: 1594, height: 884 });
  await page.waitForTimeout(150);
  const fullHeight = await page.evaluate(() => Math.max(884, document.documentElement.scrollHeight, document.body.scrollHeight));
  await page.evaluate(h => {
    const sc = document.querySelector('.side-content');
    if (sc) {
      sc.style.setProperty('min-height', `${h}px`);
      sc.style.setProperty('height', `${h}px`);
    }
  }, 884);
  await page.setViewportSize({ width: 1594, height: fullHeight });
  await page.waitForTimeout(150);
  const out = path.join(cfg.evidenceDir, name);
  await page.screenshot({ path: out, fullPage: true });
  await page.setViewportSize({ width: 1594, height: 884 });
  await page.evaluate(() => {
    const sc = document.querySelector('.side-content');
    if (sc) {
      sc.style.removeProperty('min-height');
      sc.style.removeProperty('height');
    }
  });
  shots.push({ name, width: 1594, height: fullHeight });
}

async function waitImagesLoaded(page) {
  await page.waitForFunction(() => {
    const imgs = [...document.querySelectorAll('img')].filter(img => {
      const r = img.getBoundingClientRect();
      return r.width > 0 && r.height > 0;
    });
    return imgs.every(img => img.complete && img.naturalWidth > 0);
  }, { timeout: 15000 }).catch(() => {});
}

const launchOpts = { headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage'] };
if (executable) launchOpts.executablePath = executable;
const browser = await chromium.launch(launchOpts);

try {
  const ctx = await browser.newContext({ viewport: { width: 1594, height: 884 }, deviceScaleFactor: 2, reducedMotion: 'reduce', animations: 'disabled' });
  const [cookieName, cookieValue] = cfg.cookiePair.split('=');
  await ctx.addCookies([{ name: cookieName, value: cookieValue, url: cfg.baseUrl + '/', httpOnly: true, sameSite: 'Strict' }]);
  const page = await ctx.newPage();
  page.on('pageerror', e => errors.push(`pageerror: ${e.message}`));
  page.on('console', msg => { if (msg.type() === 'error') errors.push(`console: ${msg.text()}`); });
  page.on('response', r => {
    if (r.status() >= 400) badResponses.push(`${r.status()} ${r.url()}`);
  });

  // Step 1: Left nav -> 项目 -> 素材 N 个 -> files page
  await page.goto(cfg.baseUrl + '/', { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('.nav [data-nav="projects"]', { timeout: 15000 });
  await page.waitForTimeout(300);
  const homeErrors = errors.splice(0);
  const homeBadResponses = badResponses.splice(0);
  await page.locator('.nav [data-nav="projects"]').click();
  await page.waitForSelector('[data-files]', { timeout: 15000 });
  await page.waitForFunction(() => {
    const btn = document.querySelector('[data-files]');
    return btn && /素材 \d+ 个/.test(btn.textContent || '');
  }, { timeout: 15000 });
  const projBtnText = (await page.locator('[data-files]').first().innerText()).replace(/\s+/g, ' ').trim();
  const mCount = projBtnText.match(/素材\s*(\d+)\s*个/);
  assert.ok(mCount, `projects button missing 素材 N 个: ${projBtnText}`);
  const projCount = Number(mCount[1]);
  assert.equal(projCount, 6, `expected projects count 6, got ${projCount} (${projBtnText})`);

  await page.locator('[data-files]').first().click();
  await page.waitForSelector('.fl-row', { timeout: 15000 });
  await page.waitForFunction(() => document.querySelectorAll('.fl-row').length === 6, { timeout: 15000 });
  await waitImagesLoaded(page);
  const filesBtnText = (await page.locator('[data-files-btn]').innerText()).trim();
  assert.equal(filesBtnText, `素材 ${projCount}`, `files tab count mismatch: ${filesBtnText}`);
  const treeTextInitial = (await page.locator('[data-tree]').innerText()).replace(/\s+/g, ' ').trim();
  const mendRowUsageInitial = await page.evaluate((aid) => {
    const row = document.querySelector(`.fl-row[data-row-id="a-${aid}"]`);
    const cell = row?.querySelector('.fl-use');
    return (cell?.innerText || row?.innerText || '').replace(/\s+/g, ' ').trim();
  }, cfg.mendAssetId);
  const step1Check = await checkVisibleTextAndColors(page, 'step1');
  await verifyDisk('step1');
  await shoot(page, 'walk-1.png');
  steps.step1 = { ok: true, projBtnText, filesBtnText, rowCount: 6, imgCount: step1Check.imgCount, treeTextInitial, mendRowUsageInitial };

  // Step 2: Select 2 -> 批量改名 -> rename -> verify disk -> 改回原名 -> verify disk
  await page.locator(`[data-pick="a-${cfg.renameIds[0]}"]`).check();
  await page.locator(`[data-pick="a-${cfg.renameIds[1]}"]`).check();
  await page.waitForSelector('[data-act="rename-plan"]', { timeout: 10000 });
  await page.locator('[data-act="rename-plan"]').click();
  await page.waitForSelector('.rns-dialog[open] input.rns-input', { timeout: 15000 });
  const inputs = page.locator('.rns-dialog[open] input.rns-input');
  assert.equal(await inputs.count(), 2, 'expected 2 rename inputs');
  for (let i = 0; i < 2; i++) {
    await page.waitForFunction(() => document.querySelectorAll('.rns-dialog[open] input.rns-input').length === 2, { timeout: 15000 });
    const inp = page.locator('.rns-dialog[open] input.rns-input').nth(i);
    await inp.fill(cfg.newWords[i]);
    await inp.blur();
    await page.waitForFunction(([idx, val]) => {
      const dlg = document.querySelector('.rns-dialog[open]');
      const inps = dlg?.querySelectorAll('input.rns-input');
      return dlg && inps?.length === 2 && inps[idx].value === val && dlg.innerText.includes(val);
    }, [i, cfg.newWords[i]], { timeout: 15000 });
  }
  await page.waitForFunction((w) => {
    const dlg = document.querySelector('.rns-dialog[open]');
    const btn = dlg?.querySelector('[data-action="rename-apply"]');
    return dlg && btn && !btn.disabled && dlg.innerText.includes(w[0]) && dlg.innerText.includes(w[1]) && btn.innerText.includes('改好这 2 个');
  }, cfg.newWords, { timeout: 15000 });
  await page.locator('.rns-dialog[open] [data-action="rename-apply"]').click();
  await page.waitForFunction(() => {
    const dlg = document.querySelector('.rns-dialog[open]');
    return dlg && dlg.innerText.includes('改好了 2 个');
  }, { timeout: 15000 });
  await page.locator('.rns-dialog[open] button.btn--pri').click();
  await page.waitForFunction(() => !document.querySelector('.rns-dialog[open]'), { timeout: 10000 });
  await page.waitForFunction((w) => {
    const t = document.querySelector('[data-files]')?.innerText || '';
    return t.includes(w[0]) && t.includes(w[1]);
  }, cfg.newWords, { timeout: 15000 });
  await waitImagesLoaded(page);
  await checkVisibleTextAndColors(page, 'step2-renamed');
  const diskRenamed = await verifyDisk('step2-renamed');
  await shoot(page, 'walk-2.png');

  // Restore original names via 改回原名
  for (const id of cfg.renameIds) {
    const cb = page.locator(`[data-pick="a-${id}"]`);
    if (!(await cb.isChecked())) await cb.check();
  }
  await page.locator('[data-more-menu] > summary').click();
  await page.waitForSelector('[data-act="rename-restore"]', { timeout: 10000 });
  await page.locator('[data-act="rename-restore"]').click();
  await page.waitForSelector('.rns-dialog[open] [data-action="rename-apply"]', { timeout: 15000 });
  await page.waitForFunction(() => {
    const btn = document.querySelector('.rns-dialog[open] [data-action="rename-apply"]');
    return btn && !btn.disabled && btn.innerText.includes('改好这 2 个');
  }, { timeout: 15000 });
  await page.locator('.rns-dialog[open] [data-action="rename-apply"]').click();
  await page.waitForFunction(() => {
    const dlg = document.querySelector('.rns-dialog[open]');
    return dlg && dlg.innerText.includes('改好了 2 个');
  }, { timeout: 15000 });
  await page.locator('.rns-dialog[open] button.btn--pri').click();
  await page.waitForFunction(() => !document.querySelector('.rns-dialog[open]'), { timeout: 10000 });
  await page.waitForFunction((orig) => {
    const t = document.querySelector('[data-files]')?.innerText || '';
    return t.includes(orig[0]) && t.includes(orig[1]);
  }, cfg.origNames, { timeout: 15000 });
  const restoredTitlesOnPage = await page.evaluate((ids) => {
    return ids.map(id => {
      const row = document.querySelector(`.fl-row[data-row-id="a-${id}"]`);
      const titleEl = row?.querySelector('.fl-name b, .fl-title, strong');
      return (titleEl?.innerText || row?.innerText || '').replace(/\s+/g, ' ').trim();
    });
  }, cfg.renameIds);
  for (let i = 0; i < cfg.origTitles.length; i++) {
    assert.ok(restoredTitlesOnPage[i].includes(cfg.origTitles[i]), `restored title mismatch on row ${i}: ${restoredTitlesOnPage[i]} (expected ${cfg.origTitles[i]})`);
    assert.ok(!restoredTitlesOnPage[i].includes(cfg.origNames[i].replace(/\.[^.]+$/, '') + ' '), `row ${i} shows raw filename stem instead of original title: ${restoredTitlesOnPage[i]}`);
  }
  const diskRestoredNames = await verifyDisk('step2-restored');
  steps.step2 = { ok: true, renamed: diskRenamed, restored: diskRestoredNames, restoredTitlesOnPage };

  // Step 3: Pick 1 item (not first) and click 去修 -> mend page shows it first & checked
  for (const id of cfg.allIds) {
    const cb = page.locator(`[data-pick="a-${id}"]`);
    if (await cb.count() && await cb.isChecked()) await cb.uncheck();
  }
  await page.locator(`[data-pick="a-${cfg.mendAssetId}"]`).check();
  await page.locator('[data-act="mend"]').click();
  await page.waitForSelector('.md-outl li', { timeout: 15000 });
  await waitImagesLoaded(page);
  const firstTodo = await page.evaluate((aid) => {
    const li = document.querySelector('.md-outl li');
    const cb = li?.querySelector('input[type="checkbox"]');
    return {
      text: (li?.innerText || '').trim(),
      assetId: cb?.getAttribute('data-md-todo') || '',
      checked: Boolean(cb?.checked),
    };
  }, cfg.mendAssetId);
  assert.equal(firstTodo.assetId, cfg.mendAssetId, `expected ${cfg.mendAssetId} first in todo, got ${JSON.stringify(firstTodo)}`);
  assert.equal(firstTodo.checked, true, `expected ${cfg.mendAssetId} checked in todo, got ${JSON.stringify(firstTodo)}`);
  await checkVisibleTextAndColors(page, 'step3');
  const todoImgs = await page.evaluate(() => {
    const imgs = [...document.querySelectorAll('.md-outl li img')];
    return { count: imgs.length, ok: imgs.every(i => i.complete && i.naturalWidth > 0) };
  });
  assert.equal(todoImgs.count, 6, `expected 6 todo thumbnails in mend, got ${JSON.stringify(todoImgs)}`);
  assert.equal(todoImgs.ok, true, `todo thumbnails failed to load: ${JSON.stringify(todoImgs)}`);
  await verifyDisk('step3');
  await shoot(page, 'walk-3.png');
  steps.step3 = { ok: true, firstTodo, todoImgs };

  // Step 4: Upload repaired file -> matched -> verify right text -> 换上 -> verify right text & disk -> back to files & verify 已修
  await page.locator('[data-md-file-input]').setInputFiles([cfg.repairedPath]);
  await page.waitForFunction(() => document.querySelectorAll('.md-pair[data-pair-state="ready"]').length === 1, { timeout: 30000 });
  await waitImagesLoaded(page);
  const cmpBefore = await page.evaluate(() => {
    const used = document.querySelector('[data-md-used]')?.innerText?.trim() || '';
    const oldImg = document.querySelector('.md-bai .md-old img');
    const newImg = document.querySelector('.md-bai .md-new img');
    const slider = document.querySelector('[data-md-split]');
    return {
      used,
      oldW: oldImg?.getBoundingClientRect().width || 0,
      oldNW: oldImg?.naturalWidth || 0,
      newW: newImg?.getBoundingClientRect().width || 0,
      newNW: newImg?.naturalWidth || 0,
      sliderW: slider?.getBoundingClientRect().width || 0,
    };
  });
  assert.ok(cmpBefore.used.includes(`「${cfg.projectTitle}」用着它，换上以后跟着变`), `unexpected pre-swap text: ${cmpBefore.used}`);
  assert.ok(cmpBefore.oldW > 0 && cmpBefore.oldNW > 0, `before compare img broken: ${JSON.stringify(cmpBefore)}`);
  assert.ok(cmpBefore.newW > 0 && cmpBefore.newNW > 0, `after compare img broken: ${JSON.stringify(cmpBefore)}`);
  assert.ok(cmpBefore.sliderW > 0, `compare slider has zero width: ${JSON.stringify(cmpBefore)}`);
  const swapAllLabel = (await page.locator('[data-md-swapall]').innerText()).trim();
  assert.equal(swapAllLabel, '换上', `single ready item button should say 换上, got: ${swapAllLabel}`);

  await page.locator('[data-md-swap]').first().click();
  await page.waitForFunction(() => document.querySelectorAll('.md-pair[data-pair-state="swapped"]').length === 1, { timeout: 30000 });
  await waitImagesLoaded(page);
  const usedAfter = (await page.locator('[data-md-used]').innerText()).trim();
  assert.ok(usedAfter.includes(`「${cfg.projectTitle}」用着它，已经跟着变了`), `unexpected post-swap text: ${usedAfter}`);
  const todoAfterSwap = await page.evaluate(() => {
    const title = (document.querySelector('[data-design-id="mend-out"] h3')?.innerText || '').trim();
    const items = [...document.querySelectorAll('.md-outl li')].map(li => ({
      assetId: li.querySelector('input[type="checkbox"]')?.getAttribute('data-md-todo') || '',
      text: (li.innerText || '').replace(/\s+/g, ' ').trim(),
    }));
    return { title, items };
  });
  assert.equal(todoAfterSwap.title, '还没修的 5 个', `expected 还没修的 5 个 after swap, got: ${JSON.stringify(todoAfterSwap)}`);
  assert.equal(todoAfterSwap.items.length, 5, `expected 5 todo items after swap, got: ${JSON.stringify(todoAfterSwap)}`);
  assert.equal(new Set(todoAfterSwap.items.map(i => i.assetId)).size, 5, `duplicate todo items after swap: ${JSON.stringify(todoAfterSwap)}`);
  assert.ok(!todoAfterSwap.items.some(i => i.assetId === cfg.mendAssetId), `swapped original stayed in todo: ${JSON.stringify(todoAfterSwap)}`);
  assert.ok(!todoAfterSwap.items.some(i => i.text.includes('（已修）')), `repaired item leaked into todo: ${JSON.stringify(todoAfterSwap)}`);
  await checkVisibleTextAndColors(page, 'step4-mend');
  const diskAfterSwap = await verifyDisk('step4-swapped');
  await shoot(page, 'walk-4.png');

  // Back to files page via left nav 项目 -> 素材 N 个
  await page.locator('.nav [data-nav="projects"]').click();
  await page.waitForSelector('[data-files]', { timeout: 15000 });
  await page.locator('[data-files]').first().click();
  await page.waitForFunction(() => document.querySelectorAll('.fl-row').length === 6, { timeout: 15000 });
  await waitImagesLoaded(page);
  const swappedRow = await page.evaluate(() => {
    const rows = [...document.querySelectorAll('.fl-row')];
    const hit = rows.find(r => (r.innerText || '').includes('已修'));
    if (!hit) return null;
    const useEl = hit.querySelector('.fl-use');
    return {
      rowId: hit.getAttribute('data-row-id') || '',
      text: (hit.innerText || '').replace(/\s+/g, ' ').trim(),
      useText: (useEl?.innerText || '').replace(/\s+/g, ' ').trim(),
    };
  });
  assert.ok(swappedRow && swappedRow.rowId, 'expected a row marked 已修 after swap');
  const swappedRowId = swappedRow.rowId;
  const swappedRowText = swappedRow.text;
  assert.ok(swappedRowText.includes('已修'), `expected 已修 on swapped row, got: ${swappedRowText}`);
  assert.equal(swappedRow.useText, mendRowUsageInitial, `swapped row 用在哪 changed! before=${mendRowUsageInitial} after=${swappedRow.useText}`);
  assert.ok(!swappedRow.useText.includes('没用过'), `swapped row wrongly says 没用过: ${swappedRow.useText}`);
  const treeTextAfterSwap = (await page.locator('[data-tree]').innerText()).replace(/\s+/g, ' ').trim();
  assert.ok(!treeTextAfterSwap.includes('road'), `repaired asset leaked into folder scene 'road': ${treeTextAfterSwap}`);
  assert.ok(treeTextAfterSwap.includes('02 山路 6'), `expected all 6 items under 02 山路 after swap: ${treeTextAfterSwap}`);
  const expectedTreeAfterSwap = treeTextInitial.replace('待修 4 修过的 0', '待修 3 修过的 1');
  assert.notEqual(expectedTreeAfterSwap, treeTextInitial, `initial tree missing 待修 4 修过的 0: ${treeTextInitial}`);
  assert.equal(treeTextAfterSwap, expectedTreeAfterSwap, `left tree counts changed unexpectedly after swap!\nbefore:   ${treeTextInitial}\nexpected: ${expectedTreeAfterSwap}\nafter:    ${treeTextAfterSwap}`);
  steps.step4 = { ok: true, cmpBefore, swapAllLabel, usedAfter, todoAfterSwap, swappedRowId, swappedRowText, treeTextAfterSwap, disk: diskAfterSwap };

  // Step 5: Pick 2 (including swapped one) -> 移走 -> verify disk -> 全部放回来 -> verify restored swapped is REPAIRED copy
  await page.locator(`[data-pick="${swappedRowId}"]`).check();
  await page.locator(`[data-pick="a-${cfg.otherEvictId}"]`).check();
  await page.locator('[data-more-menu] > summary').click();
  await page.waitForSelector('[data-fst-open]', { timeout: 10000 });
  await page.locator('[data-fst-open]').click();
  await page.waitForSelector('.fst-dlg[open] [data-fst-confirm]', { timeout: 15000 });
  const confirmTxt = (await page.locator('.fst-dlg[open] [data-fst-confirm]').innerText()).trim();
  assert.equal(confirmTxt, '移走这 2 个', `unexpected evict confirm button: ${confirmTxt}`);
  await page.locator('.fst-dlg[open] [data-fst-confirm]').click();
  await page.waitForSelector('[data-fst-cleared] [data-fst-restore-all]', { timeout: 30000 });
  const clearedText = (await page.locator('[data-fst-cleared]').innerText()).replace(/\s+/g, ' ').trim();
  assert.ok(clearedText.includes('已移走 2 个'), `expected 已移走 2 个, got: ${clearedText}`);
  await checkVisibleTextAndColors(page, 'step5-evicted');
  const diskAfterEvict = await verifyDisk('step5-evicted');
  await shoot(page, 'walk-5.png');

  await page.locator('[data-fst-restore-all]').click();
  await page.waitForFunction(() => !document.querySelector('[data-fst-cleared]') && !document.querySelector('[data-fst-progress]'), { timeout: 30000 });
  const diskAfterRestore = await verifyDisk('step5-restored');
  steps.step5 = { ok: true, clearedText, evicted: diskAfterEvict, restored: diskAfterRestore };

  // Step 6: Back to mend -> verify fixed selection shows 选的都修好了 & excluded from todo -> click 撤回这一个 -> verify disk reverted to original
  const otherPick = page.locator(`[data-pick="a-${cfg.otherEvictId}"]`);
  if (await otherPick.isChecked()) await otherPick.uncheck();
  const rowPick = page.locator(`[data-pick="${swappedRowId}"]`);
  if (!(await rowPick.isChecked())) await rowPick.check();
  await page.locator('[data-act="mend"]').click();
  await page.waitForSelector('.md-pair[data-pair-state="swapped"]', { timeout: 15000 });
  await page.waitForFunction(() => (document.body.innerText || '').includes('选的都修好了'), { timeout: 10000 });
  const todoBeforeUndo = await page.evaluate(() => {
    const title = (document.querySelector('[data-design-id="mend-out"] h3')?.innerText || '').trim();
    const noteEl = document.querySelector('[data-md-all-fixed], [data-md-out-note]');
    const noteRect = noteEl ? noteEl.getBoundingClientRect() : { width: 0, height: 0 };
    const items = [...document.querySelectorAll('.md-outl li')].map(li => ({
      assetId: li.querySelector('input[type="checkbox"]')?.getAttribute('data-md-todo') || '',
      text: (li.innerText || '').replace(/\s+/g, ' ').trim(),
    }));
    return { title, noteText: (noteEl?.innerText || '').trim(), noteW: noteRect.width, noteH: noteRect.height, items };
  });
  assert.equal(todoBeforeUndo.items.length, 5, `fixed item wrongly entered todo before undo: ${JSON.stringify(todoBeforeUndo)}`);
  assert.ok(!todoBeforeUndo.items.some(i => i.text.includes('（已修）')), `repaired item leaked into todo before undo: ${JSON.stringify(todoBeforeUndo)}`);
  assert.ok(todoBeforeUndo.noteText.includes('选的都修好了') && todoBeforeUndo.noteW > 0 && todoBeforeUndo.noteH > 0, `expected visible 选的都修好了 notice: ${JSON.stringify(todoBeforeUndo)}`);
  await page.locator('.md-pair[data-pair-state="swapped"] [data-md-select]').first().click();
  await page.waitForSelector('[data-md-undo]', { timeout: 10000 });
  await page.locator('[data-md-undo]').first().click();
  await page.waitForFunction(() => document.querySelectorAll('.md-pair[data-pair-state="swapped"]').length === 0, { timeout: 30000 });
  await page.waitForFunction(() => document.querySelectorAll('.md-outl li').length === 6, { timeout: 15000 });
  await waitImagesLoaded(page);
  const todoAfterUndo = await page.evaluate(() => {
    const title = (document.querySelector('[data-design-id="mend-out"] h3')?.innerText || '').trim();
    const items = [...document.querySelectorAll('.md-outl li')].map(li => ({
      assetId: li.querySelector('input[type="checkbox"]')?.getAttribute('data-md-todo') || '',
      text: (li.innerText || '').replace(/\s+/g, ' ').trim(),
    }));
    return { title, items };
  });
  assert.equal(todoAfterUndo.title, '还没修的 6 个', `expected 还没修的 6 个 after undo, got: ${JSON.stringify(todoAfterUndo)}`);
  assert.equal(todoAfterUndo.items.length, 6, `expected 6 todo items after undo, got: ${JSON.stringify(todoAfterUndo)}`);
  assert.equal(new Set(todoAfterUndo.items.map(i => i.assetId)).size, 6, `duplicate todo items after undo: ${JSON.stringify(todoAfterUndo)}`);
  assert.ok(!todoAfterUndo.items.some(i => i.text.includes('（已修）')), `repaired item stayed in todo after undo: ${JSON.stringify(todoAfterUndo)}`);
  assert.ok(todoAfterUndo.items.some(i => i.assetId === cfg.mendAssetId), `original item missing from todo after undo: ${JSON.stringify(todoAfterUndo)}`);
  await checkVisibleTextAndColors(page, 'step6');
  const diskAfterUndo = await verifyDisk('step6-undone');
  await shoot(page, 'walk-6.png');
  steps.step6 = { ok: true, todoBeforeUndo, todoAfterUndo, undone: diskAfterUndo };

  console.log('WALK_F20 ' + JSON.stringify({ homeErrors, homeBadResponses, errors, badResponses, steps, shots }));
} catch (err) {
  let diag = {};
  try {
    const pages = browser.contexts().flatMap(c => c.pages());
    if (pages.length) {
      diag = await pages[0].evaluate(() => {
        const dp = document.querySelector('#desk-page');
        const rns = document.querySelector('.rns-dialog');
        const fst = document.querySelector('.fst-dlg');
        return {
          url: location.href,
          dpHidden: dp?.hidden,
          dpDisplay: dp ? getComputedStyle(dp).display : 'missing',
          flRowCount: document.querySelectorAll('.fl-row').length,
          flState: (document.querySelector('[data-state]')?.innerText || '').slice(0, 300),
          rnsOpen: rns?.open,
          rnsText: (rns?.innerText || '').slice(0, 800),
          rnsInputs: [...document.querySelectorAll('.rns-dialog input.rns-input')].map(i => i.value),
          rnsApply: (() => { const b = document.querySelector('.rns-dialog [data-action="rename-apply"]'); return b ? { text: b.innerText, disabled: b.disabled } : null; })(),
          fstOpen: fst?.open,
          fstText: (fst?.innerText || '').slice(0, 500),
          dpText: (dp?.innerText || '').slice(0, 500),
        };
      });
    }
  } catch (e2) {
    diag = { diagError: e2.message };
  }
  console.log('WALK_F20_DIAG ' + JSON.stringify({ errors, badResponses, steps, shots, diag, err: err.message }));
  throw err;
} finally {
  await browser.close();
}
"""


def test_files_mend_full_walkthrough(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    shm = Path("/dev/shm")
    if not shm.is_dir() or os.stat(shm).st_dev == os.stat(tmp_path).st_dev:
        pytest.skip("no separate volume at /dev/shm for cross-volume walkthrough")
    node, module, executable = _resolve_playwright()

    with tempfile.TemporaryDirectory(dir="/dev/shm", prefix="pdesk-f20-") as ext_tmp:
        ext_root = Path(ext_tmp) / "archive-disk"
        media_root = tmp_path / "media-root"
        state_dir = tmp_path / "state"
        settings_dir = state_dir / "settings"
        for d in (ext_root, media_root, state_dir, settings_dir):
            d.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))

        server = serve(state_dir=state_dir, port=0)
        worker = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        worker.start()
        app = next(
            cell.cell_contents
            for cell in server.RequestHandlerClass._write_request.__closure__
            if hasattr(cell.cell_contents, "direct_video")
        )
        app.media_root = media_root
        app.trash_backend = _TempTrashBackend(tmp_path / "trash")
        app.returned_downloads_dir = tmp_path / "downloads"
        app.returned_downloads_dir.mkdir(parents=True, exist_ok=True)
        app.returned_app_paths = {"wink": tmp_path / "WinkStudio.app", "meitu": tmp_path / "美图秀秀.app"}
        app.returned_app_paths["meitu"].mkdir(parents=True, exist_ok=True)
        app.returned_app_opener = lambda app_name, app_path, paths: None

        loc_store = archive_location_config.ArchiveLocationConfigStore(settings_dir)
        volumes = {
            media_root.resolve(): {"volumeId": "vol-local", "availableBytes": 50 * 1024**3},
            ext_root.resolve(): {"volumeId": "vol-ext-f20", "availableBytes": 50 * 1024**3},
        }
        probe = lambda p: volumes.get(Path(p).resolve())
        reg = archive_location_config.register_location(
            loc_store,
            folder_ref="ext-ref-f20",
            volume_id="vol-ext-f20",
            label="归档盘一号",
            is_browser=True,
            volume_probe=probe,
            folder_resolver=lambda _a, _r: ext_root,
            local_root=media_root,
        )
        ext_loc_id = reg["location"]["id"]
        app.settings_dir = settings_dir
        app.archive_location_store = loc_store
        app.archive_roots = {ext_loc_id: ext_root}
        app.archive_volume_probe = probe
        app.resolve_archive_location = lambda loc_id: ext_root if loc_id == ext_loc_id else None

        index_path = state_dir / "asset-library" / ali.INDEX_NAME
        index_path.parent.mkdir(parents=True, exist_ok=True)
        app.asset_index_path = index_path
        ali._write(index_path, ali.empty_index())

        project_title = "两天一夜"
        work_dir = media_root / "projects" / "two-days"
        (work_dir / "road").mkdir(parents=True, exist_ok=True)
        (work_dir / "ai-analysis").mkdir(parents=True, exist_ok=True)
        write_json_atomic(work_dir / "project-manifest.json", {"title": project_title})
        pid = str(app.store.create_project(title=project_title, local_workspace=str(work_dir))["id"])

        arch_dir_rel = "archive/2026/20260515_山路"
        arch_dir = ext_root / arch_dir_rel
        arch_dir.mkdir(parents=True, exist_ok=True)

        items_spec = [
            ("asset_f20_1", "20260515_山路_农舍日落_01.jpg", "农舍日落 01", "2026-05-15T18:50:00", "2026:05:15 18:50:00", "待防抖"),
            ("asset_f20_2", "20260515_山路_湖边日落_02.jpg", "湖边日落 02", "2026-05-15T19:05:00", "2026:05:15 19:05:00", "待修"),
            ("asset_f20_3", "20260515_山路_松林晨雾_03.jpg", "松林晨雾 03", "2026-05-15T19:15:00", "2026:05:15 19:15:00", "待修"),
            ("asset_f20_4", "20260515_山路_木桥溪水_04.jpg", "木桥溪水 04", "2026-05-15T19:25:00", "2026:05:15 19:25:00", "待修"),
            ("asset_f20_5", "20260515_山路_石阶苔藓_05.jpg", "石阶苔藓 05", "2026-05-15T19:35:00", "2026:05:15 19:35:00", "待防抖"),
            ("asset_f20_6", "20260515_山路_山顶云海_06.jpg", "山顶云海 06", "2026-05-15T19:45:00", "2026:05:15 19:45:00", "待修"),
        ]

        orig_shas: dict[str, str] = {}
        orig_names: dict[str, str] = {}
        orig_titles: dict[str, str] = {}
        work_paths: dict[str, Path] = {}
        usage_items = []
        manifest_items = []

        for i, (aid, fname, title, cap, exif_dt, quality_tag) in enumerate(items_spec):
            arch_path = arch_dir / fname
            _make_distinct_photo(arch_path, 70 + i * 3, exif_dt=exif_dt)
            sha = file_sha256(arch_path)
            work_rel = f"road/{fname}"
            work_path = work_dir / work_rel
            shutil.copy2(arch_path, work_path)
            assert os.stat(work_path).st_dev != os.stat(arch_path).st_dev

            orig_shas[aid] = sha
            orig_names[aid] = fname
            orig_titles[aid] = title
            work_paths[aid] = work_path

            arch_rel = f"{arch_dir_rel}/{fname}"
            _add_asset_to_index(
                index_path,
                asset_id=aid,
                title=title,
                rel_path=arch_rel,
                disk_path=arch_path,
                location_id=ext_loc_id,
                captured_at=cap,
                place="山路",
                facts=title,
                tags=[{"category": "quality", "value": quality_tag, "source": "human"}],
            )
            with ali._locked(index_path):
                idx = ali.load_index(index_path)
                existing = ali.get_asset(idx, aid)
                assert existing is not None
                latest = existing["versions"][-1]
                usage = dict(latest.get("usage") or {"favorites": [], "added": [], "used": []})
                usage["added"] = [{"projectId": pid, "title": project_title}]
                usage["used"] = [{
                    "projectId": pid,
                    "projectTitle": project_title,
                    "startMs": i * 3000,
                    "endMs": (i + 1) * 3000,
                    "planRevision": 1,
                    "at": "2026-05-15T20:00:00Z",
                }]
                updated, _ = ali.upsert_asset(idx, {**existing, "scene": "02 山路", "usage": usage})
                ali._write(index_path, updated)

            usage_items.append({
                "relPath": work_rel,
                "assetId": aid,
                "sha256": sha,
                "size": work_path.stat().st_size,
                "ranges": [],
                "receiptIds": [f"rcpt-{aid}"],
                "addedAt": "2026-05-15T10:00:00Z",
            })
            manifest_items.append({
                "assetId": aid,
                "original": fname,
                "name": fname,
                "path": arch_rel,
                "sha256": sha,
            })

        write_json_atomic(arch_dir / "archive_manifest.json", {"version": 1, "files": manifest_items})
        write_json_atomic(work_dir / project_usage.MATERIAL_USAGE_RELPATH, {
            "schema_version": 1,
            "revision": 1,
            "updated_at": now_iso(),
            "items": usage_items,
        })

        mend_asset_id = "asset_f20_3"
        other_evict_id = "asset_f20_4"
        rename_ids = ["asset_f20_1", "asset_f20_2"]
        new_words = ["晨雾农舍", "碧湖倒影"]

        repaired_path = tmp_path / "to_upload" / "20260515_山路_松林晨雾_03_wink.jpg"
        _retouch_photo(
            arch_dir / orig_names[mend_asset_id],
            repaired_path,
            brightness=1.18,
            exif_dt="2026:05:15 19:15:00",
            software="Wink",
        )
        repaired_sha = file_sha256(repaired_path)
        assert repaired_sha != orig_shas[mend_asset_id]

        def _assert_all_originals_untouched() -> dict[str, str]:
            paths = {}
            for aid, expected_sha in orig_shas.items():
                rel, full = _read_asset_archive_path(index_path, ext_root, aid)
                assert full.is_file(), f"archive original missing for {aid}: {full}"
                actual = file_sha256(full)
                assert actual == expected_sha, f"archive original SHA changed for {aid}: {actual} != {expected_sha}"
                paths[aid] = rel
            return paths

        def _verify_step(step: str) -> dict:
            arch_paths = _assert_all_originals_untouched()
            if step == "step2-renamed":
                for aid, word in zip(rename_ids, new_words):
                    assert word in Path(arch_paths[aid]).name, f"expected {word} in {arch_paths[aid]}"
                for aid, wp in work_paths.items():
                    assert file_sha256(wp) == orig_shas[aid]
                return {"renamed": [Path(arch_paths[a]).name for a in rename_ids]}
            if step == "step2-restored":
                idx = ali.load_index(index_path)
                for aid in rename_ids:
                    assert Path(arch_paths[aid]).name == orig_names[aid], f"{arch_paths[aid]} != {orig_names[aid]}"
                    asset = ali.get_asset(idx, aid)
                    assert asset is not None
                    assert asset["title"] == orig_titles[aid], f"title not restored for {aid}: {asset['title']} != {orig_titles[aid]}"
                for aid, wp in work_paths.items():
                    assert file_sha256(wp) == orig_shas[aid]
                return {"restored": [Path(arch_paths[a]).name for a in rename_ids]}
            if step in ("step1", "step3"):
                for aid, wp in work_paths.items():
                    assert wp.is_file() and file_sha256(wp) == orig_shas[aid]
                return {"allOriginal": True}
            if step == "step4-swapped":
                assert file_sha256(work_paths[mend_asset_id]) == repaired_sha, "work copy did not switch to repaired SHA"
                for aid, wp in work_paths.items():
                    if aid != mend_asset_id:
                        assert file_sha256(wp) == orig_shas[aid]
                return {"workCopy": "repaired"}
            if step == "step5-evicted":
                assert not work_paths[mend_asset_id].exists(), "swapped work copy should be evicted"
                assert not work_paths[other_evict_id].exists(), "other work copy should be evicted"
                for aid, wp in work_paths.items():
                    if aid not in (mend_asset_id, other_evict_id):
                        assert file_sha256(wp) == orig_shas[aid]
                return {"evicted": [mend_asset_id, other_evict_id]}
            if step == "step5-restored":
                actual_mend = file_sha256(work_paths[mend_asset_id])
                assert actual_mend == repaired_sha, (
                    f"restored swapped work copy reverted to original instead of repaired! "
                    f"actual={actual_mend} repaired={repaired_sha} orig={orig_shas[mend_asset_id]}"
                )
                assert file_sha256(work_paths[other_evict_id]) == orig_shas[other_evict_id]
                return {"restoredSwapped": "repaired"}
            if step == "step6-undone":
                actual_mend = file_sha256(work_paths[mend_asset_id])
                assert actual_mend == orig_shas[mend_asset_id], (
                    f"after mend undo, work copy did not revert to original! actual={actual_mend} orig={orig_shas[mend_asset_id]}"
                )
                idx = ali.load_index(index_path)
                orig_asset = ali.get_asset(idx, mend_asset_id)
                assert orig_asset is not None
                orig_used = (orig_asset["versions"][-1].get("usage") or {}).get("used") or []
                assert any(u.get("projectId") == pid for u in orig_used), f"original asset lost usage after undo: {orig_used}"
                return {"afterUndo": "original"}
            return {"ok": True}

        verifier_srv, verifier_port = _start_verifier(_verify_step)
        try:
            cookie_pair = server.desk_sessions.exchange(server.desk_sessions.link.split("#")[1]).split(";")[0]
            cfg = {
                "baseUrl": f"http://127.0.0.1:{server.server_port}",
                "verifyUrl": f"http://127.0.0.1:{verifier_port}",
                "cookiePair": cookie_pair,
                "projectId": pid,
                "projectTitle": project_title,
                "allIds": [s[0] for s in items_spec],
                "renameIds": rename_ids,
                "newWords": new_words,
                "origNames": [orig_names[a] for a in rename_ids],
                "origTitles": [orig_titles[a] for a in rename_ids],
                "mendAssetId": mend_asset_id,
                "otherEvictId": other_evict_id,
                "repairedPath": str(repaired_path),
                "evidenceDir": str(EVIDENCE_DIR),
            }
            proc = subprocess.run(
                [node, "--input-type=module", "-", module, executable, json.dumps(cfg, ensure_ascii=False)],
                input=WALK_JS,
                text=True,
                capture_output=True,
                cwd=ROOT,
                timeout=240,
            )
            assert proc.returncode == 0, f"STDOUT:\n{proc.stdout[-3000:]}\nSTDERR:\n{proc.stderr[-3000:]}"
            walk_line = next(line[9:] for line in proc.stdout.splitlines() if line.startswith("WALK_F20 "))
            report = json.loads(walk_line)
            assert report["errors"] == [], f"browser errors: {report['errors']} | badResponses: {report['badResponses']}"
            assert report["badResponses"] == [], f"unexpected >=400 responses: {report['badResponses']}"
            for i in range(1, 7):
                shot = EVIDENCE_DIR / f"walk-{i}.png"
                assert shot.is_file() and shot.stat().st_size > 1000, f"missing or empty screenshot {shot}"
        finally:
            verifier_srv.shutdown()
            verifier_srv.server_close()
            server.shutdown()
            worker.join()
            server.server_close()

"""L32 UI tests: mountSlots caches [data-slot] nodes and isolates per-slot module failures."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from intake import archive_replica, asset_library_index
from scripts.atomic_write import write_bytes_atomic
from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright
from studio.desk.sessions import issue_session
from studio.project_store import ProjectStore
from studio.server import StudioApplication


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _make_library_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    state_dir = tmp_path / "state"
    local_root = tmp_path / "media"
    for directory in (state_dir / "settings", local_root / "archive"):
        directory.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(local_root))

    data = b"synthetic-slot-test-video-" * 2048
    digest = _sha256(data)
    rel = "archive/2026/20261225_实拍/clip_01.mp4"
    write_bytes_atomic(local_root / rel, data)

    idx = asset_library_index.empty_index()
    idx, _ = asset_library_index.upsert_asset(
        idx,
        {
            "asset_id": "slot_asset_01",
            "title": "clip_01.mp4",
            "category": "video",
            "public_status": "internal",
            "card_path": "cards/slot_asset_01.asset.md",
            "icloud_copy": None,
            "source_project": None,
            "source": "batch:slot",
            "source_relative_path": rel,
            "source_sha256": digest,
            "source_size": len(data),
            "notes": "",
            "tags": ["实拍"],
            "uses": [],
            "cuts": [],
            "speech": [{"startMs": 1000, "endMs": 4000, "text": "山顶的风真大"}],
            "segments": [
                {
                    "startMs": 1000,
                    "endMs": 4000,
                    "visual": "山顶风景",
                    "speech": "山顶的风真大",
                    "stable": True,
                }
            ],
            "locations": [
                {
                    "path": rel,
                    "locationId": "local",
                    "verified": True,
                    "sha256": digest,
                    "kind": "original",
                }
            ],
        },
    )
    asset_library_index.save_index(state_dir / "asset-library" / "index.json", idx)

    store = ProjectStore(state_dir)
    app = StudioApplication(store)
    archive_replica.stop_replicas(app)
    app.media_root = local_root

    server = ThreadingHTTPServer(("127.0.0.1", 0), app.handler())
    port = server.server_address[1]
    base = f"http://127.0.0.1:{port}"
    app.video_workflow.origin = base
    app.server = server
    server.desk_sessions = issue_session(state_dir, base + "/")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    cookie_pair = server.desk_sessions.exchange(server.desk_sessions.link.split("#")[1]).split(";")[0]
    cookie_name, cookie_value = cookie_pair.split("=", 1)

    def close() -> None:
        server.shutdown()
        app.review_jobs.close()
        try:
            app.video_workflow.close()
        finally:
            server.server_close()
        thread.join(timeout=5)

    return base, cookie_name, cookie_value, close


_DELAY_AND_CLICK_JS = r"""
import assert from 'node:assert/strict';

const cfg = JSON.parse(process.argv[2]);
const {chromium} = await import(cfg.module);
const browser = await chromium.launch({executablePath: cfg.executable || undefined});
try {
  const ctx = await browser.newContext({viewport: {width: 390, height: 844}, reducedMotion: 'reduce'});
  await ctx.addCookies([{name: cfg.cookieName, value: cfg.cookieValue, url: cfg.base}]);
  const page = await ctx.newPage();
  page.setDefaultTimeout(15000);

  let tagsRequested = false;
  let tagsReleased = false;
  let tagsStartedAt = 0;
  let whereRequested = false;
  let clickedAt = 0;

  // Delay both library-tags (first slot) and library-where (last slot) by 2s.
  // Clicking the card immediately moves [data-slot="where"] into <dialog> before
  // mountSlots even reaches it, proving slots are cached before any await.
  await page.route('**/pages/library-tags.js', async route => {
    tagsRequested = true;
    tagsStartedAt = Date.now();
    await new Promise(resolve => setTimeout(resolve, 2000));
    tagsReleased = true;
    await route.continue();
  });

  await page.route('**/pages/library-where.js', async route => {
    whereRequested = true;
    await new Promise(resolve => setTimeout(resolve, 2000));
    await route.continue();
  });

  await page.goto(`${cfg.base}/#view=library`);
  await page.waitForFunction(() => document.body.innerText.includes('clip_01.mp4'));
  await page.locator('text=clip_01.mp4').first().click();
  clickedAt = Date.now();

  assert.equal(tagsRequested, true, 'expected /pages/library-tags.js to be requested before clicking card');
  assert.equal(tagsReleased, false, 'card should be clicked while /pages/library-tags.js is still delayed');
  assert.ok(clickedAt - tagsStartedAt < 1900, `clicked too late (${clickedAt - tagsStartedAt}ms)`);

  await page.locator('dialog.clipd[open]').waitFor({state: 'visible'});
  await page.locator('dialog.clipd [data-slot="where"] [data-lwh-state]').waitFor({state: 'visible', timeout: 10000});
  await page.locator('dialog.clipd [data-slot="tags"] [data-design-id="library-tags"]').waitFor({state: 'visible', timeout: 10000});
  assert.equal(whereRequested, true, 'expected /pages/library-where.js to be requested even after slot moved');

  const dialogText = await page.locator('dialog.clipd').innerText();
  assert.ok(dialogText.includes('在哪'), `dialog missing 在哪: ${dialogText}`);
  assert.ok(dialogText.includes('只在电脑上'), `dialog missing 只在电脑上: ${dialogText}`);
  assert.ok(dialogText.includes('标签'), `dialog missing 标签: ${dialogText}`);

  // Close modal, run a speech search, reopen, and confirm 说的话 also appears inside the dialog.
  await page.locator('dialog.clipd [data-close]').click();
  await page.locator('dialog.clipd').waitFor({state: 'detached'});
  const searchInput = page.locator('input[type="search"]').first();
  await searchInput.fill('山顶');
  await page.waitForFunction(() => document.body.innerText.includes('山顶的风真大'));
  await page.locator('text=clip_01.mp4').first().click();
  await page.locator('dialog.clipd[open]').waitFor({state: 'visible'});
  await page.locator('dialog.clipd [data-design-id="library-said"]').waitFor({state: 'visible', timeout: 10000});
  const saidCheck1 = await page.evaluate(() => {
    const all = [...document.querySelectorAll('[data-design-id="library-said"]')];
    const el = all[0] || null;
    const r = el ? el.getBoundingClientRect() : {width: 0, height: 0};
    return {
      count: all.length,
      spokenWrapCount: document.querySelectorAll('dialog.clipd [data-spoken-wrap]').length,
      component: el ? el.getAttribute('data-design-component') : null,
      isNewBlock: Boolean(el && el.classList.contains('lsd-root')),
      w: r.width,
      h: r.height,
    };
  });
  assert.equal(saidCheck1.count, 1, `page must have exactly one library-said: ${JSON.stringify(saidCheck1)}`);
  assert.equal(saidCheck1.spokenWrapCount, 0, `old spoken-wrap must be removed once lsd-root mounts: ${JSON.stringify(saidCheck1)}`);
  assert.equal(saidCheck1.component, 'saidline');
  assert.equal(saidCheck1.isNewBlock, true);
  assert.ok(saidCheck1.w > 0 && saidCheck1.h > 0, `library-said must have positive rect: ${JSON.stringify(saidCheck1)}`);
  const searchedText = await page.locator('dialog.clipd').innerText();
  assert.ok(searchedText.includes('说的话'), `dialog missing 说的话: ${searchedText}`);
  assert.ok(searchedText.includes('在哪'), `dialog missing 在哪 after search: ${searchedText}`);
  assert.ok(searchedText.includes('标签'), `dialog missing 标签 after search: ${searchedText}`);
  assert.ok(searchedText.includes('山顶的风真大'), `dialog missing speech text: ${searchedText}`);

  await ctx.close();
} finally {
  await browser.close();
}
"""


_SLOT_500_AND_RETRY_JS = r"""
import assert from 'node:assert/strict';

const cfg = JSON.parse(process.argv[2]);
const {chromium} = await import(cfg.module);
const browser = await chromium.launch({executablePath: cfg.executable || undefined});
try {
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}, reducedMotion: 'reduce'});
  await ctx.addCookies([{name: cfg.cookieName, value: cfg.cookieValue, url: cfg.base}]);
  const page = await ctx.newPage();
  page.setDefaultTimeout(15000);

  let whereAttempts = 0;
  let whereFetchAttempts = 0;
  await page.route('**/pages/library-where.js', async route => {
    whereAttempts += 1;
    if (route.request().resourceType() === 'fetch') whereFetchAttempts += 1;
    if (whereAttempts === 1) {
      await route.fulfill({status: 500, contentType: 'text/plain', body: 'boom'});
      return;
    }
    await route.continue();
  });

  await page.goto(`${cfg.base}/#view=library`);
  await page.waitForFunction(() => document.body.innerText.includes('clip_01.mp4'));
  const searchInput = page.locator('input[type="search"]').first();
  await searchInput.fill('山顶');
  await page.waitForFunction(() => document.body.innerText.includes('山顶的风真大'));
  await page.locator('text=clip_01.mp4').first().click();

  await page.locator('dialog.clipd[open]').waitFor({state: 'visible'});
  await page.locator('dialog.clipd [data-slot="where"] [data-slot-error="library-where"]').waitFor({state: 'visible', timeout: 10000});
  await page.locator('dialog.clipd [data-slot="tags"] [data-design-id="library-tags"]').waitFor({state: 'visible', timeout: 10000});
  await page.locator('dialog.clipd [data-design-id="library-said"]').waitFor({state: 'visible', timeout: 10000});
  const saidCheck2 = await page.evaluate(() => {
    const all = [...document.querySelectorAll('[data-design-id="library-said"]')];
    const el = all[0] || null;
    const r = el ? el.getBoundingClientRect() : {width: 0, height: 0};
    return {
      count: all.length,
      spokenWrapCount: document.querySelectorAll('dialog.clipd [data-spoken-wrap]').length,
      component: el ? el.getAttribute('data-design-component') : null,
      w: r.width,
      h: r.height,
    };
  });
  assert.equal(saidCheck2.count, 1, `page must have exactly one library-said: ${JSON.stringify(saidCheck2)}`);
  assert.equal(saidCheck2.spokenWrapCount, 0, `old spoken-wrap must be removed: ${JSON.stringify(saidCheck2)}`);
  assert.equal(saidCheck2.component, 'saidline');
  assert.ok(saidCheck2.w > 0 && saidCheck2.h > 0, `library-said rect must be positive: ${JSON.stringify(saidCheck2)}`);

  const errText = await page.locator('dialog.clipd [data-slot="where"]').innerText();
  assert.ok(errText.includes('没读到'), `failed slot missing 没读到: ${errText}`);
  assert.ok(errText.includes('再试一次'), `failed slot missing 再试一次: ${errText}`);
  const wholePageError = await page.locator('.desk-state[data-design-state="error"]').count();
  assert.equal(wholePageError, 1, 'only the failed slot should render an error block, not the whole page');

  await page.locator('dialog.clipd [data-slot="where"] [data-state-action="retry"]').click();
  await page.locator('dialog.clipd [data-slot="where"] [data-lwh-state]').waitFor({state: 'visible', timeout: 10000});
  assert.equal(whereFetchAttempts, 2, `expected exactly 2 fetch attempts for library-where.js, got ${whereFetchAttempts} (total requests ${whereAttempts})`);
  assert.equal(await page.locator('dialog.clipd [data-slot-error="library-where"]').count(), 0);
  const recoveredText = await page.locator('dialog.clipd [data-slot="where"]').innerText();
  assert.ok(recoveredText.includes('只在电脑上'), `recovered slot missing 只在电脑上: ${recoveredText}`);

  await ctx.close();
} finally {
  await browser.close();
}
"""


def _run_node(script: str, cfg: dict[str, object]) -> None:
    node, module = _resolve_node_and_playwright()
    exe = _resolve_browser_executable() or ""
    full_cfg = {**cfg, "module": module, "executable": exe}
    proc = subprocess.run(
        [node, "--input-type=module", "-", json.dumps(full_cfg)],
        input=script,
        text=True,
        capture_output=True,
        cwd=ROOT,
        timeout=90,
    )
    assert proc.returncode == 0, f"STDOUT:\n{proc.stdout[-2000:]}\nSTDERR:\n{proc.stderr[-2000:]}"


def test_library_slots_mount_when_where_delayed_before_card_click(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base, cookie_name, cookie_value, close = _make_library_server(tmp_path, monkeypatch)
    try:
        _run_node(
            _DELAY_AND_CLICK_JS,
            {"base": base, "cookieName": cookie_name, "cookieValue": cookie_value},
        )
    finally:
        close()


_SAID_FALLBACK_AND_SWAP_JS = r"""
import assert from 'node:assert/strict';

const cfg = JSON.parse(process.argv[2]);
const {chromium} = await import(cfg.module);
const browser = await chromium.launch({executablePath: cfg.executable || undefined});
try {
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}, reducedMotion: 'reduce'});
  await ctx.addCookies([{name: cfg.cookieName, value: cfg.cookieValue, url: cfg.base}]);
  const page = await ctx.newPage();
  page.setDefaultTimeout(15000);

  let saidAttempts = 0;
  await page.route('**/pages/library-said.js', async route => {
    saidAttempts += 1;
    if (saidAttempts === 1) {
      await route.fulfill({status: 500, contentType: 'text/plain', body: 'boom'});
      return;
    }
    await route.continue();
  });

  await page.goto(`${cfg.base}/#view=library`);
  await page.waitForFunction(() => document.body.innerText.includes('clip_01.mp4'));
  const searchInput = page.locator('input[type="search"]').first();
  await searchInput.fill('山顶');
  await page.waitForFunction(() => document.body.innerText.includes('山顶的风真大'));
  await page.locator('text=clip_01.mp4').first().click();

  await page.locator('dialog.clipd[open]').waitFor({state: 'visible'});
  await page.locator('dialog.clipd [data-slot="said"] [data-slot-error="library-said"]').waitFor({state: 'visible', timeout: 10000});
  await page.locator('dialog.clipd [data-spoken-wrap] [data-design-id="library-said"]').waitFor({state: 'visible', timeout: 10000});

  const fallbackInfo = await page.evaluate(() => {
    const all = [...document.querySelectorAll('[data-design-id="library-said"]')];
    const el = all[0] || null;
    const r = el ? el.getBoundingClientRect() : {width: 0, height: 0};
    return {
      count: all.length,
      inFallback: Boolean(el && el.closest('[data-spoken-wrap]')),
      component: el ? el.getAttribute('data-design-component') : null,
      text: el ? el.innerText : '',
      w: r.width,
      h: r.height,
    };
  });
  assert.equal(fallbackInfo.count, 1, `fallback state must have exactly one library-said: ${JSON.stringify(fallbackInfo)}`);
  assert.equal(fallbackInfo.inFallback, true, `when slot fails, old spoken-wrap must be shown: ${JSON.stringify(fallbackInfo)}`);
  assert.equal(fallbackInfo.component, 'saidline');
  assert.ok(fallbackInfo.text.includes('山顶的风真大'), `fallback text missing speech: ${fallbackInfo.text}`);
  assert.ok(fallbackInfo.w > 0 && fallbackInfo.h > 0, `fallback rect must be positive: ${JSON.stringify(fallbackInfo)}`);

  await page.locator('dialog.clipd [data-slot="said"] [data-state-action="retry"]').click();
  await page.locator('dialog.clipd .lsd-root[data-design-id="library-said"]').waitFor({state: 'visible', timeout: 10000});
  const swappedInfo = await page.evaluate(() => {
    const all = [...document.querySelectorAll('[data-design-id="library-said"]')];
    const el = all[0] || null;
    const r = el ? el.getBoundingClientRect() : {width: 0, height: 0};
    return {
      count: all.length,
      spokenWrapCount: document.querySelectorAll('dialog.clipd [data-spoken-wrap]').length,
      isNewBlock: Boolean(el && el.classList.contains('lsd-root')),
      component: el ? el.getAttribute('data-design-component') : null,
      w: r.width,
      h: r.height,
    };
  });
  assert.equal(swappedInfo.count, 1, `after retry mount, page must still have one library-said: ${JSON.stringify(swappedInfo)}`);
  assert.equal(swappedInfo.spokenWrapCount, 0, `after retry mount, old spoken-wrap must be removed: ${JSON.stringify(swappedInfo)}`);
  assert.equal(swappedInfo.isNewBlock, true);
  assert.equal(swappedInfo.component, 'saidline');
  assert.ok(swappedInfo.w > 0 && swappedInfo.h > 0, `new block rect must be positive: ${JSON.stringify(swappedInfo)}`);

  await ctx.close();
} finally {
  await browser.close();
}
"""


def test_library_slot_500_isolated_and_retry_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base, cookie_name, cookie_value, close = _make_library_server(tmp_path, monkeypatch)
    try:
        _run_node(
            _SLOT_500_AND_RETRY_JS,
            {"base": base, "cookieName": cookie_name, "cookieValue": cookie_value},
        )
    finally:
        close()


def test_library_said_fallback_when_slot_fails_and_swaps_on_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base, cookie_name, cookie_value, close = _make_library_server(tmp_path, monkeypatch)
    try:
        _run_node(
            _SAID_FALLBACK_AND_SWAP_JS,
            {"base": base, "cookieName": cookie_name, "cookieValue": cookie_value},
        )
    finally:
        close()

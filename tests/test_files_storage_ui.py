"""F06b frontend tests for studio/static/pages/files-storage.js: hygiene, real walkthrough, edge states, captures."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from contextlib import contextmanager
from pathlib import Path
from threading import Thread

import pytest
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
for _p in (str(ROOT), str(SCRIPTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from intake import archive_replica, asset_library_index, project_usage  # noqa: E402
from scripts.atomic_write import write_bytes_atomic, write_json_atomic  # noqa: E402
from scripts.media import file_sha256  # noqa: E402
from studio.server import serve  # noqa: E402
from studio.settings import archive_location_config  # noqa: E402

SLOT_JS = ROOT / "studio/static/pages/files-storage.js"
FILES_JS = ROOT / "studio/static/pages/files.js"


def test_files_storage_static_contracts_and_css_hygiene():
    assert SLOT_JS.exists(), "missing studio/static/pages/files-storage.js"
    js = SLOT_JS.read_text(encoding="utf-8")

    # Module export and shared helpers
    assert "export function mount(" in js
    assert "from '/ui/bytes.js'" in js
    assert "formatBytes" in js
    assert "from '/ui/desk.js'" in js
    assert "toldOr" in js
    assert "footage.copies.show" in js
    assert "footage.copies.evict" in js
    assert "footage.restore" in js
    assert "jobs.show" in js
    assert "jobs.stop" in js

    # Copy contract: no 30-day limit wording, must say 随时能放回来
    assert "随时能放回来" in js
    assert "30 天内" not in js

    # Typography contract primitives
    assert "sec-title" in js
    assert "data-typo-role" in js

    # CSS hygiene
    css = js.split("STYLES.replaceSync(`", 1)[1].split("`);", 1)[0]
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", css), "hardcoded hex color in files-storage.js CSS"
    assert not re.search(r"\brgba?\(", css), "hardcoded rgb/rgba color in files-storage.js CSS"
    assert not re.search(r"font-size:\s*\d", css), "hardcoded pixel font-size in files-storage.js CSS"
    without_hover_media = re.sub(r"@media\s*\(hover:\s*hover\)\s*\{(?:[^{}]|\{[^{}]*\})*\}", "", css)
    assert ":hover" not in without_hover_media, "found :hover outside @media (hover:hover)"

    # No inline style attributes
    assert 'style="' not in js, "inline style attribute violates CSP hygiene"

    # files.js button reset must not override .btn borders
    files_js = FILES_JS.read_text(encoding="utf-8")
    assert ".fl-page :where(button:not(.btn))" in files_js


def _make_sample_jpeg(color: tuple[int, int, int], size: tuple[int, int] = (320, 200)) -> bytes:
    img = Image.new("RGB", size, color)
    draw = ImageDraw.Draw(img)
    w, h = size
    draw.rectangle((0, int(h * 0.58), w, h), fill=(max(0, color[0] - 28), max(0, color[1] - 24), max(0, color[2] - 18)))
    draw.ellipse((int(w * 0.65), int(h * 0.14), int(w * 0.85), int(h * 0.14 + w * 0.2)), fill=(min(255, color[0] + 45), min(255, color[1] + 38), min(255, color[2] + 20)))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=82)
    return buf.getvalue()


def _resolve_playwright():
    try:
        from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright
        node, module = _resolve_node_and_playwright()
        executable = _resolve_browser_executable() or ""
        return node, module, executable
    except Exception:
        module = os.environ.get("PLAYWRIGHT_MODULE")
        if not module:
            pytest.skip("Playwright browser unavailable in this environment")
        return "node", module, os.environ.get("VIDEO_RENDER_BROWSER") or ""


@contextmanager
def _live_server(state_dir: Path, media_root: Path):
    server = serve(state_dir=state_dir, port=0)
    worker = Thread(target=server.serve_forever, args=(0.02,))
    worker.start()
    port = server.server_port
    app = next(
        cell.cell_contents
        for cell in server.RequestHandlerClass._write_request.__closure__
        if hasattr(cell.cell_contents, "direct_video")
    )
    app.media_root = media_root
    try:
        session = server.desk_sessions
        cookie_pair = session.exchange(session.link.split("#")[1]).split(";")[0]
        cookie_name, cookie_value = cookie_pair.split("=", 1)
        yield server, app, port, {"origin": session.origin, "cookieName": cookie_name, "cookieValue": cookie_value}
    finally:
        server.shutdown()
        worker.join()
        server.server_close()


def _seed_storage_fixture(app, media_root: Path, ext_root: Path) -> dict:
    # Stop the 5s background replica watcher before registering ext_root so it cannot
    # replicate asset0000203 ("本地同盘 03") onto ext_root while Chromium is starting.
    archive_replica.stop_watcher(app)
    ext_root.mkdir(parents=True, exist_ok=True)
    media_root.mkdir(parents=True, exist_ok=True)
    settings_dir = app.store.state_dir / "settings"
    settings_dir.mkdir(parents=True, exist_ok=True)

    ext_online = {"on": True}
    loc_store = archive_location_config.ArchiveLocationConfigStore(settings_dir)
    volumes = {
        media_root.resolve(): {"volumeId": "vol-local", "availableBytes": 50 * 1024**3},
        ext_root.resolve(): {"volumeId": "vol-ext-1", "availableBytes": 50 * 1024**3},
    }
    probe = lambda p: volumes.get(Path(p).resolve()) if (ext_online["on"] or Path(p).resolve() == media_root.resolve()) else None

    reg = archive_location_config.register_location(
        loc_store,
        folder_ref="ext-ref-1",
        volume_id="vol-ext-1",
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
    app.resolve_archive_location = lambda loc_id: ext_root if (loc_id == ext_loc_id and ext_online["on"]) else None
    archive_replica.stop_replicas(app)

    work_dir = media_root / "projects" / "2026-mountain"
    (work_dir / "road").mkdir(parents=True, exist_ok=True)
    (work_dir / "ai-analysis").mkdir(parents=True, exist_ok=True)
    write_json_atomic(work_dir / "project-manifest.json", {"title": "山路游记"})
    pid = app.store.create_project(title="山路游记", local_workspace=str(work_dir))["id"]

    items = [
        ("asset0000201", "20260515_山路_农舍日落_01.jpg", "农舍日落 01", "2026-05-15T18:50:00", (200, 120, 70), ext_loc_id, ext_root),
        ("asset0000202", "20260515_山路_湖边日落_02.jpg", "湖边日落 02", "2026-05-15T19:05:00", (180, 95, 60), ext_loc_id, ext_root),
        ("asset0000203", "20260515_山路_本地同盘_03.jpg", "本地同盘 03", "2026-05-15T19:15:00", (90, 130, 110), "local", media_root),
    ]

    index = asset_library_index.empty_index()
    usage_items = []
    meta = {}

    for aid, fname, title, cap, color, loc_id, arch_base in items:
        raw = _make_sample_jpeg(color, size=(640, 400))
        arch_rel = f"archive/2026/20260515_山路/{fname}"
        arch_path = arch_base / arch_rel
        write_bytes_atomic(arch_path, raw, random_temp=True, cleanup="always")

        work_rel = f"road/{fname}"
        work_path = work_dir / work_rel
        shutil.copy2(arch_path, work_path)
        sha = hashlib.sha256(raw).hexdigest()
        size = len(raw)

        index, _ = asset_library_index.upsert_asset(index, {
            "asset_id": aid,
            "title": title,
            "category": "image",
            "capturedAt": cap,
            "scene": "02 山路",
            "public_status": "internal",
            "card_path": f"cards/{aid}.asset.md",
            "icloud_copy": None,
            "source_project": None,
            "source": "batch:test",
            "source_relative_path": arch_rel,
            "source_sha256": sha,
            "source_size": size,
            "notes": "",
            "tags": [],
            "uses": [],
            "cuts": [],
            "locations": [{
                "path": arch_rel,
                "locationId": loc_id,
                "kind": "original",
                "verified": True,
                "sha256": sha,
            }],
        })
        usage_items.append({
            "relPath": work_rel,
            "assetId": aid,
            "sha256": sha,
            "size": size,
            "ranges": [],
            "receiptIds": [f"rcpt-{aid}"],
            "addedAt": "2026-05-15T10:00:00Z",
        })
        meta[aid] = {
            "title": title,
            "workPath": str(work_path),
            "archPath": str(arch_path),
            "sha256": sha,
            "size": size,
        }

    idx_path = app.store.state_dir / "asset-library" / asset_library_index.INDEX_NAME
    asset_library_index.save_index(idx_path, index)
    app.asset_index_path = idx_path

    write_json_atomic(work_dir / project_usage.MATERIAL_USAGE_RELPATH, {
        "schema_version": 1,
        "revision": 1,
        "updated_at": "2026-05-15T20:00:00Z",
        "items": usage_items,
    })

    return {
        "projectId": pid,
        "extOnline": ext_online,
        "extRoot": ext_root,
        "workDir": str(work_dir),
        "meta": meta,
    }


WALKTHROUGH_SCRIPT = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';

const [module, executable, dataJson] = process.argv.slice(2);
const {origin, cookieName, cookieValue, projectId, titles, workPaths} = JSON.parse(dataJson);
const {chromium} = await import(module);
const browser = await chromium.launch({executablePath: executable || undefined});

const errors = [];
try {
  const ctx = await browser.newContext({viewport: {width: 1594, height: 884}, reducedMotion: 'reduce'});
  await ctx.addCookies([{name: cookieName, value: cookieValue, url: origin, httpOnly: true, sameSite: 'Strict'}]);
  const page = await ctx.newPage();
  page.on('pageerror', err => errors.push(err.message));

  // One start-up read is held back until the confirm dialog is open: its late answer must not mount the page again.
  let release;
  const held = new Promise(resolve => { release = resolve; });
  await page.route('**/api/setup/state', async route => { await held; await route.continue(); });

  await page.goto(`${origin}/`, {waitUntil: 'domcontentloaded'});
  await page.waitForFunction(() => document.querySelector('[data-nav="projects"]')?.onclick, null, {timeout: 15000});
  await page.evaluate(pid => { location.hash = `view=files&projectId=${encodeURIComponent(pid)}`; }, projectId);
  await page.waitForSelector('[data-design-id="files-list"] .fl-row', {timeout: 15000});

  // 1) Same-volume ONLY -> no primary button
  await page.locator('[data-pick="a-asset0000203"]').check();
  await page.click('[data-more-menu] summary');
  await page.waitForSelector('[data-fst-open]', {timeout: 10000});
  const menuText = await page.locator('[data-fst-open]').innerText();
  assert.ok(menuText.includes('移走') && menuText.includes('随时能放回来'), `bad menu text: ${menuText}`);
  assert.ok(!menuText.includes('30 天内'), `forbidden 30 天内 wording: ${menuText}`);
  await page.click('[data-fst-open]');
  await page.waitForSelector('dialog.fst-dlg[open] dl.fst-fx', {timeout: 10000});
  const sameOnlyText = await page.locator('dialog.fst-dlg').innerText();
  assert.ok(sameOnlyText.includes('和归档在同一块盘上'), `missing same_volume reason: ${sameOnlyText}`);
  assert.equal(await page.locator('dialog.fst-dlg [data-fst-confirm]').count(), 0, 'all-blocked must have no primary button');
  await page.click('dialog.fst-dlg [data-fst-close]');

  // 2) Mixed selection (2 cross-volume + 1 same-volume) -> primary says 移走这 2 个, blocked listed separately
  await page.locator('[data-pick="a-asset0000201"]').check();
  await page.locator('[data-pick="a-asset0000202"]').check();
  await page.click('[data-more-menu] summary');
  await page.click('[data-fst-open]');
  await page.waitForSelector('dialog.fst-dlg[open] [data-fst-confirm]', {timeout: 10000});
  // The unread count is asked for right after start-up finishes, so seeing that request means start-up is done.
  const started = page.waitForRequest(req => req.url().endsWith('/api/desk/run/status'), {timeout: 15000});
  release();
  await started;
  assert.equal(await page.locator('dialog.fst-dlg[open] [data-fst-confirm]').count(), 1, 'late start-up reads closed the open dialog');
  const mixedText = await page.locator('dialog.fst-dlg').innerText();
  assert.ok(mixedText.includes('移走这 2 个'), `expected 移走这 2 个: ${mixedText}`);
  assert.ok(mixedText.includes('随时能放回来'), `missing 随时能放回来: ${mixedText}`);
  assert.ok(mixedText.includes(titles.a1) && mixedText.includes(titles.a2), `missing titles: ${mixedText}`);
  assert.ok(mixedText.includes(titles.a3) && mixedText.includes('和归档在同一块盘上'), `missing blocked item: ${mixedText}`);
  const freesText = await page.locator('dialog.fst-dlg [data-fst-frees]').textContent();
  assert.ok(freesText && freesText.trim().length > 0, `empty frees text: ${freesText}`);

  // Confirm eviction -> real delete on disk
  await page.click('dialog.fst-dlg [data-fst-confirm]');
  await page.waitForFunction(() => !document.querySelector('dialog.fst-dlg'), {timeout: 15000});
  await page.waitForSelector('[data-fst-cleared-row="asset0000201"]', {timeout: 15000});
  const clearedRows = await page.locator('[data-fst-cleared-row]').count();
  assert.equal(clearedRows, 2, `expected 2 cleared rows, got ${clearedRows}`);
  assert.equal(fs.existsSync(workPaths.a1), false, 'work copy a1 must be deleted on disk');
  assert.equal(fs.existsSync(workPaths.a2), false, 'work copy a2 must be deleted on disk');
  assert.equal(fs.existsSync(workPaths.a3), true, 'same-volume copy a3 must stay on disk');
  const resText = await page.locator('[data-fst-result]').innerText();
  assert.ok(resText.includes('已移走 2 个'), `expected 已移走 2 个: ${resText}`);

  // 3) Reload page -> cleared list persists from server
  await page.reload({waitUntil: 'domcontentloaded'});
  await page.waitForSelector('[data-nav="projects"]', {timeout: 15000});
  await page.evaluate(pid => { location.hash = `view=files&projectId=${encodeURIComponent(pid)}`; }, projectId);
  await page.waitForSelector('[data-fst-cleared-row="asset0000201"]', {timeout: 15000});
  assert.equal(await page.locator('[data-fst-cleared-row]').count(), 2);

  // 4) Restore both via real background job: wait specifically for 已放回 2 个 (not stale 已移走 2 个)
  await page.click('[data-fst-restore-all]');
  await page.waitForFunction(
    () => (document.querySelector('[data-fst-result]')?.innerText || '').includes('已放回 2 个'),
    {timeout: 20000},
  );
  const restoreText = await page.locator('[data-fst-result]').innerText();
  assert.ok(restoreText.includes('已放回 2 个'), `expected 已放回 2 个: ${restoreText}`);
  await page.waitForFunction(() => document.querySelectorAll('[data-fst-cleared-row]').length === 0, {timeout: 15000});
  assert.equal(fs.existsSync(workPaths.a1), true, 'restored work copy a1 must exist on disk');
  assert.equal(fs.existsSync(workPaths.a2), true, 'restored work copy a2 must exist on disk');

  assert.deepEqual(errors, []);
  console.log('OK');
} finally {
  await browser.close();
}
"""


def test_files_storage_real_walkthrough_clear_and_restore(tmp_path: Path, monkeypatch):
    node, module, executable = _resolve_playwright()
    shm = Path("/dev/shm")
    if not shm.is_dir() or os.stat(shm).st_dev == os.stat(tmp_path).st_dev:
        pytest.skip("no separate volume at /dev/shm for cross-volume eviction test")

    ext_base = Path(tempfile.mkdtemp(prefix="fst-ext-", dir=str(shm)))
    media_root = tmp_path / "media"
    state_dir = tmp_path / "state"
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))

    try:
        with _live_server(state_dir, media_root) as (_srv, app, _port, auth):
            fx = _seed_storage_fixture(app, media_root, ext_base / "archive-disk")
            payload = json.dumps({
                **auth,
                "projectId": fx["projectId"],
                "titles": {
                    "a1": fx["meta"]["asset0000201"]["title"],
                    "a2": fx["meta"]["asset0000202"]["title"],
                    "a3": fx["meta"]["asset0000203"]["title"],
                },
                "workPaths": {
                    "a1": fx["meta"]["asset0000201"]["workPath"],
                    "a2": fx["meta"]["asset0000202"]["workPath"],
                    "a3": fx["meta"]["asset0000203"]["workPath"],
                },
            })
            res = subprocess.run(
                [node, "--input-type=module", "-", module, executable, payload],
                input=WALKTHROUGH_SCRIPT,
                text=True,
                capture_output=True,
                cwd=ROOT,
                timeout=120,
            )
            assert res.returncode == 0, f"STDOUT:\n{res.stdout[-2000:]}\nSTDERR:\n{res.stderr[-2000:]}"

            # Both cross-volume files restored with identical SHA-256, archive untouched, same-volume untouched
            for aid in ("asset0000201", "asset0000202", "asset0000203"):
                m = fx["meta"][aid]
                assert Path(m["workPath"]).is_file(), f"missing restored work copy {aid}"
                assert file_sha256(Path(m["workPath"])) == m["sha256"], f"sha mismatch after restore {aid}"
                assert Path(m["archPath"]).is_file(), f"missing archive {aid}"
                assert file_sha256(Path(m["archPath"])) == m["sha256"], f"archive sha changed {aid}"
    finally:
        shutil.rmtree(ext_base, ignore_errors=True)


EDGE_SCRIPT = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';

const [module, executable, payloadPath] = process.argv.slice(2);
const {images, outDir} = JSON.parse(fs.readFileSync(payloadPath, 'utf-8'));
const {chromium} = await import(module);
const browser = await chromium.launch({executablePath: executable || undefined});
const origin = 'http://127.0.0.1:8798';
const root = process.cwd();

const MIME = {
  '.css': 'text/css; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.html': 'text/html; charset=utf-8',
  '.svg': 'image/svg+xml',
};

const ROWS = [
  ['a-a1', 'a1', '农舍日落 01', '20260515_山路_农舍日落_01.heic', 'photo', '2026-05-15T18:50:00', null, 'raw', '原片', '', false, '206.jpg'],
  ['a-a2', 'a2', '公路转弯 01', '20260515_山路_公路转弯_01.mp4', 'video', '2026-05-15T16:48:00', 9000, 'shaky', '原片', '抖', false, '182.jpg'],
  ['a-a3', 'a3', '山谷和河 01', '20260515_山路_山谷和河_01.mov', 'video', '2026-05-15T16:12:00', 22000, 'raw', '原片', '', true, '482.jpg'],
];

function filesPayload() {
  return {
    projectId: 'p-mountain', groupTitle: '周末去山里', workCount: 3, total: 3, shown: 3,
    span: {from: '2026-05-15T16:12:00', to: '2026-05-15T18:50:00'},
    scenes: [{name: '02 山路', count: 3}],
    states: {shaky: 1, toFix: 0, fixed: 0, raw360: 0, unnamed: 0},
    works: [{projectId: 'w1', title: '两天一夜', count: 3}],
    unusedCount: 2,
    rows: ROWS.map(([rowId, assetId, title, fileName, kind, capturedAt, durationMs, state, stateNote, fixNote, starred, pic]) => ({
      rowId, assetId, version: 1, title, no: '01', fileName, kind,
      frame: `/draft-pic/${pic}`, capturedAt, durationMs, state, stateNote, fixNote, starred,
      useIn: [], usedCount: 0, scene: '02 山路', tags: [], work: 'w1', registered: true,
    })),
    cursor: null, revision: 'fl-1', unreadable: [],
  };
}

function shellHtml() {
  const index = fs.readFileSync(path.join(root, 'studio/static/index.html'), 'utf-8');
  return index.replace(/<script[^>]*app\.js[^>]*><\/script>/i, '');
}

const errors = [];
const unexpected404s = [];

async function setupRoute(page, handlers) {
  await page.route(`${origin}/**`, async route => {
    const p = new URL(route.request().url()).pathname;
    if (p === '/' || p === '/index.html') {
      return route.fulfill({status: 200, contentType: 'text/html; charset=utf-8', body: shellHtml()});
    }
    if (p.startsWith('/draft-pic/')) {
      const b64 = images[p.slice('/draft-pic/'.length)];
      if (!b64) return route.fulfill({status: 404, body: 'missing'});
      return route.fulfill({status: 200, contentType: 'image/jpeg', body: Buffer.from(b64, 'base64')});
    }
    if (handlers[p]) {
      return handlers[p](route);
    }
    if (p === '/api/desk/run/footage.files.show') {
      return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: filesPayload()})});
    }
    if (p.startsWith('/api/')) {
      return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {}})});
    }
    const localPath = p === '/typography-tokens.css'
      ? path.join(root, 'design/generated/typography-tokens.css')
      : path.join(root, 'studio/static', p.replace(/^\/+/, ''));
    if (fs.existsSync(localPath) && fs.statSync(localPath).isFile()) {
      return route.fulfill({status: 200, contentType: MIME[path.extname(localPath)] || 'application/octet-stream', body: fs.readFileSync(localPath)});
    }
    unexpected404s.push(p);
    return route.fulfill({status: 404, body: 'not found'});
  });
}

async function mountFilesAndStorage(page, {pick = [], clearSession = true} = {}) {
  await page.goto(`${origin}/`, {waitUntil: 'domcontentloaded'});
  await page.evaluate(async ({pick, clearSession}) => {
    if (clearSession) sessionStorage.clear();
    document.querySelector('.topbar').hidden = true;
    document.querySelector('#review-screen').hidden = true;
    const host = document.querySelector('#desk-page');
    host.hidden = false;
    host.replaceChildren();
    for (const btn of document.querySelectorAll('[data-nav]')) {
      btn.setAttribute('aria-current', btn.dataset.nav === 'projects' ? 'page' : 'false');
    }
    const homeCount = document.querySelector('#home-count');
    if (homeCount) { homeCount.hidden = false; homeCount.textContent = '3'; }
    const acct = document.querySelector('.acct');
    if (acct) {
      acct.hidden = false;
      acct.querySelector('[data-deskstate]').textContent = '策划台已连上';
      acct.querySelector('[data-deskline]').textContent = '在等新稿';
      acct.querySelector('.av').textContent = '野';
      acct.querySelector('[data-account]').textContent = '山野的装备柜';
    }
    const desk = await import('/ui/desk.js');
    const catalog = [
      {op: 'footage.files.show', readOnly: true},
      {
        op: 'footage.copies.show', readOnly: true,
        slots: [{screen: 'files', name: 'storage', module: 'files-storage'}],
      },
      {op: 'footage.copies.evict'},
      {op: 'footage.restore'},
      {op: 'jobs.show', readOnly: true},
      {op: 'jobs.stop'},
    ];
    desk.configureDesk('tok-demo', catalog);
    const ac = new AbortController();
    const disposers = [];
    const ctx = {
      root: host,
      screen: 'files',
      projectId: 'p-mountain',
      draft: {node: 'all', view: 'list', query: ''},
      run: desk.run,
      go: () => {},
      signal: ac.signal,
      onDispose: fn => { if (fn) disposers.push(typeof fn === 'function' ? fn : fn.dispose); },
      catalog,
      stateBlock: desk.stateBlock,
    };
    const filesMod = await import('/pages/files.js');
    const mounted = filesMod.mount(ctx);
    ctx.onDispose(mounted);
    await desk.mountSlots(ctx);
    window.__unmountFiles = () => {
      ac.abort();
      for (const fn of disposers.reverse()) fn?.();
    };
    await new Promise(r => setTimeout(r, 250));
    for (const id of pick) {
      const cb = host.querySelector(`[data-pick="${id}"]`);
      if (cb) { cb.checked = true; cb.dispatchEvent(new Event('change', {bubbles: true})); }
    }
  }, {pick, clearSession});
  await page.waitForTimeout(300);
}

async function stretchAndShot(page, vp, filePath) {
  const fullHeight = await page.evaluate(() => Math.max(document.documentElement.scrollHeight, document.body.scrollHeight));
  await page.setViewportSize({width: vp.width, height: fullHeight});
  await page.waitForTimeout(150);
  await page.screenshot({path: filePath, fullPage: true});
  await page.setViewportSize({width: vp.width, height: vp.height});
}

async function assertCommon(page, label, vp) {
  const res = await page.evaluate(() => ({
    ty: getComputedStyle(document.documentElement).getPropertyValue('--ty-body-size').trim(),
    overflow: document.documentElement.scrollWidth - window.innerWidth,
    bad: /\b(undefined|null|NaN)\b/.test(document.body.innerText || ''),
  }));
  assert.ok(res.ty !== '', `${label}: missing --ty-body-size`);
  assert.equal(res.bad, false, `${label}: found bad token`);
  if (vp.width <= 400) assert.ok(res.overflow <= 1, `${label}: mobile overflow ${res.overflow}`);
}

try {
  fs.mkdirSync(outDir, {recursive: true});

  // A) stale_revision re-fetches and does NOT delete silently; BE-11 unreadable never says 没有可移的
  {
    const ctx = await browser.newContext({viewport: {width: 1594, height: 884}, reducedMotion: 'reduce', animations: 'disabled'});
    const page = await ctx.newPage();
    page.on('pageerror', e => errors.push(e.message));
    let showCount = 0;
    let evictCount = 0;
    let mode = 'normal';
    await setupRoute(page, {
      '/api/desk/run/footage.copies.show': route => {
        showCount += 1;
        if (mode === 'unreadable') {
          return route.fulfill({status: 503, contentType: 'application/json', body: JSON.stringify({ok: false, error: {code: 'copies_unreadable', message: '可移走清单没读到'}})});
        }
        const frees = showCount >= 2 ? 700_000_000 : 1_200_000_000;
        return route.fulfill({
          status: 200, contentType: 'application/json',
          body: JSON.stringify({ok: true, data: {
            projectId: 'p-mountain', title: '周末去山里',
            items: [
              {assetId: 'a1', title: '农舍日落 01', relPath: 'road/a1.heic', bytes: frees, canClear: true, reason: null, reasonText: '', archive: [{locationId: 'e1', label: '归档盘一号', online: true}], usedBy: []},
              {assetId: 'a2', title: '公路转弯 01', relPath: 'road/a2.mp4', bytes: 500_000_000, canClear: showCount < 2, reason: showCount < 2 ? null : 'same_volume', reasonText: showCount < 2 ? '' : '和归档在同一块盘上，清了也腾不出地方', archive: [{locationId: 'e1', label: '归档盘一号', online: true}], usedBy: []},
            ],
            freesBytes: frees, blockedCount: showCount < 2 ? 0 : 1, cleared: [], remind: null, revision: `rev-${showCount}`,
          }}),
        });
      },
      '/api/desk/run/footage.copies.evict': route => {
        evictCount += 1;
        if (evictCount === 1) {
          return route.fulfill({status: 409, contentType: 'application/json', body: JSON.stringify({ok: false, error: {code: 'stale_revision', message: '这份列表已经变了，请刷新后再清'}})});
        }
        return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {receiptId: 'r1', cleared: [{assetId: 'a1'}], skipped: [], freedBytes: 700_000_000}})});
      },
    });
    await mountFilesAndStorage(page, {pick: ['a-a1', 'a-a2']});
    await page.click('[data-more-menu] summary');
    await page.click('[data-fst-open]');
    await page.waitForSelector('dialog.fst-dlg[open] [data-fst-confirm]');
    await page.click('dialog.fst-dlg [data-fst-confirm]');
    await page.waitForFunction(() => (document.querySelector('[data-fst-dlg-err]')?.textContent || '').includes('已重新算好'), {timeout: 10000});
    assert.equal(evictCount, 1);
    assert.ok((await page.locator('dialog.fst-dlg [data-fst-frees]').textContent()).includes('700 MB'));
    await page.click('dialog.fst-dlg [data-fst-close]');

    // BE-11 unreadable check
    mode = 'unreadable';
    await page.click('[data-more-menu] summary');
    await page.click('[data-fst-open]');
    await page.waitForSelector('dialog.fst-dlg [data-fst-dlg-retry]');
    const errDlgText = await page.locator('dialog.fst-dlg').innerText();
    assert.ok(errDlgText.includes('没读到') && !errDlgText.includes('没有可移的'), `bad BE-11 text: ${errDlgText}`);
    await page.click('dialog.fst-dlg [data-fst-close]');
    await ctx.close();
  }

  // B) Background progress + stop + refresh persistence + leave-and-return result
  {
    const ctx = await browser.newContext({viewport: {width: 1594, height: 884}, reducedMotion: 'reduce', animations: 'disabled'});
    const page = await ctx.newPage();
    page.on('pageerror', e => errors.push(e.message));
    let jobState = 'running';
    let stopCalled = 0;
    await setupRoute(page, {
      '/api/desk/run/footage.copies.show': route => route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({ok: true, data: {
          projectId: 'p-mountain', title: '周末去山里',
          items: [
            {assetId: 'a1', title: '农舍日落 01', relPath: 'road/a1.heic', bytes: 600_000_000, canClear: true, reason: null, reasonText: '', archive: [], usedBy: []},
            {assetId: 'a2', title: '公路转弯 01', relPath: 'road/a2.mp4', bytes: 600_000_000, canClear: true, reason: null, reasonText: '', archive: [], usedBy: []},
          ],
          freesBytes: 1_200_000_000, blockedCount: 0, cleared: [], remind: null, revision: 'rev-job',
        }}),
      }),
      '/api/desk/run/footage.copies.evict': route => route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({ok: true, data: {jobId: 'desk-evict-1'}}),
      }),
      '/api/desk/run/jobs.show': route => route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({ok: true, data: jobState === 'running'
          ? {jobId: 'desk-evict-1', kind: 'desk', state: 'running', step: '正在清第 3 个，一共 12 个', progress: {done: 2, total: 12, bytesDone: 200, bytesTotal: 1200}}
          : {jobId: 'desk-evict-1', kind: 'desk', state: 'stopped', step: '已停下', progress: {done: 2, total: 12}, receipt: {cleared: [{assetId: 'a1'}, {assetId: 'a2'}], skipped: [], freedBytes: 1_200_000_000}},
        }),
      }),
      '/api/desk/run/jobs.stop': route => {
        stopCalled += 1;
        jobState = 'stopped';
        return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {stopping: true}})});
      },
    });
    await mountFilesAndStorage(page, {pick: ['a-a1', 'a-a2']});
    await page.click('[data-more-menu] summary');
    await page.click('[data-fst-open]');
    await page.waitForSelector('dialog.fst-dlg [data-fst-confirm]');
    await page.click('dialog.fst-dlg [data-fst-confirm]');
    await page.waitForFunction(() => (document.querySelector('[data-fst-step]')?.textContent || '').includes('正在清第 3 个，一共 12 个'), {timeout: 10000});

    // Reload / remount keeps progress!
    await mountFilesAndStorage(page, {pick: [], clearSession: false});
    await page.waitForFunction(() => (document.querySelector('[data-fst-step]')?.textContent || '').includes('正在清第 3 个，一共 12 个'), {timeout: 10000});

    // Stop job -> done items stay counted
    await page.click('[data-fst-stop]');
    await page.waitForFunction(() => (document.querySelector('[data-fst-result]')?.textContent || '').includes('做完的 2 个算做完'), {timeout: 10000});
    assert.equal(stopCalled, 1);
    await ctx.close();
  }

  // C) Leave page right after clicking evict (jobId response delayed) & stale session without jobId cleared on boot
  {
    const ctx = await browser.newContext({viewport: {width: 1594, height: 884}, reducedMotion: 'reduce', animations: 'disabled'});
    const page = await ctx.newPage();
    page.on('pageerror', e => errors.push(e.message));
    let evictDone = false;
    let jobsPoll = 0;
    await setupRoute(page, {
      '/api/desk/run/footage.copies.show': route => route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({ok: true, data: {
          projectId: 'p-mountain', title: '周末去山里',
          items: evictDone ? [] : [{assetId: 'a1', title: '农舍日落 01', relPath: 'road/a1.heic', bytes: 1_200_000_000, canClear: true, reason: null, reasonText: '', archive: [], usedBy: []}],
          freesBytes: evictDone ? 0 : 1_200_000_000, blockedCount: 0,
          cleared: evictDone ? [{assetId: 'a1', title: '农舍日落 01', relPath: 'road/a1.heic', bytes: 1_200_000_000, clearedAt: '2026-12-25T10:00:00Z', needDisk: null}] : [],
          remind: null, revision: evictDone ? 'rev-2' : 'rev-1',
        }}),
      }),
      '/api/desk/run/footage.copies.evict': async route => {
        await new Promise(r => setTimeout(r, 300));
        return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {jobId: 'desk-leave-1'}})});
      },
      '/api/desk/run/jobs.show': route => {
        jobsPoll += 1;
        evictDone = true;
        return route.fulfill({
          status: 200, contentType: 'application/json',
          body: JSON.stringify({ok: true, data: {
            jobId: 'desk-leave-1', kind: 'desk', state: 'done', step: '已完成',
            progress: {done: 1, total: 1, bytesDone: 1_200_000_000, bytesTotal: 1_200_000_000},
            receipt: {cleared: [{assetId: 'a1'}], skipped: [], freedBytes: 1_200_000_000},
          }}),
        });
      },
    });
    // Seed a bogus sessionStorage entry with NO jobId -> must be dropped on boot, restore button stays enabled
    await page.goto(`${origin}/`, {waitUntil: 'domcontentloaded'});
    await page.evaluate(() => {
      sessionStorage.setItem('fst-job:p-mountain', JSON.stringify({
        jobId: null, kind: 'evict', total: 2, startedAt: Date.now(), step: '正在清第 1 个', sync: true,
      }));
    });
    await mountFilesAndStorage(page, {pick: ['a-a1'], clearSession: false});
    assert.equal(await page.locator('[data-fst-progress]').count(), 0, 'progress without jobId must not linger');
    const storedAfterBoot = await page.evaluate(() => sessionStorage.getItem('fst-job:p-mountain'));
    assert.equal(storedAfterBoot, null, 'sessionStorage job without jobId must be cleared');

    await page.click('[data-more-menu] summary');
    await page.click('[data-fst-open]');
    await page.waitForSelector('dialog.fst-dlg [data-fst-confirm]');
    await page.click('dialog.fst-dlg [data-fst-confirm]');
    // Immediately unmount / navigate away
    await page.evaluate(() => window.__unmountFiles?.());
    await page.waitForTimeout(550);
    // Return to files page
    await mountFilesAndStorage(page, {pick: [], clearSession: false});
    await page.waitForSelector('[data-fst-result]', {timeout: 10000});
    assert.ok((await page.locator('[data-fst-result]').innerText()).includes('已移走 1 个'));
    assert.equal(await page.locator('[data-fst-cleared-row="a1"]').count(), 1);
    assert.equal(await page.locator('[data-fst-restore="a1"]').isDisabled(), false, 'restore button must be enabled after job finishes');
    assert.ok(jobsPoll >= 1);
    await ctx.close();
  }

  // C2) Over 5 cleared items -> collapse to 5 + 还有 N 个 toggle expands all
  {
    const ctx = await browser.newContext({viewport: {width: 1594, height: 884}, reducedMotion: 'reduce', animations: 'disabled'});
    const page = await ctx.newPage();
    page.on('pageerror', e => errors.push(e.message));
    const sevenCleared = Array.from({length: 7}, (_, i) => ({
      assetId: `c${i + 1}`,
      title: `山路素材 0${i + 1}`,
      relPath: `road/20260515_山路_素材_0${i + 1}.mp4`,
      bytes: 100_000_000,
      clearedAt: '2026-12-25T10:00:00Z',
      needDisk: null,
    }));
    await setupRoute(page, {
      '/api/desk/run/footage.copies.show': route => route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({ok: true, data: {
          projectId: 'p-mountain', title: '周末去山里', items: [], freesBytes: 0, blockedCount: 0,
          cleared: sevenCleared, remind: null, revision: 'rev-7',
        }}),
      }),
    });
    await mountFilesAndStorage(page, {pick: []});
    await page.waitForSelector('[data-fst-expand-cleared]');
    assert.equal(await page.locator('[data-fst-cleared-row]').count(), 5);
    assert.ok((await page.locator('[data-fst-expand-cleared]').innerText()).includes('还有 2 个'));
    await page.click('[data-fst-expand-cleared]');
    assert.equal(await page.locator('[data-fst-cleared-row]').count(), 7);
    assert.equal(await page.locator('[data-fst-expand-cleared]').count(), 0);
    await ctx.close();
  }

  // D) Required screenshots for pdesk-solid-f06b (u: 1594x884 @2x, m: 390x844 @2x)
  for (const [label, vp] of [['u', {width: 1594, height: 884}], ['m', {width: 390, height: 844}]]) {
    // files-more & files-clear
    {
      const ctx = await browser.newContext({viewport: vp, deviceScaleFactor: 2, reducedMotion: 'reduce', animations: 'disabled'});
      const page = await ctx.newPage();
      page.on('pageerror', e => errors.push(e.message));
      await setupRoute(page, {
        '/api/desk/run/footage.copies.show': route => route.fulfill({
          status: 200, contentType: 'application/json',
          body: JSON.stringify({ok: true, data: {
            projectId: 'p-mountain', title: '周末去山里',
            items: [
              {assetId: 'a1', title: '农舍日落 01', relPath: 'road/20260515_山路_农舍日落_01.heic', bytes: 700_000_000, canClear: true, reason: null, reasonText: '', archive: [{locationId: 'e1', label: '归档盘一号', online: true}], usedBy: []},
              {assetId: 'a2', title: '公路转弯 01', relPath: 'road/20260515_山路_公路转弯_01.mp4', bytes: 500_000_000, canClear: true, reason: null, reasonText: '', archive: [{locationId: 'e1', label: '归档盘一号', online: true}], usedBy: []},
              {assetId: 'a3', title: '山谷和河 01', relPath: 'road/20260515_山路_山谷和河_01.mov', bytes: 420_000_000, canClear: false, reason: 'same_volume', reasonText: '和归档在同一块盘上，清了也腾不出地方', archive: [{locationId: 'local', label: '本机', online: true}], usedBy: []},
            ],
            freesBytes: 1_200_000_000, blockedCount: 1, cleared: [], remind: null, revision: 'rev-cap',
          }}),
        }),
      });
      await mountFilesAndStorage(page, {pick: ['a-a1', 'a-a2', 'a-a3']});
      await page.click('[data-more-menu] summary');
      await page.waitForTimeout(150);
      await assertCommon(page, `files-more-${label}`, vp);
      await page.screenshot({path: path.join(outDir, `files-more-${label}.png`), fullPage: false});

      await page.click('[data-fst-open]');
      await page.waitForSelector('dialog.fst-dlg[open] [data-fst-confirm]');
      await page.waitForTimeout(150);
      const dlgTxt = await page.locator('dialog.fst-dlg').innerText();
      assert.ok(!dlgTxt.includes('road/'), `dialog must not show folder path: ${dlgTxt}`);
      await assertCommon(page, `files-clear-${label}`, vp);
      await page.screenshot({path: path.join(outDir, `files-clear-${label}.png`), fullPage: false});
      await ctx.close();
    }

    // files-cleared
    {
      const ctx = await browser.newContext({viewport: vp, deviceScaleFactor: 2, reducedMotion: 'reduce', animations: 'disabled'});
      const page = await ctx.newPage();
      await setupRoute(page, {
        '/api/desk/run/footage.copies.show': route => route.fulfill({
          status: 200, contentType: 'application/json',
          body: JSON.stringify({ok: true, data: {
            projectId: 'p-mountain', title: '周末去山里', items: [], freesBytes: 0, blockedCount: 0,
            cleared: [
              {assetId: 'a1', title: '农舍日落 01', relPath: 'road/20260515_山路_农舍日落_01.heic', bytes: 700_000_000, clearedAt: '2026-12-25T10:00:00Z', needDisk: null},
              {assetId: 'a2', title: '公路转弯 01', relPath: 'road/20260515_山路_公路转弯_01.mp4', bytes: 500_000_000, clearedAt: '2026-12-25T10:00:00Z', needDisk: null},
            ],
            remind: null, revision: 'rev-cleared',
          }}),
        }),
      });
      await mountFilesAndStorage(page, {pick: []});
      await page.waitForSelector('[data-fst-cleared-row="a1"]');
      const clearedTxt = await page.locator('[data-fst-cleared]').innerText();
      assert.ok(!clearedTxt.includes('road/'), `cleared list must not show folder path: ${clearedTxt}`);
      assert.ok(clearedTxt.includes('放回原来的位置，放之前先核对是不是同一份'), `missing verify wording: ${clearedTxt}`);
      if (vp.width <= 400) {
        const sameRow = await page.evaluate(() => {
          const row = document.querySelector('[data-fst-cleared-row="a1"]');
          const info = row.querySelector('.fst-item-info').getBoundingClientRect();
          const btn = row.querySelector('[data-fst-restore="a1"]').getBoundingClientRect();
          return {btnLeft: btn.left, infoRight: info.right, btnTop: btn.top, infoBottom: info.bottom};
        });
        assert.ok(sameRow.btnLeft >= sameRow.infoRight - 2, `mobile restore button must stay right of info: ${JSON.stringify(sameRow)}`);
        assert.ok(sameRow.btnTop < sameRow.infoBottom, `mobile restore button must stay on same row: ${JSON.stringify(sameRow)}`);
      }
      await assertCommon(page, `files-cleared-${label}`, vp);
      await stretchAndShot(page, vp, path.join(outDir, `files-cleared-${label}.png`));
      await ctx.close();
    }

    // files-clearing
    {
      const ctx = await browser.newContext({viewport: vp, deviceScaleFactor: 2, reducedMotion: 'reduce', animations: 'disabled'});
      const page = await ctx.newPage();
      await setupRoute(page, {
        '/api/desk/run/footage.copies.show': route => route.fulfill({
          status: 200, contentType: 'application/json',
          body: JSON.stringify({ok: true, data: {
            projectId: 'p-mountain', title: '周末去山里', items: [], freesBytes: 0, blockedCount: 0, cleared: [], remind: null, revision: 'rev-clearing',
          }}),
        }),
        '/api/desk/run/jobs.show': route => route.fulfill({
          status: 200, contentType: 'application/json',
          body: JSON.stringify({ok: true, data: {
            jobId: 'desk-cap-1', kind: 'desk', state: 'running',
            step: '正在清第 3 个，一共 12 个',
            progress: {done: 2, total: 12, bytesDone: 300_000_000, bytesTotal: 1_200_000_000},
          }}),
        }),
      });
      await page.goto(`${origin}/`, {waitUntil: 'domcontentloaded'});
      await page.evaluate(() => {
        sessionStorage.setItem('fst-job:p-mountain', JSON.stringify({
          jobId: 'desk-cap-1', kind: 'evict', total: 12, startedAt: Date.now(), step: '正在清第 3 个，一共 12 个',
        }));
      });
      await mountFilesAndStorage(page, {pick: [], clearSession: false});
      await page.waitForSelector('[data-fst-progress]');
      await assertCommon(page, `files-clearing-${label}`, vp);
      await stretchAndShot(page, vp, path.join(outDir, `files-clearing-${label}.png`));
      await ctx.close();
    }

    // files-offline
    {
      const ctx = await browser.newContext({viewport: vp, deviceScaleFactor: 2, reducedMotion: 'reduce', animations: 'disabled'});
      const page = await ctx.newPage();
      await setupRoute(page, {
        '/api/desk/run/footage.copies.show': route => route.fulfill({
          status: 200, contentType: 'application/json',
          body: JSON.stringify({ok: true, data: {
            projectId: 'p-mountain', title: '周末去山里', items: [], freesBytes: 0, blockedCount: 0,
            cleared: [
              {assetId: 'a1', title: '农舍日落 01', relPath: 'road/20260515_山路_农舍日落_01.heic', bytes: 700_000_000, clearedAt: '2026-12-25T10:00:00Z', needDisk: '归档盘一号'},
            ],
            remind: null, revision: 'rev-off',
          }}),
        }),
        '/api/desk/run/footage.restore': route => route.fulfill({
          status: 409, contentType: 'application/json',
          body: JSON.stringify({ok: false, error: {code: 'source_offline', message: '归档盘「归档盘一号」没插上，插上再放回'}}),
        }),
      });
      await mountFilesAndStorage(page, {pick: []});
      await page.waitForSelector('[data-fst-restore="a1"]');
      const offlinePhrase = '在「归档盘一号」上，插上再放回来';
      const beforeTxt = await page.locator('[data-fst-cleared-row="a1"]').innerText();
      assert.equal(beforeTxt.split(offlinePhrase).length - 1, 1, `expected offline text once before click: ${beforeTxt}`);
      await page.click('[data-fst-restore="a1"]');
      await page.waitForSelector('[data-fst-row-err]');
      const rowTxt = await page.locator('[data-fst-cleared-row="a1"]').innerText();
      assert.equal(rowTxt.split(offlinePhrase).length - 1, 1, `expected offline text once after click: ${rowTxt}`);
      await assertCommon(page, `files-offline-${label}`, vp);
      await stretchAndShot(page, vp, path.join(outDir, `files-offline-${label}.png`));
      await ctx.close();
    }
  }

  console.log('REPORT ' + JSON.stringify({errors, unexpected404s}));
  if (errors.length || unexpected404s.length) process.exit(1);
} finally {
  await browser.close();
}
"""


def _load_capture_images(tmp_path: Path) -> dict[str, str]:
    pic_names = ["206.jpg", "182.jpg", "482.jpg"]
    draft_pics_dir = os.environ.get("DRAFT_PICS")
    extracted_dir: Path | None = None
    tar_path = ROOT / ".shoot" / "pics.tar"
    if not draft_pics_dir and tar_path.is_file():
        extracted_dir = tmp_path / "pics"
        extracted_dir.mkdir(parents=True, exist_ok=True)
        with tarfile.open(tar_path, "r") as tf:
            for member in tf.getmembers():
                name = Path(member.name).name
                if member.isfile() and name in pic_names:
                    src = tf.extractfile(member)
                    if src is not None:
                        write_bytes_atomic(extracted_dir / name, src.read(), random_temp=True, cleanup="always")

    source_dir = Path(draft_pics_dir) if draft_pics_dir else extracted_dir
    images: dict[str, str] = {}
    palette = [(192, 118, 72), (112, 124, 96), (72, 112, 128)]
    for name, color in zip(pic_names, palette):
        if source_dir and (source_dir / name).is_file():
            raw = (source_dir / name).read_bytes()
        else:
            raw = _make_sample_jpeg(color)
        images[name] = base64.b64encode(raw).decode("ascii")
    return images


def test_files_storage_edge_states_and_captures(tmp_path: Path):
    node, module, executable = _resolve_playwright()
    images = _load_capture_images(tmp_path)
    out_dir = Path.home() / ".photo-content-os/evidence/pdesk-solid-f06b"
    payload_file = tmp_path / "edge-payload.json"
    write_json_atomic(payload_file, {"images": images, "outDir": str(out_dir)}, random_temp=True, cleanup="always")
    res = subprocess.run(
        [node, "--input-type=module", "-", module, executable, str(payload_file)],
        input=EDGE_SCRIPT,
        text=True,
        capture_output=True,
        cwd=ROOT,
        timeout=180,
    )
    assert res.returncode == 0, f"STDOUT:\n{res.stdout[-2000:]}\nSTDERR:\n{res.stderr[-2000:]}"
    for name in (
        "files-more-u.png", "files-more-m.png",
        "files-clear-u.png", "files-clear-m.png",
        "files-cleared-u.png", "files-cleared-m.png",
        "files-clearing-u.png", "files-clearing-m.png",
        "files-offline-u.png", "files-offline-m.png",
    ):
        assert (out_dir / name).is_file(), f"missing capture {name}"

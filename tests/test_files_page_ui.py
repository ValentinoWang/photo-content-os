"""F08b frontend tests for studio/static/pages/files.js: static hygiene, real walkthrough, and captures."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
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

from _support import SHORT_TAPS_JS  # noqa: E402
from intake import archive_batch, asset_library_index, project_usage  # noqa: E402
from media_ops import project_files  # noqa: E402
from scripts.atomic_write import write_bytes_atomic, write_json_atomic  # noqa: E402
from scripts.media import file_sha256, stable_json_hash  # noqa: E402
from studio.desk import cli  # noqa: E402
from studio.server import serve  # noqa: E402

PAGE_JS = ROOT / "studio/static/pages/files.js"


def test_files_page_static_contracts_and_css_hygiene():
    assert PAGE_JS.exists(), "missing studio/static/pages/files.js"
    js = PAGE_JS.read_text(encoding="utf-8")

    # Module export and shared components
    assert "export function mount(" in js
    assert "from '/ui/clipview.js'" in js
    assert "openClipView(" in js
    assert "import('/ui/renamesheet.js')" in js
    assert "footage.rename.plan" in js
    assert 'data-slot="storage"' in js
    assert "ctx.files =" in js

    # Forbidden copy
    assert "送去做图文" not in js

    # Required design IDs
    for did in ("files-head", "files-tree", "files-list", "files-bar"):
        assert f'data-design-id="{did}"' in js, f"missing designId {did}"

    # Typography contract primitives
    assert "sec-title" in js
    assert "data-typo-role" in js
    assert "data-field" in js
    assert "field-label" in js

    # Rules text copied from inbox.js
    assert "写成「日期_地点或活动_画面_序号」" in js
    assert "待防抖、太暗这些会变的" in js
    assert "同名的接着编号" in js

    # CSS hygiene
    css = js.split("STYLES.replaceSync(`", 1)[1].split("`);", 1)[0]
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", css), "hardcoded hex color in files.js CSS"
    assert not re.search(r"\brgba?\(", css), "hardcoded rgb/rgba color in files.js CSS"
    assert not re.search(r"font-size:\s*\d", css), "hardcoded pixel font-size in files.js CSS"
    without_hover_media = re.sub(r"@media\s*\(hover:\s*hover\)\s*\{(?:[^{}]|\{[^{}]*\})*\}", "", css)
    assert ":hover" not in without_hover_media, "found :hover outside @media (hover:hover)"

    # No inline style attributes
    assert 'style="' not in js, "inline style attribute violates CSP hygiene"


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


def _seed_walkthrough_data(app, media_root: Path) -> dict[str, str]:
    group_dir = media_root / "weekend_mountain"
    work_a = group_dir / "trip"
    work_b = group_dir / "ride"
    work_a.mkdir(parents=True, exist_ok=True)
    work_b.mkdir(parents=True, exist_ok=True)
    write_json_atomic(group_dir / "project-manifest.json", {"title": "周末去山里"})
    write_json_atomic(work_a / "project-manifest.json", {"title": "两天一夜"})
    write_json_atomic(work_b / "project-manifest.json", {"title": "湖边骑行"})
    pid_a = app.store.create_project(title="两天一夜", local_workspace=str(work_a))["id"]
    app.store.create_project(title="湖边骑行", local_workspace=str(work_b))

    files = [
        ("asset0000101", "road/20260515_山路_农舍日落_01.jpg", "农舍日落 01", "02 山路", "2026-05-15T18:50:00", (200, 120, 70), [], True),
        ("asset0000102", "road/20260515_山路_湖边日落_02.jpg", "湖边日落 02", "02 山路", "2026-05-15T19:05:00", (180, 95, 60), [{"category": "状态", "value": "待防抖", "source": "ai"}], False),
        ("asset0000103", "road/20260515_山路_山谷和河_01.jpg", "山谷和河 01", "02 山路", "2026-05-15T16:12:00", (80, 120, 140), [], False),
        ("asset0000104", "lake/20260514_湖边_小船_01.jpg", "小船 01", "03 湖边", "2026-05-14T10:02:00", (70, 110, 130), [], False),
    ]

    inbox_dir = media_root / "_inbox_seed"
    inbox_dir.mkdir(parents=True, exist_ok=True)
    scan_id = "2" * 64
    revision = 1
    scan_items = []
    plan_names = []
    facts = {}
    story = {}
    fit = {}
    usage_items = []
    for aid, rel, title, scene, cap, color, tags, _is_used in files:
        raw = _make_sample_jpeg(color)
        file_name = Path(rel).name
        src_file = inbox_dir / file_name
        write_bytes_atomic(src_file, raw, random_temp=True, cleanup="always")
        disk = work_a / rel
        write_bytes_atomic(disk, raw, random_temp=True, cleanup="always")
        sha = hashlib.sha256(raw).hexdigest()
        usage_items.append({"relPath": rel, "assetId": aid, "sha256": sha, "size": len(raw), "ranges": [], "receiptIds": ["r1"]})
        scan_items.append({
            "assetId": aid, "media_id": aid, "filename": file_name, "relative_path": file_name,
            "absolute_path": str(src_file), "media_type": "image", "sha256": sha, "size": len(raw),
            "captured_local": cap,
        })
        plan_names.append({
            "assetId": aid, "original": file_name, "name": file_name,
            "directory": f"2026/{cap[:10].replace('-', '')}_山路", "directoryOnly": False,
            "date": cap[:10], "place": "山路", "scene": scene, "sha256": sha,
            "tier": "可能有用", "tierReason": "测试素材",
            "tags": [t["value"] for t in tags], "note": "",
        })
        facts[aid] = title
        story[aid] = "测试"
        fit[aid] = "测试"

    plan_id = stable_json_hash([scan_id, revision, [f[0] for f in files]])
    plan = {
        "planId": plan_id, "scanId": scan_id, "revision": revision,
        "members": [f[0] for f in files], "place": "山路", "scene": "02 山路",
        "note": "walkthrough", "names": plan_names, "facts": facts, "story": story, "fit": fit,
    }
    app.scan_loader = lambda sid: {"manifest_version": 1, "items": scan_items} if sid == scan_id else None
    app.plan_loader = lambda pid: plan if pid == plan_id else None
    archive_batch.archive_batch(
        plan_id=plan_id, batch_revision=revision, members=[f[0] for f in files],
        app=app, local_root=media_root, rename=False, key=f"wt-{plan_id[:12]}",
    )

    # Apply post-archive metadata via real upsert_asset (asset1 actually used on timeline; others unused)
    idx_path = app.asset_index_path
    with asset_library_index._locked(idx_path):
        current = asset_library_index._upgrade(asset_library_index._read(idx_path))
        working = json.loads(json.dumps(current))
        for aid, _rel, title, scene, cap, _color, tags, is_used in files:
            existing = asset_library_index.get_asset(working, aid)
            assert existing is not None
            latest = existing["versions"][-1]
            usage = dict(latest.get("usage") or {"favorites": [], "added": [], "used": []})
            usage["added"] = [{"projectId": pid_a, "title": "两天一夜"}]
            if is_used:
                usage["used"] = [{"projectId": pid_a, "projectTitle": "两天一夜", "startMs": 0, "endMs": 3000, "planRevision": 1, "at": "2026-05-15T20:00:00Z"}]
            payload = {**existing, "title": title, "scene": scene, "capturedAt": cap, "tags": tags, "usage": usage}
            working, _ = asset_library_index.upsert_asset(working, payload)
        asset_library_index._write(idx_path, working)

    # Add 1 unregistered old video file inside work_a
    unreg_vid = work_a / "old/OLD_0001.mp4"
    write_bytes_atomic(unreg_vid, b"not-a-real-mp4", random_temp=True, cleanup="always")

    write_json_atomic(work_a / project_usage.MATERIAL_USAGE_RELPATH, {
        "schema_version": 1, "revision": 1, "updated_at": "2026-05-15T20:00:00Z", "items": usage_items,
    })
    write_json_atomic(work_b / project_usage.MATERIAL_USAGE_RELPATH, {
        "schema_version": 1, "revision": 1, "updated_at": "2026-05-15T20:00:00Z", "items": [],
    })
    return {
        "pid_a": pid_a,
        "work_a": str(work_a),
        "index_path": str(app.asset_index_path),
        "sunset_1": str(work_a / "road/20260515_山路_农舍日落_01.jpg"),
        "sunset_2": str(work_a / "road/20260515_山路_湖边日落_02.jpg"),
    }


WALKTHROUGH_SCRIPT = r"""
import assert from 'node:assert/strict';

const [module, executable, dataJson] = process.argv.slice(2);
const {origin, cookieName, cookieValue, projectId} = JSON.parse(dataJson);
const {chromium} = await import(module);
const browser = await chromium.launch({executablePath: executable || undefined});

const errors = [];
try {
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}, reducedMotion: 'reduce'});
  await ctx.addCookies([{name: cookieName, value: cookieValue, url: origin, httpOnly: true, sameSite: 'Strict'}]);
  const page = await ctx.newPage();
  const badClipRequests = [];
  const consoleErrors = [];
  const badResponses = [];
  page.on('pageerror', err => errors.push(err.message));
  page.on('console', msg => { if (msg.type() === 'error') consoleErrors.push(msg.text()); });
  page.on('response', res => { if (res.status() >= 400) badResponses.push(`${res.status()} ${res.url()}`); });
  page.on('request', req => {
    const u = req.url();
    if (u.includes('/api/footage/clip/') && u.includes('/u-')) badClipRequests.push(u);
  });

  const dumpDebug = async () => {
    const txt = await page.evaluate(() => ({
      hash: location.hash,
      deskHidden: document.querySelector('#desk-page')?.hidden,
      deskText: (document.querySelector('#desk-page')?.innerText || '').slice(0, 600),
      statusText: (document.querySelector('#desk-status')?.innerText || '').slice(0, 300),
    })).catch(() => ({}));
    console.error('DEBUG', JSON.stringify({errors, consoleErrors, badResponses, txt}));
  };

  const assertNoBadTokens = async label => {
    const text = await page.evaluate(() => document.body.innerText || '');
    assert.ok(!/\b(undefined|null|NaN)\b/.test(text), `found bad token in ${label}: ${text.slice(0, 400)}`);
  };

  await page.goto(`${origin}/`, {waitUntil: 'domcontentloaded'});
  await page.waitForSelector('[data-nav="projects"]', {timeout: 15000});
  await page.waitForTimeout(300);
  await page.evaluate(pid => { location.hash = `view=files&projectId=${encodeURIComponent(pid)}`; }, projectId);
  try {
    await page.waitForSelector('[data-design-id="files-list"] .fl-row', {timeout: 15000});
  } catch (err) {
    await dumpDebug();
    throw err;
  }
  await assertNoBadTokens('initial');
  assert.equal(await page.locator('[data-nav="projects"]').getAttribute('aria-current'), 'page');

  // Verify sidebar "没用过" count equals rows displaying "没用过"
  const unusedCheck = await page.evaluate(() => {
    const btn = document.querySelector('[data-node="unused"]');
    const sidebarCount = Number(btn?.querySelector('.ty-note')?.textContent?.trim() || '0');
    const rowCount = [...document.querySelectorAll('.fl-row .fl-use')].filter(el => el.textContent.trim() === '没用过').length;
    return {sidebarCount, rowCount, totalRows: document.querySelectorAll('.fl-row').length};
  });
  assert.equal(unusedCheck.totalRows, 5);
  assert.equal(unusedCheck.sidebarCount, unusedCheck.rowCount, `unused mismatch: ${JSON.stringify(unusedCheck)}`);

  // Open unregistered old video in clipview -> must NOT request /api/footage/clip/.../u-... or show broken video/play button
  await page.locator('.fl-row', {hasText: 'OLD_0001.mp4'}).locator('[data-look]').click();
  await page.waitForSelector('dialog.clipd[open]');
  const unregModal = await page.evaluate(() => ({
    hasVideo: Boolean(document.querySelector('dialog.clipd video')),
    playHidden: document.querySelector('dialog.clipd [data-play]')?.hidden !== false,
  }));
  assert.equal(unregModal.hasVideo, false);
  assert.equal(unregModal.playHidden, true);
  assert.deepEqual(badClipRequests, []);
  await page.click('dialog.clipd [data-close]');

  // Open naming rules dialog and close it
  await page.click('[data-rules]');
  await page.waitForSelector('.fl-dlg .fl-dlg-rules');
  const ruleCount = await page.locator('.fl-dlg .fl-dlg-rules li').count();
  assert.equal(ruleCount, 3);
  await page.click('.fl-dlg [data-close]');

  // Search "日落", expect 2 rows
  await page.fill('[data-find]', '日落');
  await page.waitForFunction(() => document.querySelectorAll('.fl-row').length === 2, {timeout: 10000});

  // Select both sunset rows
  const boxes = page.locator('[data-pick]');
  await boxes.nth(0).check();
  await boxes.nth(1).check();
  await page.waitForSelector('[data-design-id="files-bar"]:not([hidden])');
  const pickedText = await page.locator('[data-picked-label]').textContent();
  assert.equal(pickedText.trim(), '选了 2 个');

  // Selection persists when switching scene
  await page.click('[data-node="scene:03 湖边"]');
  await page.waitForFunction(() => document.querySelector('[data-listname]')?.textContent === '03 湖边', {timeout: 10000});
  assert.equal((await page.locator('[data-picked-label]').textContent()).trim(), '选了 2 个');

  // Switch back to all + "日落", move both to "03 湖边"
  await page.click('[data-node="all"]');
  await page.waitForFunction(() => document.querySelectorAll('.fl-row').length === 2, {timeout: 10000});
  await page.click('[data-more-menu] summary');
  await page.click('[data-act="move-scene"]');
  await page.waitForSelector('#fl-scene-input');
  await page.fill('#fl-scene-input', '03 湖边');
  await page.click('.fl-dlg [data-submit]');
  await page.waitForFunction(() => !document.querySelector('.fl-dlg'), {timeout: 10000});

  // Success uses shell #toast
  const toastShown = await page.evaluate(() => document.querySelector('#toast')?.classList.contains('show'));
  assert.equal(toastShown, true, 'expected shell #toast to show on scene move');

  // Star both
  await page.click('[data-more-menu] summary');
  await page.click('[data-act="star"]');
  await page.waitForFunction(() => document.querySelectorAll('.fl-row .fl-star').length === 2, {timeout: 10000});

  // Toggle grid mode: photo overlay must hide .fl-sta-note and show .fl-grid-note under filename
  await page.click('[data-view="grid"]');
  assert.equal(await page.locator('[data-files].fl-big').count(), 1);
  const gridCheck = await page.evaluate(() => {
    const staNote = document.querySelector('.fl-list.fl-big .fl-sta-note');
    const gridNote = document.querySelector('.fl-list.fl-big .fl-grid-note');
    return {
      staNoteDisplay: staNote ? getComputedStyle(staNote).display : 'none',
      gridNoteDisplay: gridNote ? getComputedStyle(gridNote).display : 'none',
    };
  });
  assert.equal(gridCheck.staNoteDisplay, 'none');
  assert.equal(gridCheck.gridNoteDisplay, 'block');
  await page.click('[data-view="list"]');

  // Filtered-empty state names both query AND active node condition and never has undefined/null/NaN
  await page.click('[data-node="scene:02 山路"]');
  await page.waitForTimeout(150);
  await page.fill('[data-find]', '不存在的关键词');
  await page.waitForFunction(() => (document.querySelector('[data-state]')?.textContent || '').includes('不存在的关键词'), {timeout: 10000});
  const emptyNote = await page.locator('[data-state]').textContent();
  assert.ok(emptyNote.includes('不存在的关键词') && emptyNote.includes('02 山路'), `expected both filter conditions in empty note: ${emptyNote}`);
  await assertNoBadTokens('filtered-empty');
  await page.click('[data-state] [data-state-action]');
  await page.waitForFunction(() => document.querySelectorAll('.fl-row').length === 5, {timeout: 10000});

  // Click a row to open clipview modal
  await page.locator('.fl-row [data-look]').first().click();
  await page.waitForSelector('dialog.clipd[open]');
  await page.click('dialog.clipd [data-close]');

  // Reload page and confirm both starred and moved to 03 湖边 persisted
  await page.reload({waitUntil: 'domcontentloaded'});
  await page.waitForTimeout(500);
  await page.evaluate(pid => { location.hash = `view=files&projectId=${encodeURIComponent(pid)}`; }, projectId);
  await page.waitForSelector('[data-design-id="files-list"] .fl-row', {timeout: 15000});
  await page.click('[data-node="scene:03 湖边"]');
  await page.waitForFunction(() => document.querySelectorAll('.fl-row').length === 3, {timeout: 10000});
  const starsAfterReload = await page.locator('.fl-row .fl-star').count();
  assert.equal(starsAfterReload, 2);

  // Mobile 390px: tree scrolls horizontally as pills, no page overflow
  await page.setViewportSize({width: 390, height: 844});
  await page.waitForTimeout(200);
  const mobileMetrics = await page.evaluate(() => {
    const tree = document.querySelector('[data-tree]');
    const style = getComputedStyle(tree);
    return {
      treeDisplay: style.display,
      overflow: document.documentElement.scrollWidth - window.innerWidth,
      tyBodySize: getComputedStyle(document.documentElement).getPropertyValue('--ty-body-size').trim(),
    };
  });
  assert.equal(mobileMetrics.treeDisplay, 'flex');
  assert.ok(mobileMetrics.overflow <= 1, `mobile overflow: ${mobileMetrics.overflow}`);
  assert.ok(mobileMetrics.tyBodySize !== '', 'missing --ty-body-size');
  await assertNoBadTokens('mobile');
  assert.deepEqual(errors, []);
  console.log('OK');
} finally {
  await browser.close();
}
"""


def test_files_page_real_walkthrough(tmp_path: Path, monkeypatch):
    node, module, executable = _resolve_playwright()
    media_root = tmp_path / "media"
    state_dir = tmp_path / "state"
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))

    with _live_server(state_dir, media_root) as (_srv, app, _port, auth):
        info = _seed_walkthrough_data(app, media_root)
        sha1_before = file_sha256(Path(info["sunset_1"]))
        sha2_before = file_sha256(Path(info["sunset_2"]))

        payload = json.dumps({**auth, "projectId": info["pid_a"]})
        res = subprocess.run(
            [node, "--input-type=module", "-", module, executable, payload],
            input=WALKTHROUGH_SCRIPT,
            text=True,
            capture_output=True,
            cwd=ROOT,
            timeout=120,
        )
        assert res.returncode == 0, f"STDOUT:\n{res.stdout[-2000:]}\nSTDERR:\n{res.stderr[-2000:]}"

        # Confirm files did NOT move on disk
        assert Path(info["sunset_1"]).is_file() and file_sha256(Path(info["sunset_1"])) == sha1_before
        assert Path(info["sunset_2"]).is_file() and file_sha256(Path(info["sunset_2"])) == sha2_before

        # Confirm file-scenes.json and index favorites actually written on disk
        scenes_doc = json.loads((Path(info["work_a"]) / project_files.FILE_SCENES_RELPATH).read_text(encoding="utf-8"))
        assert scenes_doc["items"]["road/20260515_山路_农舍日落_01.jpg"] == "03 湖边"
        assert scenes_doc["items"]["road/20260515_山路_湖边日落_02.jpg"] == "03 湖边"

        idx = asset_library_index.load_index(Path(info["index_path"]))
        for aid in ("asset0000101", "asset0000102"):
            favs = asset_library_index.get_asset(idx, aid)["versions"][-1]["usage"]["favorites"]
            assert len(favs) == 1 and favs[0]["startMs"] is None and favs[0]["endMs"] is None


CAPTURE_SCRIPT = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';

const [module, executable, payloadPath] = process.argv.slice(2);
const {images, outDir, sharedOutDir} = JSON.parse(fs.readFileSync(payloadPath, 'utf-8'));
const {chromium} = await import(module);
const browser = await chromium.launch({executablePath: executable || undefined});
const origin = 'http://127.0.0.1:8799';
const root = process.cwd();

const MIME = {
  '.css': 'text/css; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.html': 'text/html; charset=utf-8',
  '.svg': 'image/svg+xml',
};

const DRAFT_ROWS = [
  ['r1', 'a1', '山谷和河 01', '20260515_山路_山谷和河_01.mov', 'video', '2026-05-15T16:12:00', 22000, 'raw', '原片', '', true, '482.jpg', 'days'],
  ['r2', 'a2', '盘山公路 01', '20260515_山路_盘山公路_01_已修.mp4', 'video', '2026-05-15T16:31:00', 18000, 'fixed', '在这里防抖', '', false, '191.jpg', 'days'],
  ['r3', 'a3', '公路转弯 01', '20260515_山路_公路转弯_01.mp4', 'video', '2026-05-15T16:48:00', 9000, 'shaky', '原片', '抖', false, '182.jpg', 'days'],
  ['r4', 'a4', '草地歇脚 01', '20260515_山路_草地歇脚_01.jpg', 'photo', '2026-05-15T17:02:00', null, 'raw', '原片', '', false, '103.jpg', 'unused'],
  ['r5', 'a5', '山顶草坡 01', '20260515_山路_山顶草坡_01.mov', 'video', '2026-05-15T17:20:00', 11000, 'toFix', 'Wink 去噪', '太暗', false, '484.jpg', 'days'],
  ['r6', 'a6', '手里的相机 01', '20260515_山路_手里的相机_01_已修.jpg', 'photo', '2026-05-15T17:26:00', null, 'fixed', '美图秀秀', '', true, '454.jpg', 'days'],
  ['r7', 'a7', '林间路 01', '20260515_山路_林间路_01.mp4', 'video', '2026-05-15T18:05:00', 16000, 'raw', '原片', '', false, '202.jpg', 'days'],
  ['r8', 'a8', '山脊背影 01', '20260515_山路_山脊背影_01.mov', 'video', '2026-05-15T18:42:00', 14000, 'raw', '原片', '', true, '177.jpg', 'days'],
  ['r9', 'a9', '农舍日落 01', '20260515_山路_农舍日落_01.heic', 'photo', '2026-05-15T18:50:00', null, 'raw', '原片', '', false, '206.jpg', 'days'],
  ['r10', 'a10', '天黑的人影 01', '20260515_山路_天黑的人影_01.mov', 'video', '2026-05-15T19:20:00', 8000, 'raw', '原片', '', false, '505.jpg', 'days'],
];

function samplePayload(mode = 'normal') {
  if (mode === 'empty') {
    return {
      projectId: 'p-mountain', groupTitle: '周末去山里', workCount: 3, total: 0, shown: 0, span: null,
      scenes: [], states: {shaky: 0, toFix: 0, fixed: 0, raw360: 0, unnamed: 0},
      works: [{projectId: 'w1', title: '两天一夜', count: 0}], unusedCount: 0,
      rows: [], cursor: null, revision: 'fl-empty', unreadable: [],
    };
  }
  const rows = DRAFT_ROWS.map(([rowId, assetId, title, fileName, kind, capturedAt, durationMs, state, stateNote, fixNote, starred, pic, use]) => ({
    rowId, assetId, version: 1, title, no: '01', fileName, kind,
    frame: `/draft-pic/${pic}`,
    capturedAt, durationMs, state, stateNote, fixNote, starred,
    useIn: use === 'days' ? [{projectId: 'w1', title: '两天一夜', stage: '正在剪'}] : [],
    usedCount: use === 'days' ? 1 : 0,
    scene: '02 山路', tags: [], work: 'w1', registered: true,
  }));
  if (mode === 'mixed_rename') {
    rows.push({
      rowId: 'u-old001', assetId: null, version: 0, title: 'IMG_0099', no: '', fileName: 'IMG_0099.jpg', kind: 'photo',
      frame: '', capturedAt: '2026-05-15T19:30:00', durationMs: null, state: 'raw', stateNote: '原片', fixNote: '',
      starred: false, useIn: [], usedCount: 0, scene: '02 山路', tags: [], work: 'w1', registered: false,
    });
  }
  return {
    projectId: 'p-mountain', groupTitle: '周末去山里', workCount: 3, total: 376, shown: mode === 'filtered' ? 0 : 138,
    span: mode === 'filtered' ? null : {from: '2026-05-15T16:05:00', to: '2026-05-15T19:22:00'},
    scenes: [
      {name: '01 出发', count: 24},
      {name: '02 山路', count: 138},
      {name: '03 湖边', count: 96},
      {name: '04 铁路', count: 41},
      {name: '05 夜里', count: 59},
      {name: '人像', count: 18},
    ],
    states: {shaky: 4, toFix: 2, fixed: 31, raw360: 24, unnamed: 1},
    works: [
      {projectId: 'w1', title: '两天一夜', count: 61},
      {projectId: 'w2', title: '湖边骑行', count: 91},
      {projectId: 'w3', title: '沿路照片', count: 224},
    ],
    unusedCount: 212,
    rows: mode === 'filtered' ? [] : rows,
    cursor: mode === 'filtered' ? null : '60',
    revision: 'fl-sample',
    unreadable: [],
  };
}

function shellHtml() {
  const index = fs.readFileSync(path.join(root, 'studio/static/index.html'), 'utf-8');
  return index.replace(/<script[^>]*app\.js[^>]*><\/script>/i, '');
}

const errors = [];
const unexpected404s = [];
let revealBodies = [];
let revealOutsideOnce = false;

async function mountScreen(page, mode, {pickDefaults = false, view = 'list', query = '', renameStub = 'valid'} = {}) {
  await page.route(`${origin}/**`, async route => {
    const reqUrl = new URL(route.request().url());
    const p = reqUrl.pathname;
    if (p === '/' || p === '/index.html') {
      return route.fulfill({status: 200, contentType: 'text/html; charset=utf-8', body: shellHtml()});
    }
    if (p === '/ui/renamesheet.js') {
      if (renameStub === 'missing_export') {
        return route.fulfill({status: 200, contentType: 'text/javascript; charset=utf-8', body: 'export const wrongName = () => {};'});
      }
      return route.fulfill({
        status: 200,
        contentType: 'text/javascript; charset=utf-8',
        body: 'export function openRename(opts) { window.__renameCalls = window.__renameCalls || []; window.__renameCalls.push({mode: opts.mode, items: opts.items, hasRun: typeof opts.run === "function", hasOnDone: typeof opts.onDone === "function"}); return {close() {}}; }',
      });
    }
    if (p.startsWith('/draft-pic/')) {
      const picName = p.slice('/draft-pic/'.length);
      const b64 = images[picName];
      if (!b64) return route.fulfill({status: 404, body: 'missing'});
      return route.fulfill({status: 200, contentType: 'image/jpeg', body: Buffer.from(b64, 'base64')});
    }
    if (p === '/api/desk/run/footage.files.show') {
      if (mode === 'error') {
        return route.fulfill({status: 503, contentType: 'application/json', body: JSON.stringify({ok: false, error: {code: 'files_unreadable', message: '素材没读到，归档里的原片没有动'}})});
      }
      if (mode === 'loading') {
        await new Promise(r => setTimeout(r, 12000));
      }
      return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: samplePayload(mode)})});
    }
    if (p === '/api/desk/run/footage.files.mark' && mode === 'save_error') {
      return route.fulfill({status: 503, contentType: 'application/json', body: JSON.stringify({ok: false, error: {code: 'files_unreadable', message: '收藏没存上，原片没有动'}})});
    }
    if (p === '/api/desk/run/footage.files.reveal') {
      const body = JSON.parse(route.request().postData() || '{}');
      revealBodies.push(body);
      if (revealOutsideOnce) {
        revealOutsideOnce = false;
        return route.fulfill({
          status: 403,
          contentType: 'application/json',
          body: JSON.stringify({ok: false, error: {code: 'outside_allowed', message: '不能打开素材目录外面的文件'}}),
        });
      }
      return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {revealed: true, rowId: (body.rowIds || [])[0] || '', count: (body.rowIds || []).length, fileName: 'a.mp4'}})});
    }
    if (p.startsWith('/api/')) {
      return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {}})});
    }
    const localPath = p === '/typography-tokens.css'
      ? path.join(root, 'design/generated/typography-tokens.css')
      : path.join(root, 'studio/static', p.replace(/^\/+/, ''));
    if (fs.existsSync(localPath) && fs.statSync(localPath).isFile()) {
      const ext = path.extname(localPath);
      return route.fulfill({status: 200, contentType: MIME[ext] || 'application/octet-stream', body: fs.readFileSync(localPath)});
    }
    unexpected404s.push(p);
    return route.fulfill({status: 404, body: 'not found'});
  });

  await page.goto(`${origin}/`, {waitUntil: 'domcontentloaded'});
  await page.evaluate(async ({mode, pickDefaults, view, query}) => {
    // Activate the real shell frame with 项目 selected.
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
    desk.configureDesk('tok-demo', [
      {op: 'footage.files.show', readOnly: true},
      {op: 'footage.files.mark'},
      {op: 'footage.files.scene'},
      {op: 'footage.files.reveal'},
      {op: 'footage.rename.plan'},
    ]);
    const filesMod = await import('/pages/files.js');
    filesMod.mount({
      root: host,
      projectId: 'p-mountain',
      draft: {node: mode === 'empty' ? 'all' : 'scene:02 山路', view, query},
      run: desk.run,
      go: () => {},
      signal: new AbortController().signal,
      onDispose: () => {},
      catalog: [
        {op: 'footage.files.show'},
        {op: 'footage.rename.plan'},
      ],
      stateBlock: desk.stateBlock,
    });
    if (pickDefaults) {
      await new Promise(r => setTimeout(r, 300));
      for (const id of ['r3', 'r5']) {
        const cb = host.querySelector(`[data-pick="${id}"]`);
        if (cb) { cb.checked = true; cb.dispatchEvent(new Event('change', {bubbles: true})); }
      }
    }
  }, {mode, pickDefaults, view, query});
  if (mode !== 'loading') {
    await page.waitForTimeout(450);
    await page.evaluate(async () => {
      if (document.fonts?.ready) await document.fonts.ready;
      const imgs = [...document.querySelectorAll('img')];
      await Promise.all(imgs.map(img => img.complete ? Promise.resolve() : new Promise(r => { img.onload = r; img.onerror = r; })));
    });
  } else {
    await page.waitForTimeout(250);
  }
}

async function stretchAndShot(page, vp, filePath) {
  const fullHeight = await page.evaluate(() => Math.max(document.documentElement.scrollHeight, document.body.scrollHeight));
  await page.setViewportSize({width: vp.width, height: fullHeight});
  await page.mouse.move(0, 0);
  await page.waitForTimeout(150);
  await page.screenshot({path: filePath, fullPage: true});
  await page.setViewportSize({width: vp.width, height: vp.height});
}

async function measureBoxes(page) {
  return page.evaluate(() => {
    const out = {};
    for (const id of ['files-head', 'files-tree', 'files-list', 'files-bar']) {
      const el = document.querySelector(`[data-design-id="${id}"]`);
      if (!el) continue;
      const r = el.getBoundingClientRect();
      const s = getComputedStyle(el);
      out[id] = {
        x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height),
        pad: s.padding, rad: s.borderRadius, font: s.fontSize, lh: s.lineHeight,
      };
    }
    const toggle = document.querySelector('[data-view="list"]')?.parentElement;
    if (toggle) {
      const tr = toggle.getBoundingClientRect();
      out.viewToggle = {x: Math.round(tr.x), y: Math.round(tr.y), w: Math.round(tr.width), h: Math.round(tr.height)};
    }
    const hitHeight = el => {
      if (!el) return 0;
      const r = el.getBoundingClientRect();
      const after = getComputedStyle(el, '::after');
      if (after.content === 'none' || after.position !== 'absolute') return r.height;
      return r.height - (parseFloat(after.top) || 0) - (parseFloat(after.bottom) || 0);
    };
    const nd0 = document.querySelector('.fl-nd');
    const findInp = document.querySelector('[data-find]');
    const worksBtn = document.querySelector('[data-works-btn]');
    const filesBtn = document.querySelector('[data-files-btn]');
    out.geom = {
      ndH: nd0 ? Number(nd0.getBoundingClientRect().height.toFixed(1)) : null,
      ndHitH: nd0 ? Number(hitHeight(nd0).toFixed(1)) : null,
      findH: findInp ? Number(findInp.getBoundingClientRect().height.toFixed(1)) : null,
      worksBtnH: worksBtn ? Number(worksBtn.getBoundingClientRect().height.toFixed(1)) : null,
      filesBtnH: filesBtn ? Number(filesBtn.getBoundingClientRect().height.toFixed(1)) : null,
      worksBtnHitH: worksBtn ? Number(hitHeight(worksBtn).toFixed(1)) : null,
      scrollH: Math.round(document.documentElement.scrollHeight),
    };
    const navCur = document.querySelector('[data-nav][aria-current="page"]');
    out.navSelected = navCur ? navCur.dataset.nav : null;
    out.badTokens = /\b(undefined|null|NaN)\b/.test(document.body.innerText || '');
    return out;
  });
}

try {
  fs.rmSync(outDir, {recursive: true, force: true});
  fs.mkdirSync(outDir, {recursive: true});
  const metrics = {};

  // 1. User window 1594x884 @2x + scroll-to-bottom check + dock/rename/reveal assertions
  {
    const vp = {width: 1594, height: 884};
    const ctx = await browser.newContext({viewport: vp, deviceScaleFactor: 2, reducedMotion: 'reduce', animations: 'disabled'});
    const page = await ctx.newPage();
    page.on('pageerror', e => errors.push(e.message));
    await mountScreen(page, 'normal', {pickDefaults: true});

    // Check real 1594x884 viewport scrolled to bottom: last row completely above dock
    await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
    await page.waitForTimeout(150);
    const clearance = await page.evaluate(() => {
      const rows = document.querySelectorAll('[data-design-id="files-list"] .fl-row');
      const last = rows[rows.length - 1]?.getBoundingClientRect();
      const dock = document.querySelector('[data-design-id="files-bar"]')?.getBoundingClientRect();
      return {lastBottom: last?.bottom ?? 0, dockTop: dock?.top ?? 0, rowCount: rows.length};
    });
    assert.ok(clearance.rowCount === 10 && clearance.lastBottom <= clearance.dockTop, `last row covered by dock: ${JSON.stringify(clearance)}`);
    await page.evaluate(() => window.scrollTo(0, 0));

    // Multi-select reveal sends BOTH rowIds
    revealBodies = [];
    await page.click('[data-more-menu] summary');
    await page.click('[data-act="reveal"]');
    await page.locator('#toast.show').waitFor({state: 'visible', timeout: 5000});
    assert.equal(revealBodies.length, 1);
    assert.deepEqual(revealBodies[0].rowIds, ['r3', 'r5']);

    // 403 outside_allowed shows server message (never denied/expired), and retry clears error
    revealOutsideOnce = true;
    await page.click('[data-more-menu] summary');
    await page.click('[data-act="reveal"]');
    await page.locator('.fl-err-note').waitFor({state: 'visible'});
    const dockErrText = ((await page.locator('.fl-err-note').textContent()) || '').trim();
    assert.equal(dockErrText, '不能打开素材目录外面的文件');
    assert.ok(!dockErrText.includes('请先在这台电脑上允许访问'));
    assert.equal(await page.locator('[data-design-state="expired"]').count(), 0);
    await page.click('[data-more-menu] summary');
    await page.click('[data-act="reveal"]');
    await page.locator('.fl-err-note').waitFor({state: 'detached'});

    // Rename stub checks (names + original)
    await page.click('[data-act="rename-plan"]');
    await page.waitForFunction(() => (window.__renameCalls || []).length === 1, undefined, {timeout: 5000});
    await page.click('[data-more-menu] summary');
    await page.click('[data-act="rename-restore"]');
    await page.waitForFunction(() => (window.__renameCalls || []).length === 2, undefined, {timeout: 5000});
    const renameCalls = await page.evaluate(() => window.__renameCalls || []);
    assert.equal(renameCalls.length, 2, `expected 2 rename calls, got ${renameCalls.length}`);
    assert.equal(renameCalls[0].mode, 'names');
    assert.equal(renameCalls[1].mode, 'original');
    assert.equal(renameCalls[0].hasRun, true);
    assert.equal(renameCalls[0].hasOnDone, true);
    assert.deepEqual(renameCalls[0].items.map(i => i.assetId), ['a3', 'a5']);
    assert.ok(renameCalls[0].items[0].frame && renameCalls[0].items[0].fileName && renameCalls[0].items[0].title);

    // Dismiss toast and clear hover before screenshot
    await page.evaluate(() => { const t = document.querySelector('#toast'); if (t) t.classList.remove('show', 'fl-toast-up'); });
    await page.mouse.move(0, 0);

    metrics.u = await measureBoxes(page);
    assert.equal(metrics.u.navSelected, 'projects');
    assert.equal(metrics.u.badTokens, false);
    assert.equal(metrics.u.geom.findH, 38, `desktop find input height: ${JSON.stringify(metrics.u.geom)}`);
    assert.equal(metrics.u.geom.worksBtnH, 32, `desktop works seg height: ${JSON.stringify(metrics.u.geom)}`);
    assert.equal(metrics.u['files-bar'].h, 62, `desktop dock height: ${JSON.stringify(metrics.u['files-bar'])}`);
    assert.ok(Math.abs(metrics.u.geom.scrollH - 1071) <= 1, `desktop scrollH 1071±1: ${JSON.stringify(metrics.u.geom)}`);
    const ty = await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--ty-body-size').trim());
    if (!ty) errors.push('missing --ty-body-size');
    await stretchAndShot(page, vp, path.join(outDir, 'files-u-full.png'));
    await ctx.close();
  }

  // 1b. Rename mixed registered+unregistered & missing export feedback check
  {
    const ctx = await browser.newContext({viewport: {width: 1594, height: 884}, reducedMotion: 'reduce', animations: 'disabled'});
    const page = await ctx.newPage();
    await mountScreen(page, 'mixed_rename', {pickDefaults: false});
    await page.locator('[data-pick="r3"]').check();
    await page.locator('[data-pick="u-old001"]').check();
    await page.click('[data-act="rename-plan"]');
    await page.waitForFunction(() => {
      const note = document.querySelector('[data-picked-note]')?.textContent || '';
      return note.includes('没归档的 1 个改不了名') && (window.__renameCalls || []).length === 1;
    }, undefined, {timeout: 5000});
    const noteText = await page.locator('[data-picked-note]').textContent();
    assert.ok(noteText.includes('没归档的 1 个改不了名'), `expected unregistered warning: ${noteText}`);
    const calls = await page.evaluate(() => window.__renameCalls || []);
    assert.equal(calls.length, 1);
    assert.deepEqual(calls[0].items.map(i => i.assetId), ['a3']);
    await ctx.close();

    const ctx2 = await browser.newContext({viewport: {width: 1594, height: 884}, reducedMotion: 'reduce', animations: 'disabled'});
    const page2 = await ctx2.newPage();
    await mountScreen(page2, 'normal', {pickDefaults: true, renameStub: 'missing_export'});
    await page2.click('[data-act="rename-plan"]');
    await page2.waitForFunction(() => (document.querySelector('[data-picked-note]')?.textContent || '').includes('改名窗口没打开'), undefined, {timeout: 5000});
    const missingNote = await page2.locator('[data-picked-note]').textContent();
    assert.ok(missingNote.includes('改名窗口没打开'), `expected missing export error: ${missingNote}`);
    await ctx2.close();
  }

  // 2. Wide 1920x1080 full
  {
    const vp = {width: 1920, height: 1080};
    const ctx = await browser.newContext({viewport: vp, reducedMotion: 'reduce', animations: 'disabled'});
    const page = await ctx.newPage();
    page.on('pageerror', e => errors.push(e.message));
    await mountScreen(page, 'normal', {pickDefaults: true});
    metrics.d = await measureBoxes(page);
    await stretchAndShot(page, vp, path.join(outDir, 'files-d-full.png'));
    await ctx.close();
  }

  // 3. Mobile 390x844 @2x full
  {
    const vp = {width: 390, height: 844};
    const ctx = await browser.newContext({viewport: vp, deviceScaleFactor: 2, reducedMotion: 'reduce', animations: 'disabled'});
    const page = await ctx.newPage();
    page.on('pageerror', e => errors.push(e.message));
    await mountScreen(page, 'normal', {pickDefaults: true});
    metrics.m = await measureBoxes(page);
    assert.equal(metrics.m.geom.worksBtnH, 32, `mobile works seg height: ${JSON.stringify(metrics.m.geom)}`);
    assert.equal(metrics.m.geom.filesBtnH, 32, `mobile files seg height: ${JSON.stringify(metrics.m.geom)}`);
    assert.ok(metrics.m.geom.worksBtnHitH >= 40, `mobile works seg hit height >= 40: ${JSON.stringify(metrics.m.geom)}`);
    assert.equal(metrics.m.geom.ndH, 36, `mobile tree pill height: ${JSON.stringify(metrics.m.geom)}`);
    assert.ok(metrics.m.geom.ndHitH >= 40, `mobile tree pill hit height >= 40: ${JSON.stringify(metrics.m.geom)}`);
    assert.equal(metrics.m.geom.findH, 38, `mobile find input height: ${JSON.stringify(metrics.m.geom)}`);
    const mobShortTaps = await page.evaluate(() => {
      __SHORT_TAPS_JS__
      const res = shortTaps();
      for (const el of document.querySelectorAll('.fl-tree')) el.scrollLeft = 0;
      return res;
    });
    assert.deepEqual(mobShortTaps, [], `mobile short taps: ${JSON.stringify(mobShortTaps)}`);
    await stretchAndShot(page, vp, path.join(outDir, 'files-m-full.png'));
    await ctx.close();
  }

  // 4. Grid + states on 1594x884 (u) and Mobile 390x844 (m)
  for (const [label, vp] of [['u', {width: 1594, height: 884}], ['m', {width: 390, height: 844}]]) {
    for (const [name, mode, opts] of [
      ['grid', 'normal', {view: 'grid'}],
      ['empty', 'empty', {}],
      ['filtered', 'filtered', {query: '雪山'}],
      ['error', 'error', {}],
      ['loading', 'loading', {}],
    ]) {
      const ctx = await browser.newContext({viewport: vp, reducedMotion: 'reduce', animations: 'disabled'});
      const page = await ctx.newPage();
      await mountScreen(page, mode, opts);
      if (name === 'filtered') {
        const txt = await page.locator('[data-state]').textContent();
        assert.ok(txt.includes('雪山') && txt.includes('02 山路') && txt.includes('没有找到'), `filtered text wrong: ${txt}`);
        assert.equal(await page.evaluate(() => /\b(undefined|null|NaN)\b/.test(document.body.innerText || '')), false);
      }
      if (name === 'loading') {
        const bars = await page.locator('[data-tree] .fl-tree-skel i').count();
        assert.equal(bars, 6, `expected 6 tree skeleton bars, got ${bars}`);
      }
      if (name === 'error') {
        assert.equal(await page.locator('[data-tree]').isVisible(), false, 'tree must be hidden on error');
      }
      if (['empty', 'filtered', 'error'].includes(name)) {
        const borderWidth = await page.evaluate(() => {
          const btn = document.querySelector('[data-state] [data-state-action]');
          if (!btn) return null;
          return parseFloat(getComputedStyle(btn).borderTopWidth || '0');
        });
        assert.ok(borderWidth !== null && borderWidth > 0, `${name} state button border width must be > 0, got ${borderWidth}`);
      }
      await page.screenshot({path: path.join(outDir, `files-${name}-${label}.png`), fullPage: true});
      if (sharedOutDir && ['empty', 'error'].includes(name)) {
        fs.mkdirSync(sharedOutDir, {recursive: true});
        await page.screenshot({path: path.join(sharedOutDir, `files-${name}-${label}.png`), fullPage: true});
      }
      await ctx.close();
    }
    // save_error state: error message must appear in dock [data-picked-note], NOT top feedback banner
    const ctx = await browser.newContext({viewport: vp, reducedMotion: 'reduce', animations: 'disabled'});
    const page = await ctx.newPage();
    await mountScreen(page, 'save_error', {pickDefaults: true});
    await page.click('[data-more-menu] summary');
    await page.click('[data-act="star"]');
    await page.waitForFunction(() => (document.querySelector('[data-picked-note]')?.textContent || '').includes('收藏没存上'), undefined, {timeout: 5000});
    const saveErrText = await page.locator('[data-picked-note]').textContent();
    assert.ok(saveErrText.includes('收藏没存上'), `expected save error in dock note: ${saveErrText}`);
    assert.equal(await page.locator('[data-feedback]').isVisible(), false, 'top feedback banner should stay hidden');
    await stretchAndShot(page, vp, path.join(outDir, `files-save-err-${label}.png`));
    await ctx.close();
  }

  console.log('METRICS ' + JSON.stringify(metrics));
  console.log('REPORT ' + JSON.stringify({errors, unexpected404s}));
  if (errors.length || unexpected404s.length) process.exit(1);
} finally {
  await browser.close();
}
"""


def _load_capture_images(tmp_path: Path) -> dict[str, str]:
    pic_names = ["482.jpg", "191.jpg", "182.jpg", "103.jpg", "484.jpg", "454.jpg", "202.jpg", "177.jpg", "206.jpg", "505.jpg"]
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
    palette = [
        (72, 112, 128), (94, 120, 88), (112, 124, 96), (132, 118, 92), (96, 134, 102),
        (120, 98, 86), (76, 118, 82), (146, 112, 82), (192, 118, 72), (82, 86, 104),
    ]
    for name, color in zip(pic_names, palette):
        if source_dir and (source_dir / name).is_file():
            raw = (source_dir / name).read_bytes()
        else:
            raw = _make_sample_jpeg(color)
        images[name] = base64.b64encode(raw).decode("ascii")
    return images


def test_files_page_draft_aligned_captures(tmp_path: Path):
    node, module, executable = _resolve_playwright()
    images = _load_capture_images(tmp_path)

    out_dir = Path.home() / ".photo-content-os/evidence/f08b-files"
    shared_out_dir = Path.home() / ".photo-content-os/evidence/pdesk-solid-f06b"
    payload_file = tmp_path / "capture-payload.json"
    write_json_atomic(
        payload_file,
        {"images": images, "outDir": str(out_dir), "sharedOutDir": str(shared_out_dir)},
        random_temp=True,
        cleanup="always",
    )
    res = subprocess.run(
        [node, "--input-type=module", "-", module, executable, str(payload_file)],
        input=CAPTURE_SCRIPT.replace("__SHORT_TAPS_JS__", SHORT_TAPS_JS),
        text=True,
        capture_output=True,
        cwd=ROOT,
        timeout=180,
    )
    assert res.returncode == 0, f"STDOUT:\n{res.stdout[-2000:]}\nSTDERR:\n{res.stderr[-2000:]}"
    for line in res.stdout.splitlines():
        if line.startswith("METRICS "):
            print(line)
    for name in (
        "files-u-full.png", "files-d-full.png", "files-m-full.png",
        "files-grid-u.png", "files-grid-m.png",
        "files-empty-u.png", "files-empty-m.png",
        "files-filtered-u.png", "files-filtered-m.png",
        "files-error-u.png", "files-error-m.png",
        "files-loading-u.png", "files-loading-m.png",
        "files-save-err-u.png", "files-save-err-m.png",
    ):
        assert (out_dir / name).is_file(), f"missing capture {name}"
    for name in ("files-empty-u.png", "files-empty-m.png", "files-error-u.png", "files-error-m.png"):
        assert (shared_out_dir / name).is_file(), f"missing shared capture {name}"

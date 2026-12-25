"""Real-browser + real-server UI tests and evidence captures for film phone-drive bar (X1)."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading

import pytest

from scripts.atomic_write import write_bytes_atomic, write_json_atomic, write_text_atomic
from scripts.media_ops import phone_drive
from studio.project_store import ProjectStore
from studio.roughcut import film_store
from studio.server import serve
from tests.test_film_drive import (
    _create_fake_drive,
    _make_checker,
    _make_mp4,
    _update_fake_state,
    _write_drive_config,
)

ROOT = Path(__file__).resolve().parents[1]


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


def _seed_workspace(media_root: Path, title: str = "夏夜骑行") -> Path:
    ws = media_root / "projects" / "work-x1-ui"
    (ws / "source").mkdir(parents=True, exist_ok=True)
    (ws / "outputs").mkdir(parents=True, exist_ok=True)
    _make_mp4(ws / "source" / "clip01.mp4", duration=1.5, freq=440, color="0x336655")
    write_json_atomic(ws / "project-manifest.json", {"title": title, "id": "work-x1-ui"}, fsync=True, cleanup="always")
    (ws / "ai-analysis" / "shots" / "frames").mkdir(parents=True, exist_ok=True)
    write_json_atomic(
        ws / "ai-analysis" / "media-manifest.json",
        {"items": [{"type": "video"}]},
        fsync=True,
        cleanup="always",
    )
    write_bytes_atomic(ws / "ai-analysis" / "shots" / "frames" / "S0001.jpg", b"\xff\xd8\xff\xd9")
    write_json_atomic(
        ws / "ai-analysis" / "shots" / "shots.json",
        {
            "run_status": "complete",
            "hook_candidates": [],
            "shots": [
                {
                    "id": "S0001",
                    "kind": "video",
                    "scene": "travel",
                    "source_relative_path": "source/clip01.mp4",
                    "start_sec": 0.0,
                    "end_sec": 1.5,
                    "duration_sec": 1.5,
                    "frames": ["ai-analysis/shots/frames/S0001.jpg"],
                    "status": "usable",
                    "model_decision": None,
                    "rejection_reasons": [],
                    "model_reason": "画面清楚",
                }
            ],
        },
        fsync=True,
        cleanup="always",
    )
    return ws


def test_film_drive_real_browser_all_states_and_screenshots(tmp_path, monkeypatch):
    node, module, executable = _resolve_playwright()
    media_root = tmp_path / "media"
    state_dir = tmp_path / "state"
    ws = _seed_workspace(media_root)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))

    store = ProjectStore(state_dir)
    project = store.create_project(title="夏夜骑行", local_workspace=str(ws))
    v1_path = ws / "outputs" / "v1.mp4"
    v1_bytes = _make_mp4(v1_path, duration=3.0, freq=520, color="0x2f5d62")
    v1 = film_store.receive_film(
        state_dir,
        project_id=project["id"],
        revision=project["revision"],
        source_kind="manual",
        export_id="exp-x1-ui-1",
        local_ref=v1_path,
        sha256=hashlib.sha256(v1_bytes).hexdigest(),
        check_runner=_make_checker(3.0),
    )

    fake = _create_fake_drive(tmp_path)
    evidence_dir = Path.home() / ".photo-content-os" / "evidence" / "pdesk-x1"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    l41_evidence_dir = Path.home() / ".photo-content-os" / "evidence" / "pdesk-l41"
    l41_evidence_dir.mkdir(parents=True, exist_ok=True)

    server = serve(state_dir=state_dir, host="127.0.0.1", port=0)
    port = server.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    cookie_pair = server.desk_sessions.exchange(server.desk_sessions.link.split("#")[1]).split(";")[0]
    cookie_name, cookie_value = cookie_pair.split("=", 1)
    worker = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    worker.start()

    script = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';

const [
  modulePath,
  executable,
  baseUrl,
  cookieName,
  cookieValue,
  projectId,
  v1Id,
  v1SizeStr,
  stateDir,
  fakeScript,
  fakeStatePath,
  fakeLogPath,
  evidenceDir,
  l41EvidenceDir,
] = process.argv.slice(1);

const v1Size = Number(v1SizeStr);
const cfgPath = path.join(stateDir, 'phone-drive.json');
const {chromium} = await import(modulePath);
const browser = await chromium.launch({executablePath: executable || undefined});
const errors = [];
const bad404s = [];

function writeJson(filePath, obj) {
  const tmp = `${filePath}.${process.pid}.tmp`;
  fs.writeFileSync(tmp, JSON.stringify(obj, null, 2) + '\n', 'utf-8');
  fs.renameSync(tmp, filePath);
}

function updateFake(patch) {
  const cur = JSON.parse(fs.readFileSync(fakeStatePath, 'utf-8'));
  writeJson(fakeStatePath, {...cur, ...patch});
}

function countUploads() {
  if (!fs.existsSync(fakeLogPath)) return 0;
  return fs
    .readFileSync(fakeLogPath, 'utf-8')
    .split('\n')
    .filter(Boolean)
    .map(line => JSON.parse(line))
    .filter(ev => ev.event === 'uploaded').length;
}

async function assertMobileBar(page, label, {expectWidths} = {}) {
  await page.setViewportSize({width: 390, height: 844});
  await page.waitForTimeout(120);
  const metrics = await page.evaluate(() => {
    const bar = document.querySelector('[data-design-id="film-bar"]');
    const btns = [...bar.querySelectorAll('.fb-btn')];
    const btnStats = btns.map(b => {
      const r = b.getBoundingClientRect();
      const range = document.createRange();
      range.selectNodeContents(b);
      const lineRects = [...range.getClientRects()].filter(cr => cr.width > 0 && cr.height > 0);
      const distinctTops = [];
      for (const cr of lineRects) {
        if (!distinctTops.some(t => Math.abs(t - cr.top) < 4)) distinctTops.push(cr.top);
      }
      return {
        text: b.textContent.trim(),
        width: r.width,
        height: r.height,
        top: r.top,
        right: r.right,
        left: r.left,
        lines: distinctTops.length,
      };
    });
    return {
      overflow: document.documentElement.scrollWidth > window.innerWidth + 1,
      barRight: bar.getBoundingClientRect().right,
      btnStats,
    };
  });
  assert.equal(metrics.overflow, false, `${label}: horizontal overflow at 390: ${JSON.stringify(metrics)}`);
  assert.ok(metrics.barRight <= 391, `${label}: bar exceeds 390: ${JSON.stringify(metrics)}`);
  if (metrics.btnStats.length > 1) {
    const rowTop = metrics.btnStats[0].top;
    for (const b of metrics.btnStats) {
      assert.ok(Math.abs(b.top - rowTop) <= 2, `${label}: button ${b.text} wrapped to another row: ${JSON.stringify(metrics.btnStats)}`);
    }
  }
  for (const b of metrics.btnStats) {
    assert.ok(b.height >= 41.5, `${label}: button ${b.text} height ${b.height} < 42`);
    assert.ok(b.right <= 391, `${label}: button ${b.text} right ${b.right} > 390`);
    assert.ok(b.lines <= 1, `${label}: button ${b.text} wrapped to ${b.lines} lines`);
  }
  if (expectWidths) {
    assert.equal(metrics.btnStats.length, expectWidths.length, `${label}: button count mismatch: ${JSON.stringify(metrics.btnStats)}`);
    metrics.btnStats.forEach((b, idx) => {
      assert.ok(
        Math.abs(b.width - expectWidths[idx]) <= 1,
        `${label}: button ${b.text} width ${b.width} differs from expected ${expectWidths[idx]} by >1px`,
      );
    });
  }
}

async function snapBoth(page, prefix, opts = {}) {
  await page.setViewportSize({width: 1594, height: 884});
  await page.waitForTimeout(120);
  await page.screenshot({path: path.join(evidenceDir, `${prefix}-1594.png`)});
  await assertMobileBar(page, prefix, opts);
  await page.screenshot({path: path.join(evidenceDir, `${prefix}-390.png`)});
  if (opts.l41Shot) {
    await page.screenshot({path: path.join(l41EvidenceDir, opts.l41Shot)});
  }
  await page.setViewportSize({width: 1594, height: 884});
  await page.waitForTimeout(80);
}

try {
  const ctx = await browser.newContext({
    viewport: {width: 1594, height: 884},
    reducedMotion: 'reduce',
  });
  await ctx.addCookies([{name: cookieName, value: cookieValue, url: baseUrl}]);
  const page = await ctx.newPage();
  page.on('pageerror', e => errors.push(e.message));
  page.on('response', r => {
    if (r.status() === 404) bad404s.push(new URL(r.url()).pathname);
  });

  const filmUrl = `${baseUrl}/#view=film&projectId=${encodeURIComponent(projectId)}`;

  // 1. Unconfigured: existing copy completely unchanged, no drive button
  await page.goto(filmUrl, {waitUntil: 'domcontentloaded'});
  await page.waitForSelector('[data-design-id="film-bar"]', {timeout: 15000});
  await page.waitForFunction(() => {
    const bar = document.querySelector('[data-design-id="film-bar"]');
    return bar && bar.innerText.includes('定下来以后，随时能找回这一版');
  }, undefined, {timeout: 10000});
  assert.equal(await page.locator('[data-fb-open-drive]').count(), 0);

  // 2. Configured, not finalized yet: "<检查那句>。定下来以后能存到手机云盘"
  writeJson(cfgPath, {command: [fakeScript]});
  await page.reload({waitUntil: 'domcontentloaded'});
  await page.waitForFunction(() => {
    const bar = document.querySelector('[data-design-id="film-bar"]');
    return bar && bar.innerText.includes('检查都过了。定下来以后能存到手机云盘');
  }, undefined, {timeout: 10000});
  assert.equal(await page.locator('[data-fb-open-drive]').count(), 0);
  await snapBoth(page, 'unfinalized', {expectWidths: [155, 175], l41Shot: 'two-buttons-390.png'});

  // 3. Finalize -> "这一版已经定了，能存到手机云盘", primary button "存到手机云盘"
  await page.locator('[data-fb-finalize]').click();
  await page.waitForFunction(() => {
    const bar = document.querySelector('[data-design-id="film-bar"]');
    const btn = bar?.querySelector('[data-fb-open-drive]');
    return bar && bar.innerText.includes('这一版已经定了，能存到手机云盘') && btn && btn.classList.contains('pri');
  }, undefined, {timeout: 10000});
  assert.equal(await page.locator('[data-fb-back]').count(), 1);
  await snapBoth(page, 'ready-primary', {expectWidths: [155, 175]});

  // 4. Open confirm dialog -> exact title, copy, buttons; cancel works
  await page.locator('[data-fb-open-drive]').click();
  const dlg = page.locator('dialog.fb-dialog');
  await dlg.waitFor({state: 'visible', timeout: 5000});
  const dlgText = await dlg.innerText();
  assert.ok(dlgText.includes('存到手机云盘？'), dlgText);
  assert.ok(dlgText.includes('第 1 版'), dlgText);
  assert.ok(dlgText.includes('传到你自己的手机云盘。原片和工程不传'), dlgText);
  assert.ok(dlgText.includes('先不') && dlgText.includes('存过去'), dlgText);
  await page.screenshot({path: path.join(evidenceDir, 'dialog-1594.png')});
  await dlg.locator('[data-fb-cancel]').click();
  await page.waitForFunction(() => !document.querySelector('dialog.fb-dialog'));

  // 5. Uploading -> "正在存到手机云盘，<size>，已经传了 N 秒", button "停下" -> click "停下"
  updateFake({upload_mode: 'slow', upload_delay: 15.0});
  await page.locator('[data-fb-open-drive]').click();
  await page.locator('dialog.fb-dialog [data-fb-confirm]').click();
  await page.waitForFunction(() => {
    const bar = document.querySelector('[data-design-id="film-bar"]');
    return bar && bar.innerText.includes('正在存到手机云盘') && bar.innerText.includes('已经传了') && !!bar.querySelector('[data-fb-stop-drive]');
  }, undefined, {timeout: 10000});
  await snapBoth(page, 'uploading');

  await page.locator('[data-fb-stop-drive]').click();
  await page.waitForFunction(() => {
    const bar = document.querySelector('[data-design-id="film-bar"]');
    return bar && bar.innerText.includes('已停下') && !!bar.querySelector('[data-fb-open-drive]');
  }, undefined, {timeout: 10000});

  // 6. Quota exceeded -> "手机云盘只剩 ...，这一版要 ...。先在手机上删几个再存" + "再试一次"
  const limit = 3221225472;
  const remaining = Math.max(1, v1Size - 512);
  updateFake({upload_mode: 'ok', limit_bytes: limit, used_bytes: limit - remaining, reserved_bytes: 0, files: []});
  await page.locator('[data-fb-open-drive]').click();
  await page.locator('dialog.fb-dialog [data-fb-confirm]').click();
  await page.waitForFunction(() => {
    const bar = document.querySelector('[data-design-id="film-bar"]');
    return bar && bar.innerText.includes('手机云盘只剩') && bar.innerText.includes('这一版要') && bar.innerText.includes('先在手机上删几个再存') && !!bar.querySelector('[data-fb-retry-drive]');
  }, undefined, {timeout: 10000});
  await snapBoth(page, 'quota-failed');

  // 7. Retry -> succeeds -> "已存到手机云盘，M 月 D 日 HH:MM", secondary button "再存一次"
  updateFake({upload_mode: 'ok', used_bytes: 0, reserved_bytes: 0, files: []});
  await page.locator('[data-fb-retry-drive]').click();
  await page.waitForFunction(() => {
    const bar = document.querySelector('[data-design-id="film-bar"]');
    const btn = bar?.querySelector('[data-fb-open-drive]');
    return bar
      && /已存到手机云盘，\d+ 月 \d+ 日 \d{2}:\d{2}/.test(bar.innerText)
      && btn && !btn.classList.contains('pri') && btn.textContent.trim() === '再存一次'
      && !bar.querySelector('[data-fb-retry-drive]');
  }, undefined, {timeout: 10000});
  assert.equal(countUploads(), 1, 'initial save should upload once');
  await snapBoth(page, 'done');

  // 7b. File still on drive -> click "再存一次" -> no re-upload, shows "已经在手机云盘里"
  await page.locator('[data-fb-open-drive]').click();
  await page.locator('dialog.fb-dialog [data-fb-confirm]').click();
  await page.waitForFunction(() => !document.querySelector('dialog.fb-dialog'), undefined, {timeout: 10000});
  await page.waitForFunction(() => {
    const bar = document.querySelector('[data-design-id="film-bar"]');
    const btn = bar?.querySelector('[data-fb-open-drive]');
    return bar
      && /已经在手机云盘里，\d+ 月 \d+ 日 \d{2}:\d{2}/.test(bar.innerText)
      && btn && !btn.classList.contains('pri') && btn.textContent.trim() === '再存一次';
  }, undefined, {timeout: 10000});
  assert.equal(countUploads(), 1, 're-save while file exists on drive must not re-upload');

  // 7c. File deleted from drive -> click "再存一次" -> actually uploads, shows "已存到手机云盘"
  updateFake({files: [], used_bytes: 0, reserved_bytes: 0});
  await page.locator('[data-fb-open-drive]').click();
  await page.locator('dialog.fb-dialog [data-fb-confirm]').click();
  await page.waitForFunction(() => !document.querySelector('dialog.fb-dialog'), undefined, {timeout: 10000});
  await page.waitForFunction(() => {
    const bar = document.querySelector('[data-design-id="film-bar"]');
    const btn = bar?.querySelector('[data-fb-open-drive]');
    return bar
      && /已存到手机云盘，\d+ 月 \d+ 日 \d{2}:\d{2}/.test(bar.innerText)
      && btn && !btn.classList.contains('pri') && btn.textContent.trim() === '再存一次';
  }, undefined, {timeout: 10000});
  assert.equal(countUploads(), 2, 're-save after deletion on drive must actually upload');

  // 8. Broken / missing command -> "手机云盘的命令找不到了", no button
  writeJson(cfgPath, {command: ['/nonexistent/phone-drive-cli']});
  await page.reload({waitUntil: 'domcontentloaded'});
  await page.waitForFunction(() => {
    const bar = document.querySelector('[data-design-id="film-bar"]');
    return bar && bar.innerText.includes('手机云盘的命令找不到了') && !bar.querySelector('[data-fb-open-drive]') && !bar.querySelector('[data-fb-retry-drive]');
  }, undefined, {timeout: 10000});
  await snapBoth(page, 'broken');

  // 9. Also verify secondary button layout when deliver is ready ("回去再改" + "存到手机云盘" + primary "交回策划台")
  writeJson(cfgPath, {command: [fakeScript]});
  // Reset drive state file so v1 is idle again
  const filmsRoot = path.join(stateDir, 'films');
  for (const sub of fs.readdirSync(filmsRoot)) {
    const driveState = path.join(filmsRoot, sub, 'phone-drive.json');
    if (fs.existsSync(driveState)) fs.unlinkSync(driveState);
  }
  await page.route('**/api/desk/run/film.list', async route => {
    const resp = await route.fetch();
    const json = await resp.json();
    if (json?.data) {
      json.data.deliver = {
        available: true,
        reread: false,
        rehandoff: false,
        state: 'ready',
        versionId: null,
        at: null,
        message: '可以交回策划台',
      };
    }
    await route.fulfill({response: resp, body: JSON.stringify(json), contentType: 'application/json'});
  });
  await page.reload({waitUntil: 'domcontentloaded'});
  await page.waitForFunction(() => {
    const bar = document.querySelector('[data-design-id="film-bar"]');
    const driveBtn = bar?.querySelector('[data-fb-open-drive]');
    const delivBtn = bar?.querySelector('[data-fb-open-deliver]');
    return bar && bar.innerText.includes('这一版已经定了，能存到手机云盘') && driveBtn && !driveBtn.classList.contains('pri') && delivBtn && delivBtn.classList.contains('pri');
  }, undefined, {timeout: 10000});
  assert.equal(await page.locator('[data-fb-back]').count(), 1);
  await snapBoth(page, 'ready-secondary-with-deliver', {l41Shot: 'three-buttons-390.png'});

  assert.deepEqual(bad404s, [], `unexpected 404s: ${JSON.stringify(bad404s)}`);
  assert.deepEqual(errors, [], `page errors: ${JSON.stringify(errors)}`);
  console.log('FILM_DRIVE_UI_OK');
} finally {
  await browser.close();
}
"""
    try:
        proc = subprocess.run(
            [
                node, "--input-type=module", "-e", script,
                module, executable, base_url, cookie_name, cookie_value,
                project["id"], v1["versionId"], str(v1["byteSize"]),
                str(state_dir), str(fake["script"]), str(fake["state"]),
                str(fake["log"]), str(evidence_dir), str(l41_evidence_dir),
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert "FILM_DRIVE_UI_OK" in proc.stdout
        for name in (
            "unfinalized-1594.png",
            "unfinalized-390.png",
            "ready-primary-1594.png",
            "ready-primary-390.png",
            "dialog-1594.png",
            "uploading-1594.png",
            "uploading-390.png",
            "quota-failed-1594.png",
            "quota-failed-390.png",
            "done-1594.png",
            "done-390.png",
            "broken-1594.png",
            "broken-390.png",
            "ready-secondary-with-deliver-1594.png",
            "ready-secondary-with-deliver-390.png",
        ):
            assert (evidence_dir / name).is_file(), f"missing screenshot {name}"
        for name in ("two-buttons-390.png", "three-buttons-390.png"):
            assert (l41_evidence_dir / name).is_file(), f"missing l41 screenshot {name}"
    finally:
        server.shutdown()
        worker.join(timeout=5)
        server.server_close()

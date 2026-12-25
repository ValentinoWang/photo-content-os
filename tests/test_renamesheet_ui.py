"""F07 UI tests for studio/static/ui/renamesheet.js: static contracts, real walkthrough, and 3-viewport captures."""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from threading import Thread

import pytest

from scripts.atomic_write import write_bytes_atomic
from scripts.intake import archive_batch, asset_library_index
from scripts.media import file_sha256
from studio.server import serve

ROOT = Path(__file__).resolve().parents[1]
SHEET_JS = ROOT / "studio/static/ui/renamesheet.js"
ARCHIVE_DIR_REL = f"{archive_batch.ARCHIVE_ROOT_DIRNAME}/2026/20260515_山路"


def test_renamesheet_static_contracts_and_css_hygiene():
    assert SHEET_JS.exists(), "missing studio/static/ui/renamesheet.js"
    js = SHEET_JS.read_text(encoding="utf-8")

    assert "export function openRename(" in js
    assert "from '/ui/desk.js'" in js
    assert "toldOr(" in js
    assert "sec-title" in js
    assert 'data-typo-role' in js
    assert "field-label" in js
    assert "data-field" in js
    assert "改好这 " in js
    assert "撤回" in js
    assert "改好了 " in js
    assert "只改名字，作品里照样认得" in js
    assert "画面里是什么" in js
    assert "rns-sr-only" in js
    assert "归档清单没读到，名字已经改好" in js
    assert "这个名字已经有了，这一组先不改" in js
    assert "var(--f-mo)" not in js
    assert "width:44px;height:44px" in js
    assert "border-radius:50%" in js
    assert "focusInitialTarget" in js

    css = js.split("const RNS_CSS = `", 1)[1].split("`;", 1)[0]
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", css), "hardcoded hex color in renamesheet CSS"
    assert not re.search(r"\brgba?\(", css), "hardcoded rgb/rgba color in renamesheet CSS"
    assert not re.search(r"font-size:\s*\d", css), "hardcoded font-size in renamesheet CSS"
    without_hover_media = re.sub(r"@media\s*\(hover:\s*hover\)\s*\{(?:[^{}]|\{[^{}]*\})*\}", "", css)
    assert ":hover" not in without_hover_media, ":hover outside @media (hover:hover)"


def _make_sample_jpeg(color: tuple[int, int, int]) -> bytes:
    import io
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (240, 160), color)
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, 96, 240, 160), fill=(max(0, color[0] - 25), max(0, color[1] - 20), max(0, color[2] - 15)))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=82)
    return buf.getvalue()


WALKTHROUGH_SCRIPT = r"""
import { createRequire } from 'node:module';
const require = createRequire(import.meta.url);
const [modulePath, executable, payloadJson] = process.argv.slice(2);
const { chromium } = require(modulePath);
const payload = JSON.parse(payloadJson);

const launchOpts = { headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage'] };
if (executable) launchOpts.executablePath = executable;

const browser = await chromium.launch(launchOpts);
const report = { errors: [], notFound: [], typoSize: '', overflow: [], walkthrough: {}, checks: { sessionExpired: [] } };
try {
  const sessionCookie = [{
    name: payload.cookieName,
    value: payload.cookieValue,
    url: payload.base,
    httpOnly: true,
    sameSite: 'Strict',
  }];
  const ctx = await browser.newContext({
    viewport: { width: 1594, height: 884 },
    deviceScaleFactor: 2,
    reducedMotion: 'reduce',
  });
  await ctx.addCookies(sessionCookie);
  const page = await ctx.newPage();
  page.on('pageerror', err => report.errors.push(String(err)));
  page.on('response', resp => {
    if (resp.status() === 404 && !resp.url().includes('favicon.ico')) {
      report.notFound.push(resp.url());
    }
  });

  // Load real Studio projects page using real exchanged session cookie and wait for real boot.
  await page.goto(payload.base + '/#projects', { waitUntil: 'networkidle' });
  await page.waitForSelector('#desk-page, .side', { timeout: 15000 });
  await page.waitForTimeout(300);

  report.typoSize = await page.evaluate(() =>
    getComputedStyle(document.documentElement).getPropertyValue('--ty-body-size').trim()
  );

  // 1) REAL walkthrough against the live server (no page.route mocking!).
  const walkResult = await page.evaluate(async (data) => {
    const desk = await import('/ui/desk.js');
    const sheet = await import('/ui/renamesheet.js');
    const doneEvents = [];
    const handle = sheet.openRename({
      run: desk.run,
      mode: 'names',
      items: data.items,
      onDone: ev => doneEvents.push(ev),
    });

    const waitText = async (predicate, timeoutMs = 10000) => {
      const start = Date.now();
      while (Date.now() - start < timeoutMs) {
        const dialog = document.querySelector('dialog.rns-dialog');
        if (dialog && predicate(dialog)) return dialog;
        await new Promise(r => setTimeout(r, 80));
      }
      throw new Error('timeout waiting for dialog state');
    };

    const readyDlg = await waitText(d => Boolean(d.querySelector('[data-action="rename-apply"]:not(:disabled)')));
    const focusTag = document.activeElement?.tagName || '';
    const focusIsInput = Boolean(document.activeElement?.matches('input.rns-input'));
    const newNames = [...readyDlg.querySelectorAll('.rns-to')].map(n => n.textContent.trim());
    readyDlg.querySelector('[data-action="rename-apply"]').click();

    const doneDlg = await waitText(d => d.textContent.includes('改好了 3 个') && Boolean(d.querySelector('[data-action="rename-undo"]')));
    const doneMatches = (doneDlg.textContent.match(/改好了 3 个/g) || []).length;
    const afterApplyList = await desk.run('assets.list', {});
    const afterApplyNames = (afterApplyList?.data?.hits || []).map(h => h.fileName || h.title || '');
    doneDlg.querySelector('[data-action="rename-undo"]').click();
    await waitText(d => d.textContent.includes('已经撤回'));
    handle.close();
    return { newNames, doneMatches, focusTag, focusIsInput, afterApplyNames, doneCount: doneEvents.length };
  }, { items: payload.items });
  report.walkthrough = walkResult;
  await ctx.close();

  // 2) Captures at 3 viewports x 5 states reusing the authenticated live session cookie.
  const viewports = [
    { suffix: 'u', width: 1594, height: 884, scale: 2 },
    { suffix: 'd', width: 1920, height: 1080, scale: 1 },
    { suffix: 'm', width: 390, height: 844, scale: 2 },
  ];
  const states = ['normal', 'conflict', 'applying', 'done', 'error'];

  for (const vp of viewports) {
    for (const st of states) {
      const sctx = await browser.newContext({
        viewport: { width: vp.width, height: vp.height },
        deviceScaleFactor: vp.scale,
        reducedMotion: 'reduce',
      });
      await sctx.addCookies(sessionCookie);
      const sp = await sctx.newPage();
      sp.on('pageerror', err => report.errors.push(`${vp.suffix}/${st}: ${err}`));
      await sp.goto(payload.base + '/#projects', { waitUntil: 'networkidle' });
      await sp.waitForSelector('#desk-page, .side', { timeout: 15000 });
      await sp.waitForTimeout(250);

      const check = await sp.evaluate(async ({ mode, state, sampleItems }) => {
        const sheet = await import('/ui/renamesheet.js');
        const stubRun = async (op) => {
          if (state === 'error' && op === 'footage.rename.plan') {
            const e = new Error('fail');
            e.told = '素材索引读不到，原来的文件没有动。';
            throw e;
          }
          if (op === 'footage.rename.plan') {
            const groups = sampleItems.map((it, idx) => ({
              key: it.assetId,
              members: [{
                assetId: it.assetId,
                from: it.fileName,
                to: state === 'conflict' && idx === 1 ? 'OCCUPIED.JPG' : `20260515_山路_晚霞_0${idx + 1}.jpg`,
              }],
              conflict: state === 'conflict' && idx === 1
                ? { code: 'target_exists', message: '「OCCUPIED.JPG」这个名字已经有了，这一组先不改' }
                : null,
            }));
            const count = groups.filter(g => !g.conflict).length;
            return { data: { planId: 'pl-shot', revision: 1, groups, count } };
          }
          if (op === 'footage.rename.apply') {
            if (state === 'applying') return { data: { jobId: 'job-shot' } };
            return { data: { renameId: 'rn-shot', renamed: sampleItems.length, waitingDisk: 0, skipped: [] } };
          }
          if (op === 'jobs.show') {
            return { data: { state: 'running', progress: { done: 2, total: 3 }, step: '正在改名' } };
          }
          if (op === 'footage.rename.undo') {
            return { data: { jobId: 'job-undo' } };
          }
          return { data: {} };
        };

        const handle = sheet.openRename({ run: stubRun, mode, items: sampleItems });
        const wait = (ms) => new Promise(r => setTimeout(r, ms));
        await wait(250);
        if (state === 'applying' || state === 'done') {
          const btn = document.querySelector('[data-action="rename-apply"]');
          if (btn) btn.click();
          await wait(320);
        }
        const dlg = document.querySelector('dialog.rns-dialog');
        const hasHScroll = dlg ? dlg.scrollWidth > dlg.clientWidth + 1 : false;
        const pageHScroll = document.documentElement.scrollWidth > window.innerWidth + 1;
        const sessionExpiredShown = document.body.innerText.includes('这一页放太久了');
        const errDupCount = state === 'error' && dlg ? (dlg.textContent.match(/素材索引读不到/g) || []).length : 0;
        const doneDupCount = state === 'done' && dlg ? (dlg.textContent.match(/改好了 3 个/g) || []).length : 0;
        return { hasHScroll, pageHScroll, hasHandle: Boolean(handle), sessionExpiredShown, errDupCount, doneDupCount };
      }, { mode: 'names', state: st, sampleItems: payload.items });

      if (check.hasHScroll || check.pageHScroll) {
        report.overflow.push({ vp: vp.suffix, state: st, ...check });
      }
      if (check.sessionExpiredShown) {
        report.checks.sessionExpired.push(`${vp.suffix}/${st}`);
      }
      if (st === 'error' && check.errDupCount !== 1) {
        report.checks.errDup = check.errDupCount;
      }
      if (st === 'done' && check.doneDupCount !== 1) {
        report.checks.doneDup = check.doneDupCount;
      }
      const shot = await sp.screenshot({ fullPage: false, animations: 'disabled' });
      console.log(`PNG rns-${st}-${vp.suffix} ${shot.toString('base64')}`);
      await sctx.close();
    }
  }
} finally {
  await browser.close();
}
console.log('REPORT ' + JSON.stringify(report));
"""


def test_renamesheet_walkthrough_and_captures():
    try:
        from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright
        node, module = _resolve_node_and_playwright()
        executable = _resolve_browser_executable() or ""
    except Exception:
        module = os.environ.get("PLAYWRIGHT_MODULE")
        if not module:
            pytest.skip("Playwright browser unavailable in this environment")
        node = "node"
        executable = os.environ.get("VIDEO_RENDER_BROWSER") or ""

    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        state_dir = td_path / "state"
        media_root = td_path / "media"
        state_dir.mkdir(parents=True, exist_ok=True)
        (media_root / ARCHIVE_DIR_REL).mkdir(parents=True, exist_ok=True)
        old_env = os.environ.get("LOCAL_MEDIA_ROOT")
        os.environ["LOCAL_MEDIA_ROOT"] = str(media_root)
        server = serve(state_dir=state_dir, port=0)
        worker = Thread(target=server.serve_forever, args=(0.02,))
        worker.start()
        try:
            port = server.server_port
            app = next(
                cell.cell_contents
                for cell in server.RequestHandlerClass._write_request.__closure__
                if hasattr(cell.cell_contents, "direct_video")
            )
            app.media_root = media_root
            idx_path = app.asset_index_path
            idx_path.parent.mkdir(parents=True, exist_ok=True)
            asset_library_index._write(idx_path, asset_library_index.empty_index())

            items = []
            originals = []
            colors = [(92, 128, 102), (120, 96, 84), (72, 104, 134)]
            index = asset_library_index.empty_index()
            for i, color in enumerate(colors):
                aid = f"ui-rns-{i + 1}"
                fname = f"20260515_山路_原始_{i + 1:02d}.jpg"
                rel = f"{ARCHIVE_DIR_REL}/{fname}"
                data = _make_sample_jpeg(color)
                write_bytes_atomic(media_root / rel, data, random_temp=True, cleanup="error")
                sha = file_sha256(media_root / rel)
                index, _ = asset_library_index.upsert_asset(index, {
                    "asset_id": aid,
                    "title": f"原始{i + 1}",
                    "category": "风景",
                    "public_status": "internal",
                    "card_path": f"cards/{aid}.asset.md",
                    "icloud_copy": None,
                    "source_project": None,
                    "source": "archive",
                    "source_relative_path": rel,
                    "source_sha256": sha,
                    "source_size": len(data),
                    "originalFilename": f"IMG_{i + 1:04d}.JPG",
                    "place": "山路",
                    "notes": "",
                    "tags": [],
                    "uses": [],
                    "cuts": [],
                    "locations": [{"path": rel, "locationId": "local", "kind": "original", "verified": True, "sha256": sha}],
                })
                b64 = base64.b64encode(data).decode("ascii")
                items.append({
                    "assetId": aid,
                    "title": f"晚霞{i + 1}",
                    "fileName": fname,
                    "frame": f"data:image/jpeg;base64,{b64}",
                })
                originals.append((media_root / rel, sha))
            asset_library_index._write(idx_path, index)

            cookie_pair = server.desk_sessions.exchange(server.desk_sessions.link.split("#")[1]).split(";")[0]
            cookie_name, cookie_value = cookie_pair.split("=", 1)
            payload = json.dumps({
                "base": server.desk_sessions.origin,
                "cookieName": cookie_name,
                "cookieValue": cookie_value,
                "items": items,
            }, ensure_ascii=False)
            result = subprocess.run(
                [node, "--input-type=module", "-", module, executable, payload],
                input=WALKTHROUGH_SCRIPT,
                text=True,
                capture_output=True,
                cwd=ROOT,
                timeout=150,
            )
            assert result.returncode == 0, f"STDOUT:\n{result.stdout[-2000:]}\nSTDERR:\n{result.stderr[-3000:]}"

            out_dir = Path.home() / ".photo-content-os/evidence/f07-renamesheet"
            out_dir.mkdir(parents=True, exist_ok=True)
            saved = []
            report = None
            for line in result.stdout.splitlines():
                if line.startswith("PNG "):
                    _, name, b64 = line.split(" ", 2)
                    write_bytes_atomic(out_dir / f"{name}.png", base64.b64decode(b64), random_temp=True, cleanup="always")
                    saved.append(name)
                elif line.startswith("REPORT "):
                    report = json.loads(line[7:])

            assert report is not None, "missing REPORT output"
            assert report["errors"] == [], report["errors"]
            assert report["notFound"] == [], report["notFound"]
            assert report["typoSize"], "empty --ty-body-size"
            assert report["overflow"] == [], report["overflow"]
            assert report.get("checks", {}).get("sessionExpired") == [], report["checks"]
            assert "errDup" not in report.get("checks", {}), report["checks"]
            assert "doneDup" not in report.get("checks", {}), report["checks"]
            assert report["walkthrough"]["focusIsInput"] is True, report["walkthrough"]
            assert report["walkthrough"]["doneMatches"] == 1, report["walkthrough"]
            assert len(report["walkthrough"]["newNames"]) == 3
            new_stems = {Path(n).stem for n in report["walkthrough"]["newNames"]}
            seen_names = set(report["walkthrough"].get("afterApplyNames") or [])
            assert any(s in n or n in s for s in new_stems for n in seen_names), (new_stems, seen_names)
            assert len(saved) == 15

            # After walkthrough apply + undo, all 3 original files must be back on disk with original SHA-256!
            for orig_path, orig_sha in originals:
                assert orig_path.is_file(), f"missing reverted file {orig_path}"
                assert file_sha256(orig_path) == orig_sha
        finally:
            server.shutdown()
            worker.join()
            server.server_close()
            if old_env is None:
                os.environ.pop("LOCAL_MEDIA_ROOT", None)
            else:
                os.environ["LOCAL_MEDIA_ROOT"] = old_env


F20C_SCRIPT = r"""
import { createRequire } from 'node:module';
const require = createRequire(import.meta.url);
const [modulePath, executable, payloadJson] = process.argv.slice(2);
const { chromium } = require(modulePath);
const payload = JSON.parse(payloadJson);

const launchOpts = { headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage'] };
if (executable) launchOpts.executablePath = executable;

const browser = await chromium.launch(launchOpts);
const report = { errors: [], checks: {} };
try {
  const sessionCookie = [{
    name: payload.cookieName,
    value: payload.cookieValue,
    url: payload.base,
    httpOnly: true,
    sameSite: 'Strict',
  }];
  const viewports = [
    { suffix: 'd', width: 1594, height: 884, scale: 1 },
    { suffix: 'm', width: 390, height: 844, scale: 2 },
  ];
  const scenarios = [
    {
      name: 'waiting',
      applied: { renameId: 'rn-wait', renamed: 3, waitingFiles: 2, waitingDisk: 0, skipped: [] },
    },
    {
      name: 'waiting-zero',
      applied: { renameId: 'rn-wait-0', renamed: 0, waitingFiles: 2, waitingDisk: 0, skipped: [] },
      noShot: true,
    },
    {
      name: 'skipped-2',
      applied: {
        renameId: 'rn-skip2',
        renamed: 2,
        waitingDisk: 0,
        skipped: [
          {
            assetId: 's1',
            fileName: '20260515_山路_甲_01.jpg',
            code: 'target_exists',
            message: '「20260515_山路_乙_01.jpg」这个名字已经有了，这一组先不改（暂存 .rns-hide123.jpg）',
          },
          {
            assetId: 's2',
            fileName: '20260515_山路_丙_01.jpg',
            code: 'left_on_temp',
            message: '「20260515_山路_丙_01.jpg」改不回去，那个名字被别的文件占了，它现在叫「.rns-keep99.jpg」',
          },
        ],
      },
    },
    {
      name: 'skipped-6',
      applied: {
        renameId: 'rn-skip6',
        renamed: 1,
        waitingDisk: 0,
        skipped: [1, 2, 3, 4, 5, 6].map(n => ({
          assetId: `sk-${n}`,
          fileName: `20260515_山路_跳过_${String(n).padStart(2, '0')}.jpg`,
          code: 'target_exists',
          message: `第 ${n} 个目标名字已经有了，这一组先不改`,
        })),
      },
    },
  ];

  for (const vp of viewports) {
    for (const sc of scenarios) {
      const ctx = await browser.newContext({
        viewport: { width: vp.width, height: vp.height },
        deviceScaleFactor: vp.scale,
        reducedMotion: 'reduce',
      });
      await ctx.addCookies(sessionCookie);
      const page = await ctx.newPage();
      page.on('pageerror', err => report.errors.push(`${vp.suffix}/${sc.name}: ${err}`));
      await page.goto(payload.base + '/#projects', { waitUntil: 'networkidle' });
      await page.waitForSelector('#desk-page, .side', { timeout: 15000 });
      await page.waitForTimeout(200);

      const res = await page.evaluate(async ({ scenario, sampleItems }) => {
        const sheet = await import('/ui/renamesheet.js');
        const stubRun = async (op) => {
          if (op === 'footage.rename.plan') {
            return {
              data: {
                planId: 'pl-f20c',
                revision: 1,
                count: sampleItems.length,
                groups: sampleItems.map((it, i) => ({
                  key: it.assetId,
                  members: [{ assetId: it.assetId, from: it.fileName, to: `20260515_山路_新_${i + 1}.jpg` }],
                  conflict: null,
                })),
              },
            };
          }
          if (op === 'footage.rename.apply') {
            return { data: scenario.applied };
          }
          if (op === 'footage.rename.undo') {
            return { data: { undone: 0, skipped: [{ assetId: 'e1', message: '外接盘没插上。插回来会先改完，那时再点一次撤回' }] } };
          }
          return { data: {} };
        };
        const handle = sheet.openRename({ run: stubRun, mode: 'names', items: sampleItems });
        const wait = ms => new Promise(r => setTimeout(r, ms));
        await wait(220);
        document.querySelector('[data-action="rename-apply"]')?.click();
        await wait(250);
        const dlg = document.querySelector('dialog.rns-dialog');
        const box = dlg?.querySelector('.rns-state');
        const boxRect = box ? box.getBoundingClientRect() : { width: 0, height: 0 };
        const undoBtn = dlg?.querySelector('[data-action="rename-undo"]');
        const undoRect = undoBtn ? undoBtn.getBoundingClientRect() : { width: 0, height: 0 };
        const rowsBefore = [...(dlg?.querySelectorAll('.rns-skipped-item') || [])].map(n => {
          const r = n.getBoundingClientRect();
          return { text: n.textContent.trim(), w: r.width, h: r.height };
        });
        const toggleBtn = dlg?.querySelector('[data-action="rename-skipped-all"]');
        const toggleRect = toggleBtn ? toggleBtn.getBoundingClientRect() : { width: 0, height: 0 };
        const text = dlg?.textContent || '';
        const hasWarn = Boolean(box?.classList.contains('is-warn'));
        const hasHScroll = dlg ? dlg.scrollWidth > dlg.clientWidth + 1 : true;
        return { text, hasWarn, hasHScroll, boxRect: { w: boxRect.width, h: boxRect.height }, undoEnabled: Boolean(undoBtn && !undoBtn.disabled), undoRect: { w: undoRect.width, h: undoRect.height }, rowsBefore, toggleRect: { w: toggleRect.width, h: toggleRect.height }, toggleText: toggleBtn?.textContent?.trim() || '', hasHandle: Boolean(handle) };
      }, { scenario: sc, sampleItems: payload.items });

      report.checks[`${sc.name}-${vp.suffix}`] = res;
      if (!sc.noShot) {
        const shot = await page.screenshot({ fullPage: false, animations: 'disabled' });
        console.log(`PNG f20c-${sc.name}-${vp.suffix} ${shot.toString('base64')}`);
      }
      if (sc.name === 'skipped-6') {
        const afterExpand = await page.evaluate(() => {
          document.querySelector('[data-action="rename-skipped-all"]')?.click();
          return [...document.querySelectorAll('.rns-skipped-item')].map(n => {
            const r = n.getBoundingClientRect();
            return { w: r.width, h: r.height };
          });
        });
        report.checks[`${sc.name}-expanded-${vp.suffix}`] = afterExpand;
      }
      await ctx.close();
    }
  }
} finally {
  await browser.close();
}
console.log('REPORT ' + JSON.stringify(report));
"""


def test_renamesheet_f20c_waiting_and_skipped_states():
    try:
        from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright
        node, module = _resolve_node_and_playwright()
        executable = _resolve_browser_executable() or ""
    except Exception:
        module = os.environ.get("PLAYWRIGHT_MODULE")
        if not module:
            pytest.skip("Playwright browser unavailable in this environment")
        node = "node"
        executable = os.environ.get("VIDEO_RENDER_BROWSER") or ""

    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        state_dir = td_path / "state"
        media_root = td_path / "media"
        state_dir.mkdir(parents=True, exist_ok=True)
        (media_root / ARCHIVE_DIR_REL).mkdir(parents=True, exist_ok=True)
        old_env = os.environ.get("LOCAL_MEDIA_ROOT")
        os.environ["LOCAL_MEDIA_ROOT"] = str(media_root)
        server = serve(state_dir=state_dir, port=0)
        worker = Thread(target=server.serve_forever, args=(0.02,))
        worker.start()
        try:
            items = [
                {"assetId": f"f20c-{i}", "title": f"素材{i}", "fileName": f"20260515_山路_原_{i:02d}.jpg"}
                for i in (1, 2, 3)
            ]
            cookie_pair = server.desk_sessions.exchange(server.desk_sessions.link.split("#")[1]).split(";")[0]
            cookie_name, cookie_value = cookie_pair.split("=", 1)
            payload = json.dumps({
                "base": server.desk_sessions.origin,
                "cookieName": cookie_name,
                "cookieValue": cookie_value,
                "items": items,
            }, ensure_ascii=False)
            result = subprocess.run(
                [node, "--input-type=module", "-", module, executable, payload],
                input=F20C_SCRIPT,
                text=True,
                capture_output=True,
                cwd=ROOT,
                timeout=150,
            )
            assert result.returncode == 0, f"STDOUT:\n{result.stdout[-2000:]}\nSTDERR:\n{result.stderr[-3000:]}"

            out_dir = Path.home() / ".photo-content-os/evidence/pdesk-f20c"
            out_dir.mkdir(parents=True, exist_ok=True)
            report = None
            for line in result.stdout.splitlines():
                if line.startswith("PNG "):
                    _, name, b64 = line.split(" ", 2)
                    write_bytes_atomic(out_dir / f"{name}.png", base64.b64decode(b64), random_temp=True, cleanup="always")
                elif line.startswith("REPORT "):
                    report = json.loads(line[7:])

            assert report is not None
            assert report["errors"] == [], report["errors"]
            checks = report["checks"]
            for vp in ("d", "m"):
                w = checks[f"waiting-{vp}"]
                assert w["hasWarn"] is True, w
                assert w["boxRect"]["w"] > 0 and w["boxRect"]["h"] > 0, w
                assert w["hasHScroll"] is False, w
                assert "改好了 3 个，还有 2 个在外接盘上没改完" in w["text"], w["text"]
                assert "插回外接盘，会自己接着改" in w["text"], w["text"]
                assert w["undoEnabled"] is True and w["undoRect"]["w"] > 0 and w["undoRect"]["h"] > 0, w

                wz = checks[f"waiting-zero-{vp}"]
                assert wz["hasWarn"] is True, wz
                assert "外接盘拔掉了，还有 2 个没改完" in wz["text"], wz["text"]
                assert "插回外接盘，会自己接着改" in wz["text"], wz["text"]
                assert wz["undoEnabled"] is True and wz["undoRect"]["w"] > 0 and wz["undoRect"]["h"] > 0, wz

                s2 = checks[f"skipped-2-{vp}"]
                assert "没改的 2 个" in s2["text"], s2["text"]
                assert len(s2["rowsBefore"]) == 2, s2
                assert all(r["w"] > 0 and r["h"] > 0 for r in s2["rowsBefore"]), s2
                assert ".rns-hide123.jpg" not in s2["text"], s2["text"]
                assert ".rns-keep99.jpg" in s2["text"], s2["text"]

                s6 = checks[f"skipped-6-{vp}"]
                assert "没改的 6 个" in s6["text"], s6["text"]
                assert len(s6["rowsBefore"]) == 4, s6
                assert all(r["w"] > 0 and r["h"] > 0 for r in s6["rowsBefore"]), s6
                assert s6["toggleText"] == "看全部" and s6["toggleRect"]["w"] > 0 and s6["toggleRect"]["h"] > 0, s6
                s6e = checks[f"skipped-6-expanded-{vp}"]
                assert len(s6e) == 6 and all(r["w"] > 0 and r["h"] > 0 for r in s6e), s6e
        finally:
            server.shutdown()
            worker.join()
            server.server_close()
            if old_env is None:
                os.environ.pop("LOCAL_MEDIA_ROOT", None)
            else:
                os.environ["LOCAL_MEDIA_ROOT"] = old_env


F20D_SCRIPT = r"""
import { pathToFileURL } from 'node:url';
const [modulePath, executable, payloadRaw] = process.argv.slice(2);
const payload = JSON.parse(payloadRaw);
const pw = await import(pathToFileURL(modulePath).href);
const chromium = pw.chromium || pw.default?.chromium;
const launchOpts = { headless: true };
if (executable) launchOpts.executablePath = executable;
const browser = await chromium.launch(launchOpts);

const report = { errors: [], checks: {} };
try {
  const sessionCookie = [{
    name: payload.cookieName,
    value: payload.cookieValue,
    url: payload.base,
    httpOnly: true,
    sameSite: 'Strict',
  }];
  const viewports = [
    { suffix: 'd', width: 1594, height: 884, scale: 1 },
    { suffix: 'm', width: 390, height: 844, scale: 2 },
  ];
  const scenarios = [
    {
      name: 'backup-only',
      applied: { renameId: 'rn-bak', renamed: 3, waitingFiles: 0, waitingDisk: 3, skipped: [] },
    },
    {
      name: 'files-only',
      applied: { renameId: 'rn-files', renamed: 3, waitingFiles: 2, waitingDisk: 0, skipped: [] },
    },
    {
      name: 'both-waiting',
      applied: { renameId: 'rn-both', renamed: 3, waitingFiles: 2, waitingDisk: 3, skipped: [] },
    },
    {
      name: 'undo-waiting',
      applied: { renameId: 'rn-undo-w', renamed: 1, waitingFiles: 1, waitingDisk: 0, skipped: [] },
      doUndo: true,
      undoResp: {
        undone: 0,
        skipped: [
          {
            assetId: 'f20d-1',
            fileName: '20260515_山路_原_01.jpg',
            code: 'waiting_disk',
            message: '外接盘没插上。插回来会先改完，那时再点一次撤回',
          },
        ],
      },
    },
    {
      name: 'zero-renamed-backup-only',
      applied: { renameId: 'rn-zero-bak', renamed: 0, waitingFiles: 0, waitingDisk: 3, skipped: [] },
      noShot: true,
    },
  ];

  for (const vp of viewports) {
    for (const sc of scenarios) {
      const ctx = await browser.newContext({
        viewport: { width: vp.width, height: vp.height },
        deviceScaleFactor: vp.scale,
        reducedMotion: 'reduce',
      });
      await ctx.addCookies(sessionCookie);
      const page = await ctx.newPage();
      page.on('pageerror', err => report.errors.push(`${vp.suffix}/${sc.name}: ${err}`));
      await page.goto(payload.base + '/#projects', { waitUntil: 'networkidle' });
      await page.waitForSelector('#desk-page, .side', { timeout: 15000 });
      await page.waitForTimeout(200);

      const res = await page.evaluate(async ({ scenario, sampleItems }) => {
        const sheet = await import('/ui/renamesheet.js');
        const stubRun = async (op) => {
          if (op === 'footage.rename.plan') {
            return {
              data: {
                planId: 'pl-f20d',
                revision: 1,
                count: sampleItems.length,
                groups: sampleItems.map((it, i) => ({
                  key: it.assetId,
                  members: [{ assetId: it.assetId, from: it.fileName, to: `20260515_山路_新_${i + 1}.jpg` }],
                  conflict: null,
                })),
              },
            };
          }
          if (op === 'footage.rename.apply') {
            return { data: scenario.applied };
          }
          if (op === 'footage.rename.undo') {
            return { data: scenario.undoResp || { undone: 0, skipped: [] } };
          }
          return { data: {} };
        };
        const handle = sheet.openRename({ run: stubRun, mode: 'names', items: sampleItems });
        const wait = ms => new Promise(r => setTimeout(r, ms));
        await wait(220);
        document.querySelector('[data-action="rename-apply"]')?.click();
        await wait(250);
        if (scenario.doUndo) {
          document.querySelector('[data-action="rename-undo"]')?.click();
          await wait(250);
        }
        const dlg = document.querySelector('dialog.rns-dialog');
        const box = dlg?.querySelector('.rns-state');
        const boxRect = box ? box.getBoundingClientRect() : { width: 0, height: 0 };
        const cs = box ? getComputedStyle(box) : null;
        const undoBtn = dlg?.querySelector('[data-action="rename-undo"]');
        const undoRect = undoBtn ? undoBtn.getBoundingClientRect() : { width: 0, height: 0 };
        const skipItems = [...(dlg?.querySelectorAll('.rns-skipped-item') || [])].map(n => {
          const r = n.getBoundingClientRect();
          return { text: n.textContent.trim(), w: r.width, h: r.height };
        });
        const notes = [...(box?.querySelectorAll('p') || [])].map(n => {
          const r = n.getBoundingClientRect();
          return { text: n.textContent.trim(), w: r.width, h: r.height };
        });
        const strong = box?.querySelector('strong');
        const strongRect = strong ? strong.getBoundingClientRect() : { width: 0, height: 0 };
        const hasHScroll = dlg ? dlg.scrollWidth > dlg.clientWidth + 1 : true;
        return {
          text: dlg?.textContent || '',
          strongText: strong?.textContent?.trim() || '',
          strongRect: { w: strongRect.width, h: strongRect.height },
          notes,
          hasOk: Boolean(box?.classList.contains('is-ok')),
          hasWarn: Boolean(box?.classList.contains('is-warn')),
          bg: cs?.backgroundColor || '',
          color: cs?.color || '',
          borderColor: cs?.borderColor || '',
          boxRect: { w: boxRect.width, h: boxRect.height },
          undoPresent: Boolean(undoBtn),
          undoEnabled: Boolean(undoBtn && !undoBtn.disabled),
          undoRect: { w: undoRect.width, h: undoRect.height },
          skipItems,
          hasHScroll,
          hasHandle: Boolean(handle),
        };
      }, { scenario: sc, sampleItems: payload.items });

      report.checks[`${sc.name}-${vp.suffix}`] = res;
      if (!sc.noShot) {
        const shot = await page.screenshot({ fullPage: false, animations: 'disabled' });
        console.log(`PNG f20d-${sc.name}-${vp.suffix} ${shot.toString('base64')}`);
      }
      await ctx.close();
    }
  }
} finally {
  await browser.close();
}
console.log('REPORT ' + JSON.stringify(report));
"""


def test_renamesheet_f20d_four_waiting_states_and_screenshots():
    try:
        from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright
        node, module = _resolve_node_and_playwright()
        executable = _resolve_browser_executable() or ""
    except Exception:
        module = os.environ.get("PLAYWRIGHT_MODULE")
        if not module:
            pytest.skip("Playwright browser unavailable in this environment")
        node = "node"
        executable = os.environ.get("VIDEO_RENDER_BROWSER") or ""

    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        state_dir = td_path / "state"
        media_root = td_path / "media"
        state_dir.mkdir(parents=True, exist_ok=True)
        (media_root / ARCHIVE_DIR_REL).mkdir(parents=True, exist_ok=True)
        old_env = os.environ.get("LOCAL_MEDIA_ROOT")
        os.environ["LOCAL_MEDIA_ROOT"] = str(media_root)
        server = serve(state_dir=state_dir, port=0)
        worker = Thread(target=server.serve_forever, args=(0.02,))
        worker.start()
        try:
            items = [
                {"assetId": f"f20d-{i}", "title": f"素材{i}", "fileName": f"20260515_山路_原_{i:02d}.jpg"}
                for i in (1, 2, 3)
            ]
            cookie_pair = server.desk_sessions.exchange(server.desk_sessions.link.split("#")[1]).split(";")[0]
            cookie_name, cookie_value = cookie_pair.split("=", 1)
            payload = json.dumps({
                "base": server.desk_sessions.origin,
                "cookieName": cookie_name,
                "cookieValue": cookie_value,
                "items": items,
            }, ensure_ascii=False)
            result = subprocess.run(
                [node, "--input-type=module", "-", module, executable, payload],
                input=F20D_SCRIPT,
                text=True,
                capture_output=True,
                cwd=ROOT,
                timeout=150,
            )
            assert result.returncode == 0, f"STDOUT:\n{result.stdout[-2000:]}\nSTDERR:\n{result.stderr[-3000:]}"

            out_dir = Path.home() / ".photo-content-os/evidence/pdesk-f20d"
            out_dir.mkdir(parents=True, exist_ok=True)
            report = None
            for line in result.stdout.splitlines():
                if line.startswith("PNG "):
                    _, name, b64 = line.split(" ", 2)
                    write_bytes_atomic(out_dir / f"{name}.png", base64.b64decode(b64), random_temp=True, cleanup="always")
                elif line.startswith("REPORT "):
                    report = json.loads(line[7:])

            assert report is not None
            assert report["errors"] == [], report["errors"]
            checks = report["checks"]
            for vp in ("d", "m"):
                bak = checks[f"backup-only-{vp}"]
                fil = checks[f"files-only-{vp}"]
                both = checks[f"both-waiting-{vp}"]
                undo = checks[f"undo-waiting-{vp}"]
                zbak = checks[f"zero-renamed-backup-only-{vp}"]

                # 1. Backup-only: GREEN (is-ok), distinct color from warn, visible box & note.
                assert bak["hasOk"] is True and bak["hasWarn"] is False, bak
                assert bak["boxRect"]["w"] > 0 and bak["boxRect"]["h"] > 0, bak
                assert bak["strongRect"]["w"] > 0 and bak["strongRect"]["h"] > 0, bak
                assert bak["strongText"] == "改好了 3 个", bak
                assert any(n["text"] == "外接盘上的 3 份，插上后自己跟着改名" and n["w"] > 0 and n["h"] > 0 for n in bak["notes"]), bak
                assert "没改完" not in bak["text"], bak
                assert "插回外接盘，会自己接着改" not in bak["text"], bak
                assert bak["undoEnabled"] is True and bak["undoRect"]["w"] > 0 and bak["undoRect"]["h"] > 0, bak
                assert bak["hasHScroll"] is False, bak

                # 2. Files-only: YELLOW (is-warn), computed colors differ from green backup-only.
                assert fil["hasWarn"] is True and fil["hasOk"] is False, fil
                assert fil["boxRect"]["w"] > 0 and fil["boxRect"]["h"] > 0, fil
                assert fil["bg"] and bak["bg"] and fil["bg"] != bak["bg"], (fil["bg"], bak["bg"])
                assert fil["color"] and bak["color"] and fil["color"] != bak["color"], (fil["color"], bak["color"])
                assert fil["strongText"] == "改好了 3 个，还有 2 个在外接盘上没改完", fil
                assert any(n["text"] == "插回外接盘，会自己接着改" and n["w"] > 0 and n["h"] > 0 for n in fil["notes"]), fil
                assert "插上后自己跟着改名" not in fil["text"], fil
                assert fil["hasHScroll"] is False, fil

                # 3. Both waiting: YELLOW (is-warn), shows BOTH messages with positive dimensions.
                assert both["hasWarn"] is True and both["hasOk"] is False, both
                assert both["bg"] == fil["bg"] and both["color"] == fil["color"], (both, fil)
                assert both["boxRect"]["w"] > 0 and both["boxRect"]["h"] > 0, both
                assert both["strongText"] == "改好了 3 个，还有 2 个在外接盘上没改完", both
                assert any(n["text"] == "插回外接盘，会自己接着改" and n["w"] > 0 and n["h"] > 0 for n in both["notes"]), both
                assert any(n["text"] == "外接盘上的 3 份，插上后自己跟着改名" and n["w"] > 0 and n["h"] > 0 for n in both["notes"]), both
                assert both["hasHScroll"] is False, both

                # 4. Undo while waiting: YELLOW (is-warn), clear non-misleading copy, visible skipped row.
                assert undo["hasWarn"] is True and undo["hasOk"] is False, undo
                assert undo["bg"] == fil["bg"] and undo["color"] == fil["color"], (undo, fil)
                assert undo["boxRect"]["w"] > 0 and undo["boxRect"]["h"] > 0, undo
                assert len(undo["skipItems"]) == 1 and undo["skipItems"][0]["w"] > 0 and undo["skipItems"][0]["h"] > 0, undo
                assert "外接盘没插上。插回来会先改完，那时再点一次撤回" in undo["text"], undo
                assert "外接盘没插上，插回来会先改完，再撤回" not in undo["text"], undo
                assert undo["hasHScroll"] is False, undo

                # 5. canUndoResult follows waitingFiles (0 renamed + 0 waitingFiles + 3 waitingDisk -> no undo button).
                assert zbak["undoPresent"] is False, zbak
        finally:
            server.shutdown()
            worker.join()
            server.server_close()
            if old_env is None:
                os.environ.pop("LOCAL_MEDIA_ROOT", None)
            else:
                os.environ["LOCAL_MEDIA_ROOT"] = old_env
